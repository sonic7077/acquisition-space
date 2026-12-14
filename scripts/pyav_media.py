"""Pure-Python PyAV + Pillow media utilities with transparent FFmpeg fallback.

Allows audio decoding, WAV resampling, MP4/H.264+AAC encoding, media probing,
frame extraction, video validation, and CJK font resolution to work reliably
even on headless Linux servers where system `ffmpeg`/`ffprobe` binaries or
desktop fonts are not installed.
"""
from __future__ import annotations

from fractions import Fraction
import glob
import io
import math
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import NamedTemporaryFile
import wave

import numpy as np
from PIL import Image, ImageFont

CJK_FONT_CANDIDATES = (
    r'C:\Windows\Fonts\msyhbd.ttc',
    r'C:\Windows\Fonts\simhei.ttf',
    '/System/Library/Fonts/Hiragino Sans GB.ttc',
    '/System/Library/Fonts/PingFang.ttc',
    '/System/Library/Fonts/STHeiti Medium.ttc',
    '/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc',
    '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
    '/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc',
    '/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc',
    '/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc',
    '/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc',
    '/usr/share/fonts/truetype/wqy/wqy-microhei.ttc',
    '/usr/share/fonts/truetype/arphic/uming.ttc',
    '/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf',
)

CJK_FONT_GLOBS = (
    '/usr/share/fonts/**/*Noto*CJK*',
    '/usr/share/fonts/**/*NotoSansSC*',
    '/usr/share/fonts/**/*SourceHan*',
    '/usr/share/fonts/**/*WenQuanYi*',
    '/usr/share/fonts/**/*wqy*',
    '/usr/share/fonts/**/*DroidSansFallback*',
    '/usr/local/share/fonts/**/*CJK*',
    '/usr/local/share/fonts/**/*NotoSansSC*',
)

CJK_FONT_URLS = (
    'https://cdn.jsdelivr.net/gh/googlefonts/noto-cjk@main/Sans/SubsetOTF/SC/NotoSansSC-Bold.otf',
    'https://raw.githubusercontent.com/googlefonts/noto-cjk/main/Sans/SubsetOTF/SC/NotoSansSC-Bold.otf',
)


def _is_executable_file(path: str | Path | None) -> bool:
    if not path:
        return False
    p = Path(path).expanduser()
    return p.is_file() and os.access(p, os.X_OK)


def _managed_bin(name: str) -> str | None:
    runtime_dir = os.environ.get('ACQUISITION_VIDEO_RUNTIME_DIR', '').strip()
    if not runtime_dir and os.environ.get('ACQUISITION_DATA_DIR', '').strip():
        runtime_dir = str(Path(os.environ['ACQUISITION_DATA_DIR']).expanduser().resolve() / 'video-runtime')
    if runtime_dir:
        cand = Path(runtime_dir).expanduser() / 'bin' / name
        if _is_executable_file(cand):
            return str(cand)
    return None


def ffmpeg_bin() -> str | None:
    for cand in (os.environ.get('PIXKIT_FFMPEG', '').strip(), shutil.which('ffmpeg'), _managed_bin('ffmpeg')):
        if _is_executable_file(cand):
            return str(Path(cand).expanduser())
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if _is_executable_file(exe):
            return exe
    except Exception:
        pass
    return None


def ffprobe_bin() -> str | None:
    for cand in (shutil.which('ffprobe'), _managed_bin('ffprobe')):
        if _is_executable_file(cand):
            return str(Path(cand).expanduser())
    return None


def pyav_available() -> bool:
    try:
        import av
        codecs = av.codecs_available
        return bool(('libx264' in codecs or 'h264' in codecs) and 'aac' in codecs)
    except Exception:
        return False


def media_backend() -> str:
    env_ff = os.environ.get('PIXKIT_FFMPEG', '').strip()
    if _is_executable_file(env_ff) or _is_executable_file(shutil.which('ffmpeg')):
        return 'ffmpeg'
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if _is_executable_file(exe):
            return 'imageio-ffmpeg'
    except Exception:
        pass
    if pyav_available():
        return 'pyav'
    return 'none'


def media_ready() -> bool:
    return media_backend() != 'none'


def _font_cache_dir() -> Path:
    base = Path(os.environ.get('XDG_CACHE_HOME') or (Path.home() / '.cache'))
    return base / 'acquisition-space' / 'fonts'


def _download_cached_cjk_font() -> str | None:
    cache_dir = _font_cache_dir()
    target = cache_dir / 'NotoSansSC-Bold.otf'
    if target.is_file() and target.stat().st_size > 100_000:
        return str(target)
    try:
        import httpx
    except Exception:
        return None
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    for url in CJK_FONT_URLS:
        tmp_path = None
        try:
            with httpx.Client(timeout=httpx.Timeout(20, connect=8), follow_redirects=True) as client:
                resp = client.get(url)
                if resp.status_code != 200 or len(resp.content) < 100_000:
                    continue
                with NamedTemporaryFile(dir=cache_dir, prefix='.font-', suffix='.otf', delete=False) as tmp:
                    tmp.write(resp.content)
                    tmp_path = Path(tmp.name)
                ImageFont.truetype(str(tmp_path), 24)
                tmp_path.replace(target)
                return str(target)
        except Exception:
            if tmp_path:
                tmp_path.unlink(missing_ok=True)
    return None


def find_cjk_font(*, allow_download: bool = False) -> str | None:
    for env_key in ('PIXKIT_FONT', 'ACQUISITION_PRESENTER_FONT'):
        p = os.environ.get(env_key, '').strip()
        if p and os.path.isfile(p):
            return p
    cache_dir = _font_cache_dir()
    if cache_dir.is_dir():
        for ext in ('*.otf', '*.ttf', '*.ttc'):
            hits = sorted(cache_dir.glob(ext))
            for hit in hits:
                if hit.is_file() and hit.stat().st_size > 50_000:
                    return str(hit)
    for path in CJK_FONT_CANDIDATES:
        if os.path.isfile(path):
            return path
    for pattern in CJK_FONT_GLOBS:
        for hit in sorted(glob.glob(pattern, recursive=True)):
            if os.path.isfile(hit) and hit.lower().endswith(('.ttf', '.otf', '.ttc')):
                return hit
    if allow_download:
        downloaded = _download_cached_cjk_font()
        if downloaded:
            return downloaded
    return None


def find_any_font(*, allow_download: bool = False) -> str | None:
    cjk = find_cjk_font(allow_download=allow_download)
    if cjk:
        return cjk
    for pattern in ('/usr/share/fonts/**/*.ttc', '/usr/share/fonts/**/*.ttf', '/usr/share/fonts/**/*.otf'):
        for hit in sorted(glob.glob(pattern, recursive=True)):
            if os.path.isfile(hit):
                return hit
    return None


def load_font(size: int, *, allow_download: bool = False):
    path = find_any_font(allow_download=allow_download)
    if path:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            pass
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def probe_media(path: str | Path) -> dict:
    """Return ffprobe-compatible {'streams': [...], 'format': {'duration': ...}}."""
    file_path = Path(path)
    probe = ffprobe_bin()
    if probe:
        result = subprocess.run(
            [probe, '-v', 'error', '-protocol_whitelist', 'file',
             '-show_streams', '-show_format', '-of', 'json', str(file_path)],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=25,
        )
        return __import__('json').loads(result.stdout)

    import av

    streams: list[dict] = []
    with av.open(str(file_path)) as container:
        fmt_dur = (container.duration / av.time_base) if container.duration is not None else 0.0
        for s in container.streams:
            s_dur = float(s.duration * s.time_base) if (s.duration is not None and s.time_base) else fmt_dur
            if s.type == 'video':
                rate = s.average_rate or s.base_rate or Fraction(0, 1)
                rate_str = f'{rate.numerator}/{rate.denominator}' if isinstance(rate, Fraction) else str(rate)
                disp = getattr(s, 'disposition', None)
                attached_pic = 1 if (disp and 'attached_pic' in str(disp).lower()) else 0
                streams.append({
                    'codec_type': 'video',
                    'codec_name': s.codec_context.name,
                    'width': int(s.codec_context.width),
                    'height': int(s.codec_context.height),
                    'avg_frame_rate': rate_str,
                    'duration': f'{s_dur:.6f}',
                    'disposition': {'attached_pic': attached_pic},
                })
            elif s.type == 'audio':
                streams.append({
                    'codec_type': 'audio',
                    'codec_name': s.codec_context.name,
                    'sample_rate': str(int(s.codec_context.sample_rate or 0)),
                    'channels': int(s.codec_context.channels or 0),
                    'duration': f'{s_dur:.6f}',
                })
        if fmt_dur <= 0 and streams:
            fmt_dur = max(float(st.get('duration') or 0) for st in streams)
    return {'streams': streams, 'format': {'duration': f'{fmt_dur:.6f}'}}


def decode_audio_to_pcm(
    audio_bytes: bytes,
    *,
    sample_rate: int = 24000,
    channels: int = 1,
    input_format: str = 'mp3',
) -> bytes:
    if not audio_bytes:
        raise ValueError('音频数据为空')
    fmt = 'wav' if audio_bytes[:4] in (b'RIFF', b'RF64') else input_format
    ff = ffmpeg_bin()
    if ff:
        cmd = [
            ff, '-nostdin', '-hide_banner', '-loglevel', 'error',
            '-f', fmt, '-i', 'pipe:0',
            '-ac', str(channels), '-ar', str(sample_rate), '-f', 's16le', 'pipe:1',
        ]
        completed = subprocess.run(cmd, input=audio_bytes, capture_output=True, check=True, timeout=60)
        return completed.stdout

    import av

    layout = 'mono' if channels == 1 else 'stereo'
    resampler = av.AudioResampler(format='s16', layout=layout, rate=sample_rate)
    chunks: list[bytes] = []
    open_kwargs = {'format': fmt} if fmt in ('mp3', 'wav', 'flac', 'ogg', 'aac') else {}
    try:
        container = av.open(io.BytesIO(audio_bytes), **open_kwargs)
    except Exception:
        container = av.open(io.BytesIO(audio_bytes))
    with container:
        audio_streams = [s for s in container.streams if s.type == 'audio']
        if not audio_streams:
            raise ValueError('音频流不存在')
        for frame in container.decode(audio_streams[0]):
            for resampled in resampler.resample(frame):
                chunks.append(resampled.to_ndarray().tobytes())
        for resampled in resampler.resample(None):
            chunks.append(resampled.to_ndarray().tobytes())
    return b''.join(chunks)


def convert_audio_to_wav(
    src: str | Path,
    dst: str | Path,
    *,
    sample_rate: int = 16000,
    channels: int = 1,
    max_seconds: float | None = None,
) -> Path:
    src_path, dst_path = Path(src), Path(dst)
    ff = ffmpeg_bin()
    if ff:
        cmd = [
            ff, '-y', '-hide_banner', '-loglevel', 'error', '-nostdin',
            '-protocol_whitelist', 'file',
            '-threads', '1', '-i', str(src_path), '-map', '0:a:0',
            '-ac', str(channels), '-ar', str(sample_rate), '-c:a', 'pcm_s16le',
        ]
        if max_seconds is not None:
            cmd.extend(['-t', str(max_seconds)])
        cmd.append(str(dst_path))
        subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=90, check=True)
        return dst_path

    import av

    layout = 'mono' if channels == 1 else 'stereo'
    resampler = av.AudioResampler(format='s16', layout=layout, rate=sample_rate)
    max_bytes = int(max_seconds * sample_rate * channels * 2) if max_seconds is not None else None
    written = 0
    with av.open(str(src_path)) as container, wave.open(str(dst_path), 'wb') as out_wav:
        audio_streams = [s for s in container.streams if s.type == 'audio']
        if not audio_streams:
            raise ValueError('未找到可提取的音轨')
        out_wav.setnchannels(channels)
        out_wav.setsampwidth(2)
        out_wav.setframerate(sample_rate)
        for frame in container.decode(audio_streams[0]):
            for resampled in resampler.resample(frame):
                raw = resampled.to_ndarray().tobytes()
                if max_bytes is not None and written + len(raw) > max_bytes:
                    raw = raw[:max(0, max_bytes - written)]
                if raw:
                    out_wav.writeframes(raw)
                    written += len(raw)
                if max_bytes is not None and written >= max_bytes:
                    return dst_path
        for resampled in resampler.resample(None):
            raw = resampled.to_ndarray().tobytes()
            if max_bytes is not None and written + len(raw) > max_bytes:
                raw = raw[:max(0, max_bytes - written)]
            if raw:
                out_wav.writeframes(raw)
                written += len(raw)
    return dst_path


def extract_frame_rgb(video_path: str | Path, at_seconds: float = 0.5) -> Image.Image:
    import av

    with av.open(str(video_path)) as container:
        video_stream = container.streams.video[0]
        target = max(0.0, float(at_seconds))
        if target > 0 and video_stream.time_base:
            try:
                container.seek(int(target / float(video_stream.time_base)), stream=video_stream, backward=True)
            except Exception:
                pass
        chosen = None
        for frame in container.decode(video_stream):
            chosen = frame
            pts = float(frame.pts * video_stream.time_base) if (frame.pts is not None and video_stream.time_base) else 0.0
            if pts >= target - 0.05:
                break
        if chosen is None:
            raise ValueError('无法读取视频画面帧')
        return chosen.to_image().convert('RGB')


def read_wav_stereo_float(path: str | Path, target_sr: int = 44100) -> np.ndarray:
    """Read WAV (or any audio) into a contiguous (N, 2) float32 array in [-1, 1]."""
    p = Path(path)
    try:
        with wave.open(str(p), 'rb') as wf:
            sr = wf.getframerate()
            ch = wf.getnchannels()
            sw = wf.getsampwidth()
            raw = wf.readframes(wf.getnframes())
        if sw == 2:
            arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
            if ch == 1:
                stereo = np.stack([arr, arr], axis=1)
            else:
                stereo = arr.reshape(-1, ch)[:, :2]
            if sr == target_sr or len(stereo) == 0:
                return stereo
            new_len = max(1, int(round(len(stereo) * target_sr / sr)))
            x_old = np.linspace(0.0, 1.0, len(stereo), endpoint=False)
            x_new = np.linspace(0.0, 1.0, new_len, endpoint=False)
            left = np.interp(x_new, x_old, stereo[:, 0])
            right = np.interp(x_new, x_old, stereo[:, 1])
            return np.stack([left, right], axis=1).astype(np.float32)
    except Exception:
        pass
    pcm = decode_audio_to_pcm(p.read_bytes(), sample_rate=target_sr, channels=2, input_format='wav')
    arr = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    return arr.reshape(-1, 2)


def mix_audio_tracks_pcm16(
    voice_wav: str | Path | None,
    sfx_wav: str | Path,
    *,
    t_from: float = 0.0,
    duration: float | None = None,
    sample_rate: int = 44100,
) -> np.ndarray:
    """Mix voice + sfx WAV into stereo int16 PCM with +3dB gain and 0.95 soft limiter."""
    sfx = read_wav_stereo_float(sfx_wav, target_sr=sample_rate)
    start_idx = max(0, int(round(t_from * sample_rate)))
    sfx = sfx[start_idx:]
    if voice_wav:
        voice = read_wav_stereo_float(voice_wav, target_sr=sample_rate)[start_idx:]
        length = int(round(duration * sample_rate)) if duration is not None else max(len(voice), len(sfx))
        out = np.zeros((max(1, length), 2), dtype=np.float32)
        v_len = min(len(voice), len(out))
        s_len = min(len(sfx), len(out))
        out[:v_len] += voice[:v_len]
        out[:s_len] += sfx[:s_len]
    else:
        length = int(round(duration * sample_rate)) if duration is not None else len(sfx)
        out = np.zeros((max(1, length), 2), dtype=np.float32)
        s_len = min(len(sfx), len(out))
        out[:s_len] += sfx[:s_len]
    # +3 dB boost + smooth limiter at 0.95 matching pixkit's ffmpeg filter chain
    out *= 1.4125375
    limit = 0.95
    over = np.abs(out) > limit
    if np.any(over):
        out[over] = np.sign(out[over]) * (limit + (1.0 - limit) * np.tanh((np.abs(out[over]) - limit) / (1.0 - limit)))
    return np.clip(out * 32767.0, -32768, 32767).astype(np.int16)


def encode_video_pyav(
    frame_iter,
    width: int,
    height: int,
    fps: int,
    out_path: str | Path,
    *,
    pcm_audio: np.ndarray | None = None,
    audio_rate: int = 44100,
    audio_layout: str = 'stereo',
    crf: int = 18,
    preset: str = 'medium',
    audio_bitrate: int = 192000,
) -> Path:
    """Stream RGB PIL Images (or HxWx3 uint8 ndarrays) + PCM16 audio into H.264/AAC MP4 via PyAV."""
    import av

    target = Path(out_path)
    with av.open(str(target), mode='w', options={'movflags': '+faststart'}) as container:
        vstream = container.add_stream('libx264', rate=int(fps))
        vstream.width = int(width)
        vstream.height = int(height)
        vstream.pix_fmt = 'yuv420p'
        vstream.options = {'preset': preset, 'crf': str(crf)}

        astream = None
        if pcm_audio is not None and len(pcm_audio) > 0:
            astream = container.add_stream('aac', rate=int(audio_rate))
            astream.layout = audio_layout
            astream.bit_rate = int(audio_bitrate)

        for frame_obj in frame_iter:
            if isinstance(frame_obj, Image.Image):
                if frame_obj.mode != 'RGB':
                    frame_obj = frame_obj.convert('RGB')
                arr = np.asarray(frame_obj, dtype=np.uint8)
            else:
                arr = np.asarray(frame_obj, dtype=np.uint8)
            vframe = av.VideoFrame.from_ndarray(arr, format='rgb24')
            for packet in vstream.encode(vframe):
                container.mux(packet)
        for packet in vstream.encode():
            container.mux(packet)

        if astream is not None and pcm_audio is not None:
            resampler = av.AudioResampler(format='fltp', layout=audio_layout, rate=int(audio_rate))
            samples_per_chunk = 1024
            total = pcm_audio.shape[0]
            for offset in range(0, total, samples_per_chunk):
                chunk = np.ascontiguousarray(pcm_audio[offset:offset + samples_per_chunk], dtype=np.int16)
                aframe = av.AudioFrame.from_ndarray(chunk.reshape(1, -1), format='s16', layout=audio_layout)
                aframe.sample_rate = int(audio_rate)
                for resampled in resampler.resample(aframe):
                    for packet in astream.encode(resampled):
                        container.mux(packet)
            for resampled in resampler.resample(None):
                for packet in astream.encode(resampled):
                    container.mux(packet)
            for packet in astream.encode():
                container.mux(packet)
    return target


def sample_gray_frames_pyav(video_path: str | Path, width: int = 64, height: int = 36, min_samples: int = 8) -> bytes:
    """Decode entire video & audio streams via PyAV, returning concatenated grayscale thumbnails."""
    import av

    with av.open(str(video_path)) as container:
        vstream = container.streams.video[0]
        astream = container.streams.audio[0] if container.streams.audio else None
        dur = (container.duration / av.time_base) if container.duration else 1.0
        interval = 1.0 / max(2.0, min_samples / max(0.25, dur))
        next_t = 0.0
        chunks: list[bytes] = []
        streams = [vstream, astream] if astream else [vstream]
        for packet in container.demux(streams):
            for frame in packet.decode():
                if isinstance(frame, av.VideoFrame):
                    t = float(frame.pts * vstream.time_base) if (frame.pts is not None and vstream.time_base) else next_t
                    if t + 1e-6 >= next_t:
                        thumb = frame.to_image().convert('L').resize((width, height))
                        chunks.append(thumb.tobytes())
                        next_t = t + interval
    return b''.join(chunks)
