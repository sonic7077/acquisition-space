"""Admin settings endpoints for MiniMax voice cloning and connection checks."""
from pathlib import Path
from uuid import uuid4

from fastapi import Depends, File, Form, HTTPException, UploadFile

from .db import Record, now
from .integrations.common import IntegrationError
from .integrations.minimax_tts import (
    CLONE_AUDIO_LIMIT,
    CLONE_MIME_TYPES,
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    MiniMaxTTSClient,
    configured_api_key,
    validate_base_url,
    validate_voice_id,
)
from .security import admin_only


def minimax_settings(db) -> dict:
    row = db.get(Record, 'system-settings')
    return dict((row.payload or {}).get('minimax_tts') or {}) if row else {}


def register(app, get_db, current, audit):
    def build_client(db):
        cfg = minimax_settings(db)
        try:
            api_key = configured_api_key(cfg, app.state.secrets)
            if not api_key:
                raise IntegrationError('请先保存 MiniMax API Key')
            base_url = validate_base_url(cfg.get('base_url') or DEFAULT_BASE_URL)
        except (IntegrationError, ValueError) as exc:
            raise HTTPException(409, str(exc)) from None
        return MiniMaxTTSClient(
            api_key,
            base_url,
            group_id=cfg.get('group_id') or '',
            model=cfg.get('model') or DEFAULT_MODEL,
        )

    @app.post('/api/settings/minimax-tts/check')
    def check_minimax_connection(user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        client = build_client(db)
        db.commit()
        try:
            with client:
                result = client.check_connection()
        except IntegrationError as exc:
            raise HTTPException(502, str(exc)) from None
        return result

    @app.post('/api/settings/minimax-tts/clone')
    def clone_minimax_voice(
        reference_audio: UploadFile = File(...),
        voice_name: str = Form('', max_length=80),
        voice_id: str = Form('', max_length=256),
        authorized: bool = Form(False),
        user=Depends(current),
        db=Depends(get_db),
    ):
        admin_only(user)
        if not authorized:
            raise HTTPException(422, '请确认这是本人录音或已获得声音权利人授权')
        filename = reference_audio.filename or 'voice-sample.mp3'
        ext = Path(filename).suffix.lower()
        if ext not in CLONE_MIME_TYPES:
            raise HTTPException(422, 'MiniMax 声音克隆参考音频支持 MP3、M4A、WAV 格式')
        content = reference_audio.file.read(CLONE_AUDIO_LIMIT + 1)
        if not 0 < len(content) <= CLONE_AUDIO_LIMIT:
            raise HTTPException(422, '参考音频须大于 0 且不超过 20 MB')
        target_voice_id = (voice_id or '').strip() or f'acq_{uuid4().hex[:16]}'
        try:
            target_voice_id = validate_voice_id(target_voice_id, for_clone=True)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        client = build_client(db)
        db.commit()
        try:
            with client:
                file_id = client.upload_clone_audio(filename, content)
                client.clone_voice(file_id, target_voice_id)
        except IntegrationError as exc:
            raise HTTPException(502, str(exc)) from None

        cleaned_name = (voice_name or '').strip() or Path(filename).stem[:40] or target_voice_id
        db.connection().exec_driver_sql('BEGIN IMMEDIATE')
        db.refresh(user)
        admin_only(user)
        row = db.get(Record, 'system-settings')
        payload = dict(row.payload or {}) if row else {}
        section = dict(payload.get('minimax_tts') or {})
        section['voice_id'] = target_voice_id
        section['voice_name'] = cleaned_name
        payload['minimax_tts'] = section
        if row is None:
            db.add(Record(id='system-settings', kind='settings', payload=payload))
        else:
            row.payload = payload
            row.updated_at = now()
        audit(db, user, '克隆并保存 MiniMax 音色', target_voice_id)
        return {'voice_id': target_voice_id, 'voice_name': cleaned_name}
