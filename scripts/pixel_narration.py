"""Build local voiceover and measured caption cues for a Pixel Explainer job."""

import argparse
import json
import math
import os
import importlib.util
from pathlib import Path
import re
import subprocess
import struct
import sys
import wave

if __package__:
    from .video_schemes import NARRATION_SPEED
else:
    from video_schemes import NARRATION_SPEED

KOKORO_REPO = "hexgrad/Kokoro-82M-v1.1-zh"
DEFAULT_KOKORO_PYTHON = Path.home() / ".local/share/acquisition-space/pixel-tts/bin/python"
VOICE_PACKS = {"male": "zm_010", "female": "zf_001"}


def default_kokoro_python():
    configured = os.environ.get("ACQUISITION_PIXEL_TTS_DIR", "").strip()
    if configured:
        return Path(configured).expanduser().resolve() / "bin/python"
    return DEFAULT_KOKORO_PYTHON
MAX_JOB_BYTES = 64 * 1024
MAX_SCRIPT_CHARS = 2500
MAX_AUDIO_SECONDS = 300
MAX_REFERENCE_BYTES = 10 * 1024 * 1024
QWEN_SAMPLE_RATE = 24000
SUBTITLE_LENGTH = 48
REFERENCE_FORMATS = {".wav": "wav", ".mp3": "mp3", ".m4a": "mov", ".flac": "flac"}
TEMPO_TIMEOUT_EXIT = 4


class TempoTimeout(Exception):
    pass


def split_narration(body):
    sentences = re.findall(r"[^。！？!?；;\n]+[。！？!?；;]*|[。！？!?；;]+", body)
    segments = []
    for sentence in sentences:
        for start in range(0, len(sentence), SUBTITLE_LENGTH):
            if segment := sentence[start:start + SUBTITLE_LENGTH].strip():
                segments.append(segment)
    return segments


def load_job(manifest):
    if manifest.is_symlink() or not manifest.is_file():
        raise ValueError("无法读取配音任务")
    with manifest.open("rb") as stream:
        raw = stream.read(MAX_JOB_BYTES + 1)
    if len(raw) > MAX_JOB_BYTES:
        raise ValueError("配音任务超过大小限制")
    job = json.loads(raw)
    if not isinstance(job, dict):
        raise ValueError("配音任务格式无效")
    body = job.get("body")
    if not isinstance(body, str) or len(body) > MAX_SCRIPT_CHARS or not body.strip():
        raise ValueError("配音正文须为 1 至 2500 字")
    voice = job.get("voice")
    if voice not in ("male", "female", "clone"):
        raise ValueError("请选择默认男声、默认女声或克隆声音")
    if voice == "clone":
        engine = job.get("clone_engine", "spark")
        if engine not in ("spark", "qwen"):
            raise ValueError("声音克隆引擎不受支持")
        job["clone_engine"] = engine
        audio = Path(job.get("reference_audio") or "")
        if (audio.is_symlink() or audio.resolve().parent != manifest.resolve().parent
                or not audio.is_file() or audio.stat().st_size > MAX_REFERENCE_BYTES):
            raise ValueError("参考音频须为任务目录内不超过 10 MB 的文件")
        job["reference_audio"] = str(audio.resolve())
        reference_text = job.get("reference_text") or ""
        if not isinstance(reference_text, str) or len(reference_text) > 500:
            raise ValueError("参考音频转写最多 500 字")
        job["reference_text"] = reference_text.strip()
    return job


def change_tempo(pcm, sample_rate, speed):
    command = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
               "-f", "s16le", "-ar", str(sample_rate), "-ac", "1", "-i", "pipe:0",
               "-af", f"atempo={speed:g}", "-f", "s16le", "pipe:1"]
    try:
        return subprocess.run(command, input=pcm, capture_output=True, check=True, timeout=30).stdout
    except subprocess.TimeoutExpired:
        # Reuse the synthesized PCM if FFmpeg is slow to start.
        print("FFmpeg 语速处理超时，正在重试", file=sys.stderr)
    try:
        return subprocess.run(command, input=pcm, capture_output=True, check=True, timeout=60).stdout
    except subprocess.TimeoutExpired:
        raise TempoTimeout from None


def clean_clone_pauses(pcm, sample_rate):
    if not pcm or len(pcm) % 2:
        return b''
    frame = max(1, sample_rate // 50) * 2
    voiced = []
    for start in range(0, len(pcm), frame):
        samples = list(struct.iter_unpack('<h', pcm[start:start + frame]))
        rms = math.sqrt(sum(value * value for (value,) in samples) / len(samples))
        if rms >= 260:
            voiced.append(start)
    if len(voiced) < 3:
        return b''
    padding = 4 * frame
    kept = []
    start = max(0, voiced[0] - padding)
    for first, second in zip(voiced, voiced[1:]):
        if second - first > 35 * frame:
            kept.append(pcm[start:first + frame + padding])
            kept.append(bytes(12 * frame))
            start = second - padding
    kept.append(pcm[start:voiced[-1] + frame + padding])
    return b''.join(kept)


def write_narration(output, sentences, sample_rate, synthesize, *, speed=NARRATION_SPEED, cloning=False):
    if not sentences:
        raise ValueError("稿件没有可朗读的内容")
    cursor = 0
    pause = round(sample_rate / (5 * speed))
    captions = []
    with wave.open(str(output / "narration.wav"), "wb") as audio:
        audio.setparams((1, 2, sample_rate, 0, "NONE", "not compressed"))
        for index, sentence in enumerate(sentences):
            pcm = synthesize(sentence)
            if cloning:
                pcm = clean_clone_pauses(pcm, sample_rate)
                if not pcm:
                    pcm = clean_clone_pauses(synthesize(sentence), sample_rate)
                if not pcm:
                    raise ValueError(f'本人配音第 {index + 1} 段没有检测到人声，请检查参考录音后重试')
            if pcm and len(pcm) % 2 == 0 and speed != 1:
                pcm = change_tempo(pcm, sample_rate, speed)
            if not pcm or len(pcm) % 2:
                raise ValueError("配音引擎返回无效音频")
            if index:
                audio.writeframes(b"\0\0" * pause)
                cursor += pause
            end = cursor + len(pcm) // 2
            if end > sample_rate * MAX_AUDIO_SECONDS:
                raise ValueError("配音成品超出 5 分钟，请缩短正文")
            audio.writeframes(pcm)
            captions.append([round(cursor / sample_rate, 4), round(end / sample_rate, 4), sentence])
            cursor = end
    (output / "captions.json").write_text(json.dumps(captions, ensure_ascii=False), encoding="utf-8")


def pcm16(samples):
    import numpy as np

    samples = np.asarray(samples, dtype=np.float32).reshape(-1)
    if not np.isfinite(samples).all():
        raise ValueError("配音引擎返回无效音频")
    return (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2").tobytes()


def kokoro_synthesizer(voice):
    from kokoro import KModel, KPipeline
    from loguru import logger
    import torch

    logger.remove()
    if importlib.util.find_spec("en_core_web_sm") is None:
        raise ValueError("本地配音缺少英文词音素模型，请联系管理员")
    torch.set_num_threads(2)
    model = KModel(repo_id=KOKORO_REPO).to("cpu").eval()
    english = KPipeline(lang_code="a", repo_id=KOKORO_REPO, model=False)

    def english_phonemes(text):
        return next((result.phonemes for result in english(text)), "")

    pipeline = KPipeline(lang_code="z", repo_id=KOKORO_REPO, model=model, en_callable=english_phonemes)
    pack = pipeline.load_voice(VOICE_PACKS[voice])

    def synthesize(text):
        return b"".join(pcm16(result.audio.detach().cpu().numpy())
                        for result in pipeline(text, voice=pack) if result.audio is not None)

    return 24000, synthesize


def prepare_reference(job, directory, sample_rate):
    prepared = directory / "voice-reference.wav"
    audio_format = REFERENCE_FORMATS.get(Path(job["reference_audio"]).suffix.lower())
    if audio_format is None:
        raise ValueError("参考音频支持 WAV、MP3、M4A、FLAC")
    demuxer_options = ["-enable_drefs", "0", "-use_absolute_path", "0"] if audio_format == "mov" else []
    subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-protocol_whitelist", "file",
         "-f", audio_format, *demuxer_options, "-i", job["reference_audio"],
         "-map", "0:a:0", "-t", "30", "-ac", "1", "-ar", str(sample_rate), "-c:a", "pcm_s16le", str(prepared)],
        check=True, capture_output=True, timeout=30,
    )
    with wave.open(str(prepared), "rb") as audio:
        if audio.getnframes() < sample_rate * 2:
            raise ValueError("参考音频需要至少 2 秒清晰人声")
    return prepared


def spark_synthesizer(job, directory):
    model_dir = Path(job["spark_model_dir"]).resolve()
    source_dir = Path(job["spark_root"]).resolve()
    if not (source_dir / "cli/SparkTTS.py").is_file() or not (model_dir / "config.yaml").is_file():
        raise ValueError("Spark-TTS 源代码或已获许可的模型目录不可用")
    sys.path.insert(0, str(source_dir))
    from cli.SparkTTS import SparkTTS
    import torch

    if torch.backends.mps.is_available():
        device = torch.device("mps")
    elif torch.cuda.is_available():
        device = torch.device("cuda:0")
    else:
        device = torch.device("cpu")
        torch.set_num_threads(2)
    prepared = prepare_reference(job, directory, 16000)
    model = SparkTTS(model_dir, device)
    prompt_text = job["reference_text"] or None

    def synthesize(text):
        result = model.inference(text, prepared, prompt_text=prompt_text)
        if isinstance(result, torch.Tensor):
            result = result.detach().cpu().numpy()
        return pcm16(result)

    return int(model.sample_rate), synthesize


def qwen_synthesizer(job):
    import mlx.core as mx
    import numpy as np
    from mlx_audio.tts.utils import load_model

    model_dir = Path(job["qwen_model_dir"]).resolve()
    if not (model_dir / "config.json").is_file():
        raise ValueError("Qwen3-TTS 本地模型目录不可用")
    model = load_model(str(model_dir))
    sample_rate = int(model.sample_rate)
    reference_text = job["reference_text"]
    if not reference_text:
        raise ValueError("Qwen3-TTS 克隆需要与参考录音匹配的逐字稿")
    with wave.open(job["reference_audio"], "rb") as audio:
        if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (1, 2, sample_rate):
            raise ValueError("Qwen3-TTS 参考录音格式不匹配")
        samples = np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2")
    reference = mx.array(samples.astype(np.float32) / 32768)

    def synthesize(text):
        # Qwen emits acoustic tokens at 12 Hz. Bound decoding on each short segment
        # so a missed stop token cannot keep a worker synthesizing one sentence.
        budget = min(320, max(96, 5 * len(text) + 40))
        return b"".join(pcm16(result.audio) for result in model.generate(
            text, ref_audio=reference, ref_text=reference_text, lang_code="Chinese",
            max_tokens=budget, temperature=0.7,
        ))

    return sample_rate, synthesize


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--run-engine", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    manifest = args.manifest.absolute()
    try:
        job = load_job(manifest)
        cloning = job["voice"] == "clone"
        engine = job.get("clone_engine") if cloning else None
        required = {"spark": ("spark_python", "spark_root", "spark_model_dir"),
                    "qwen": ("qwen_python", "qwen_model_dir")}
        if cloning and not all(job.get(key) for key in required[engine]):
            name = "Qwen3-TTS" if engine == "qwen" else "Spark-TTS"
            raise ValueError(f"请管理员配置 {name} 环境和本地模型")
        if not args.run_engine:
            executable = job[f"{engine}_python"] if cloning else (job.get("kokoro_python") or default_kokoro_python())
            python = Path(executable).expanduser().absolute()
            if not python.is_file() or not os.access(python, os.X_OK):
                raise ValueError("本机配音运行环境未安装，请联系管理员")
            os.environ["HF_HUB_OFFLINE"] = "1"
            os.environ["TRANSFORMERS_OFFLINE"] = "1"
            os.environ["PYTORCH_ENABLE_MPS_FALLBACK"] = "1"
            os.execv(str(python), [str(python), str(Path(__file__).resolve()),
                                   "--manifest", str(manifest), "--run-engine"])
        else:
            directory = manifest.parent
            if engine == "qwen":
                sample_rate, synthesize = qwen_synthesizer(job)
            elif cloning:
                sample_rate, synthesize = spark_synthesizer(job, directory)
            else:
                sample_rate, synthesize = kokoro_synthesizer(job["voice"])
            write_narration(directory, split_narration(job["body"]), sample_rate, synthesize, cloning=cloning)
    except TempoTimeout:
        print("FFmpeg 语速处理重试后仍超时", file=sys.stderr)
        return TEMPO_TIMEOUT_EXIT
    except (ValueError, OSError, RuntimeError, ImportError, subprocess.SubprocessError) as error:
        if isinstance(error, ValueError):
            print(str(error), file=sys.stderr)
        else:
            print(f"本地配音失败（{type(error).__name__}），请核对模型、语音或参考音频", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
