"""Isolated subprocess worker for faster-whisper transcription.

Running CTranslate2 / ONNX Runtime / WhisperModel in a short-lived child process ensures:
1. Any native crash or Linux OOM-kill never terminates the main uvicorn HTTP server (preventing Nginx 502).
2. 100% of model & runtime memory is immediately reclaimed by the OS on process exit.
3. CPU scheduling priority (nice +10) and bounded thread counts keep web API responses snappy.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
import wave


def _lower_priority() -> None:
    try:
        if hasattr(os, 'nice'):
            os.nice(10)
    except OSError:
        pass


def _emit_progress(percent: int, stage: str = '') -> None:
    clamped = max(0, min(100, int(percent)))
    if stage:
        sys.stderr.write(f'STAGE:{clamped}:{stage}\n')
    else:
        sys.stderr.write(f'PROGRESS:{clamped}\n')
    sys.stderr.flush()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Isolated faster-whisper transcription worker')
    parser.add_argument('--model-dir', required=True)
    parser.add_argument('--audio', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--threads', type=int, default=1)
    parser.add_argument('--beam-size', type=int, default=3)
    parser.add_argument('--language', default='')
    parser.add_argument('--initial-prompt', default='')
    args = parser.parse_args(argv)

    _lower_priority()

    import numpy as np
    from faster_whisper import WhisperModel

    _emit_progress(0, '加载本机 Whisper 模型')
    threads = max(1, min(4, int(args.threads or 1)))
    beam_size = max(1, min(5, int(args.beam_size or 3)))
    model = WhisperModel(
        args.model_dir,
        device='cpu',
        compute_type='int8',
        cpu_threads=threads,
        local_files_only=True,
    )

    audio_path = Path(args.audio)
    duration = 0.0
    audio_input: object = str(audio_path)
    try:
        with wave.open(str(audio_path), 'rb') as wav:
            rate = wav.getframerate()
            channels = wav.getnchannels()
            width = wav.getsampwidth()
            frames = wav.getnframes()
            if rate:
                duration = frames / rate
            if rate == 16_000 and channels == 1 and width == 2 and frames > 0:
                pcm = wav.readframes(frames)
                audio_input = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    except (wave.Error, EOFError):
        duration = 0.0

    default_prompt = (
        '以下是简体中文保险与家庭保障口播，请按原话使用简体中文和规范标点逐字记录。'
        '常见专业词：百万医疗险、重疾险、意外险、防癌险、癌症复发险、定期寿险、增额终身寿险、年金险、税优健康险、'
        '惠民保、城乡居民医保、职工医保、社保、免健康告知、健康告知、核保、标体、除外、加费、延期、拒保、'
        '既往症、并发症、免赔额、等待期、保额、保费、理赔、报销比例、续保、保证续保、豁免、住院津贴、门诊、住院。'
    )
    prompt_text = (
        (args.initial_prompt or '').strip()
        or os.environ.get('FASTER_WHISPER_INITIAL_PROMPT', '').strip()
        or default_prompt
    )
    kwargs: dict[str, object] = {
        'task': 'transcribe',
        'beam_size': beam_size,
        'temperature': 0.0,
        'condition_on_previous_text': False if args.language else True,
        'initial_prompt': prompt_text,
    }
    if args.language:
        kwargs['language'] = args.language

    _emit_progress(1, '识别语音')
    try:
        segments, _info = model.transcribe(audio_input, vad_filter=True, **kwargs)
    except Exception as exc:
        sys.stderr.write(f'WARN:vad_filter_failed:{type(exc).__name__}\n')
        sys.stderr.flush()
        segments, _info = model.transcribe(audio_input, vad_filter=False, **kwargs)

    parts: list[str] = []
    last_reported = 0
    for seg in segments:
        piece = (seg.text or '').strip()
        if piece:
            parts.append(piece)
        if duration > 0:
            pct = min(99, max(1, int(seg.end * 100 / duration)))
            if pct >= last_reported + 5:
                last_reported = pct
                _emit_progress(pct)

    out_path = Path(args.output)
    tmp_path = out_path.with_suffix(out_path.suffix + '.tmp')
    tmp_path.write_text('\n'.join(parts), encoding='utf-8')
    os.replace(tmp_path, out_path)
    _emit_progress(100)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
