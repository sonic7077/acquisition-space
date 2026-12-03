"""Private, reusable Spark-TTS reference audio owned by the signed-in administrator."""

import hashlib
from io import BytesIO
import os
from pathlib import Path
import struct
import subprocess
from tempfile import NamedTemporaryFile, TemporaryDirectory
import wave

from cryptography.fernet import InvalidToken
from fastapi import File, Form, HTTPException, Request, UploadFile

from .security import admin_only


REFERENCE_LIMIT = 10 * 1024 * 1024
SAMPLE_RATE = 16_000
SAMPLE_WIDTH = 2
REFERENCE_FORMATS = {
    '.wav': 'wav', '.mp3': 'mp3', '.m4a': 'mov', '.flac': 'flac',
    '.webm': 'matroska', '.ogg': 'ogg',
}


def reference_path(app, user_id):
    owner = hashlib.sha256(user_id.encode()).hexdigest()
    return app.state.data_dir / 'pixel-voices' / owner


def has_reference(app, user_id):
    return reference_path(app, user_id).is_file()


def read_reference(app, user_id):
    try:
        saved = reference_path(app, user_id).read_bytes()
        contents = app.state.secrets.cipher.decrypt(saved)
        text_length, = struct.unpack_from('>H', contents)
        end = 2 + text_length
        if not contents[end:].startswith(b'RIFF'):
            return None
        return contents[end:], contents[2:end].decode('utf-8')
    except (FileNotFoundError, InvalidToken, UnicodeDecodeError, struct.error):
        return None


def save_reference(app, user_id, raw, transcript):
    target = reference_path(app, user_id)
    target.parent.mkdir(mode=0o700, exist_ok=True)
    text = transcript.encode('utf-8')
    # Store the transcript and WAV in one authenticated record so they change together.
    encrypted = app.state.secrets.cipher.encrypt(struct.pack('>H', len(text)) + text + raw)
    with NamedTemporaryFile(dir=target.parent, prefix='.upload-', delete=False) as staged:
        try:
            staged.write(encrypted)
            staged.flush()
            os.fsync(staged.fileno())
            staged.close()
            os.replace(staged.name, target)
        finally:
            Path(staged.name).unlink(missing_ok=True)


def normalize_reference(app, upload):
    extension = Path(upload.filename or '').suffix.lower()
    demuxer = REFERENCE_FORMATS.get(extension)
    if not demuxer:
        raise HTTPException(422, '参考音频支持 WAV、MP3、M4A、FLAC、WebM、Ogg')
    raw = upload.file.read(REFERENCE_LIMIT + 1)
    if not 0 < len(raw) <= REFERENCE_LIMIT:
        raise HTTPException(422, '参考音频须大于 0 且不超过 10 MB')

    # A seekable input supports M4A files whose metadata follows the audio stream.
    with TemporaryDirectory(dir=app.state.data_dir, prefix='pixel-voice-check-') as folder:
        source = Path(folder) / 'sample'
        source.write_bytes(raw)
        demux_options = ['-enable_drefs', '0', '-use_absolute_path', '0'] if demuxer == 'mov' else []
        try:
            result = subprocess.run(
                ['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error', '-xerror',
                 '-protocol_whitelist', 'file,pipe', '-f', demuxer, *demux_options,
                 '-i', str(source), '-map', '0:a:0', '-t', '30', '-ac', '1',
                 '-ar', str(SAMPLE_RATE), '-c:a', 'pcm_s16le', '-f', 's16le', 'pipe:1'],
                capture_output=True, check=True, timeout=25,
                env={key: os.environ[key] for key in ('PATH', 'LANG', 'LC_ALL') if key in os.environ},
            )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            raise HTTPException(422, '无法读取参考音频，请核对格式或重新录制') from None
        except OSError:
            raise HTTPException(503, '本机语音处理环境不可用，请联系管理员') from None
    if len(result.stdout) < SAMPLE_RATE * SAMPLE_WIDTH * 2:
        raise HTTPException(422, '参考音频需要至少 2 秒清晰人声')
    normalized = BytesIO()
    with wave.open(normalized, 'wb') as audio:
        audio.setnchannels(1)
        audio.setsampwidth(SAMPLE_WIDTH)
        audio.setframerate(SAMPLE_RATE)
        audio.writeframes(result.stdout)
    return normalized.getvalue()


def register(app, session_user, audit):
    def require_admin(request, db):
        user = session_user(request, db)
        admin_only(user)
        return user

    @app.get('/api/settings/pixel-voice')
    def pixel_voice_status(request: Request):
        with app.state.Session() as db:
            user = require_admin(request, db)
            return {'configured': has_reference(app, user.id)}

    @app.put('/api/settings/pixel-voice')
    def pixel_voice_save(request: Request, reference_audio: UploadFile = File(...),
                         reference_text: str = Form(''), authorized: bool = Form(False)):
        with app.state.Session() as db:
            require_admin(request, db)
        if not authorized:
            raise HTTPException(422, '请确认这是本人录音并同意用于生成配音')
        if len(reference_text) > 500:
            raise HTTPException(422, '参考音频文字不能超过 500 字')
        normalized = normalize_reference(app, reference_audio)
        with app.state.Session.begin() as db:
            db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            user = require_admin(request, db)
            save_reference(app, user.id, normalized, reference_text.strip())
            audit(db, user, '保存本人参考音频', user.id)
        return {'configured': True}

    @app.delete('/api/settings/pixel-voice')
    def pixel_voice_delete(request: Request):
        with app.state.Session.begin() as db:
            db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            user = require_admin(request, db)
            target = reference_path(app, user.id)
            if target.is_file():
                target.unlink()
                audit(db, user, '删除本人参考音频', user.id)
        return {'configured': False}
