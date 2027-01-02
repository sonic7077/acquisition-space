"""Audio -> word-level timeline aligner (official pixel-explainer-video compatible).

Outputs:
  words.json     [[start_sec, end_sec, "word"], ...]   -- read by pixkit.Timeline & lanshu_runtime
  segments.txt   one line per segment "start-end text" -- human-readable verification

Supports system ffmpeg, imageio_ffmpeg, or PyAV fallback for PCM decoding.
"""
from __future__ import annotations

import argparse
import gc
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import numpy as np

try:
    from scripts.whisper_lock import acquire_whisper_lock
except ImportError:
    from whisper_lock import acquire_whisper_lock  # type: ignore


def find_ffmpeg() -> str | None:
    for cand in (
        os.environ.get('PIXKIT_FFMPEG'),
        shutil.which('ffmpeg'),
        os.path.join(os.path.expanduser('~'), 'tools', 'ffbin', 'ffmpeg.exe'),
    ):
        if cand and os.path.exists(cand) and os.access(cand, os.X_OK):
            return cand
    try:
        import imageio_ffmpeg

        bundled = imageio_ffmpeg.get_ffmpeg_exe()
        if bundled and os.path.exists(bundled) and os.access(bundled, os.X_OK):
            return bundled
    except Exception:
        pass
    return None


def decode_audio_16k_mono(audio_path: str | Path) -> np.ndarray:
    ff = find_ffmpeg()
    if ff:
        proc = subprocess.run(
            [ff, '-v', 'error', '-i', str(audio_path), '-ac', '1', '-ar', '16000', '-f', 's16le', '-'],
            capture_output=True,
            check=True,
        )
        return np.frombuffer(proc.stdout, np.int16).astype(np.float32) / 32768.0
    try:
        from scripts.pyav_media import decode_audio_mono_float
    except ImportError:
        from pyav_media import decode_audio_mono_float  # type: ignore
    return decode_audio_mono_float(Path(audio_path), sample_rate=16000)


def transcribe_words(
    audio_path: str | Path,
    outdir: str | Path,
    *,
    model: str = 'small',
    prompt: str = '',
    language: str = 'zh',
    beam_size: int = 5,
) -> list[list]:
    from faster_whisper import WhisperModel

    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    audio = decode_audio_16k_mono(audio_path)
    words: list[list] = []
    lines: list[str] = []
    with acquire_whisper_lock(timeout=300):
        whisper = WhisperModel(model, device='cpu', compute_type='int8')
        try:
            segs, _ = whisper.transcribe(
                audio,
                language=language,
                beam_size=max(1, int(beam_size)),
                word_timestamps=True,
                condition_on_previous_text=False,
                initial_prompt=prompt or None,
            )
            for seg in segs:
                for w in seg.words or ():
                    words.append([round(float(w.start), 2), round(float(w.end), 2), str(w.word)])
                lines.append(f'{seg.start:7.2f}-{seg.end:7.2f} {seg.text.strip()}')
        finally:
            del whisper
            gc.collect()
    (out / 'words.json').write_text(json.dumps(words, ensure_ascii=False), encoding='utf-8')
    (out / 'segments.txt').write_text('\n'.join(lines), encoding='utf-8')
    return words


def main() -> None:
    ap = argparse.ArgumentParser(description='Transcribe audio into word-level timestamps.')
    ap.add_argument('audio')
    ap.add_argument('outdir')
    ap.add_argument('--model', default='small')
    ap.add_argument('--prompt', default='', help='Domain terms to improve recognition accuracy')
    ap.add_argument('--beam-size', type=int, default=5, help='Whisper decoding beam size (1 = fast alignment)')
    args = ap.parse_args()
    words = transcribe_words(args.audio, args.outdir, model=args.model, prompt=args.prompt, beam_size=args.beam_size)
    duration = words[-1][1] if words else 0.0
    print(f'Aligned {len(words)} words ({duration:.1f}s) -> {args.outdir}', flush=True)


if __name__ == '__main__':
    main()
