"""Private, versioned pixel renders for the pending publication media drawer."""

from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
from time import monotonic
from typing import Literal

from fastapi import Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import select

from .db import Record, User, live_record, now, uid
from .permissions import has_feature
from . import pixel_voice
from .security import can_record, require_record
from scripts.video_schemes import STYLES, catalog, render_options

ROOT = Path(__file__).resolve().parents[2]
KIND = 'pixel_media_jobs'
SHORT_SKILLS = {'original-video-writer', 'viral-rewrite-writer'}
RUNNING = {'narrating', 'rendering'}
VOICE_DIR = Path.home() / '.local/share/acquisition-space/pixel-tts'
REFERENCE_LIMIT = 10 * 1024 * 1024
MEDIA_LIMIT = 100 * 1024 * 1024
OUTPUTS = {
    'video': ('video.mp4', 'video/mp4'),
    'portrait': ('cover-portrait.png', 'image/png'),
    'landscape': ('cover-landscape.png', 'image/png'),
}
LOG = logging.getLogger(__name__)


class AttachInput(BaseModel):
    cover: Literal['portrait', 'landscape']


class RenderError(Exception):
    pass


def skill_dir():
    configured = os.environ.get('ACQUISITION_PIXEL_SKILL', '').strip()
    return Path(configured).expanduser() if configured else Path.home() / '.codex/skills/pixel-explainer-video'


def voice_dir():
    configured = os.environ.get('ACQUISITION_PIXEL_TTS_DIR', '').strip()
    return Path(configured).expanduser().resolve() if configured else VOICE_DIR


def render_python():
    return os.environ.get('ACQUISITION_PIXEL_PYTHON') or shutil.which('python3.11') or sys.executable


def render_ready():
    tts_dir = voice_dir()
    return all((
        (skill_dir() / 'scripts/pixkit.py').is_file(),
        Path(render_python()).is_file(),
        (tts_dir / 'bin/python').is_file(),
        (tts_dir / '.ready').is_file(),
        shutil.which('ffmpeg'),
        shutil.which('ffprobe'),
    ))


def spark_runtime():
    runtime = {field: os.environ.get('ACQUISITION_' + field.upper(), '')
               for field in ('spark_python', 'spark_root', 'spark_model_dir')}
    if (all(runtime.values())
            and all(Path(value).is_absolute() for value in runtime.values())
            and Path(runtime['spark_python']).is_file()
            and os.access(runtime['spark_python'], os.X_OK)
            and (Path(runtime['spark_root']) / 'cli/SparkTTS.py').is_file()
            and (Path(runtime['spark_model_dir']) / 'config.yaml').is_file()):
        return runtime
    return {}


CLONE_ENGINE_NAMES = {'spark': 'Spark-TTS', 'qwen': 'Qwen3-TTS'}


def clone_engine(saved):
    return saved.get('clone_engine', 'spark' if saved.get('spark_enabled') else 'off')


def qwen_runtime():
    python = Path(os.environ.get('ACQUISITION_QWEN_PYTHON', ''))
    model = Path(os.environ.get('ACQUISITION_QWEN_MODEL_DIR', ''))
    if (python.is_absolute() and python.is_file() and os.access(python, os.X_OK)
            and model.is_absolute() and all((model / file).is_file() for file in (
                'config.json', 'model.safetensors', 'speech_tokenizer/model.safetensors',
            ))):
        return {'qwen_python': str(python), 'qwen_model_dir': str(model)}
    return {}


def clone_runtime(engine):
    if engine == 'qwen':
        return qwen_runtime()
    return spark_runtime() if engine == 'spark' else {}


def settings(db):
    row = db.get(Record, 'system-settings')
    return row.payload.get('pixel_media', {}) if row else {}


def job_root(app, job_id):
    return app.state.data_dir / 'pixel-media' / job_id


def job_view(row):
    fields = ('draft_id', 'version', 'status', 'progress', 'error', 'cover', 'scheme', 'variant', 'voice', 'replace_job_id')
    return {'id': row.id, 'saved_voice': bool(row.payload.get('saved_voice')), **{field: row.payload[field] for field in fields if field in row.payload}}


def media_blocker(draft):
    if draft.payload.get('publish_derivative'):
        return None
    if draft.payload.get('approved_version') != draft.payload['version']:
        return '请先批准当前稿件版本'
    return None


def draft_for(db, user, key, version, *, write=False):
    draft = db.get(Record, key)
    if not live_record(draft, 'drafts'):
        raise HTTPException(404, '稿件不存在')
    require_record(db, user, draft, write=write)
    payload = draft.payload
    if payload.get('skill') not in SHORT_SKILLS:
        raise HTTPException(422, '仅短视频稿件支持按文案生成')
    if payload['version'] != version:
        raise HTTPException(409, '稿件已更新，请重新选择当前版本')
    if write and (blocker := media_blocker(draft)):
        raise HTTPException(409, blocker)
    return draft


def jobs():
    return select(Record).where(Record.kind == KIND)


def current_job(db, draft_id, version):
    return db.scalar(jobs().where(
        Record.payload['draft_id'].as_string() == draft_id,
        Record.payload['version'].as_integer() == version,
    ).order_by(Record.created_at.desc(), Record.id.desc()).limit(1))


def package_for(db, draft):
    if draft.payload.get('skill') not in SHORT_SKILLS:
        return None
    return db.scalar(jobs().where(
        Record.payload['draft_id'].as_string() == draft.id,
        Record.payload['version'].as_integer() == draft.payload['version'],
        Record.payload['asset_ids'][0].as_string().is_not(None),
    ).order_by(Record.updated_at.desc(), Record.id.desc()).limit(1))


def require_manual_upload(db, draft):
    if package_for(db, draft):
        raise HTTPException(409, '当前版本已使用生成媒体，请在待发布任务中管理')


def package_assets(db, app, user, draft, package):
    assets = {}
    for key in package.payload.get('asset_ids', []):
        row = db.get(Record, key)
        if (live_record(row, 'assets') and row.payload.get('draft_id') == draft.id
                and row.payload.get('draft_version') == draft.payload['version']
                and row.payload.get('source_type') == 'ai_generated'
                and can_record(db, user, row) and (app.state.data_dir / 'assets' / key).is_file()):
            assets[row.payload['type']] = row
    return assets if assets.keys() == {'video', 'cover'} else {}


def reference_digest(audio, transcript):
    return hashlib.sha256(audio + transcript.encode('utf-8')).hexdigest()


def matching_reference(app, db, row):
    user = db.get(User, row.payload['requested_by'])
    reference = pixel_voice.read_reference(app, user.id) if user and user.role == 'admin' else None
    if reference and reference_digest(*reference) == row.payload.get('reference_digest'):
        return reference
    return None


def file_digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def register(app, get_db, current, audit):
    @app.get('/api/assets/pixel/config')
    def config(user=Depends(current), db=Depends(get_db)):
        saved = settings(db)
        enabled = bool(saved.get('enabled') and render_ready())
        engine = clone_engine(saved)
        clone_available = bool(enabled and clone_runtime(engine))
        clone_unavailable_reason = None
        if enabled and not clone_available:
            clone_unavailable_reason = 'spark_disabled' if engine == 'off' else 'clone_runtime_missing'
        schemes = catalog()
        for scheme in schemes:
            for variant in scheme['variants']:
                if style_demo_file(scheme['id'], variant['id']):
                    variant['demo_url'] = str(app.url_path_for('style_demo', scheme=scheme['id'], variant=variant['id']))
        return {
            'enabled': enabled,
            'schemes': schemes,
            'clone_available': clone_available,
            **({'clone_engine': engine} if engine in CLONE_ENGINE_NAMES else {}),
            'clone_unavailable_reason': clone_unavailable_reason,
            'reference_configured': user.role == 'admin' and pixel_voice.has_reference(app, user.id),
        }

    def style_demo_file(scheme, variant):
        if variant not in STYLES.get(scheme, {}):
            return None
        path = app.state.data_dir / 'video-style-demos' / scheme / f'{variant}.mp4'
        return path if path.is_file() else None

    @app.get('/api/assets/pixel/demos/{scheme}/{variant}')
    def style_demo(scheme: str, variant: str, user=Depends(current), db=Depends(get_db)):
        path = style_demo_file(scheme, variant)
        if path is None:
            raise HTTPException(404, '当前风格暂无 Demo')
        db.commit()
        return FileResponse(path, media_type='video/mp4')

    @app.get('/api/assets/pixel')
    def status(draft_id: str, version: int, user=Depends(current), db=Depends(get_db)):
        draft = draft_for(db, user, draft_id, version)
        row = current_job(db, draft_id, version)
        if not row:
            return {'job': None}
        job = job_view(row)
        if row.payload['status'] == 'attached' and not package_assets(db, app, user, draft, row):
            job = {**job, 'status': 'failed', 'error': '已关联媒体已被删除，可以重新生成'}
        previous = db.scalar(jobs().where(
            Record.id != row.id, Record.payload['draft_id'].as_string() == draft_id,
            Record.payload['version'].as_integer() == version,
            Record.payload['status'].as_string().in_(('ready', 'attached')),
        ).order_by(Record.created_at.desc(), Record.id.desc()).limit(1))
        return {'job': job, **({'previous': job_view(previous)} if previous else {})}

    @app.post('/api/assets/pixel', status_code=202)
    def enqueue(draft_id: str = Form(...), version: int = Form(...),
                voice: Literal['male', 'female', 'clone'] = Form(...),
                reference_audio: UploadFile | None = File(None), reference_text: str = Form(''),
                authorized: bool = Form(False), use_saved_reference: bool = Form(False),
                scheme: Literal['pixel', 'lanshu'] = Form('pixel'), variant: str = Form('', max_length=50),
                prompt: str = Form('', max_length=600), replace_job_id: str = Form('', max_length=100),
                user=Depends(current), db=Depends(get_db)):
        draft = draft_for(db, user, draft_id, version, write=True)
        saved = settings(db)
        if not saved.get('enabled') or not render_ready():
            raise HTTPException(409, '请管理员启用视频生成并检查运行环境')
        body = (draft.payload.get('body') or '').strip()
        if not body or len(body) > 1500:
            raise HTTPException(422, '请输入 1 至 1500 字的短视频正文')
        variant = variant or next(iter(STYLES[scheme]))
        if variant not in STYLES[scheme]:
            raise HTTPException(422, '请选择当前方案支持的风格')
        prompt = prompt.strip()
        if prompt and not render_options(prompt):
            raise HTTPException(422, '请输入可应用的改动，例如关闭配乐、暖色、大字幕、封面文案：正文标题、重点：保障责任')
        existing = current_job(db, draft_id, version)
        if replace_job_id:
            if existing and existing.payload.get('replace_job_id') == replace_job_id and existing.payload['status'] != 'failed':
                return job_view(existing)
            if not existing or existing.id != replace_job_id:
                raise HTTPException(409, '生成记录已更新，请刷新后重试')
            if existing.payload['status'] in RUNNING | {'queued'}:
                raise HTTPException(409, '当前视频仍在生成')
        elif existing and existing.payload['status'] != 'failed':
            if existing.payload['status'] != 'attached' or package_assets(db, app, user, draft, existing):
                return job_view(existing)
            finish(existing, 'failed', '已关联媒体已被删除')
        if db.scalar(jobs().where(Record.payload['status'].as_string() == 'queued').limit(20).offset(19)):
            raise HTTPException(409, '视频生成任务较多，请稍后再试')
        key = uid()
        work = job_root(app, key)
        payload = {'draft_id': draft_id, 'version': version, 'voice': voice, 'requested_by': user.id,
                   'status': 'queued', 'progress': 0, 'scheme': scheme, 'variant': variant,
                   'prompt': prompt, 'saved_voice': use_saved_reference}
        if replace_job_id:
            payload['replace_job_id'] = replace_job_id
        if use_saved_reference and (voice != 'clone' or reference_audio or reference_text):
            raise HTTPException(422, '请选择一种参考音频来源')
        if voice == 'clone':
            if not use_saved_reference and (not reference_audio or not authorized):
                raise HTTPException(422, '请上传有权使用的参考音频并确认授权')
            engine = clone_engine(saved)
            if engine == 'off':
                raise HTTPException(409, '管理员尚未启用音色克隆')
            if not clone_runtime(engine):
                raise HTTPException(409, f'运行主机尚未配置 {CLONE_ENGINE_NAMES[engine]}，请联系管理员')
            payload['clone_engine'] = engine
        if use_saved_reference:
            reference = pixel_voice.read_reference(app, user.id) if user.role == 'admin' else None
            if not reference:
                raise HTTPException(409, '个人参考音频不可用，请到系统设置检查')
            payload['reference_digest'] = reference_digest(*reference)
        elif voice == 'clone':
            extension = Path(reference_audio.filename or '').suffix.lower()
            if extension not in ('.wav', '.mp3', '.m4a', '.flac'):
                raise HTTPException(422, '参考音频支持 WAV、MP3、M4A、FLAC')
            clip = reference_audio.file.read(REFERENCE_LIMIT + 1)
            if not 0 < len(clip) <= REFERENCE_LIMIT:
                raise HTTPException(422, '参考音频须大于 0 且不超过 10 MB')
            if len(reference_text) > 500:
                raise HTTPException(422, '参考音频文字不能超过 500 字')
            filename = 'reference' + extension
            work.mkdir(parents=True, mode=0o700)
            (work / filename).write_bytes(clip)
            payload.update(reference_file=filename, reference_text=reference_text.strip())
        row = Record(id=key, kind=KIND, owner_id=draft.owner_id, ip_id=draft.ip_id, payload=payload)
        db.add(row)
        audit(db, user, '重新生成视频' if replace_job_id else '提交视频生成', draft_id)
        return job_view(row)

    def require_job(key, db, user, *, write=False):
        row = db.get(Record, key)
        if not live_record(row, KIND):
            raise HTTPException(404, '生成任务不存在')
        draft = draft_for(db, user, row.payload['draft_id'], row.payload['version'], write=write)
        return row, draft

    @app.post('/api/assets/pixel/{key}/attach')
    def attach(key: str, data: AttachInput, user=Depends(current), db=Depends(get_db)):
        row, draft = require_job(key, db, user, write=True)
        p = row.payload
        if p['status'] == 'attached':
            if p['cover'] != data.cover:
                raise HTTPException(409, '此任务已关联另一张封面')
            if package_assets(db, app, user, draft, row):
                return job_view(row)
            raise HTTPException(409, '已关联媒体已被删除')
        if p['status'] != 'ready':
            raise HTTPException(409, '请等待视频和封面生成完成')
        if current_job(db, draft.id, p['version']).id != row.id:
            raise HTTPException(409, '已有更新的生成任务，请刷新后选择最新预览')
        source_dir = job_root(app, row.id)
        label = '蓝书' if p.get('scheme') == 'lanshu' else '像素'
        media = [('video', 'video', f'{label}短视频.mp4'),
                 (data.cover, 'cover', f'{label}封面-' + ('3x4' if data.cover == 'portrait' else '4x3') + '.png')]
        written = []
        try:
            for output, kind, name in media:
                filename, _ = OUTPUTS[output]
                source = source_dir / filename
                if not source.is_file() or not 0 < source.stat().st_size <= MEDIA_LIMIT:
                    raise HTTPException(409, '生成文件不可用，请联系管理员')
                asset_id = uid()
                target = app.state.data_dir / 'assets' / asset_id
                os.link(source, target)
                written.append(target)
                db.add(Record(id=asset_id, kind='assets', ip_id=draft.ip_id, owner_id=draft.owner_id, payload={
                    'draft_id': draft.id, 'draft_version': p['version'], 'type': kind, 'filename': name,
                    'bytes': source.stat().st_size, 'hash': file_digest(source), 'source_type': 'ai_generated',
                }))
            row.payload = {**p, 'status': 'attached', 'cover': data.cover, 'asset_ids': [path.name for path in written]}
            row.updated_at = now()
            audit(db, user, '预览并关联视频与封面', draft.id)
            db.commit()
        except Exception:
            for path in written:
                path.unlink(missing_ok=True)
            raise
        return job_view(row)

    @app.get('/api/assets/pixel/{key}/{output}')
    def preview(key: str, output: Literal['video', 'portrait', 'landscape'],
                user=Depends(current), db=Depends(get_db)):
        row, _ = require_job(key, db, user)
        if row.payload['status'] not in ('ready', 'attached'):
            raise HTTPException(404, '预览文件尚未生成')
        filename, mime = OUTPUTS[output]
        path = job_root(app, row.id) / filename
        if not path.is_file():
            raise HTTPException(404, '预览文件不可用')
        db.commit()
        return FileResponse(path, media_type=mime)


def run_command(command, work, timeout, error, progress=None):
    # Kill the process group, including FFmpeg children of the renderer.
    env = {key: os.environ[key] for key in (
        'PATH', 'HOME', 'LANG', 'LC_ALL', 'TMPDIR', 'XDG_CACHE_HOME', 'XDG_CONFIG_HOME',
        'HF_HOME', 'HF_HUB_OFFLINE', 'PIXKIT_FONT', 'PIXKIT_FFMPEG',
        'ACQUISITION_LANSHU_RUNTIME', 'ACQUISITION_PIXEL_TTS_DIR', 'ACQUISITION_PIXEL_SKILL',
    ) if key in os.environ}
    log_path = work / 'output.log'
    deadline = monotonic() + timeout
    with log_path.open('ab') as log, log_path.open('rb') as reader:
        reader.seek(0, os.SEEK_END)
        proc = subprocess.Popen(command, cwd=work, env=env, stdout=log, stderr=log, start_new_session=True)
        try:
            while True:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise RenderError('生成超时，请缩短正文或检查生成环境')
                try:
                    code = proc.wait(timeout=min(remaining, 3) if progress else remaining)
                    if code:
                        LOG.warning('Pixel media job %s: %s exited with status %s',
                                    work.name, Path(command[1]).name, code)
                        raise RenderError(error)
                    return
                except subprocess.TimeoutExpired:
                    if progress:
                        values = [int(line[9:]) for line in reader.readlines()
                                  if line.startswith(b'PROGRESS ') and line[9:].strip().isdigit()]
                        if values:
                            progress(45 + min(100, max(values)) * 53 // 100)
        finally:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait()


def generate(work, payload, stage):
    manifest = work / 'job.json'
    manifest.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
    run_command([sys.executable, str(ROOT / 'scripts/pixel_narration.py'), '--manifest', str(manifest)],
                work, 900, '配音生成失败，请检查音频或联系管理员核对语音环境')
    stage('rendering', 45)
    script = 'lanshu_video.py' if payload.get('scheme') == 'lanshu' else 'pixel_video.py'
    run_command([render_python(), str(ROOT / 'scripts' / script), '--manifest', str(manifest),
                 '--skill-dir', str(skill_dir())], work, 1800, '视频渲染失败，请联系管理员',
                progress=lambda percent: stage('rendering', percent))
    if any(not (work / filename).is_file() or not 0 < (work / filename).stat().st_size <= MEDIA_LIMIT
           for filename, _ in OUTPUTS.values()):
        raise RenderError('生成文件缺失或超过 100 MB')


def still_writable(db, row):
    user = db.get(User, row.payload['requested_by'])
    draft = db.get(Record, row.payload['draft_id'])
    if (user and user.active and has_feature(db, user, 'assets') and live_record(draft, 'drafts')
            and draft.payload['version'] == row.payload['version']
            and not media_blocker(draft) and can_record(db, user, draft, write=True)):
        return draft
    return None


def finish(row, status, error=None):
    row.payload = {key: val for key, val in row.payload.items()
                   if key not in ('reference_file', 'reference_text', 'reference_digest',
                                  'lease_until', 'worker_lock')}
    row.payload = {**row.payload, 'status': status, 'error': error,
                   'progress': 100 if status == 'ready' else row.payload['progress']}
    row.updated_at = now()


def run_once(app):
    # All workers for this data directory share the lock. The OS releases it if a worker exits.
    with (app.state.data_dir / 'pixel-media.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return run_locked(app)


def run_locked(app):
    with app.state.Session.begin() as db:
        db.connection().exec_driver_sql('BEGIN IMMEDIATE')
        active = False
        for running in db.scalars(jobs().where(Record.payload['status'].as_string().in_(RUNNING))):
            # Jobs from an older deployment still rely on the expiration time.
            if running.payload.get('worker_lock') or running.payload.get('lease_until', '') < now():
                finish(running, 'failed', '生成进程已中断，请重新提交')
                shutil.rmtree(job_root(app, running.id), ignore_errors=True)
            else:
                active = True
        if active:
            return False

        row = db.scalar(jobs().where(Record.payload['status'].as_string() == 'queued')
                        .order_by(Record.created_at, Record.id).limit(1))
        if not row:
            return False
        key = row.id
        work = job_root(app, key)
        draft = still_writable(db, row)
        saved = settings(db)
        cloning = row.payload['voice'] == 'clone'
        engine = row.payload.get('clone_engine', 'spark')
        runtime = clone_runtime(engine) if cloning and engine == clone_engine(saved) else {}
        if not draft or not saved.get('enabled') or (cloning and not runtime):
            finish(row, 'failed', '稿件版本、权限或生成配置已变更，请重新提交')
            shutil.rmtree(work, ignore_errors=True)
            return True
        payload = {'title': draft.payload['title'], 'body': draft.payload['body'],
                   'cover': draft.payload.get('cover') or '', 'voice': row.payload['voice'],
                   'scheme': row.payload.get('scheme', 'pixel'), 'variant': row.payload.get('variant', 'arcade'),
                   'prompt': row.payload.get('prompt', '')}
        work.mkdir(parents=True, exist_ok=True, mode=0o700)
        if cloning:
            if row.payload.get('reference_digest'):
                reference = matching_reference(app, db, row)
                if not reference:
                    finish(row, 'failed', '个人参考音频已删除或更换，请重新提交')
                    shutil.rmtree(work, ignore_errors=True)
                    return True
                audio, transcript = reference
                path = work / 'reference.wav'
                path.write_bytes(audio)
            else:
                path = work / row.payload['reference_file']
                transcript = row.payload['reference_text']
            payload.update(runtime, clone_engine=engine, reference_audio=str(path), reference_text=transcript)
        row.payload = {**row.payload, 'status': 'narrating', 'progress': 10,
                       'worker_lock': True,
                       'lease_until': (datetime.now(timezone.utc) + timedelta(minutes=50)).isoformat()}
        lease = row.payload['lease_until']
        row.updated_at = now()

    def stage(status, progress):
        with app.state.Session.begin() as db:
            db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            row = db.get(Record, key)
            if row.payload.get('lease_until') == lease and row.payload['progress'] < progress:
                row.payload = {**row.payload, 'status': status, 'progress': progress}
                row.updated_at = now()

    error = None
    try:
        generate(work, payload, stage)
    except RenderError as exc:
        error = str(exc)
    except Exception as exc:
        LOG.warning('Pixel media task %s failed (%s)', key, type(exc).__name__)
        error = '视频生成遇到错误，请检查运行环境后重试'

    with app.state.Session.begin() as db:
        db.connection().exec_driver_sql('BEGIN IMMEDIATE')
        row = db.get(Record, key)
        if row.payload.get('lease_until') != lease:
            return True
        if (not still_writable(db, row) or not settings(db).get('enabled')
                or (cloning and clone_engine(settings(db)) != engine)):
            error = '生成期间稿件版本、权限或配置已变化，请重新提交'
        elif row.payload.get('reference_digest') and not matching_reference(app, db, row):
            error = '个人参考音频已删除或更换，请重新提交'
        if error:
            shutil.rmtree(work, ignore_errors=True)
        else:
            keep = {filename for filename, _ in OUTPUTS.values()}
            for path in work.iterdir():
                if path.name in keep:
                    continue
                if path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path)
                else:
                    path.unlink()
        finish(row, 'failed' if error else 'ready', error)
    return True
