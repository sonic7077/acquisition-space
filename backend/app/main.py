from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal
import csv
import hashlib
import io
import ipaddress
import json
import os
import re
import secrets
from threading import Lock
import time
from urllib.parse import urlparse

from fastapi import FastAPI, Request, Depends, HTTPException, UploadFile, File, Form
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import delete, select, func
from .db import (
    User, LoginSession, Record, PublishTarget, PublishAttempt, PlatformAccount, ExecutorNode,
    database, now, uid, as_record, business_today, live_record, mark_deleted,
    resolve_live_material_draft_counts,
)
from .security import password_hash, password_ok, dummy_timing_guard_hash, public_user, admin_only, approver, active_ip, can_ip, require_ip, SecretStore, ROLES, can_access_owner, can_record, require_record, sharing_key
from .knowledge import expand_uploads, MAX_BATCH, MAX_FILE, MAX_FILES, shared_documents, template_text, verified_document, writer_knowledge_documents
from .writing import (
    DRAFT_LIMITS, DRAFT_TEXT_INSTRUCTION, SKILLS, build_context, clean_format_markers,
    draft_checks, is_generic_draft, length_instruction, reference_context, relative_length_ranges, transcript_available, video_publish_copy,
)
from .demand_analysis import labels, patch_labels, demand_view, demand_snapshot, attach_demand, public_record, get_user_eval_rubric
from .discovery import DEFAULT_RULES, rules_for, validate_rules, author_patch, discovery_records
from .validation import record_input, text_fields
from .knowledge_categories import (
    TREE,
    create_category as create_kb_category,
    delete_category as delete_kb_category,
    flatten,
    get_user_tree as get_kb_tree,
    leaf,
    leaf_for as kb_leaf_for,
    migrate as migrate_knowledge,
    move_documents as move_kb_documents,
    rename_category as rename_kb_category,
    serialize_tree as serialize_kb_tree,
)

from .permissions import (
    FEATURES, ROLE_PERMISSIONS_ID, check_feature_request, has_feature, role_permissions, user_features, writing_feature,
)
from .writer_profiles import CONTENT_SKILLS, backfill_owner_manual_knowledge, detach_writer_templates
from .integrations import commons_images
from .integrations.feishu_target import default_url as default_feishu_url
from .pixel_media import SHORT_SKILLS, cleanup_obsolete_local_tts_files, framevideo_settings, unified_chanjing_config
from .draft_ai_suggest import DraftAiSuggestInput, suggest_draft_fixes
from .video_runtime_setup import (
    configure_runtime_env,
    ensure_full_video_runtime_async,
    runtime_status as video_runtime_status,
)
from . import writer_learning
from . import career_growth
from .system_metrics import MetricsTracker

KINDS = {'materials', 'authors', 'needs', 'leads', 'metrics', 'rules'}


class Credentials(BaseModel):
    username: str = Field(min_length=1, max_length=60)
    password: str = Field(min_length=1, max_length=256)


class LoginCredentials(Credentials):
    career_stage: str | None = Field(default=None, max_length=32)
    enforce_career_stage: bool = False


class ChangePasswordInput(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=1, max_length=256)


class UserCreate(Credentials):
    name: str = Field(min_length=1, max_length=60)
    role: Literal['admin', 'leader', 'member']
    team_id: str | None = None
    ip_ids: list[str] = Field(default_factory=list)


class UserPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=60)
    role: Literal['admin', 'leader', 'member'] | None = None
    team_id: str | None = None
    ip_ids: list[str] | None = None
    active: bool | None = None
    password: str | None = None


class RolePermissionsInput(BaseModel):
    enabled: list[str]


class DataSharingInput(BaseModel):
    member_ids: list[str]


class ContextInput(BaseModel):
    ip_id: str | None = None
    topic: str = Field(min_length=1, max_length=2000)
    skill: str = 'original-video-writer'
    writer_id: str | None = None
    writer_version: int | None = None
    need_id: str | None = None
    reference: str = Field(default='', max_length=20000)
    koubo_route: str | None = Field(default=None, max_length=20)
    world_name: str = Field(default='', max_length=40)
    primary_style: str | None = Field(default=None, max_length=40)
    secondary_style: str | None = Field(default=None, max_length=40)


class ClassifyRouteInput(BaseModel):
    topic: str = Field(default='', max_length=2000)
    reference: str = Field(default='', max_length=5000)


class ReviewCheckInput(BaseModel):
    draft_id: str | None = None
    version: int | None = None
    ip_id: str | None = None
    skill: str = 'original-video-writer'
    title: str = Field(default='', max_length=2000)
    body: str = Field(default='', max_length=20000)
    reference: str = Field(default='', max_length=20000)
    cover: str = Field(default='', max_length=2000)
    publish_copy: str = Field(default='', max_length=5000)
    fact_status: Literal['none', 'pending', 'verified'] = 'none'


def is_manual_material(payload: dict) -> bool:
    if payload.get('is_manual') or payload.get('source_type') == 'manual':
        return True
    return (
        not payload.get('collected_at')
        and not payload.get('legacy_source')
        and not payload.get('platform_id')
        and not payload.get('author_id')
        and not payload.get('source_type')
    )


def ip_fields(data):
    fields = {}
    for key, limit in (('name', 120), ('profile', 10000), ('writing_skill', 12000)):
        if key not in data:
            continue
        value = data[key]
        if not isinstance(value, str) or len(value.strip()) > limit or (key == 'name' and not value.strip()):
            raise HTTPException(422, 'IP名称、身份档案或写作Skill格式不正确')
        fields[key] = value.strip()
    if 'writing_skill_id' in data:
        skill = data['writing_skill_id']
        if not isinstance(skill, str) or (skill and skill not in CONTENT_SKILLS):
            raise HTTPException(422, '请选择有效的内容写作 Skill')
        fields['writing_skill_id'] = skill
        if skill:
            fields['writing_skill'] = ''
    return fields


def detach_ip_teams(db):
    leaders_by_team = {}
    for leader in db.scalars(select(User).where(User.role == 'leader', User.team_id.is_not(None))):
        leaders_by_team.setdefault(leader.team_id, []).append(leader)
    for ip in db.scalars(select(Record).where(Record.kind == 'ips')):
        if 'team_id' not in ip.payload:
            continue
        team_id = ip.payload.get('team_id')
        if active_ip(ip):
            for leader in leaders_by_team.get(team_id, []):
                if ip.id not in (leader.ip_ids or []):
                    leader.ip_ids = [*(leader.ip_ids or []), ip.id]
        ip.payload = {key: value for key, value in ip.payload.items() if key != 'team_id'}
    for account in db.scalars(select(PlatformAccount).where(PlatformAccount.team_id.is_not(None))):
        account.team_id = None


_NON_ASR_CHAT_MODEL_RE = re.compile(
    r'^(?:qwen|deepseek|claude|gemini|gpt-[456]|o[134]-|glm|kimi|moonshot|doubao)',
    re.IGNORECASE,
)


def _is_non_asr_chat_model(model_name: str) -> bool:
    """Return True when a model name clearly belongs to a chat/vision LLM rather than an /audio/transcriptions ASR model."""
    m = str(model_name or '').strip().lower()
    if not m:
        return False
    if any(tok in m for tok in ('whisper', 'asr', 'transcrib', 'sensevoice', 'paraformer', 'funasr', 'speech', 'audio', 'stt')):
        return False
    return bool(_NON_ASR_CHAT_MODEL_RE.match(m))


_CREATED_APPS_FOR_TEST: list = []


def create_app(data_dir=None):
    folder = Path(data_dir or os.environ.get('ACQUISITION_DATA_DIR', '.data')).resolve()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            from scripts.lanshu_runtime import cleanup_hyperframes_history_cache
            if 'PYTEST_CURRENT_TEST' not in os.environ:
                cleanup_hyperframes_history_cache()
        except Exception:
            pass
        ensure_full_video_runtime_async(folder)
        try:
            from scripts.style_demos import ensure_all_style_demos_async
            ensure_all_style_demos_async(folder, skill_dir=Path(__file__).resolve().parents[2])
        except Exception:
            pass
        try:
            from .kb_images import start_image_schedule_loop
            start_image_schedule_loop(_app)
        except Exception:
            pass
        try:
            from .writing_evolution import start_writer_evolve_schedule_loop
            start_writer_evolve_schedule_loop(_app)
        except Exception:
            pass
        try:
            from .crm.auto_import import start_crm_auto_import_loop
            start_crm_auto_import_loop(_app)
        except Exception:
            pass
        try:
            _app.state.credits.start_background_tasks()
            if 'PYTEST_CURRENT_TEST' not in os.environ:
                from threading import Thread

                def _auto_init_credits_users():
                    try:
                        with Session() as init_db:
                            active_users = [
                                {'id': u.id, 'role': u.role, 'team_id': u.team_id}
                                for u in init_db.scalars(select(User).where(User.active.is_(True)))
                            ]
                        _app.state.credits.batch_init_existing_users(active_users)
                    except Exception:
                        pass

                Thread(target=_auto_init_credits_users, name='credits-auto-init', daemon=True).start()
        except Exception:
            pass
        yield
        try:
            _app.state.credits.stop()
            _app.state.credits_engine.dispose()
        except Exception:
            pass
        try:
            if getattr(_app.state, 'engine', None) is not None:
                _app.state.engine.dispose()
        except Exception:
            pass

    app = FastAPI(title='获客空间', version='0.1.0', lifespan=lifespan)
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    (folder / 'assets').mkdir(exist_ok=True)
    app.state.data_dir = folder
    configure_runtime_env(folder)
    cleanup_obsolete_local_tts_files(folder)
    engine, Session = database(folder / 'system.db')
    app.state.engine = engine
    app.state.Session = Session
    app.state.secrets = SecretStore(folder)
    from .storage import StorageManager
    app.state.storage = StorageManager(app)
    from .credits import init_credits, register_credit_routes
    init_credits(app, folder, Session)
    metrics_tracker = MetricsTracker()
    app.state.metrics_tracker = metrics_tracker
    with Session() as db:
        db.connection().exec_driver_sql('BEGIN IMMEDIATE')
        has_users = bool(db.scalar(select(func.count()).select_from(User)))
        has_records = bool(db.scalar(select(func.count()).select_from(Record)))
        if not has_users:
            user = User(username='admin', name='管理员', password_hash=password_hash('admin', default_admin=True), role='admin', ip_ids=[])
            db.add(user)
            db.flush()
            db.add(Record(kind='audit', owner_id=user.id, payload={'actor': '系统', 'action': '创建默认管理员', 'object_id': user.id}))
        settings = db.get(Record, 'system-settings')
        if settings and 'video' in settings.payload:
            settings.payload = {k: v for k, v in settings.payload.items() if k != 'video'}
        if settings and ('chanjing_agent' in settings.payload or 'framevideo' in settings.payload):
            payload = dict(settings.payload)
            legacy_agent = dict(payload.get('chanjing_agent') or {})
            if 'app_id' in legacy_agent or 'secret_key_encrypted' in legacy_agent:
                unified_frame = unified_chanjing_config(payload, agent=False)
                unified_agent = {'enabled': bool(legacy_agent.get('enabled'))}
                payload['framevideo'] = unified_frame
                payload['chanjing_agent'] = unified_agent
                settings.payload = payload
        if settings and isinstance(settings.payload.get('collection'), dict):
            coll_cfg = dict(settings.payload['collection'])
            if not coll_cfg.get('_dev_migrated'):
                if coll_cfg.get('base_url') in (None, '', 'https://api.tikhub.io'):
                    coll_cfg['base_url'] = 'https://api.tikhub.dev'
                coll_cfg['_dev_migrated'] = True
                settings.payload = {**settings.payload, 'collection': coll_cfg}
        if settings and isinstance(settings.payload.get('transcription'), dict) and settings.payload['transcription']:
            from .integrations.transcript import local_whisper as _detect_local_whisper
            tr_cfg = dict(settings.payload['transcription'])
            tr_model = str(tr_cfg.get('model') or '').strip()
            # When built-in Whisper is present (both local & online) or a non-ASR chat/vision model was stored,
            # clear legacy cloud transcription settings so speech-to-text unifies cleanly on Whisper.
            if _detect_local_whisper() is not None or (tr_model and _is_non_asr_chat_model(tr_model)):
                settings.payload = {**settings.payload, 'transcription': {}}
        if settings:
            pm_cfg = dict(settings.payload.get('pixel_media') or {}) if isinstance(settings.payload.get('pixel_media'), dict) else {}
            if not pm_cfg.get('enabled'):
                pm_cfg['enabled'] = True
                settings.payload = {**settings.payload, 'pixel_media': pm_cfg}
        # Retain historical records and assets, but retire all unfinished generation tasks.
        for job in db.scalars(select(Record).where(Record.kind == 'video_jobs')):
            if job.payload.get('status') in ('queued', 'submitting', 'processing', 'polling', 'poll_paused', 'unknown'):
                job.payload = {**job.payload, 'status': 'cancelled', 'error': '视频生成功能已撤下，本地任务停止；平台任务需在供应商控制台核对'}
        # Reconcile materials that already produced live drafts so they move cleanly out of `new`/`pending_rewrite` into `adopted`.
        draft_counts_init = resolve_live_material_draft_counts(db)
        if draft_counts_init:
            for mat_row in db.scalars(select(Record).where(Record.kind == 'materials')):
                if (
                    live_record(mat_row, 'materials')
                    and mat_row.id in draft_counts_init
                    and (mat_row.payload or {}).get('status') in ('new', 'pending_rewrite')
                ):
                    mat_row.payload = {**mat_row.payload, 'status': 'adopted'}
                    mat_row.updated_at = now()
        migrate_knowledge(db, Record)
        detach_writer_templates(db)
        backfill_owner_manual_knowledge(db)
        detach_ip_teams(db)
        from .integrations.author_profile import sanitize_masked_xhs_authors
        from .integrations.collection import refresh_baselines
        cleaned_xhs_ips = sanitize_masked_xhs_authors(db)
        for cleaned_ip in cleaned_xhs_ips:
            refresh_baselines(app, cleaned_ip, db=db)
        db.commit()

    login_ip_lock = Lock()
    login_ip_failures: dict[str, list[float]] = {}
    pw_change_failures: dict[str, list[float]] = {}
    dummy_password_hash = dummy_timing_guard_hash()

    def _is_forbidden_upstream_ip(hostname: str) -> bool:
        try:
            ip = ipaddress.ip_address((hostname or '').strip().lower().rstrip('.'))
        except ValueError:
            return False
        return ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved

    def _validate_http_service_url(raw_url: str, label: str):
        parsed = urlparse(raw_url)
        if (parsed.scheme not in ('http', 'https') or parsed.username or parsed.password
                or parsed.query or parsed.fragment or not parsed.hostname
                or any(ch in raw_url for ch in ('\r', '\n', '\x00', ' ', '\t'))):
            raise HTTPException(422, f'{label}必须是HTTP(S)，不能内嵌凭证')
        if _is_forbidden_upstream_ip(parsed.hostname):
            raise HTTPException(422, f'{label}不允许指向链路本地或保留网段地址')

    @app.middleware('http')
    async def protect(request, call_next):
        host = request.headers.get('host', '')
        if request.method not in ('GET', 'HEAD', 'OPTIONS'):
            origin = request.headers.get('origin')
            referer = request.headers.get('referer')
            if origin:
                if urlparse(origin).netloc != host:
                    return JSONResponse({'detail': '请求来源不允许'}, status_code=403)
            elif referer and host:
                ref_netloc = urlparse(referer).netloc
                if ref_netloc and ref_netloc != host:
                    return JSONResponse({'detail': '请求来源不允许'}, status_code=403)
        response = await call_next(request)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        # Allow same-origin iframe embedding specifically for inline CRM source file previews (e.g. PDF viewer modal)
        is_inline_crm_file = (
            request.method in ('GET', 'HEAD')
            and request.url.path.startswith('/api/crm/files/')
            and str(request.query_params.get('inline') or '').lower() in ('1', 'true', 'yes')
        )
        response.headers['X-Frame-Options'] = 'SAMEORIGIN' if is_inline_crm_file else 'DENY'
        response.headers['Referrer-Policy'] = 'same-origin'
        response.headers['Permissions-Policy'] = 'camera=(), geolocation=()'
        if _cookie_secure(request):
            response.headers.setdefault('Strict-Transport-Security', 'max-age=31536000; includeSubDomains')
        if request.url.path.startswith('/api') and request.url.path != '/api/chanjing/preview-audio':
            response.headers['Cache-Control'] = 'no-store'
        return response

    @app.middleware('http')
    async def track_metrics(request, call_next):
        path = request.url.path
        token = metrics_tracker.begin_request(path)
        completed = False
        try:
            response = await call_next(request)
            completed = True
            metrics_tracker.end_request(
                token,
                request.method,
                path,
                response.status_code,
            )
            return response
        except Exception as exc:
            completed = True
            metrics_tracker.end_request(
                token,
                request.method,
                path,
                500,
                error_type=type(exc).__name__,
                error_message=str(exc),
                unhandled=True,
            )
            raise
        finally:
            if not completed:
                metrics_tracker.cancel_request(token)

    _READONLY_POST_SUFFIXES = ('/context', '/preview', '/topic-keywords', '/examples', '/derive-palette', '/persona-calibrate')

    def get_db(request: Request):
        path = request.url.path
        is_write = (
            request.method not in ('GET', 'HEAD', 'OPTIONS')
            and not (request.method == 'POST' and path.endswith(_READONLY_POST_SUFFIXES))
        )
        with Session() as db:
            if not is_write:
                db.info['_perm_memo'] = {'ip': {}, 'owner': {}}
            if is_write:
                # BEGIN IMMEDIATE serializes read/check/write invariants across processes.
                # Retry briefly on transient SQLite lock contention before bubbling up.
                from sqlalchemy.exc import OperationalError as SAOperationalError
                for attempt in range(3):
                    try:
                        db.connection().exec_driver_sql('BEGIN IMMEDIATE')
                        break
                    except SAOperationalError as exc:
                        msg = str(exc).lower()
                        if attempt < 2 and ('locked' in msg or 'busy' in msg):
                            db.rollback()
                            time.sleep(0.08 * (attempt + 1))
                            continue
                        raise
            try:
                yield db
                if is_write and db.in_transaction():
                    db.commit()
            except Exception:
                if db.in_transaction():
                    db.rollback()
                raise

    def authenticated_user(request: Request, db):
        token = request.cookies.get('session')
        sess = db.get(LoginSession, hashlib.sha256(token.encode()).hexdigest()) if token else None
        user = db.get(User, sess.user_id) if sess and sess.expires_at > now() else None
        if not user or not user.active:
            raise HTTPException(401, '请先登录')
        check_feature_request(db, user, request)
        return user

    def current(request: Request, db=Depends(get_db)):
        return authenticated_user(request, db)

    def current_actor(request: Request):
        with Session() as db:
            return authenticated_user(request, db)

    def audit(db, user, action, object_id=None):
        db.add(Record(kind='audit', owner_id=user.id if user else None, payload={'actor': user.name if user else '初始化', 'action': action, 'object_id': object_id}))

    def row_for(db, user, key, kind, *, write=False):
        row = db.get(Record, key)
        if not live_record(row, kind):
            raise HTTPException(404, '记录不存在')
        require_record(db, user, row, write=write)
        return row

    def visible(db, user, kind):
        return [r for r in db.scalars(select(Record).where(Record.kind == kind).order_by(Record.created_at.desc())) if can_record(db, user, r)]

    def delete_record(db, user, row, label):
        mark_deleted(row, user.id)
        audit(db, user, '删除' + label, row.id)
        return {'ok': True}

    def live_ip_records(db, ip_id, kind):
        return [row for row in db.scalars(select(Record).where(Record.ip_id == ip_id, Record.kind == kind))
                if live_record(row, kind)]

    def invalidate_schedules(db, draft_ids):
        if not draft_ids:
            return
        for scheduled in db.scalars(select(Record).where(Record.kind == 'schedules')):
            if (live_record(scheduled, 'schedules') and scheduled.payload.get('draft_id') in draft_ids
                    and scheduled.payload.get('status') in ('planned', 'staged')):
                scheduled.payload = {**scheduled.payload, 'status': 'needs_review'}
        for target in db.scalars(select(PublishTarget).where(PublishTarget.draft_id.in_(list(draft_ids)))):
            if target.status in ('QUEUED', 'WAITING_CLIENT_ONLINE', 'WAITING_MEDIA_SOURCE_ONLINE'):
                target.status = 'NEEDS_REVIEW'
                for att in db.scalars(select(PublishAttempt).where(PublishAttempt.target_id == target.id)):
                    if att.state in ('QUEUED', 'WAITING_CLIENT_ONLINE', 'WAITING_MEDIA_SOURCE_ONLINE'):
                        att.state = 'CANCELLED'
                        att.error_class = 'DRAFT_INVALID'
                        att.error_message = '稿件版本或批准已变化，排期已暂停'

    def setting_data(db):
        row = db.get(Record, 'system-settings')
        return row.payload if row else {'model': {}, 'copywriting': {}, 'vision': {}, 'image_generation': {}, 'pixel_media': {'enabled': True}, 'feishu': {'url': default_feishu_url()}, 'collection': {}, 'transcription': {}, 'wechat': {}, 'executor': {}, 'rules': {'overlap_min': 8, 'overlap_max': .08}}

    def mask_settings(data):
        normalized = dict(data)
        pm_view = dict(normalized.get('pixel_media') or {}) if isinstance(normalized.get('pixel_media'), dict) else {}
        pm_view.setdefault('enabled', True)
        normalized['pixel_media'] = pm_view
        if 'framevideo' in normalized or 'chanjing_agent' in normalized:
            frame_view = unified_chanjing_config(normalized, agent=False)
            agent_view = unified_chanjing_config(normalized, agent=True)
            if 'framevideo' in normalized or frame_view.get('app_id') or frame_view.get('secret_key_encrypted'):
                normalized['framevideo'] = frame_view
            if 'chanjing_agent' in normalized:
                normalized['chanjing_agent'] = agent_view
        return {section: {**{k: v for k, v in fields.items() if not k.endswith('_encrypted') and not k.startswith('_')}, **{k.removesuffix('_encrypted') + '_configured': bool(v) for k, v in fields.items() if k.endswith('_encrypted')}} for section, fields in normalized.items()}

    @app.get('/api/health')
    def health():
        from scripts.style_demos import demos_status
        vr = video_runtime_status(folder, include_logs=False)
        ds = demos_status(folder)
        return {
            'status': 'ok',
            'version': '0.1.0',
            'db_pool': type(engine.pool).__name__,
            'video_runtime': {
                'lanshu_engine': vr['lanshu_engine'],
                'markmap_ready': vr['markmap_ready'],
                'flat_ready': vr['flat_ready'],
                'jaycen_ready': vr['jaycen_ready'],
                'word_align': vr['word_align'],
                'full_ready': vr['full_ready'],
                'setup_state': vr['state'],
                'setup_stage': vr['stage'],
                'setup_progress': vr['progress'],
                'setup_error': vr['error'],
            },
            'video_demos': {
                'version': ds['version'],
                'state': ds['state'],
                'ready': ds['ready'],
                'total': ds['total'],
                'fresh_pixel': ds['fresh_pixel'],
                'fresh_hyperframes': ds['fresh_hyperframes'],
                'fresh_markmap': ds['fresh_markmap'],
                'fresh_flat': ds['fresh_flat'],
                'builtin_fallback': ds['builtin_fallback'],
                'current': ds['current'],
                'errors': ds['errors'],
            },
        }

    @app.get('/api/system/metrics')
    def system_metrics(reset_window: bool = False, user=Depends(current)):
        admin_only(user)
        return metrics_tracker.snapshot(
            folder,
            db_pool_name=type(engine.pool).__name__,
            reset_window=reset_window,
        )

    def session_profile(db, user):
        scope = []
        if user.role == 'member' and user.team_id:
            leaders = db.scalars(select(User).where(User.team_id == user.team_id,
                                                     User.role == 'leader', User.active.is_(True)))
            scope = sorted(leader.id for leader in leaders if can_access_owner(db, user, leader.id))
        elif user.role == 'leader' and user.team_id:
            scope = sorted(db.scalars(select(User.id).where(User.team_id == user.team_id, User.role == 'member')))
        revision = hashlib.sha256('|'.join(scope).encode()).hexdigest()
        from .customer_corrections import user_onboarding_seen
        return {
            **public_user(user),
            'features': user_features(db, user),
            'data_revision': revision,
            'career': career_growth.get_user_career_summary(db, user),
            'onboarding_seen': user_onboarding_seen(db, user),
        }

    def _cookie_secure(request: Request) -> bool:
        raw = os.environ.get('SECURE_COOKIE', 'auto').strip().lower()
        if raw in ('1', 'true', 'yes'):
            return True
        if raw in ('0', 'false', 'no'):
            return False
        fwd_proto = (request.headers.get('x-forwarded-proto') or '').split(',')[0].strip().lower()
        return fwd_proto == 'https' or request.url.scheme == 'https'

    @app.post('/api/auth/login')
    def login(data: LoginCredentials, request: Request, db=Depends(get_db)):
        client_ip = (request.client.host if request.client else '') or 'unknown'
        now_mono = time.monotonic()
        with login_ip_lock:
            recent = [t for t in login_ip_failures.get(client_ip, []) if now_mono - t < 300]
            if recent:
                login_ip_failures[client_ip] = recent
            else:
                login_ip_failures.pop(client_ip, None)
            if len(recent) >= 30:
                raise HTTPException(429, '该来源登录失败次数过多，请稍后重试')
        user = db.scalar(select(User).where(User.username == data.username))
        if user and user.locked_until and user.locked_until > now():
            raise HTTPException(429, '登录失败过多，请10分钟后重试')
        if not user or not user.active:
            password_ok(data.password, dummy_password_hash)
            valid = False
        else:
            valid = password_ok(data.password, user.password_hash)
        if not valid:
            with login_ip_lock:
                login_ip_failures.setdefault(client_ip, []).append(now_mono)
                if len(login_ip_failures) > 2000:
                    login_ip_failures.clear()
            if user:
                user.failures += 1
                if user.failures >= 5:
                    user.locked_until = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
                audit(db, user, '登录失败')
                db.commit()
            raise HTTPException(401, '用户名或密码错误')
        with login_ip_lock:
            login_ip_failures.pop(client_ip, None)
        user.failures = 0
        user.locked_until = None
        career_auto_assessed = None
        if data.career_stage and career_growth.normalize_career_stage(data.career_stage):
            career_growth.upsert_career_stage(db, user, data.career_stage, reason='登录时选择当前职业级别')
        else:
            resolution = career_growth.resolve_login_without_stage(
                db, user, enforce=bool(data.enforce_career_stage)
            )
            if resolution.get('require_selection'):
                raise HTTPException(
                    428,
                    {
                        'code': 'CAREER_STAGE_REQUIRED',
                        'message': '检测到该账号尚未设定老板人设，请先在下方选择您的职业资历阶段后再进入工作台。',
                    },
                )
            career_auto_assessed = resolution.get('auto_assessed')
        db.execute(delete(LoginSession).where(LoginSession.expires_at <= now()))
        raw = secrets.token_urlsafe(40)
        db.add(LoginSession(id=hashlib.sha256(raw.encode()).hexdigest(), user_id=user.id, expires_at=(datetime.now(timezone.utc) + timedelta(hours=12)).isoformat()))
        audit(db, user, '登录')
        profile_out = session_profile(db, user)
        if career_auto_assessed:
            profile_out['career_auto_assessed'] = career_auto_assessed
        response = JSONResponse(profile_out)
        response.set_cookie('session', raw, httponly=True, samesite='strict', secure=_cookie_secure(request), max_age=43200)
        return response

    @app.get('/api/auth/me')
    def me(user=Depends(current), db=Depends(get_db)):
        return JSONResponse(session_profile(db, user), headers={'Cache-Control': 'no-store'})

    @app.post('/api/auth/logout')
    def logout(request: Request, user=Depends(current), db=Depends(get_db)):
        sess = db.get(LoginSession, hashlib.sha256(request.cookies['session'].encode()).hexdigest())
        if sess:
            db.delete(sess)
        response = JSONResponse({'ok': True})
        response.delete_cookie('session', httponly=True, samesite='strict', secure=_cookie_secure(request))
        return response

    @app.post('/api/auth/change-password')
    def change_password(data: ChangePasswordInput, request: Request, user=Depends(current), db=Depends(get_db)):
        now_mono = time.monotonic()
        with login_ip_lock:
            recent = [t for t in pw_change_failures.get(user.id, []) if now_mono - t < 600]
            if recent:
                pw_change_failures[user.id] = recent
            else:
                pw_change_failures.pop(user.id, None)
            if len(recent) >= 10:
                raise HTTPException(429, '当前密码校验失败次数过多，请10分钟后重试')
        target = db.get(User, user.id)
        if not target or not target.active:
            raise HTTPException(401, '账号不存在或已停用')
        if not password_ok(data.current_password, target.password_hash):
            with login_ip_lock:
                pw_change_failures.setdefault(user.id, []).append(now_mono)
                if len(pw_change_failures) > 2000:
                    pw_change_failures.clear()
            raise HTTPException(400, '当前密码不正确')
        if data.new_password == data.current_password:
            raise HTTPException(422, '新密码不能与当前密码相同')
        target.password_hash = password_hash(data.new_password)
        target.failures = 0
        target.locked_until = None
        with login_ip_lock:
            pw_change_failures.pop(user.id, None)
        db.execute(delete(LoginSession).where(LoginSession.user_id == target.id))
        raw = secrets.token_urlsafe(40)
        db.add(LoginSession(
            id=hashlib.sha256(raw.encode()).hexdigest(),
            user_id=target.id,
            expires_at=(datetime.now(timezone.utc) + timedelta(hours=12)).isoformat(),
        ))
        audit(db, target, '修改本人登录密码', target.id)
        response = JSONResponse({'ok': True, 'message': '登录密码已修改，其他设备登录会话已自动下线'})
        response.set_cookie(
            'session', raw, httponly=True, samesite='strict',
            secure=_cookie_secure(request), max_age=43200,
        )
        return response

    @app.get('/api/users/role-permissions')
    def get_role_permissions(user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        return {
            'roles': role_permissions(db),
            'features': [{'id': key, 'label': label, 'group': group}
                         for key, (label, group) in FEATURES.items()],
        }

    @app.put('/api/users/role-permissions/{role}')
    def update_role_permissions(role: Literal['leader', 'member'], data: RolePermissionsInput,
                                user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        selected = set(data.enabled)
        if selected.difference(FEATURES):
            raise HTTPException(422, '包含未知功能')
        enabled = [key for key in FEATURES if key in selected]
        roles = role_permissions(db)
        if roles[role] != enabled:
            roles[role] = enabled
            row = db.get(Record, ROLE_PERMISSIONS_ID)
            if row is None:
                row = Record(id=ROLE_PERMISSIONS_ID, kind='role_permissions', owner_id=user.id)
                db.add(row)
            row.payload = roles
            audit(db, user, '修改角色功能权限', role)
        return {'enabled': enabled}

    def team_members(db, user):
        if user.role != 'leader' or not user.team_id:
            raise HTTPException(403, '仅团队长可管理本人数据分享')
        return list(db.scalars(select(User).where(User.team_id == user.team_id,
                                                  User.role == 'member', User.active.is_(True))
                               .order_by(User.name, User.id)))

    @app.get('/api/users/data-sharing')
    def get_data_sharing(user=Depends(current), db=Depends(get_db)):
        members = team_members(db, user)
        grant = db.get(Record, sharing_key(user.id))
        selected = (grant.payload.get('member_ids', []) if grant and
                    grant.payload.get('team_id') == user.team_id else [])
        return {'members': [{'id': member.id, 'name': member.name, 'username': member.username}
                            for member in members],
                'member_ids': [member.id for member in members if member.id in selected]}

    @app.put('/api/users/data-sharing')
    def update_data_sharing(data: DataSharingInput, user=Depends(current), db=Depends(get_db)):
        members = {member.id for member in team_members(db, user)}
        if set(data.member_ids).difference(members):
            raise HTTPException(422, '只能分享给本团队启用中的队员')
        key = sharing_key(user.id)
        row = db.get(Record, key)
        if row is None:
            row = Record(id=key, kind='data_sharing', owner_id=user.id)
            db.add(row)
        row.payload = {'team_id': user.team_id, 'member_ids': list(dict.fromkeys(data.member_ids))}
        audit(db, user, '更新本人数据分享', user.id)
        return {'member_ids': row.payload['member_ids']}

    @app.get('/api/users')
    def users(user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        result = []
        for u in db.scalars(select(User)):
            result.append({**public_user(u), 'sessions': db.scalar(select(func.count()).select_from(LoginSession).where(LoginSession.user_id == u.id, LoginSession.expires_at > now()))})
        return result

    def resolve_user_team(db, user, name, role, team_id, target=None):
        if role == 'admin':
            return None
        if team_id:
            team = db.get(Record, team_id)
            if not live_record(team, 'teams'):
                raise HTTPException(422, '团队不存在')
            return team.id
        if role == 'member':
            return None
        if target and target.role == 'leader' and target.team_id:
            team = db.get(Record, target.team_id)
            if live_record(team, 'teams'):
                return team.id
        team = Record(kind='teams', payload={'name': f'{name}的团队'}, owner_id=user.id)
        db.add(team)
        db.flush()
        audit(db, user, '创建团队', team.id)
        return team.id

    def validate_user_ips(db, ip_ids):
        for key in ip_ids:
            ip = db.get(Record, key)
            if not active_ip(ip):
                raise HTTPException(422, '授权IP不存在或已停用')

    @app.post('/api/users')
    def add_user(data: UserCreate, user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        validate_user_ips(db, data.ip_ids)
        if db.scalar(select(User).where(User.username == data.username)):
            raise HTTPException(409, '登录名已存在')
        team_id = resolve_user_team(db, user, data.name, data.role, data.team_id)
        u = User(**data.model_dump(exclude={'password', 'team_id'}), team_id=team_id,
                 password_hash=password_hash(data.password))
        db.add(u)
        db.flush()
        audit(db, user, '新增用户', u.id)
        try:
            if u.role != 'admin' and getattr(app.state, 'credits', None) is not None:
                app.state.credits.ensure_user_credit_account(
                    user_id=u.id,
                    user_role=u.role,
                    team_id=u.team_id,
                    grant_initial=True,
                )
        except Exception:
            pass
        return public_user(u)

    @app.patch('/api/users/{key}')
    def patch_user(key: str, data: UserPatch, user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        target = db.get(User, key)
        if not target:
            raise HTTPException(404, '用户不存在')
        patch = data.model_dump(exclude_unset=True)
        if any(v is None for k, v in patch.items() if k not in ('team_id',)):
            raise HTTPException(422, '字段不能留空')
        if target.role == 'admin' and target.active and (patch.get('role', 'admin') != 'admin' or patch.get('active') is False):
            if db.scalar(select(func.count()).select_from(User).where(User.role == 'admin', User.active.is_(True))) <= 1:
                raise HTTPException(409, '必须保留至少一名有效管理员')
        role = patch.get('role', target.role)
        team_id = patch.get('team_id', target.team_id if role == target.role == 'member' else None)
        if 'ip_ids' in patch:
            validate_user_ips(db, patch['ip_ids'])
        patch['team_id'] = resolve_user_team(db, user, patch.get('name', target.name), role, team_id, target)
        if (role != target.role
                or patch['team_id'] != target.team_id
                or patch.get('active', target.active) != target.active):
            own_grant = db.get(Record, sharing_key(target.id))
            if own_grant:
                db.delete(own_grant)
            for grant in db.scalars(select(Record).where(Record.kind == 'data_sharing')):
                recipients = grant.payload.get('member_ids', [])
                if target.id in recipients:
                    grant.payload = {**grant.payload, 'member_ids': [key for key in recipients if key != target.id]}
        for k, value in patch.items():
            if k == 'password':
                target.password_hash = password_hash(value)
            else:
                setattr(target, k, value)
        for sess in db.scalars(select(LoginSession).where(LoginSession.user_id == target.id)):
            db.delete(sess)
        audit(db, user, '修改用户并撤销会话', key)
        return public_user(target)

    @app.post('/api/users/{key}/revoke')
    def revoke(key: str, user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        for sess in db.scalars(select(LoginSession).where(LoginSession.user_id == key)):
            db.delete(sess)
        audit(db, user, '撤销用户会话', key)
        return {'ok': True}

    @app.get('/api/teams')
    def teams(user=Depends(current), db=Depends(get_db)):
        rows = db.scalars(select(Record).where(Record.kind == 'teams'))
        return [as_record(r) for r in rows if live_record(r, 'teams') and (user.role == 'admin' or r.id == user.team_id)]

    @app.post('/api/teams')
    def add_team(data: dict, user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        team_name = str(data.get('name', '')).strip()
        if not team_name or len(team_name) > 100:
            raise HTTPException(422, '团队名称须为1至100个字符')
        row = Record(kind='teams', payload={'name': team_name}, owner_id=user.id)
        db.add(row)
        db.flush()
        audit(db, user, '创建团队', row.id)
        return public_record(db, user, row)

    @app.get('/api/ips')
    def ips(user=Depends(current), db=Depends(get_db)):
        return [as_record(r) for r in db.scalars(select(Record).where(Record.kind == 'ips')) if can_ip(db, user, r.id)]

    @app.post('/api/ips')
    def add_ip(data: dict, user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        fields = ip_fields(data)
        if not fields.get('name'):
            raise HTTPException(422, '请填写IP名称')
        row = Record(kind='ips', payload=fields, owner_id=user.id)
        db.add(row)
        db.flush()
        return public_record(db, user, row)

    @app.patch('/api/ips/{key}')
    def patch_ip(key: str, data: dict, user=Depends(current), db=Depends(get_db)):
        approver(user)
        require_ip(db, user, key)
        if user.role != 'admin':
            other_team_users = db.scalars(select(User).where(User.active.is_(True), User.role != 'admin'))
            if any(u.id != user.id and u.team_id != user.team_id and key in (u.ip_ids or []) for u in other_team_users):
                raise HTTPException(403, '跨团队共享 IP 仅管理员可修改')
        row = db.get(Record, key)
        row.payload = {**row.payload, **ip_fields(data)}
        audit(db, user, '更新IP档案', key)
        return public_record(db, user, row)

    @app.delete('/api/ips/{key}')
    def delete_ip(key: str, user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        row = db.get(Record, key)
        if not active_ip(row):
            raise HTTPException(404, 'IP不存在')
        if any(s.payload.get('status') not in ('published', 'cancelled', 'needs_review')
               for s in live_ip_records(db, key, 'schedules')):
            raise HTTPException(409, '请先处理并删除该IP下未结束的排期')
        app.state.ops_service.ensure_publish_removable(db, PublishTarget.ip_id == key)
        bound = select(PlatformAccount.id).where(PlatformAccount.ip_id == key, PlatformAccount.active.is_(True))
        if db.scalar(bound.limit(1)):
            raise HTTPException(409, '请先在账号与授权中解除该IP绑定的发布账号')
        for member in db.scalars(select(User)):
            if key in member.ip_ids:
                member.ip_ids = [ip_id for ip_id in member.ip_ids if ip_id != key]
        return delete_record(db, user, row, 'IP')

    @app.get('/api/settings')
    def settings(user=Depends(current), db=Depends(get_db)):
        from .integrations.platforms import low_fan_rules_for
        admin_only(user)
        data = setting_data(db)
        col = dict(data.get('collection') or {})
        col['low_fan_rules'] = low_fan_rules_for(col)
        oss_cfg = app.state.storage.resolve_config(db)
        oss_raw = dict(data.get('oss') or {})
        oss_view = {
            'enabled': oss_cfg.enabled,
            'provider': oss_cfg.provider,
            'resolved_provider': oss_cfg.resolved_provider,
            'bucket': oss_cfg.bucket,
            'endpoint': oss_cfg.endpoint,
            'internal_endpoint': oss_cfg.internal_endpoint,
            'public_domain': oss_cfg.public_domain,
            'region': oss_cfg.region,
            'prefix': oss_cfg.prefix,
            'access_key_id': oss_cfg.access_key_id,
            'path_style': oss_cfg.path_style,
            'direct_upload': oss_cfg.direct_upload,
            'is_configured': oss_cfg.is_configured,
            **({'access_key_secret_encrypted': '1'} if oss_cfg.access_key_secret or oss_raw.get('access_key_secret_encrypted') else {}),
        }
        return mask_settings({**data, 'collection': col, 'discovery': rules_for(data), 'oss': oss_view})

    @app.put('/api/settings')
    def update_settings(data: dict, user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        fields = {
            'model': {'base_url', 'model', 'api_key', 'enabled'},
            'copywriting': {
                'base_url', 'model', 'api_key', 'enabled',
                'stage2_enabled', 'stage2_base_url', 'stage2_model', 'stage2_api_key',
            },
            'vision': {'base_url', 'model', 'api_key', 'enabled'},
            'feishu': {'url', 'app_id', 'app_secret', 'enabled', 'authors_table_id', 'works_table_id', 'comments_table_id', 'field_mapping', 'auth_mode'},
            'collection': {
                'base_url', 'api_key', 'daily_budget', 'enabled',
                'backup_provider', 'backup_base_url', 'backup_api_key', 'backup_enabled',
                'low_fan_rules',
            },
            'transcription': {'base_url', 'model', 'api_key'},
            'image_generation': {'base_url', 'model', 'api_key', 'enabled'},
            'minimax_tts': {'base_url', 'api_key', 'group_id', 'model', 'voice_id', 'voice_name', 'enabled'},
            'pixel_media': {'enabled', 'spark_enabled', 'clone_engine'},
            'framevideo': {'enabled', 'app_id', 'secret_key', 'voice_id', 'voice_name', 'voice_source'},
            'chanjing_agent': {'enabled', 'app_id', 'secret_key'},
            'wechat': {'enabled', 'app_id', 'app_secret', 'author', 'enable_freepublish', 'need_open_comment', 'webhook'},
            'oss': {
                'enabled', 'provider', 'bucket', 'endpoint', 'internal_endpoint',
                'public_domain', 'region', 'prefix', 'access_key_id', 'access_key_secret',
                'path_style', 'direct_upload',
            },
            'executor': {
                'prepublish_lead_minutes', 'catchup_minutes', 'preflight_minutes',
                'draft_retry_max', 'draft_retry_interval_minutes',
                'allow_client_local', 'allow_interaction_write', 'allow_account_hard_delete',
                'account_active_probe_enabled', 'account_active_probe_interval_minutes',
                'agent_download_urls',
            },
            'rules': {'overlap_min', 'overlap_max'},
            'discovery': (set(DEFAULT_RULES) - {'version'}) | {'platform_low_fan', 'platform_rules'},
        }
        value = setting_data(db)
        if 'framevideo' in data or 'chanjing_agent' in data:
            existing_frame = unified_chanjing_config(value, agent=False)
            if existing_frame.get('app_id') or existing_frame.get('secret_key_encrypted') or 'framevideo' in value:
                value['framevideo'] = existing_frame
            if 'chanjing_agent' in value:
                value['chanjing_agent'] = {'enabled': bool((value.get('chanjing_agent') or {}).get('enabled'))}
        for section, patch in data.items():
            if section not in fields or not isinstance(patch, dict):
                raise HTTPException(422, '未知设置分组')
            if section == 'discovery':
                value[section] = validate_rules(patch, value.get(section, {}))
                continue
            merged = dict(value.get(section, {}))
            for key, val in patch.items():
                if key not in fields[section]:
                    raise HTTPException(422, '未知设置字段')
                if key == 'clone_engine' and val not in ('off', 'spark', 'qwen'):
                    raise HTTPException(422, '请选择可用的声音克隆引擎')
                if section == 'feishu' and key == 'auth_mode' and val not in ('app', 'cli'):
                    raise HTTPException(422, '飞书认证方式为app或cli')
                if section == 'oss' and key == 'provider' and val not in ('auto', 'aliyun_oss', 'tencent_cos', 's3_compatible'):
                    raise HTTPException(422, '对象存储厂商类型无效')
                if section == 'collection' and key == 'low_fan_rules':
                    from .integrations.platforms import validate_low_fan_rules
                    try:
                        merged['low_fan_rules'] = validate_low_fan_rules(val, merged.get('low_fan_rules'))
                    except ValueError as exc:
                        raise HTTPException(422, str(exc)) from None
                    continue
                if section == 'executor' and key == 'agent_download_urls':
                    from .operations.agent_installer import validate_download_urls
                    try:
                        cleaned_urls = validate_download_urls(val)
                    except ValueError as exc:
                        raise HTTPException(422, str(exc)) from None
                    if not cleaned_urls:
                        merged['agent_download_urls'] = {}
                    else:
                        prev_urls = dict(merged.get('agent_download_urls') or {})
                        prev_urls.update(cleaned_urls)
                        merged['agent_download_urls'] = {k: v for k, v in prev_urls.items() if v}
                    continue
                if key in ('enabled', 'stage2_enabled', 'spark_enabled', 'allow_client_local', 'allow_interaction_write', 'allow_account_hard_delete', 'account_active_probe_enabled', 'enable_freepublish', 'need_open_comment', 'backup_enabled', 'path_style', 'direct_upload') and not isinstance(val, bool):
                    raise HTTPException(422, '启用开关必须是布尔值')
                if key == 'daily_budget' and (not isinstance(val, (int, float)) or isinstance(val, bool) or not 1 <= val <= 100000):
                    raise HTTPException(422, '每日调用预算须为1至100000')
                if key in ('catchup_minutes', 'preflight_minutes', 'prepublish_lead_minutes') and (not isinstance(val, int) or isinstance(val, bool) or not 0 <= val <= 1440):
                    raise HTTPException(422, '时间窗口须为0至1440分钟')
                if key == 'account_active_probe_interval_minutes' and (not isinstance(val, int) or isinstance(val, bool) or not 30 <= val <= 1440):
                    raise HTTPException(422, '账号主动探活间隔须为30至1440分钟')
                if key == 'draft_retry_max' and (not isinstance(val, int) or isinstance(val, bool) or not 0 <= val <= 20):
                    raise HTTPException(422, '草稿重试次数须为0至20')
                if key == 'draft_retry_interval_minutes' and (not isinstance(val, int) or isinstance(val, bool) or not 1 <= val <= 120):
                    raise HTTPException(422, '草稿重试间隔须为1至120分钟')
                if key == 'voice_source' and (not isinstance(val, int) or isinstance(val, bool) or val not in (0, 1)):
                    raise HTTPException(422, '禅境音色来源须为 0（公共音色）或 1（定制音色）')
                if key not in ('enabled', 'stage2_enabled', 'spark_enabled', 'allow_client_local', 'allow_interaction_write', 'allow_account_hard_delete', 'account_active_probe_enabled', 'enable_freepublish', 'need_open_comment', 'backup_enabled', 'path_style', 'direct_upload', 'daily_budget', 'overlap_min', 'overlap_max', 'catchup_minutes', 'preflight_minutes', 'prepublish_lead_minutes', 'account_active_probe_interval_minutes', 'draft_retry_max', 'draft_retry_interval_minutes', 'voice_source') and val is not None and (not isinstance(val, str) or len(val) > 10000):
                    raise HTTPException(422, '配置字段必须为文本且不超过10000字符')
                if section in ('model', 'copywriting', 'vision', 'image_generation', 'transcription', 'framevideo', 'chanjing_agent', 'minimax_tts', 'wechat', 'oss') and isinstance(val, str):
                    val = val.strip()
                if section == 'chanjing_agent' and key in ('app_id', 'secret_key'):
                    shared = dict(value.get('framevideo') or {})
                    if key == 'secret_key':
                        if val is None:
                            shared.pop('secret_key_encrypted', None)
                        elif isinstance(val, str) and val:
                            shared['secret_key_encrypted'] = app.state.secrets.encrypt(val)
                        for vk in ('audio_verified', 'audio_verified_app_id', 'audio_common_count', 'audio_custom_count', 'audio_verified_at'):
                            shared.pop(vk, None)
                    else:
                        if val != shared.get('app_id'):
                            for vk in ('audio_verified', 'audio_verified_app_id', 'audio_common_count', 'audio_custom_count', 'audio_verified_at'):
                                shared.pop(vk, None)
                        shared['app_id'] = val
                    value['framevideo'] = shared
                    continue
                if section == 'framevideo' and (
                    (key == 'app_id' and val != merged.get('app_id'))
                    or (key == 'secret_key' and (val is None or (isinstance(val, str) and bool(val))))
                ):
                    for vk in ('audio_verified', 'audio_verified_app_id', 'audio_common_count', 'audio_custom_count', 'audio_verified_at'):
                        merged.pop(vk, None)
                if key in ('api_key', 'stage2_api_key', 'backup_api_key', 'app_secret', 'token', 'webhook', 'secret_key', 'access_key_secret'):
                    if val is None:
                        merged.pop(key + '_encrypted', None)
                    elif isinstance(val, str) and val:
                        merged[key + '_encrypted'] = app.state.secrets.encrypt(val)
                else:
                    merged[key] = val
            if section == 'chanjing_agent':
                merged.pop('app_id', None)
                merged.pop('secret_key_encrypted', None)
            if section == 'feishu' and 'url' in patch and patch['url'] != value.get(section, {}).get('url'):
                # Table and field IDs belong to one destination. Re-detect before writing.
                for binding in ('authors_table_id','works_table_id','comments_table_id','field_mapping'):
                    merged.pop(binding,None)
            if section == 'oss' and merged.get('enabled'):
                has_secret = bool(merged.get('access_key_secret_encrypted') or os.environ.get('ACQUISITION_OSS_ACCESS_KEY_SECRET', '').strip())
                has_bucket = bool((merged.get('bucket') or os.environ.get('ACQUISITION_OSS_BUCKET') or '').strip())
                has_ep = bool((merged.get('endpoint') or merged.get('internal_endpoint') or os.environ.get('ACQUISITION_OSS_ENDPOINT') or '').strip())
                has_ak = bool((merged.get('access_key_id') or os.environ.get('ACQUISITION_OSS_ACCESS_KEY_ID') or '').strip())
                if not (has_bucket and has_ep and has_ak and has_secret):
                    raise HTTPException(422, '启用对象存储前请完整填写 Bucket 名称、Endpoint、AccessKey ID 与 AccessKey Secret')
            value[section] = merged
            if section == 'image_generation' and (merged.get('enabled') or (merged.get('base_url') or '').strip()):
                from .integrations.video_covers import endpoint
                try:
                    endpoint(merged.get('base_url'))
                except ValueError as exc:
                    raise HTTPException(422, str(exc)) from None
            if section == 'minimax_tts':
                from .integrations.minimax_tts import (
                    DEFAULT_BASE_URL,
                    DEFAULT_MODEL,
                    SUPPORTED_MODELS,
                    validate_base_url,
                    validate_voice_id,
                )
                raw_model = merged.get('model') or DEFAULT_MODEL
                if raw_model not in SUPPORTED_MODELS:
                    raise HTTPException(422, '请选择支持的音频合成模型')
                merged['model'] = raw_model
                if merged.get('base_url') or merged.get('enabled'):
                    try:
                        merged['base_url'] = validate_base_url(merged.get('base_url') or DEFAULT_BASE_URL)
                    except ValueError as exc:
                        raise HTTPException(422, str(exc)) from None
                if merged.get('voice_id'):
                    try:
                        merged['voice_id'] = validate_voice_id(merged.get('voice_id'), for_clone=False)
                    except ValueError as exc:
                        raise HTTPException(422, str(exc)) from None
                if merged.get('group_id') and len(merged['group_id']) > 64:
                    raise HTTPException(422, '分组 ID 不能超过 64 字符')
                value[section] = merged
        from .integrations.feishu_target import parse_url
        from .integrations.common import IntegrationError
        feishu_cfg = value.get('feishu', {})
        feishu_url = (feishu_cfg.get('url') or '').strip()
        if feishu_url:
            try:
                parse_url(feishu_url)
            except (IntegrationError, ValueError):
                raise HTTPException(422, '请使用有效的飞书 HTTPS base、wiki 或 docx 链接') from None
        elif feishu_cfg.get('enabled') and not default_feishu_url():
            raise HTTPException(422, '启用飞书同步前请配置有效的飞书链接')
        rule = value.get('rules', {})
        try:
            if not 2 <= int(rule.get('overlap_min', 8)) <= 100 or not 0 <= float(rule.get('overlap_max', .08)) <= 1:
                raise ValueError()
        except (ValueError, TypeError):
            raise HTTPException(422, '重合检查规则范围无效')
        model_url = (value.get('model', {}).get('base_url') or '').strip()
        if model_url:
            _validate_http_service_url(model_url, '模型服务地址')
        copywriting_url = (value.get('copywriting', {}).get('base_url') or '').strip()
        if copywriting_url:
            _validate_http_service_url(copywriting_url, '文案转写模型服务地址')
        copywriting_s2_url = (value.get('copywriting', {}).get('stage2_base_url') or '').strip()
        if copywriting_s2_url:
            _validate_http_service_url(copywriting_s2_url, '文案转写阶段2模型服务地址')
        vision_url = (value.get('vision', {}).get('base_url') or '').strip()
        if vision_url:
            _validate_http_service_url(vision_url, '视觉识别 OCR 服务地址')
        transcription_url = (value.get('transcription', {}).get('base_url') or '').strip()
        if transcription_url:
            _validate_http_service_url(transcription_url, '语音转写服务地址')
        transcription_model = (value.get('transcription', {}).get('model') or '').strip()
        if 'transcription' in data and transcription_model and _is_non_asr_chat_model(transcription_model):
            raise HTTPException(
                422,
                '语音转写仅支持兼容 /audio/transcriptions 的语音模型（如 whisper-1），请勿填入纯对话或视觉模型；图片 OCR 请配置在「AI模型 → 视觉识别 OCR」中',
            )
        if value.get('collection', {}).get('base_url') not in (None, '', 'https://api.tikhub.dev', 'https://api.tikhub.io'):
            raise HTTPException(422, 'TikHub服务地址须为 https://api.tikhub.dev（国内加速）或 https://api.tikhub.io（国际线路）')
        backup_prov = (value.get('collection', {}).get('backup_provider') or 'none').strip().lower()
        if backup_prov not in ('none', 'justoneapi', '302ai'):
            raise HTTPException(422, '备用采集源仅支持不启用（none）、JustOneAPI（justoneapi）或 302.ai（302ai）')
        backup_url = (value.get('collection', {}).get('backup_base_url') or '').strip()
        if backup_url:
            _validate_http_service_url(backup_url, '备用采集源服务地址')
        if 'collection' in data and isinstance(value.get('collection'), dict):
            value['collection'] = {
                **value['collection'],
                'backup_provider': backup_prov,
                'backup_base_url': backup_url,
                '_dev_migrated': True,
            }
        try:
            mapping = json.loads(value.get('feishu', {}).get('field_mapping') or '{}')
            if not isinstance(mapping, dict) or any(k not in ('authors', 'works', 'comments') or not isinstance(v, dict) or any(not isinstance(a, str) or not isinstance(b, str) for a,b in v.items()) for k,v in mapping.items()):
                raise ValueError()
        except (ValueError, TypeError):
            raise HTTPException(422, '飞书字段映射须为三表分组的JSON对象')
        row = db.get(Record, 'system-settings')
        if row:
            row.payload = value
        else:
            db.add(Record(id='system-settings', kind='settings', payload=value))
        if 'minimax_tts' in data and isinstance(data.get('minimax_tts'), dict) and (data['minimax_tts'].get('voice_id') or '').strip():
            from .minimax_voice import upsert_user_voice
            mm_saved = value.get('minimax_tts') or {}
            mm_vid = (mm_saved.get('voice_id') or '').strip()
            if mm_vid:
                upsert_user_voice(
                    db,
                    user,
                    mm_vid,
                    (mm_saved.get('voice_name') or '').strip() or mm_vid,
                    set_default=True,
                    source='bound',
                )
        audit(db, user, '更新系统设置（不记录配置值）')
        from .integrations.platforms import low_fan_rules_for
        col_view = dict(value.get('collection') or {})
        col_view['low_fan_rules'] = low_fan_rules_for(col_view)
        db.flush()
        oss_cfg = app.state.storage.resolve_config(db)
        oss_raw = dict(value.get('oss') or {})
        oss_view = {
            'enabled': oss_cfg.enabled,
            'provider': oss_cfg.provider,
            'resolved_provider': oss_cfg.resolved_provider,
            'bucket': oss_cfg.bucket,
            'endpoint': oss_cfg.endpoint,
            'internal_endpoint': oss_cfg.internal_endpoint,
            'public_domain': oss_cfg.public_domain,
            'region': oss_cfg.region,
            'prefix': oss_cfg.prefix,
            'access_key_id': oss_cfg.access_key_id,
            'path_style': oss_cfg.path_style,
            'direct_upload': oss_cfg.direct_upload,
            'is_configured': oss_cfg.is_configured,
            **({'access_key_secret_encrypted': '1'} if oss_cfg.access_key_secret or oss_raw.get('access_key_secret_encrypted') else {}),
        }
        return mask_settings({**value, 'collection': col_view, 'discovery': rules_for(value), 'oss': oss_view})

    def check_chanjing_connection(db, section, client, *, fallback=True):
        from .chanjing_voice import record_system_chanjing_audio_verified
        from .integrations.chanjing import ChanjingError, configured_credentials, error_message

        config = framevideo_settings(db, agent=section == 'chanjing_agent')
        db.commit()
        try:
            credentials = configured_credentials(config, app.state.secrets, fallback=fallback)
            if not all(credentials):
                raise ChanjingError('请先保存数字人服务的 App ID 和 Secret Key')
        except ChanjingError as exc:
            raise HTTPException(409, error_message(exc)) from exc
        audio_info = None
        try:
            with client(*credentials) as service:
                service.check_connection()
                audio_info = getattr(service, '_last_audio_check', None)
        except ChanjingError as exc:
            raise HTTPException(502, error_message(exc)) from exc
        if section == 'framevideo' and isinstance(audio_info, dict):
            record_system_chanjing_audio_verified(
                db,
                credentials[0],
                common_count=int(audio_info.get('common_count') or 0),
                custom_count=int(audio_info.get('custom_count') or 0),
            )
            db.commit()
        return {'ok': True}

    @app.post('/api/settings/framevideo/check')
    def check_framevideo_connection(user=Depends(current), db=Depends(get_db)):
        from .integrations.chanjing import ChanjingClient
        admin_only(user)
        return check_chanjing_connection(db, 'framevideo', ChanjingClient, fallback=True)

    @app.post('/api/settings/chanjing-agent/check')
    def check_chanjing_agent(user=Depends(current), db=Depends(get_db)):
        from .integrations.chanjing_agent import ChanjingAgentClient
        admin_only(user)
        return check_chanjing_connection(db, 'chanjing_agent', ChanjingAgentClient, fallback=True)

    @app.post('/api/settings/wechat/check')
    def check_wechat_connection(data: dict | None = None, user=Depends(current), db=Depends(get_db)):
        from .operations.wechat_draft import verify_official_account
        admin_only(user)
        payload = data or {}
        cfg = setting_data(db).get('wechat') or {}
        app_id = str(payload.get('app_id') or cfg.get('app_id') or '').strip()
        raw_secret = str(payload.get('app_secret') or '').strip()
        app_secret = raw_secret or app.state.secrets.decrypt(cfg.get('app_secret_encrypted', ''))
        db.rollback()
        res = verify_official_account(app_id=app_id, app_secret=app_secret)
        if not res.ok:
            raise HTTPException(502, res.error_message or '微信公众号接口连通校验失败')
        return {'ok': True, 'draft_count': res.draft_count}

    @app.post('/api/settings/oss/test')
    def check_oss_connection(data: dict | None = None, user=Depends(current), db=Depends(get_db)):
        from .storage import ObjectStorageClient, ObjectStorageError
        admin_only(user)
        cfg = app.state.storage.resolve_config(db, override=data if isinstance(data, dict) else None)
        db.rollback()
        if not cfg.is_configured:
            raise HTTPException(422, '请完整填写 Bucket 名称、Endpoint、AccessKey ID 与 AccessKey Secret 后再测试')
        client = ObjectStorageClient(cfg, transport=getattr(app.state, 'storage_transport', None))
        try:
            return client.test_connection()
        except ObjectStorageError as exc:
            raise HTTPException(502, str(exc)) from exc

    @app.post('/api/settings/oss/migrate')
    def migrate_oss_storage(data: dict | None = None, user=Depends(current), db=Depends(get_db)):
        from .storage import ObjectStorageError
        admin_only(user)
        payload = data if isinstance(data, dict) else {}
        apply_flag = bool(payload.get('apply', False))
        cleanup_local = bool(payload.get('cleanup_local', False))
        raw_limit = payload.get('limit', 0)
        limit = int(raw_limit) if isinstance(raw_limit, int) and not isinstance(raw_limit, bool) and raw_limit > 0 else 0
        try:
            res = app.state.storage.migrate_existing_data(
                db,
                apply=apply_flag,
                cleanup_local=cleanup_local,
                limit=limit,
            )
        except ObjectStorageError as exc:
            raise HTTPException(502, str(exc)) from exc
        if apply_flag:
            audit(db, user, f"迁移存量媒体至对象存储（{res.get('migrated_count', 0)} 个文件）")
        return res

    @app.post('/api/settings/oss/backup')
    def backup_db_to_oss(user=Depends(current), db=Depends(get_db)):
        from .storage import ObjectStorageError
        admin_only(user)
        cfg = app.state.storage.resolve_config(db)
        if not cfg.is_configured:
            raise HTTPException(422, '请先保存有效的对象存储配置后再执行云端数据库备份')
        db.rollback()
        try:
            res = app.state.storage.backup_database_to_oss()
        except ObjectStorageError as exc:
            raise HTTPException(502, str(exc)) from exc
        with Session() as audit_db:
            audit_db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            audit(audit_db, user, f"备份数据库快照至对象存储（{res['object_key']}）")
            audit_db.commit()
        return res

    from .personal_wechat import register as register_personal_wechat
    register_personal_wechat(app, get_db, current, audit)

    @app.get('/api/wechat/layout/themes')
    def wechat_layout_themes(user=Depends(current)):
        from .operations.wechat_mofang import (
            COMPONENT_LABELS,
            CURATED_WECHAT_THEMES,
            DEFAULT_THEME_ID,
            list_mofang_themes,
        )
        return {
            'default_theme_id': DEFAULT_THEME_ID,
            'curated_ids': [c['id'] for c in CURATED_WECHAT_THEMES],
            'themes': list_mofang_themes(),
            'component_labels': COMPONENT_LABELS,
        }

    @app.post('/api/wechat/layout/derive-palette')
    def wechat_layout_derive_palette(data: dict, user=Depends(current)):
        from .operations.wechat_mofang import derive_palette
        primary = str(data.get('primary') or '').strip()
        if not primary:
            raise HTTPException(422, '请填写主色 HEX 值（例如 #B68944）')
        return {
            'palette': derive_palette(
                primary,
                text_hex=str(data.get('text_main') or '').strip() or None,
                bg_hex=str(data.get('bg_main') or '').strip() or None,
            )
        }

    @app.post('/api/wechat/layout/analyze')
    def wechat_layout_analyze(data: dict, user=Depends(current)):
        from .operations.wechat_mofang import analyze_reference_article
        url = str(data.get('url') or '').strip()
        html_source = str(data.get('html') or '').strip()
        if not url and not html_source:
            raise HTTPException(422, '请输入参考文章 URL 或粘贴 HTML 源码')
        try:
            return analyze_reference_article(url=url, html_source=html_source)
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        except Exception as exc:
            raise HTTPException(502, f'抓取参考文章失败：{exc}')

    @app.get('/api/wechat/layout/insert-options')
    def wechat_layout_insert_options(draft_id: str, user=Depends(current), db=Depends(get_db)):
        from .db import PlatformAccount, PublishedPost
        from .personal_wechat import list_user_miniprograms
        draft = row_for(db, user, draft_id, 'drafts')
        imgs = schedule_images(db, user, draft)
        image_options = [
            {
                'id': img.id,
                'filename': str((img.payload or {}).get('filename') or img.id),
                'preview_url': f'/api/assets/{img.id}/preview',
                'bytes': int((img.payload or {}).get('bytes') or 0),
            }
            for img in imgs
            if (img.payload or {}).get('storage_mode', 'server') != 'local_path'
        ]
        # Collect server videos from current draft, its parent, and sibling derivatives
        parent_id = (draft.payload or {}).get('parent_draft_id') or draft.id
        family_ids = {draft.id, parent_id}
        family_titles: dict[str, str] = {draft.id: str((draft.payload or {}).get('title') or '')}
        for dr in visible(db, user, 'drafts'):
            dp = dr.payload or {}
            if dr.id == parent_id or dp.get('parent_draft_id') == parent_id:
                family_ids.add(dr.id)
                family_titles[dr.id] = str(dp.get('title') or '')
        video_options: list[dict] = []
        for a in visible(db, user, 'assets'):
            ap = a.payload or {}
            if (
                ap.get('type') == 'video'
                and ap.get('draft_id') in family_ids
                and (ap.get('storage_mode') or 'server') != 'local_path'
                and app.state.ops_service._asset_record_available(a)
            ):
                video_options.append({
                    'id': a.id,
                    'filename': str(ap.get('filename') or a.id),
                    'draft_title': family_titles.get(str(ap.get('draft_id') or ''), ''),
                    'bytes': int(ap.get('bytes') or 0),
                })

        # Published WeChat articles (real mp.weixin.qq.com/s/... URLs visible to this user)
        wx_acc_ids = {
            acc.id
            for acc in db.scalars(select(PlatformAccount).where(PlatformAccount.platform == 'GongZhongHao'))
            if user.role == 'admin' or acc.owner_user_id == user.id or acc.bound_by == user.id
        }
        published_articles: list[dict] = []
        if wx_acc_ids:
            posts = db.scalars(
                select(PublishedPost)
                .where(PublishedPost.platform == 'GongZhongHao', PublishedPost.account_id.in_(wx_acc_ids))
                .order_by(PublishedPost.post_time_utc.desc(), PublishedPost.last_synced_at.desc())
                .limit(30)
            ).all()
            seen_urls: set[str] = set()
            for post_row in posts:
                u = str(post_row.url or '').strip()
                if not u.startswith(('https://mp.weixin.qq.com/s/', 'http://mp.weixin.qq.com/s/')) or u in seen_urls:
                    continue
                seen_urls.add(u)
                published_articles.append({
                    'title': str(post_row.title or '往期公众号文章'),
                    'url': u,
                    'published_at': post_row.post_time_utc or post_row.last_synced_at,
                })

        return {
            'images': image_options,
            'videos': video_options,
            'published_articles': published_articles,
            'miniprograms': list_user_miniprograms(db, user),
        }

    @app.post('/api/wechat/layout/preview')
    def wechat_layout_preview(data: dict, user=Depends(current), db=Depends(get_db)):
        from .operations.wechat_mofang import (
            DEFAULT_THEME_ID,
            render_mofang_wechat_html,
            sanitize_orchestration_blocks,
        )
        draft_id = str(data.get('draft_id') or '').strip()
        save_to_draft = bool(data.get('save_to_draft', False))
        draft = None
        body = str(data.get('body') or '')
        title = str(data.get('title') or '')
        image_urls: list[str] = [u for u in (data.get('image_urls') or []) if isinstance(u, str)]
        saved_layout: dict = {}

        if draft_id:
            draft = row_for(db, user, draft_id, 'drafts', write=save_to_draft)
            if not body:
                body = str(draft.payload.get('body') or '')
            if not title:
                title = str(draft.payload.get('title') or '')
            if isinstance(draft.payload.get('wechat_layout'), dict):
                saved_layout = dict(draft.payload['wechat_layout'])
            if not image_urls:
                imgs = schedule_images(db, user, draft)
                image_urls = [f'/api/assets/{img.id}/preview' for img in imgs if (img.payload.get('storage_mode') or 'server') != 'local_path']

        theme_id = str(data.get('theme_id') or saved_layout.get('theme_id') or DEFAULT_THEME_ID).strip()
        custom_primary = data['custom_primary'] if 'custom_primary' in data else saved_layout.get('custom_primary')
        custom_palette = data['custom_palette'] if 'custom_palette' in data else saved_layout.get('custom_palette')
        skeleton = data['skeleton'] if 'skeleton' in data else saved_layout.get('skeleton')
        ref_title = str(data.get('reference_title') if 'reference_title' in data else saved_layout.get('reference_title') or '').strip()
        ref_url = str(data.get('reference_url') if 'reference_url' in data else saved_layout.get('reference_url') or '').strip()
        baoyu_cjk_format = bool(
            data['baoyu_cjk_format']
            if 'baoyu_cjk_format' in data
            else saved_layout.get('baoyu_cjk_format', True)
        )
        raw_article_type = str(
            data.get('article_type')
            if 'article_type' in data
            else saved_layout.get('article_type')
            or ('newspic' if (draft and (draft.payload or {}).get('skill') == 'tietu-writer') else 'news')
        ).strip().lower()
        article_type = 'newspic' if raw_article_type == 'newspic' else 'news'

        raw_blocks = data['blocks'] if 'blocks' in data else saved_layout.get('blocks')
        clean_blocks = sanitize_orchestration_blocks(raw_blocks)
        preview_blocks: list[dict] = []
        for blk in clean_blocks:
            b = dict(blk)
            aid = str(b.get('asset_id') or '').strip()
            if aid:
                asset_row = db.get(Record, aid)
                if live_record(asset_row, 'assets') and can_record(db, user, asset_row):
                    if b.get('type') == 'image' and not b.get('url'):
                        b['url'] = f'/api/assets/{aid}/preview'
                    elif b.get('type') == 'miniprogram' and not b.get('image_url'):
                        b['image_url'] = f'/api/assets/{aid}/preview'
            if b.get('type') == 'swipe_gallery' and isinstance(b.get('asset_ids'), list):
                resolved_gal: list[str] = []
                for gaid in b['asset_ids']:
                    arow = db.get(Record, str(gaid))
                    if live_record(arow, 'assets') and can_record(db, user, arow):
                        resolved_gal.append(f'/api/assets/{gaid}/preview')
                if resolved_gal:
                    b['urls'] = resolved_gal
            preview_blocks.append(b)

        rendered = render_mofang_wechat_html(
            body,
            image_urls=image_urls,
            theme_id=theme_id,
            custom_primary=custom_primary,
            custom_palette=custom_palette if isinstance(custom_palette, dict) else None,
            skeleton=skeleton if isinstance(skeleton, list) else None,
            baoyu_cjk_format=baoyu_cjk_format,
            blocks=preview_blocks,
            preview_mode=True,
        )
        layout_cfg = {
            'theme_id': rendered['theme_id'],
            'theme_name': rendered['theme_name'],
            'article_type': article_type,
            'blocks': clean_blocks,
            'custom_primary': str(custom_primary or '').strip() or None,
            'custom_palette': rendered['palette'],
            'skeleton': skeleton[:40] if isinstance(skeleton, list) and skeleton else [],
            'reference_title': ref_title,
            'reference_url': ref_url,
            'baoyu_cjk_format': baoyu_cjk_format,
            'updated_at': now(),
        }
        if save_to_draft and draft is not None:
            prev_layout = dict((draft.payload or {}).get('wechat_layout') or {})
            p = dict(draft.payload or {})
            p['wechat_layout'] = layout_cfg
            draft.payload = p
            draft.updated_at = now()
            from .customer_corrections import record_customer_correction
            wx_changes = []
            if prev_layout.get('theme_id') and prev_layout.get('theme_id') != layout_cfg['theme_id']:
                wx_changes.append({'field': '排版主题', 'before': str(prev_layout.get('theme_name') or prev_layout.get('theme_id')), 'after': str(layout_cfg['theme_name'])})
            elif not prev_layout:
                wx_changes.append({'field': '应用排版主题', 'before': '默认正文', 'after': f"{layout_cfg['theme_name']}（{article_type}）", 'force': True})
            if layout_cfg.get('custom_primary') and layout_cfg.get('custom_primary') != prev_layout.get('custom_primary'):
                wx_changes.append({'field': '自定义品牌主色', 'before': str(prev_layout.get('custom_primary') or '主题默认'), 'after': str(layout_cfg['custom_primary'])})
            if len(clean_blocks) != len(prev_layout.get('blocks') or []):
                wx_changes.append({'field': '结构化内容模块', 'before': f"{len(prev_layout.get('blocks') or [])} 个模块", 'after': f'{len(clean_blocks)} 个模块'})
            if wx_changes:
                record_customer_correction(
                    db,
                    user,
                    module='wechat_layout',
                    skill_id='wechat_layout',
                    skill_name='公众号智能排版 Skill',
                    target_id=draft.id,
                    target_title=str(p.get('title') or '未命名公众号稿件'),
                    target_page='assets',
                    action_label='保存公众号自定义排版方案',
                    summary=f"应用公众号排版主题「{layout_cfg['theme_name']}」（模块 {len(clean_blocks)} 个）",
                    changes=wx_changes,
                    ip_id=draft.ip_id,
                )
            audit(db, user, '保存公众号文章排版方案', f"{draft.id}:{layout_cfg['theme_id']}:{article_type}")
            db.commit()

        from .operations.wechat_mofang import inspect_wechat_readiness
        has_cover = False
        cover_is_local = False
        server_img_cnt = 0
        local_img_cnt = 0
        oversized_cnt = 0
        if draft is not None:
            media_bundle = app.state.ops_service.schedule_media(db, user, draft)
            cov_row = media_bundle.get('cover')
            if cov_row:
                has_cover = True
                cover_is_local = (cov_row.payload or {}).get('storage_mode') == 'local_path'
                if int((cov_row.payload or {}).get('bytes') or 0) > 2 * 1024 * 1024:
                    oversized_cnt += 1
            for img_row in (media_bundle.get('images') or []):
                ip = img_row.payload or {}
                if (ip.get('storage_mode') or 'server') == 'local_path':
                    local_img_cnt += 1
                else:
                    server_img_cnt += 1
                    if int(ip.get('bytes') or 0) > 950 * 1024:
                        oversized_cnt += 1
        is_saved_state = bool(save_to_draft and draft is not None) or (
            bool(saved_layout)
            and saved_layout.get('theme_id') == rendered['theme_id']
            and saved_layout.get('article_type', 'news') == article_type
            and (saved_layout.get('blocks') or []) == clean_blocks
        )
        inspect_report = inspect_wechat_readiness(
            title=title,
            body=body,
            article_type=article_type,
            has_cover=has_cover,
            cover_is_local=cover_is_local,
            server_image_count=server_img_cnt,
            local_image_count=local_img_cnt,
            oversized_image_count=oversized_cnt,
            blocks=clean_blocks,
            layout_saved=is_saved_state,
        )
        return {
            **rendered,
            'title': title,
            'article_type': article_type,
            'blocks': clean_blocks,
            'layout_config': layout_cfg,
            'saved': bool(save_to_draft and draft is not None),
            'inspect': inspect_report,
        }

    @app.get('/api/wechat/layout/inspect')
    def wechat_layout_inspect(draft_id: str, article_type: str | None = None, user=Depends(current), db=Depends(get_db)):
        from .operations.wechat_mofang import inspect_wechat_readiness
        draft = row_for(db, user, draft_id, 'drafts')
        p = draft.payload or {}
        saved_layout = p.get('wechat_layout') if isinstance(p.get('wechat_layout'), dict) else {}
        eff_type = str(article_type or saved_layout.get('article_type') or ('newspic' if p.get('skill') == 'tietu-writer' else 'news')).strip().lower()
        media_bundle = app.state.ops_service.schedule_media(db, user, draft)
        cov_row = media_bundle.get('cover')
        has_cover = bool(cov_row)
        cover_is_local = bool(cov_row and (cov_row.payload or {}).get('storage_mode') == 'local_path')
        server_img_cnt = 0
        local_img_cnt = 0
        oversized_cnt = 0
        for img_row in (media_bundle.get('images') or []):
            ip = img_row.payload or {}
            if (ip.get('storage_mode') or 'server') == 'local_path':
                local_img_cnt += 1
            else:
                server_img_cnt += 1
                if int(ip.get('bytes') or 0) > 950 * 1024:
                    oversized_cnt += 1
        return inspect_wechat_readiness(
            title=str(p.get('title') or ''),
            body=str(p.get('body') or ''),
            article_type=eff_type,
            has_cover=has_cover,
            cover_is_local=cover_is_local,
            server_image_count=server_img_cnt,
            local_image_count=local_img_cnt,
            oversized_image_count=oversized_cnt,
            blocks=saved_layout.get('blocks') if isinstance(saved_layout.get('blocks'), list) else [],
            layout_saved=bool(saved_layout),
        )

    @app.post('/api/wechat/layout/title-suggest')
    def wechat_layout_title_suggest(data: dict, user=Depends(current), db=Depends(get_db)):
        from .draft_ai_suggest import _call_llm, _extract_json_object
        from .operations.wechat_mofang import (
            build_wechat_title_suggest_prompts,
            suggest_wechat_titles_fallback,
        )
        draft_id = str(data.get('draft_id') or '').strip()
        try:
            hook_level = int(data.get('hook_level') or 2)
        except (TypeError, ValueError):
            hook_level = 2
        hook_level = max(1, min(3, hook_level))
        draft = row_for(db, user, draft_id, 'drafts')
        p = draft.payload or {}
        title = str(p.get('title') or '')
        body = str(p.get('body') or '')

        sys_row = db.get(Record, 'system-settings')
        model_cfg = (sys_row.payload or {}).get('model', {}) if sys_row else {}
        llm_ready = bool(
            model_cfg.get('enabled')
            and all(model_cfg.get(k) for k in ('base_url', 'model', 'api_key_encrypted'))
        )
        candidates: list[dict] = []
        source = 'rule'
        if llm_ready:
            sys_p, usr_p = build_wechat_title_suggest_prompts(title, body, hook_level)
            try:
                raw = _call_llm(app, model_cfg, sys_p, usr_p)
                parsed = _extract_json_object(raw)
                raw_cands = parsed.get('candidates') if isinstance(parsed, dict) else None
                if isinstance(raw_cands, list):
                    for item in raw_cands[:5]:
                        if not isinstance(item, dict):
                            continue
                        t = str(item.get('title') or '').strip().strip('《》「」"\'')[:30]
                        if len(t) >= 4:
                            candidates.append({
                                'title': t,
                                'angle': str(item.get('angle') or '精选推荐').strip()[:12],
                                'chars': len(t),
                            })
                    if candidates:
                        source = 'llm'
            except Exception:
                candidates = []
        if not candidates:
            candidates = suggest_wechat_titles_fallback(title, body, hook_level)
        return {
            'hook_level': hook_level,
            'source': source,
            'current_title': title,
            'candidates': candidates[:4],
        }

    @app.post('/api/wechat/layout/apply-title')
    def wechat_layout_apply_title(data: dict, user=Depends(current), db=Depends(get_db)):
        draft_id = str(data.get('draft_id') or '').strip()
        new_title = str(data.get('title') or '').strip()
        if not new_title:
            raise HTTPException(422, '标题不能为空')
        if len(new_title) > 30:
            raise HTTPException(422, '公众号标题不能超过 30 字')
        draft = row_for(db, user, draft_id, 'drafts', write=True)
        p = dict(draft.payload or {})
        old_title = str(p.get('title') or '')
        p['title'] = new_title
        draft.payload = p
        draft.updated_at = now()
        if old_title != new_title:
            from .customer_corrections import record_customer_correction
            record_customer_correction(
                db,
                user,
                module='wechat_layout',
                skill_id='wechat_layout',
                skill_name='公众号智能排版 Skill',
                target_id=draft.id,
                target_title=new_title,
                target_page='assets',
                action_label='替换公众号文章标题',
                summary=f'将公众号标题由「{old_title[:24]}」改为「{new_title[:24]}」',
                changes=[{'field': '公众号标题', 'before': old_title, 'after': new_title}],
                ip_id=draft.ip_id,
            )
        audit(db, user, '优化公众号文章标题', f'{draft.id}:{new_title}')
        db.commit()
        return {'ok': True, 'draft_id': draft.id, 'title': new_title}

    @app.get('/api/audit')
    def audits(user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        return [as_record(r) for r in db.scalars(select(Record).where(Record.kind == 'audit').order_by(Record.created_at.desc()).limit(200))]

    @app.get('/api/knowledge/categories')
    def knowledge_categories(user=Depends(current), db=Depends(get_db)):
        return serialize_kb_tree(get_kb_tree(db, user))

    @app.post('/api/knowledge/categories')
    def add_knowledge_category(data: dict, user=Depends(current), db=Depends(get_db)):
        parent_id = (str(data.get('parent_id') or '').strip() or None)
        name = str(data.get('name') or '')
        res = create_kb_category(db, user, parent_id=parent_id, name=name)
        audit(db, user, '新增知识库目录', res['created']['id'])
        return res

    @app.patch('/api/knowledge/categories/{cat_id}')
    def edit_knowledge_category(cat_id: str, data: dict, user=Depends(current), db=Depends(get_db)):
        res = rename_kb_category(db, user, cat_id, str(data.get('name') or ''))
        audit(db, user, '重命名知识库目录', cat_id)
        return res

    @app.delete('/api/knowledge/categories/{cat_id}')
    def remove_knowledge_category(cat_id: str, move_to_category_id: str = '', user=Depends(current), db=Depends(get_db)):
        res = delete_kb_category(db, user, cat_id, move_to_category_id=move_to_category_id or None)
        audit(db, user, '删除知识库目录', cat_id)
        return res

    @app.post('/api/knowledge/move')
    def move_knowledge_documents(data: dict, user=Depends(current), db=Depends(get_db)):
        raw_ids = data.get('ids')
        if not isinstance(raw_ids, list):
            single_id = data.get('id')
            raw_ids = [single_id] if single_id else []
        target_cat = str(data.get('category_id') or '').strip()
        res = move_kb_documents(db, user, raw_ids, target_cat)
        audit(db, user, f'转移知识资料目录（{res["moved_count"]} 份）', res['category_id'])
        return res

    def knowledge_fingerprint(payload):
        return payload.get('category_id'), payload.get('path'), payload.get('hash')

    @app.post('/api/knowledge/preview')
    def preview(request: Request, category_id: str = Form(...), files: list[UploadFile] = File(...)):
        with Session() as db:
            auth_user = authenticated_user(request, db)
            destination = kb_leaf_for(db, auth_user, category_id)
        if len(files) > MAX_FILES * 5:
            raise HTTPException(422, f'每次批量上传不超过 {MAX_FILES} 个文件')
        uploads = []
        total_upload_bytes = 0
        for file in files:
            remaining = MAX_BATCH - total_upload_bytes
            if remaining < 0:
                raise HTTPException(422, f'批次总大小超过限制（单文件上限 50MB，每批不超过 {MAX_FILES} 个文件）')
            raw = file.file.read(min(MAX_FILE, remaining) + 1)
            if len(raw) > MAX_FILE:
                raise HTTPException(422, f'文件「{file.filename or "未命名"}」超过单文件 50MB 上限，已禁止整批导入')
            total_upload_bytes += len(raw)
            if total_upload_bytes > MAX_BATCH:
                raise HTTPException(422, f'批次总大小超过限制（单文件上限 50MB，每批不超过 {MAX_FILES} 个文件）')
            uploads.append((file.filename or 'unknown', raw))
        ignored = []
        kb_files_dir = app.state.data_dir / 'knowledge-files'
        items = expand_uploads(uploads, ignored, file_store_dir=kb_files_dir)
        uploaded_oss_items: list[dict] = []
        try:
            if app.state.storage.active_client() is not None:
                for item in items:
                    fid = item.get('kb_file_id')
                    if fid and Path(fid).name == fid:
                        local_kb_file = kb_files_dir / fid
                        if local_kb_file.is_file():
                            oss_meta = app.state.storage.save_file(
                                f'knowledge-files/{fid}',
                                local_kb_file,
                                content_type=item.get('mime_type') or 'application/octet-stream',
                                cleanup_source_on_oss=True,
                            )
                            item.update(oss_meta)
                            uploaded_oss_items.append(oss_meta)
        except Exception:
            for item in items:
                fid = item.get('kb_file_id')
                local_kb_file = (kb_files_dir / fid) if (fid and Path(fid).name == fid) else None
                app.state.storage.delete_file(item, local_kb_file)
            raise
        with Session() as db:
            db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            try:
                user = authenticated_user(request, db)
                existing = {knowledge_fingerprint(d.payload) for d in shared_documents(db) if d.owner_id == user.id}
                for item in items:
                    item.update(destination)
                    item['duplicate'] = knowledge_fingerprint(item) in existing
                row = Record(kind='import_batch', owner_id=user.id, payload={'items': items, 'confirmed_ids': None, 'ignored': ignored, **destination})
                db.add(row)
                db.flush()
                row_id, row_ip_id = row.id, row.ip_id
                db.commit()
            except Exception:
                db.rollback()
                for item in items:
                    fid = item.get('kb_file_id')
                    local_kb_file = (kb_files_dir / fid) if (fid and Path(fid).name == fid) else None
                    app.state.storage.delete_file(item, local_kb_file)
                raise
        return {
            'id': row_id,
            'ip_id': row_ip_id,
            **destination,
            'ignored': ignored,
            'items': [
                {k: v for k, v in d.items() if k != 'text'}
                | {'preview': d['text'][:500]}
                | ({'preview_url': f'/api/knowledge/batch/{row_id}/file/{d["kb_file_id"]}'} if d.get('kb_file_id') else {})
                for d in items
            ],
        }

    @app.post('/api/knowledge/confirm')
    def confirm(data: dict, user=Depends(current), db=Depends(get_db)):
        batch = row_for(db, user, data.get('batch_id'), 'import_batch')
        if batch.payload.get('confirmed_ids') is not None:
            rows = (db.get(Record, key) for key in batch.payload['confirmed_ids'])
            return {'items': [as_record(row) for row in rows if live_record(row, 'knowledge') and can_record(db, user, row)]}
        destination = kb_leaf_for(db, user, batch.payload.get('category_id'))
        if any(item.get('category_id') != destination['category_id'] for item in batch.payload['items']):
            raise HTTPException(422, '导入目录信息不完整，请重新选择末级目录并上传')
        existing = {}
        for document in sorted((doc for doc in shared_documents(db) if doc.owner_id == batch.owner_id),
                               key=lambda row: (row.created_at, row.id)):
            existing.setdefault(knowledge_fingerprint(document.payload), document)
        confirmed = []
        for item in batch.payload['items']:
            fingerprint = knowledge_fingerprint(item)
            row = existing.get(fingerprint)
            if row is None:
                payload = {k: v for k, v in item.items() if k != 'duplicate'}
                row = Record(kind='knowledge', owner_id=batch.owner_id, payload={**payload, **destination})
                db.add(row)
                existing[fingerprint] = row
            confirmed.append(row)
        db.flush()
        batch.payload = {**batch.payload, 'confirmed_ids': [r.id for r in confirmed]}
        audit(db, user, '确认知识库导入', batch.id)
        return {'items': [as_record(row) for row in confirmed]}

    @app.get('/api/knowledge')
    def knowledge(q: str = '', user=Depends(current), db=Depends(get_db)):
        from .crm.service import enrich_kb_doc_category, purge_duplicate_chat_kb_docs
        from .knowledge_categories import is_customer_category

        purge_duplicate_chat_kb_docs(db, user)
        out_rows = []
        for r in visible(db, user, 'knowledge'):
            if q.lower() not in (r.payload['title'] + r.payload['text']).lower():
                continue
            base = {k: v for k, v in public_record(db, user, r).items() if k != 'text'}
            if is_customer_category(base.get('category_id'), base.get('category_path')):
                base.update(enrich_kb_doc_category(r.payload))
            base['characters'] = len(r.payload['text'])
            base['read_only'] = not can_record(db, user, r, write=True)
            out_rows.append(base)
        return out_rows

    from .kb_images import register as register_kb_images
    register_kb_images(app, get_db, current, audit)
    from .writing_evolution import register as register_writing_evolution
    register_writing_evolution(app, get_db, current, audit)

    @app.get('/api/knowledge/export-zip')
    def export_knowledge_zip(category_id: str = 'all', user=Depends(current), db=Depends(get_db)):
        from urllib.parse import quote
        from fastapi import Response
        from .knowledge import build_knowledge_export_zip

        fname, zip_bytes = build_knowledge_export_zip(app, db, user, category_id=category_id)
        audit(db, user, f'打包下载知识库目录（{category_id}）', category_id)
        encoded = quote(fname)
        return Response(
            content=zip_bytes,
            media_type='application/zip',
            headers={
                'Content-Disposition': f"attachment; filename=\"knowledge_export.zip\"; filename*=UTF-8''{encoded}",
            },
        )

    @app.get('/api/knowledge/batch/{batch_id}/file/{file_id}')
    def batch_knowledge_file(batch_id: str, file_id: str, user=Depends(current), db=Depends(get_db)):
        batch = row_for(db, user, batch_id, 'import_batch')
        if '/' in file_id or '\\' in file_id or '..' in file_id or Path(file_id).name != file_id:
            raise HTTPException(404, '预览文件不存在')
        item = next((it for it in (batch.payload.get('items') or []) if it.get('kb_file_id') == file_id), None)
        if not item:
            raise HTTPException(404, '预览文件不存在')
        path = app.state.data_dir / 'knowledge-files' / file_id
        return app.state.storage.serve_record_file(
            item,
            path,
            media_type=item.get('mime_type') or 'application/octet-stream',
            inline=True,
            db=db,
            not_found_detail='预览文件不存在',
        )

    @app.get('/api/knowledge/{key}/file')
    def document_file(key: str, inline: bool = False, user=Depends(current), db=Depends(get_db)):
        row = row_for(db, user, key, 'knowledge')
        fid = str((row.payload or {}).get('kb_file_id') or '').strip()
        if not fid or '/' in fid or '\\' in fid or '..' in fid or Path(fid).name != fid:
            raise HTTPException(404, '该知识资料无原始图片文件')
        path = app.state.data_dir / 'knowledge-files' / fid
        mime = (row.payload or {}).get('mime_type') or 'application/octet-stream'
        fname = (row.payload or {}).get('file_name') or f'{row.payload.get("title") or "image"}{path.suffix}'
        return app.state.storage.serve_record_file(
            row.payload,
            path,
            media_type=mime,
            filename=fname,
            inline=inline,
            db=db,
            not_found_detail='原始图片文件不存在',
        )

    @app.get('/api/knowledge/{key}')
    def document(key: str, user=Depends(current), db=Depends(get_db)):
        return public_record(db, user, row_for(db, user, key, 'knowledge'))

    def invalidate_knowledge_references(db, key, *, remove=False):
        affected = set()
        for draft in db.scalars(select(Record).where(Record.kind == 'drafts')):
            if not live_record(draft, 'drafts'):
                continue
            payload = draft.payload
            manual = payload.get('source_ids', [])
            generated = payload.get('sources', [])
            if key not in manual and not any(source['id'] == key for source in generated):
                continue
            changes = {'approved_version': None, 'fact_status': 'pending', 'status': 'pending',
                       'knowledge_change_reason': '引用的知识资料已变更，需复核'}
            if remove:
                changes.update(
                    source_ids=[source_id for source_id in manual if source_id != key],
                    sources=[source for source in generated if source['id'] != key],
                    removed_source_ids=list(dict.fromkeys([*payload.get('removed_source_ids', []), key])),
                    knowledge_change_reason='引用的知识资料已删除，请重新核验稿件事实',
                )
            draft.payload = {**payload, **changes}
            affected.add(draft.id)
        invalidate_schedules(db, affected)

    @app.delete('/api/knowledge/{key}')
    def delete_document(key: str, user=Depends(current), db=Depends(get_db)):
        approver(user)
        row = row_for(db, user, key, 'knowledge', write=True)
        kb_file_id = str((row.payload or {}).get('kb_file_id') or '').strip()
        invalidate_knowledge_references(db, key, remove=True)
        result = delete_record(db, user, row, '知识资料')
        if kb_file_id and Path(kb_file_id).name == kb_file_id:
            still_used = any(
                live_record(other, 'knowledge') and (other.payload or {}).get('kb_file_id') == kb_file_id
                for other in db.scalars(select(Record).where(Record.kind == 'knowledge'))
            )
            if not still_used:
                app.state.storage.delete_file(row.payload, app.state.data_dir / 'knowledge-files' / kb_file_id, db=db)
        return result

    @app.patch('/api/knowledge/{key}')
    def update_document(key: str, data: dict, user=Depends(current), db=Depends(get_db)):
        row = row_for(db, user, key, 'knowledge', write=True)
        approver(user)
        patch = {k: v for k, v in data.items() if k in ('text', 'title', 'status', 'valid_until', 'category_id')}
        if 'category_id' in patch:
            patch.update(kb_leaf_for(db, user, patch['category_id']))
        if patch.get('status', row.payload['status']) not in ('pending', 'verified', 'template', 'archived'):
            raise HTTPException(422, '知识状态无效')
        merged = {**row.payload, **patch}
        if 'category_id' in patch:
            merged.pop('previous_product_category', None)
        if not merged.get('text', '').strip():
            raise HTTPException(422, '知识内容不能为空')
        if merged['status'] == 'verified' and template_text(merged['path'], merged['text']):
            raise HTTPException(422, '空模板或技能说明不能作为已核验事实，请上传实际业务资料')
        if 'text' in patch:
            merged['hash'] = hashlib.sha256(merged['text'].encode()).hexdigest()
            merged['status'] = 'pending'
        if 'valid_until' in patch and patch['valid_until']:
            try:
                datetime.strptime(patch['valid_until'], '%Y-%m-%d')
            except (TypeError, ValueError):
                raise HTTPException(422, '有效期格式必须为YYYY-MM-DD')
        if 'text' in patch:
            merged['history'] = list(row.payload.get('history', [])) + [{'text': row.payload['text'], 'hash': row.payload['hash'], 'changed_at': now()}]
        if 'text' in patch or merged['status'] != 'verified' or (merged.get('valid_until') and merged['valid_until'] < business_today()):
            invalidate_knowledge_references(db, key)
        row.payload = merged
        row.updated_at = now()
        audit(db, user, '更新知识资料', key)
        return public_record(db, user, row)

    def context(db, user, data):
        if data.ip_id:
            require_ip(db, user, data.ip_id)
        if data.skill not in SKILLS:
            raise HTTPException(422, '未知写手能力')
        ip = db.get(Record, data.ip_id) if data.ip_id else None
        docs = None if data.writer_id else writer_knowledge_documents(db, user)
        ctx = build_context(ip, docs, data.topic, data.skill)
        if data.skill == 'viral-rewrite-writer':
            ctx.update(reference=data.reference, transcript_confirmed=bool(data.reference.strip()))
            ctx['prompt'] += reference_context(data.reference, ctx['transcript_confirmed'])
        ctx['rule_ids'] = []
        attach_demand(db, user, ctx, data.need_id)
        if data.writer_id:
            from .rewrite import writer_context
            if data.writer_version is None:
                raise HTTPException(422, '缺少写手版本')
            ctx = writer_context(db, user, ctx, data.writer_id, data.writer_version)
        elif data.skill in DRAFT_LIMITS or data.skill == 'viral-rewrite-writer':
            ctx['prompt'] += DRAFT_TEXT_INSTRUCTION + length_instruction(ctx)
        from .integrations.writing_skills import apply_writing_skill_strategy
        try:
            apply_writing_skill_strategy(
                ctx,
                skill=data.skill,
                topic=data.topic,
                reference_text=data.reference,
                koubo_route=data.koubo_route,
                world_name=data.world_name,
                primary_style=data.primary_style,
                secondary_style=data.secondary_style,
                db=db,
                user=user,
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        return ctx

    @app.get('/api/writing/skills-meta')
    def writing_skills_metadata(user=Depends(current), db=Depends(get_db)):
        from .integrations.writing_skills import writing_skills_meta
        from .writing_evolution import list_user_custom_style_packs
        return writing_skills_meta(custom_packs=list_user_custom_style_packs(db, user))

    @app.post('/api/writing/classify-route')
    def writing_classify_route(data: ClassifyRouteInput, user=Depends(current)):
        from .integrations.writing_skills import classify_koubo_route
        return classify_koubo_route(data.topic, data.reference)

    @app.get('/api/writing/analyses')
    def writing_analyses(user=Depends(current), db=Depends(get_db)):
        return [public_record(db, user, r) for r in visible(db, user, 'writer_analysis')]

    @app.get('/api/skills')
    def skills(user=Depends(current)):
        from .writer_profiles import CONTENT_SKILLS
        return [{'id': key, 'name': name, 'kind': 'content' if key in CONTENT_SKILLS else 'assistant'}
                for key, (name, _) in SKILLS.items()]

    @app.post('/api/writing/context')
    def writing_context(data: ContextInput, user=Depends(current), db=Depends(get_db)):
        return context(db, user, data)

    @app.post('/api/writing/generate')
    def generate(data: ContextInput, user=Depends(current), db=Depends(get_db)):
        from .writing import resolve_writer_model_config
        ctx = context(db, user, data)
        model = resolve_writer_model_config(setting_data(db), skill=ctx.get('skill'))
        if not model.get('base_url') or not model.get('model') or not model.get('api_key_encrypted') or not model.get('enabled'):
            raise HTTPException(409, '管理员尚未启用模型配置；可先导出写作上下文包')
        job_payload = {'status': 'queued', 'context': ctx, 'attempts': 0}
        credits_svc = getattr(app.state, 'credits', None)
        if credits_svc is not None:
            hold = credits_svc.reserve_credits(
                user_id=user.id,
                user_role=user.role,
                team_id=user.team_id,
                action_key='biz_ai_copywriting',
                ref_kind='writing_job',
                ref_id=str(data.ip_id or 'generic'),
            )
            job_payload['credits_op_id'] = hold.op_id
        row = Record(kind='jobs', ip_id=data.ip_id, owner_id=user.id, payload=job_payload)
        db.add(row)
        db.flush()
        audit(db, user, '提交写作任务', row.id)
        return {'id': row.id, 'status': 'queued'}

    def job_feature(row):
        return writing_feature(row.payload.get('context', {}))

    def job_view(row, user):
        hidden = {'context'} if user.role == 'admin' or row.owner_id == user.id else {'context', 'raw_output'}
        return {key: value for key, value in as_record(row).items() if key not in hidden}

    @app.get('/api/jobs')
    def jobs(user=Depends(current), db=Depends(get_db)):
        permitted = set(user_features(db, user))
        return [job_view(row, user) for row in visible(db, user, 'jobs') if job_feature(row) in permitted]

    @app.get('/api/jobs/{key}')
    def job_status(key: str, user=Depends(current), db=Depends(get_db)):
        row = row_for(db, user, key, 'jobs')
        if not has_feature(db, user, job_feature(row)):
            raise HTTPException(403, '当前角色未获授权查看此写作任务')
        return job_view(row, user)

    @app.get('/api/records/{kind}')
    def records(kind: str, user=Depends(current), db=Depends(get_db)):
        if kind not in KINDS:
            raise HTTPException(404, '页面不存在')
        if kind == 'rules':
            return [public_record(db, user, row) for row in visible(db, user, kind) if writer_learning.visible_rule(db, user, row)]
        if kind in ('materials', 'authors'):
            material_rows = visible(db, user, 'materials')
            author_rows = visible(db, user, 'authors')
            materials, authors = discovery_records(material_rows, author_rows, rules_for(setting_data(db)))
            target_rows = material_rows if kind == 'materials' else author_rows
            writable = {r.id for r in target_rows if can_record(db, user, r, write=True)}
            if kind == 'authors':
                return [{**author, 'read_only': author['id'] not in writable} for author in authors]
            from .integrations.transcript import manual_transcript_key, progress_view, supported_identity, transcript_key, transcript_states
            states = transcript_states(db)
            material_owners = {r.id: r.owner_id for r in material_rows}
            needed_owner_ids = {oid for oid in material_owners.values() if oid}
            owner_names = (
                {u.id: (u.name or u.username) for u in db.scalars(select(User).where(User.id.in_(needed_owner_ids)))}
                if needed_owner_ids else {}
            )
            # Lightweight per-material lead counts (avoids forcing Topics / PendingMaterials to load entire /records/leads)
            visible_mat_ids = {m['id'] for m in materials}
            source_to_mat_ids: dict[str, list[str]] = {}
            for m in materials:
                src = str(m.get('source') or '').strip()
                if src:
                    source_to_mat_ids.setdefault(src, []).append(m['id'])
            lead_counts: dict[str, int] = {}
            if visible_mat_ids:
                lead_meta_rows = db.execute(
                    select(
                        Record.ip_id,
                        Record.owner_id,
                        func.json_extract(Record.payload, '$.material_id'),
                        func.json_extract(Record.payload, '$.source'),
                        func.json_extract(Record.payload, '$.source_type'),
                    ).where(
                        Record.kind == 'leads',
                        func.json_extract(Record.payload, '$.deleted_at').is_(None),
                    )
                ).all()
                for l_ip, l_owner, l_mid, l_src, l_src_type in lead_meta_rows:
                    if l_mid and l_mid in visible_mat_ids:
                        if (
                            (not l_ip or can_ip(db, user, l_ip))
                            and (can_access_owner(db, user, l_owner) or (l_owner is None and l_src_type == 'platform_comment'))
                        ):
                            lead_counts[l_mid] = lead_counts.get(l_mid, 0) + 1
                    elif not l_mid and l_src:
                        matched_mids = source_to_mat_ids.get(str(l_src).strip())
                        if matched_mids and (
                            (not l_ip or can_ip(db, user, l_ip))
                            and (can_access_owner(db, user, l_owner) or (l_owner is None and l_src_type == 'platform_comment'))
                        ):
                            for mid in matched_mids:
                                lead_counts[mid] = lead_counts.get(mid, 0) + 1
            draft_counts = resolve_live_material_draft_counts(db) if visible_mat_ids else {}
            for material in materials:
                material['read_only'] = material['id'] not in writable
                material['lead_count'] = lead_counts.get(material['id'], 0)
                mat_draft_count = draft_counts.get(material['id'], 0)
                material['draft_count'] = mat_draft_count
                if mat_draft_count > 0 and material.get('status') in ('new', 'pending_rewrite'):
                    material['status'] = 'adopted'
                    if isinstance(material.get('discovery'), dict):
                        material['discovery'] = {**material['discovery'], 'available': False, 'candidate': False}
                owner_id = material_owners.get(material['id']) or material.get('owner_id')
                manual = is_manual_material(material)
                material['is_manual'] = manual
                if manual:
                    creator_name = owner_names.get(owner_id) or (user.name or user.username)
                    material['manual_author_label'] = f'本人-{creator_name}'
                    if not (material.get('author') or '').strip():
                        material['author'] = f'本人-{creator_name}'
                if user.role == 'admin':
                    material['collector_name'] = (
                        owner_names.get(owner_id)
                        or ('历史存档' if material.get('legacy_source') else '系统')
                    )
                else:
                    material.pop('collector_name', None)
                identity = supported_identity(material)
                material['transcript_supported'] = bool(identity)
                raw_state = (
                    states.get(transcript_key(material['id'], identity))
                    if identity
                    else None
                ) or states.get(manual_transcript_key(material['id']))
                if identity or raw_state:
                    state = progress_view(raw_state or {})
                    material.update(
                        transcript_status=state['status'],
                        transcript_progress=state['progress'],
                        transcript_stage=state['stage'],
                        transcript_retries=state.get('retries', 0),
                        transcript_max_retries=state.get('max_retries', 3),
                    )
                    if state.get('error'):
                        material['transcript_error'] = state['error']
                    if state.get('sync_completed_at'):
                        material['transcript_synced_at'] = state['sync_completed_at']
                    if state.get('updated_at'):
                        material['transcript_updated_at'] = state['updated_at']
                    if 'feishu' in state:
                        material['transcript_feishu_status'] = state['feishu']['status']
                        if state['feishu'].get('message'):
                            material['transcript_feishu_message'] = state['feishu']['message']
            return materials
        if kind == 'leads':
            rubric = get_user_eval_rubric(db, user)
            return [{**public_record(db, user, r), **labels(r.payload, rubric=rubric)} for r in visible(db, user, kind)]
        return [demand_view(db, user, r) if kind == 'needs' else public_record(db, user, r) for r in visible(db, user, kind)]

    @app.post('/api/records/{kind}')
    def create_record(kind: str, data: dict, user=Depends(current), db=Depends(get_db)):
        if kind not in KINDS - {'metrics'}:
            raise HTTPException(422, '此类型不能直接创建')
        if data.get('ip_id'):
            require_ip(db, user, data.get('ip_id'))
        data = record_input(data)
        if not data.get('title'):
            raise HTTPException(422, '请填写标题')
        reserved_keys = {'id', 'ip_id', 'status', 'deleted_at', 'deleted_by', 'feishu_record_id', 'source_type', 'adopted_by', 'approved_version', 'approved_by'}
        payload = {k: v for k, v in data.items() if k not in reserved_keys}
        if len(json.dumps(payload, ensure_ascii=False)) > 200_000:
            raise HTTPException(422, '记录内容超过允许大小上限')
        payload['status'] = 'candidate' if kind == 'rules' else 'new'
        owner_id = user.id
        if kind == 'rules':
            if payload.get('source') == writer_learning.FILE_SOURCE:
                raise HTTPException(422, '请从写手学习与规则上传文件')
            writer = writer_learning.bound_writer(db, user, payload.get('writer_id'), write=True)
            owner_id = writer.owner_id
        if kind == 'authors':
            payload.update(author_patch(data))
        if kind == 'needs':
            payload = {k: v for k, v in payload.items() if k in ('title', 'body', 'source', 'sel_topic', 'doc_name', 'product', 'note', 'status')}
        if kind == 'leads':
            payload = patch_labels({}, payload, rubric=get_user_eval_rubric(db, user))
        if kind == 'materials':
            if not payload.get('platform_id') and not payload.get('author_id') and not payload.get('collected_at'):
                payload['is_manual'] = True
                payload['source_type'] = 'manual'
                creator_name = user.name or user.username
                if not (payload.get('author') or '').strip():
                    payload['author'] = f'本人-{creator_name}'
        row = Record(kind=kind, ip_id=data.get('ip_id') or None, owner_id=owner_id, payload=payload)
        db.add(row)
        db.flush()
        return public_record(db, user, row)

    @app.patch('/api/records/{kind}/{key}')
    def patch_record(kind: str, key: str, data: dict, user=Depends(current), db=Depends(get_db)):
        if kind not in KINDS - {'metrics', 'rules'}:
            raise HTTPException(422, '此类型不允许直接更新')
        row = row_for(db, user, key, kind, write=True)
        data = record_input(data)
        patch = {k: v for k, v in data.items() if k in ('title', 'body', 'status', 'intent', 'lead_grade', 'owner', 'next_followup', 'reply', 'source', 'reason', 'content_type', 'sel_topic', 'doc_name', 'product', 'note')}
        if kind == 'authors':
            patch.update(author_patch(data))
        if kind == 'leads':
            patch = patch_labels(row.payload, patch, rubric=get_user_eval_rubric(db, user))
        mat_draft_count = 0
        if kind == 'materials':
            mat_draft_count = resolve_live_material_draft_counts(db).get(key, 0)
            if 'status' in patch:
                target_status = str(patch.get('status') or '').strip()
                if target_status not in ('new', 'pending_rewrite', 'adopted', 'excluded'):
                    raise HTTPException(422, '不支持的素材状态')
                # Materials with live generated drafts belong in "已生成文案素材" (adopted) unless excluded;
                # never allow regressing them back into "选题库" (new) or "待处理" (pending_rewrite).
                if mat_draft_count > 0 and target_status in ('new', 'pending_rewrite'):
                    patch['status'] = 'adopted'
        row.payload = {**row.payload, **patch}
        row.updated_at = now()
        audit(db, user, '更新' + kind, key)
        res = public_record(db, user, row)
        if kind == 'materials':
            res['draft_count'] = mat_draft_count
        return res

    @app.delete('/api/records/materials/{key}')
    def delete_material_record(key: str, user=Depends(current), db=Depends(get_db)):
        row = row_for(db, user, key, 'materials', write=True)
        return delete_record(db, user, row, '素材')

    @app.post('/api/materials/{key}/adopt')
    def adopt(key: str, data: dict, user=Depends(current), db=Depends(get_db)):
        mat = row_for(db, user, key, 'materials', write=True)
        target_ip = mat.ip_id or data.get('ip_id')
        if target_ip:
            require_ip(db, user, target_ip)
        skill = data.get('skill', 'original-video-writer')
        if skill not in SKILLS:
            raise HTTPException(422, '未知写手能力')
        for draft in visible(db, user, 'drafts'):
            if draft.ip_id == target_ip and draft.payload.get('material_id') == key and draft.payload.get('skill') == skill:
                return draft_review(db, user, draft, setting_data(db).get('rules', {}))
        if mat.payload.get('source') and not mat.payload.get('author_id'):
            existing = [r for r in visible(db, user, 'authors') if r.ip_id == mat.ip_id and r.payload.get('source') == mat.payload['source']]
            if not existing:
                db.add(Record(kind='authors', ip_id=mat.ip_id, owner_id=user.id, payload={'title': mat.payload.get('author', '素材来源作者'), 'source': mat.payload['source'], 'status': 'confirmed', 'body': '由明确采用操作加入对标池'}))
        row = Record(kind='drafts', ip_id=target_ip, owner_id=user.id, payload={'title': mat.payload['title'][:16], 'body': '', 'reference': mat.payload.get('body', ''), 'transcript_confirmed': False, 'skill': skill, 'material_id': key, 'version': 1, 'approved_version': None, 'status': 'pending', 'fact_status': 'none', 'history': []})
        db.add(row)
        db.flush()
        mat.payload = {**mat.payload, 'status': 'adopted'}
        return draft_review(db, user, row, setting_data(db).get('rules', {}))

    writer_learning.register(app, get_db, current, authenticated_user, audit)

    @app.post('/api/rules/{key}/adopt')
    def adopt_rule(key: str, data: dict, user=Depends(current), db=Depends(get_db)):
        approver(user)
        row = row_for(db, user, key, 'rules', write=True)
        writer = writer_learning.bound_writer(db, user, row.payload.get('writer_id'), write=True)
        if row.payload['status'] == 'adopted':
            return public_record(db, user, row)
        if row.payload['status'] != 'candidate':
            raise HTTPException(409, '请先生成候选规则')
        roots = set()
        evidence_ids = []
        if row.payload.get('source') != writer_learning.FILE_SOURCE:
            evidence_ids = sorted(set(data.get('evidence_ids', [])))
            for draft_id in evidence_ids:
                draft = row_for(db, user, draft_id, 'drafts', write=True)
                if (draft.payload.get('writer_snapshot') or {}).get('id') != writer.id:
                    raise HTTPException(422, '证据必须关联当前写手')
                if not any(item.get('body') and item['body'] != draft.payload.get('body') for item in draft.payload.get('history', [])):
                    raise HTTPException(422, '证据须包含真实改前改后正文')
                roots.add(draft.payload.get('material_id') or draft.payload.get('root_draft_id') or draft.id)
            if len(roots) < 3:
                raise HTTPException(409, '至少需要3篇独立根内容，重复稿件或同素材改版不能重复计数')
        current_rules = [r for r in visible(db, user, 'rules') if r.payload.get('writer_id') == writer.id and r.payload.get('status') == 'adopted' and r.id != key]
        if len(current_rules) >= 15:
            raise HTTPException(409, '规则已达15条，请先合并或归档')
        row.payload = {**row.payload, 'status': 'adopted', 'evidence_ids': evidence_ids, 'root_ids': sorted(roots), 'adopted_by': user.id}
        row.updated_at = now()
        audit(db, user, '人工采纳写手规则', key)
        return public_record(db, user, row)

    @app.post('/api/rules/{key}/archive')
    def archive_rule(key: str, user=Depends(current), db=Depends(get_db)):
        approver(user)
        row = row_for(db, user, key, 'rules', write=True)
        writer_learning.bound_writer(db, user, row.payload.get('writer_id'), write=True)
        row.payload = {**row.payload, 'status': 'archived'}
        row.updated_at = now()
        audit(db, user, '归档写手规则', key)
        return public_record(db, user, row)

    def resolve_origin_material(db, user, row, draft_by_id=None, material_cache=None):
        material_id = None
        snapshot = None
        cur = row
        visited = set()
        for _ in range(8):
            if not cur or cur.id in visited:
                break
            visited.add(cur.id)
            payload = cur.payload or {}
            if not snapshot and isinstance(payload.get('material_snapshot'), dict):
                snapshot = payload.get('material_snapshot')
            if payload.get('material_id'):
                material_id = str(payload.get('material_id'))
                break
            next_id = payload.get('parent_draft_id') or payload.get('root_draft_id')
            if not next_id:
                break
            cur = draft_by_id.get(next_id) if draft_by_id is not None and next_id in draft_by_id else db.get(Record, next_id)
        if material_id:
            if material_cache is not None and material_id in material_cache:
                mat = material_cache[material_id]
            else:
                mat = db.get(Record, material_id)
                if material_cache is not None:
                    material_cache[material_id] = mat
            if live_record(mat, 'materials'):
                if not can_record(db, user, mat):
                    return None
                mp = mat.payload or {}
                return {
                    'id': mat.id,
                    'title': mp.get('title') or '未命名素材',
                    'platform': mp.get('platform') or '',
                    'author': mp.get('author') or '',
                    'status': mp.get('status') or 'new',
                    'source': mp.get('source') or '',
                    'exists': True,
                }
        if snapshot and (snapshot.get('title') or snapshot.get('source')):
            return {
                'id': material_id or '',
                'title': snapshot.get('title') or '原始素材',
                'platform': snapshot.get('platform') or '',
                'author': snapshot.get('author') or '',
                'status': 'deleted',
                'source': snapshot.get('source') or '',
                'exists': False,
            }
        return None

    def draft_summary(db, user, row, draft_by_id=None, material_cache=None):
        p = row.payload or {}
        return {
            'id': row.id,
            'ip_id': row.ip_id,
            'owner_id': row.owner_id,
            'created_at': row.created_at,
            'updated_at': row.updated_at,
            'read_only': not can_record(db, user, row, write=True),
            'title': p.get('title') or '',
            'cover': p.get('cover') or '',
            'status': p.get('status') or 'pending',
            'version': p.get('version') or 1,
            'approved_version': p.get('approved_version'),
            'skill': p.get('skill'),
            'material_id': p.get('material_id'),
            'parent_draft_id': p.get('parent_draft_id'),
            'root_draft_id': p.get('root_draft_id'),
            'is_generic_draft': is_generic_draft(p),
            'body_length': len(str(p.get('body') or '')),
            'origin_material': resolve_origin_material(db, user, row, draft_by_id, material_cache),
            '_summary_only': True,
        }

    @app.get('/api/drafts')
    def drafts(view: str = 'full', user=Depends(current), db=Depends(get_db)):
        rows = visible(db, user, 'drafts')
        if view == 'summary':
            draft_by_id = {r.id: r for r in rows}
            material_cache = {}
            return [draft_summary(db, user, r, draft_by_id, material_cache) for r in rows]
        config = setting_data(db).get('rules', {})
        return [draft_review(db, user, r, config) for r in rows]

    def can_review_transcript(db, user, payload):
        material_id = payload.get('material_id')
        if not material_id:
            return True
        material = db.get(Record, material_id)
        return material is not None and material.kind == 'materials' and can_record(db, user, material)

    def review_checks(db, payload, config, reference_restricted):
        result = draft_checks(db, payload, config, include_reference=not reference_restricted)
        if reference_restricted:
            result[-1] = {**result[-1], 'state': 'restricted'}
        return result

    def draft_review(db, user, row, config, *, include_images=False):
        from .integrations.writing_skills import analyze_delivery_pack
        output = public_record(db, user, row)
        output.pop('review_image_ids', None)
        if include_images and row.payload.get('skill') == 'tietu-writer':
            output['review_images'] = review_image_fields(db, user, row)
        output['is_generic_draft'] = is_generic_draft(row.payload)
        if not transcript_available(row.payload):
            output.pop('reference', None)
        output['checks'] = review_checks(db, row.payload, config, output.get('reference_restricted'))
        output['delivery_pack'] = analyze_delivery_pack(row.payload)
        output['origin_material'] = resolve_origin_material(db, user, row)
        return output

    @app.post('/api/drafts/sensitive-words/refresh')
    def refresh_draft_words(request: Request, force: bool = False, background: bool = False):
        from .integrations.feishu_sensitive_words import refresh, schedule_refresh
        with Session() as db:
            user = authenticated_user(request, db)
        effective_force = bool(force and user.role == 'admin')
        if background and not effective_force:
            return schedule_refresh(app)
        return refresh(app, force=effective_force)

    @app.post('/api/drafts/checks')
    def preview_draft_checks(data: ReviewCheckInput, request: Request):
        with Session() as db:
            user = authenticated_user(request, db)
            if data.draft_id:
                row = row_for(db, user, data.draft_id, 'drafts')
                if data.version != row.payload['version']:
                    raise HTTPException(409, '稿件已经变更，请刷新后对比再保存')
                payload = row.payload
            else:
                if data.ip_id:
                    require_ip(db, user, data.ip_id)
                if data.skill not in SKILLS:
                    raise HTTPException(422, '未知写手能力')
                payload = {'skill': data.skill, 'fact_status': 'pending'}
            edits = data.model_dump(exclude_unset=True, include={'skill', 'title', 'body', 'reference', 'cover', 'publish_copy', 'fact_status'})
            if 'skill' in edits:
                if edits['skill'] not in SKILLS:
                    raise HTTPException(422, '未知写手能力')
                if edits['skill'] != payload.get('skill'):
                    edits['word_limit'] = None
            restricted = not can_review_transcript(db, user, payload)
            if 'reference' in edits:
                if restricted:
                    raise HTTPException(403, '没有对标素材的访问权限')
                edits['transcript_confirmed'] = bool(edits['reference'].strip())
            merged_payload = {**payload, **edits}
            from .integrations.writing_skills import analyze_delivery_pack
            return {
                'checks': review_checks(db, merged_payload, setting_data(db).get('rules', {}), restricted),
                'delivery_pack': analyze_delivery_pack(merged_payload),
            }

    @app.post('/api/drafts/ai-suggest-fix')
    def draft_ai_suggest_fix(data: DraftAiSuggestInput, request: Request):
        return suggest_draft_fixes(
            app,
            Session,
            authenticated_user,
            row_for,
            setting_data,
            can_review_transcript,
            review_checks,
            request,
            data,
        )

    def validate_draft_sources(db, user, source_ids):
        if not isinstance(source_ids, list) or any(
            not isinstance(source_id, str) or not source_id.strip() for source_id in source_ids
        ):
            raise HTTPException(422, '引用知识必须为有效的知识条目 ID 列表')
        unique_ids = list(dict.fromkeys(source_ids))
        for source_id in unique_ids:
            source = row_for(db, user, source_id, 'knowledge')
            if not verified_document(source):
                raise HTTPException(422, '引用知识须已核验且在有效期内')
        return unique_ids

    @app.post('/api/drafts')
    def create_draft(data: dict, user=Depends(current), db=Depends(get_db)):
        if data.get('ip_id'):
            require_ip(db, user, data['ip_id'])
        text_fields(data)
        skill = data.get('skill', 'original-video-writer')
        if skill not in SKILLS:
            raise HTTPException(422, '未知写手能力')
        if len(data.get('body', '')) > 20000 or len(data.get('reference', '')) > 20000:
            raise HTTPException(422, '稿件或参考内容超过2万字')
        if data.get('fact_status', 'none') not in ('none', 'pending', 'verified'):
            raise HTTPException(422, '事实状态无效')
        if data.get('fact_status') == 'verified':
            approver(user)
        source_ids = validate_draft_sources(db, user, data.get('source_ids', []))
        snapshot = demand_snapshot(db, user, data['need_id'], data.get('ip_id')) if data.get('need_id') else None
        row = Record(kind='drafts', ip_id=data.get('ip_id'), owner_id=user.id, payload={k: data[k] for k in ('title', 'body', 'publish_copy', 'reference', 'cover') if k in data} | {'skill': skill, 'version': 1, 'approved_version': None, 'status': 'pending', 'fact_status': data.get('fact_status', 'none'), 'history': [], 'source_ids': source_ids})
        db.add(row)
        db.flush()
        if snapshot:
            row.payload = {**row.payload, 'need_id': data['need_id'], 'demand_snapshot': snapshot}
            need = db.get(Record, data['need_id'])
            if need.kind == 'needs' and can_record(db, user, need, write=True):
                need.payload = {**need.payload, 'status': 'writing'}
        audit(db, user, '创建稿件', row.id)
        return public_record(db, user, row)

    @app.get('/api/drafts/options')
    def draft_options(user=Depends(current), db=Depends(get_db)):
        fields = ('title', 'version', 'approved_version', 'status', 'skill', 'publish_derivative')
        if has_feature(db, user, 'assets'):
            fields += ('body', 'publish_copy')
        options = []
        for row in visible(db, user, 'drafts'):
            if row.payload.get('approved_version') != row.payload.get('version'):
                continue
            snapshot = row.payload.get('writer_snapshot') or {}
            writer_id = snapshot.get('id')
            writer = db.get(Record, writer_id) if writer_id and not snapshot.get('is_system') else None
            writer_name = snapshot.get('name') if (
                snapshot.get('is_system') or (live_record(writer, 'writers') and can_record(db, user, writer))
            ) else None
            options.append({'id': row.id, 'ip_id': row.ip_id,
                            'read_only': not can_record(db, user, row, write=True),
                            'writer_name': writer_name,
                            **{field: row.payload.get(field) for field in fields}})
        return options

    @app.get('/api/drafts/{key}')
    def draft_detail(key: str, user=Depends(current), db=Depends(get_db)):
        row = row_for(db, user, key, 'drafts')
        return draft_review(db, user, row, setting_data(db).get('rules', {}), include_images=True)

    def review_image_rows(db, draft):
        for asset_id in draft.payload.get('review_image_ids', []):
            asset = db.get(Record, asset_id)
            if live_record(asset, 'assets') and asset.payload.get('draft_id') == draft.id:
                yield asset

    def review_image_fields(db, user, draft):
        fields = ('title', 'creator', 'license', 'license_url', 'source_url', 'after_paragraph', 'page_id')
        return [{'id': asset.id, **{k: asset.payload[k] for k in fields}}
                for asset in review_image_rows(db, draft) if can_record(db, user, asset)]

    def image_review_draft(db, user, key, version=None):
        approver(user)
        row = row_for(db, user, key, 'drafts', write=True)
        if not row.payload.get('publish_derivative') or row.payload.get('skill') != 'tietu-writer':
            raise HTTPException(422, '请在图文贴子稿的审核弹窗中选择配图')
        current_version = row.payload['version']
        if version is not None and version != current_version:
            raise HTTPException(409, '稿件已经变更，请刷新后重新选择配图')
        if row.payload.get('approved_version') == current_version:
            raise HTTPException(409, '当前稿件已批准，修改配图前请先退回稿件')
        return row

    def paragraph_count(body):
        return sum(bool(part.strip()) for part in body.splitlines())

    def update_image_layout(db, user, row, image_ids, action):
        version = row.payload['version']
        for asset in live_ip_records(db, row.ip_id, 'assets'):
            if asset.payload.get('draft_id') == row.id and asset.payload.get('draft_version') == version:
                asset.payload = {**asset.payload, 'draft_version': version + 1}
        row.payload = {**row.payload, 'review_image_ids': image_ids, 'version': version + 1}
        row.updated_at = now()
        audit(db, user, action, row.id)
        return draft_review(db, user, row, setting_data(db).get('rules', {}), include_images=True)

    @app.post('/api/drafts/{key}/image-search')
    def search_review_images(key: str, data: commons_images.ImageSearch, request: Request):
        with Session() as db:
            user = authenticated_user(request, db)
            image_review_draft(db, user, key)
        query = data.query.strip()
        if not query:
            raise HTTPException(422, '请输入搜图关键词')
        return {'images': commons_images.search(query)}

    @app.post('/api/drafts/{key}/images')
    def insert_review_image(key: str, data: commons_images.ImagePlacement, request: Request):
        def check_placement(db):
            user = authenticated_user(request, db)
            row = image_review_draft(db, user, key, data.version)
            images = list(review_image_rows(db, row))
            if data.after_paragraph > paragraph_count(row.payload['body']):
                raise HTTPException(422, '插入位置已变化，请重新选择')
            if len(images) >= 9:
                raise HTTPException(422, '一篇图文贴最多可插入 9 张图片')
            if any(asset.payload['page_id'] == data.page_id for asset in images):
                raise HTTPException(409, '这张图片已插入稿件')
            return user, row, [asset.id for asset in images]

        with Session() as db:
            check_placement(db)
        image, raw, mime = commons_images.download(data.page_id)
        asset_id = uid()
        path = folder / 'assets' / asset_id
        oss_meta: dict = {}
        try:
            oss_meta = app.state.storage.save_bytes(
                f'assets/{asset_id}',
                raw,
                local_path=path,
                content_type=mime,
            )
            with Session.begin() as db:
                db.connection().exec_driver_sql('BEGIN IMMEDIATE')
                user, row, ids = check_placement(db)
                asset = Record(id=asset_id, kind='assets', ip_id=row.ip_id, owner_id=row.owner_id, payload={
                    **image, 'draft_id': row.id, 'draft_version': data.version, 'type': 'image',
                    'after_paragraph': data.after_paragraph, 'mime': mime, 'review_image': True,
                    'filename': image['title'], 'hash': hashlib.sha256(raw).hexdigest(), 'bytes': len(raw),
                    **oss_meta,
                })
                db.add(asset)
                db.flush()
                return update_image_layout(db, user, row, [*ids, asset_id], '插入图文贴配图')
        except Exception:
            app.state.storage.delete_file(oss_meta, path)
            raise

    @app.delete('/api/drafts/{key}/images/{asset_id}')
    def remove_review_image(key: str, asset_id: str, version: int, user=Depends(current), db=Depends(get_db)):
        row = image_review_draft(db, user, key, version)
        ids = row.payload.get('review_image_ids', [])
        if asset_id not in ids:
            raise HTTPException(404, '稿件中没有此配图')
        asset = row_for(db, user, asset_id, 'assets', write=True)
        if asset.payload.get('draft_id') != key:
            raise HTTPException(404, '稿件中没有此配图')
        mark_deleted(asset, user.id)
        return update_image_layout(db, user, row, [item for item in ids if item != asset_id], '移除图文贴配图')

    @app.get('/api/drafts/{key}/images/{asset_id}')
    def preview_review_image(key: str, asset_id: str, user=Depends(current), db=Depends(get_db)):
        row = row_for(db, user, key, 'drafts')
        if asset_id not in row.payload.get('review_image_ids', []):
            raise HTTPException(404, '稿件中没有此配图')
        asset = row_for(db, user, asset_id, 'assets')
        path = folder / 'assets' / asset.id
        if asset.payload.get('draft_id') != key:
            raise HTTPException(404, '稿件中没有此配图')
        return app.state.storage.serve_record_file(
            asset.payload,
            path,
            media_type=asset.payload.get('mime') or 'image/png',
            inline=True,
            db=db,
            not_found_detail='稿件中没有此配图',
        )

    @app.delete('/api/drafts/{key}')
    def delete_draft(key: str, user=Depends(current), db=Depends(get_db)):
        approver(user)
        row = row_for(db, user, key, 'drafts', write=True)
        if any(live_record(s, 'schedules') and s.payload.get('draft_id') == key
               for s in db.scalars(select(Record).where(Record.kind == 'schedules'))):
            raise HTTPException(409, '请先删除关联的发布排期')
        if any(live_record(asset, 'assets') and asset.payload.get('draft_id') == key and not asset.payload.get('review_image')
               for asset in db.scalars(select(Record).where(Record.kind == 'assets'))):
            raise HTTPException(409, '请先在待发布任务中删除关联的媒体')
        for asset in review_image_rows(db, row):
            mark_deleted(asset, user.id)
        return delete_record(db, user, row, '稿件')

    @app.patch('/api/drafts/{key}')
    def edit_draft(key: str, data: dict, user=Depends(current), db=Depends(get_db)):
        row = row_for(db, user, key, 'drafts', write=True)
        text_fields(data)
        if data.get('version') != row.payload['version']:
            raise HTTPException(409, '稿件已经变更，请刷新后对比再保存')
        if len(data.get('body', '')) > 20000 or len(data.get('reference', '')) > 20000:
            raise HTTPException(422, '稿件或参考内容超过2万字')
        if 'ip_id' in data:
            ip_id = data['ip_id']
            if not isinstance(ip_id, str) or not ip_id:
                raise HTTPException(422, '请选择有效IP')
            if row.ip_id and row.ip_id != ip_id:
                raise HTTPException(409, '稿件已归属IP，无法更换')
            require_ip(db, user, ip_id)
            owner = db.get(User, row.owner_id)
            if not owner or not can_ip(db, owner, ip_id):
                raise HTTPException(403, '稿件所有者没有此IP的访问权限')
            row.ip_id = ip_id
        history = list(row.payload.get('history', []))
        history.append({k: row.payload.get(k) for k in ('version', 'skill', 'title', 'body', 'publish_copy', 'fact_status')})
        patch = {k: v for k, v in data.items() if k in ('skill', 'title', 'body', 'publish_copy', 'reference', 'cover', 'fact_status')}
        if 'demand_highlights' in data:
            raw_hl = data.get('demand_highlights')
            if raw_hl is None:
                patch['demand_highlights'] = []
            elif isinstance(raw_hl, list):
                patch['demand_highlights'] = [
                    str(item).strip()[:240]
                    for item in raw_hl[:12]
                    if isinstance(item, str) and item.strip()
                ]
            else:
                raise HTTPException(422, '需求要点必须为字符串列表')
        if 'skill' in patch:
            if patch['skill'] not in SKILLS:
                raise HTTPException(422, '未知写手能力')
            if patch['skill'] != row.payload.get('skill'):
                patch['word_limit'] = None
        if 'reference' in patch:
            if not can_review_transcript(db, user, row.payload):
                raise HTTPException(403, '没有对标素材的访问权限')
            patch['transcript_confirmed'] = bool(patch['reference'].strip())
        if 'source_ids' in data:
            patch['source_ids'] = validate_draft_sources(db, user, data['source_ids'])
        if patch.get('fact_status', 'none') not in ('none', 'pending', 'verified'):
            raise HTTPException(422, '事实状态无效')
        if patch.get('fact_status') == 'verified':
            approver(user)
        if patch.get('fact_status') in ('none', 'verified'):
            patch['knowledge_change_reason'] = None
        if row.payload.get('fact_status') == 'verified' and 'fact_status' not in patch and any(
            patch.get(k, row.payload.get(k)) != row.payload.get(k) for k in ('title', 'body', 'publish_copy', 'source_ids')
        ):
            patch['fact_status'] = 'pending'
        images = list(review_image_rows(db, row))
        positions = None
        if images and 'body' in patch and patch['body'] != row.payload['body']:
            cleaned, _, positions = clean_format_markers(row.payload['body'])
            # FormData and textarea submissions may use different newline styles.
            if patch['body'].splitlines() != cleaned.splitlines():
                positions = None
        prev_payload = dict(row.payload or {})
        row.payload = {**row.payload, **patch, 'history': history, 'version': row.payload['version'] + 1, 'approved_version': None, 'status': 'pending'}
        if row.ip_id:
            for asset in db.scalars(select(Record).where(Record.kind == 'assets')):
                if live_record(asset, 'assets') and asset.payload.get('draft_id') == key and asset.ip_id != row.ip_id:
                    asset.ip_id = row.ip_id
        for asset in images:
            asset.ip_id = row.ip_id
            old_position = asset.payload['after_paragraph']
            position = (positions[min(old_position, len(positions) - 1)] if positions is not None
                        else min(old_position, paragraph_count(row.payload['body'])))
            asset.payload = {**asset.payload, 'draft_version': row.payload['version'], 'after_paragraph': position}
        row.updated_at = now()
        from .customer_corrections import draft_skill_identity, is_skill_generated_draft, record_customer_correction
        if is_skill_generated_draft(prev_payload):
            field_labels = (
                ('title', '稿件标题'),
                ('cover', '封面文案'),
                ('body', '稿件正文'),
                ('publish_copy', '发布简述'),
            )
            diff_items = []
            changed_names = []
            for f_key, f_label in field_labels:
                if f_key in patch and str(patch.get(f_key) or '').strip() != str(prev_payload.get(f_key) or '').strip():
                    diff_items.append({
                        'field': f_label,
                        'before': str(prev_payload.get(f_key) or ''),
                        'after': str(patch.get(f_key) or ''),
                    })
                    changed_names.append(f_label)
            if diff_items:
                sk_id, sk_name = draft_skill_identity(row.payload)
                record_customer_correction(
                    db,
                    user,
                    module='draft_edit',
                    skill_id=sk_id,
                    skill_name=sk_name,
                    target_id=key,
                    target_title=str(row.payload.get('title') or prev_payload.get('title') or '未命名稿件'),
                    target_page='assets' if row.payload.get('publish_derivative') else 'drafts',
                    action_label=f"手动修改{'/'.join(changed_names)}",
                    summary=f"基于「{sk_name}」生成稿修改了{'、'.join(changed_names)}",
                    changes=diff_items,
                    ip_id=row.ip_id,
                )
        invalidate_schedules(db, {key})
        audit(db, user, '修改稿件并撤销旧批准', key)
        return draft_review(db, user, row, setting_data(db).get('rules', {}), include_images=True)

    @app.post('/api/drafts/{key}/approve')
    def approve(key: str, data: dict, user=Depends(current), db=Depends(get_db)):
        approver(user)
        row = row_for(db, user, key, 'drafts', write=True)
        if data.get('version') != row.payload['version']:
            raise HTTPException(409, '批准版本已过时')
        confirm_warnings = bool(data.get('confirm_warnings'))
        unverified_sources: list[tuple[str, str]] = []
        manual_source_ids = set(row.payload.get('source_ids') or [])
        for source_id in manual_source_ids:
            source = row_for(db, user, source_id, 'knowledge')
            if not verified_document(source):
                unverified_sources.append((source.id, str((source.payload or {}).get('title') or source.id)))
        for snap in (row.payload.get('sources') or []):
            if not isinstance(snap, dict) or not snap.get('id'):
                continue
            source_id = str(snap['id'])
            if source_id in manual_source_ids:
                continue
            source = db.get(Record, source_id)
            if not verified_document(source):
                safe_title = str(
                    ((source.payload or {}).get('title') if (live_record(source, 'knowledge') and can_record(db, user, source)) else None)
                    or snap.get('title')
                    or source_id
                )
                unverified_sources.append((source_id, safe_title))
        results = draft_checks(db, row.payload, setting_data(db).get('rules', {}))
        if any(c['id'] == 'analysis' and not c['passed'] for c in results):
            raise HTTPException(409, '辅助分析结果不能作为发表稿件批准')
        blocking_failed = [c for c in results if not c['passed'] and c['blocking']]
        if not confirm_warnings:
            if unverified_sources:
                raise HTTPException(409, '引用知识未核验或已过期，请复核')
            if blocking_failed:
                raise HTTPException(409, '稿件存在阻塞检查项，请查看规则体检并处理')
        acknowledged = [
            {'id': c['id'], 'name': c['name'], 'level': 'required' if c['blocking'] else 'warning'}
            for c in results if not c['passed']
        ]
        for src_id, src_title in unverified_sources:
            acknowledged.append({
                'id': f'source:{src_id}',
                'name': f'引用知识「{src_title}」未核验或已过期',
                'level': 'required',
            })
        row.payload = {
            **row.payload,
            'approved_version': row.payload['version'],
            'status': 'approved',
            'approved_by': user.id,
            'approved_at': now(),
            'approved_with_warnings': acknowledged,
        }
        audit(
            db,
            user,
            f'确认提示后批准稿件（忽略{len(acknowledged)}项）' if (confirm_warnings and acknowledged) else '批准稿件',
            key,
        )
        final_loop: dict | None = None
        try:
            from .writing_evolution import record_approved_final_draft
            final_loop = record_approved_final_draft(db, user, row)
        except Exception:
            final_loop = None
        out = draft_review(db, user, row, setting_data(db).get('rules', {}), include_images=True)
        if final_loop:
            out['final_draft_loop'] = final_loop
        return out

    @app.post('/api/drafts/{key}/return')
    def return_draft(key: str, data: dict, user=Depends(current), db=Depends(get_db)):
        approver(user)
        row = row_for(db, user, key, 'drafts', write=True)
        if not data.get('reason'):
            raise HTTPException(422, '请填写退回原因')
        row.payload = {**row.payload, 'status': 'returned', 'approved_version': None, 'return_reason': data['reason']}
        invalidate_schedules(db, {key})
        audit(db, user, '退回稿件', key)
        return draft_review(db, user, row, setting_data(db).get('rules', {}))

    @app.get('/api/assets')
    def assets(user=Depends(current), db=Depends(get_db)):
        out = []
        for r in visible(db, user, 'assets'):
            item = public_record(db, user, r)
            item.setdefault('storage_mode', 'local_path' if item.get('local_path') else 'server')
            item.setdefault('sort_order', 0)
            out.append(item)
        return out

    @app.post('/api/assets')
    def upload_asset(request: Request, draft_id: str = Form(...), file: UploadFile = File(...),
                     draft_version: int | None = Form(None),
                     media_role: Literal['cover', 'cover2', 'image'] | None = Form(None),
                     asset_type: str | None = Form(None),
                     sort_order: int | None = Form(None)):
        def _validate_draft(db):
            user = authenticated_user(request, db)
            draft = row_for(db, user, draft_id, 'drafts', write=True)
            derivative = draft.payload.get('publish_derivative')
            version = draft.payload['version']
            if draft_version is not None and draft_version != version:
                raise HTTPException(409, '稿件版本已变化，请刷新后重新选择上传')
            if draft.payload.get('approved_version') != version and not derivative:
                raise HTTPException(409, '请先批准当前稿件版本')
            if derivative and draft_version is None:
                raise HTTPException(422, '请选择媒体对应的子稿版本')
            return user, draft, derivative, version

        with Session() as db:
            _, draft, derivative, version = _validate_draft(db)
            skill = draft.payload.get('skill')

        max_bytes = 100 * 1024 * 1024
        key = uid()
        asset_path = folder / 'assets' / key
        hasher = hashlib.sha256()
        total_bytes = 0
        header = bytearray()
        try:
            with asset_path.open('wb') as out:
                while True:
                    chunk = file.file.read(1024 * 1024)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if total_bytes > max_bytes:
                        raise HTTPException(422, '媒体文件上限100MB')
                    if len(header) < 32:
                        header.extend(chunk[:32 - len(header)])
                    hasher.update(chunk)
                    out.write(chunk)

            head = bytes(header)
            ext = Path(file.filename or '').suffix.lower()
            is_video = ext in ('.mp4', '.mov') and b'ftyp' in head[:32]
            is_image = (
                (ext in ('.jpg', '.jpeg') and head.startswith(b'\xff\xd8\xff'))
                or (ext == '.png' and head.startswith(b'\x89PNG\r\n\x1a\n'))
                or (ext == '.webp' and len(head) >= 12 and head[:4] == b'RIFF' and head[8:12] == b'WEBP')
            )
            if not is_video and not is_image:
                raise HTTPException(422, '请上传有效 MP4/MOV 视频或 PNG/JPEG/WebP 图片')
            requested_type = (asset_type or media_role or '').strip().lower()
            if requested_type and requested_type not in ('video', 'cover', 'cover2', 'image'):
                raise HTTPException(422, '素材类型仅支持 video / cover / cover2 / image')
            if is_video and (media_role is not None or requested_type in ('cover', 'cover2', 'image')):
                raise HTTPException(422, '图片位置只接收 PNG / JPEG / WebP 图片')
            if is_image and requested_type == 'video':
                raise HTTPException(422, '视频类型仅支持 MP4 / MOV 视频文件')
            if derivative and is_video and skill in ('gzh-writer', 'tietu-writer'):
                raise HTTPException(422, '此文体只支持上传图片')
            if derivative and media_role == 'cover' and skill in ('tietu-writer', 'moments-writer'):
                raise HTTPException(422, '此文体请上传配图')
            if derivative and media_role == 'image' and skill == 'original-video-writer':
                raise HTTPException(422, '短视频图片请作为封面上传')
            default_image_type = 'image' if derivative and skill != 'original-video-writer' else 'cover'
            final_type = 'video' if is_video else (requested_type or default_image_type)
            filename = Path(file.filename or f'{key}{ext}').name
            digest = hasher.hexdigest()
            detected_mime = (
                ('video/quicktime' if ext == '.mov' else 'video/mp4')
                if is_video
                else ({'.png': 'image/png', '.webp': 'image/webp'}.get(ext, 'image/jpeg'))
            )
            oss_meta = app.state.storage.save_file(
                f'assets/{key}',
                asset_path,
                content_type=detected_mime,
                sha256_hex=digest,
                cleanup_source_on_oss=True,
            )

            with Session() as db:
                db.connection().exec_driver_sql('BEGIN IMMEDIATE')
                try:
                    user, draft, derivative, version = _validate_draft(db)
                    skill = draft.payload.get('skill')
                    next_sort = 0
                    if final_type == 'image':
                        existing_imgs = [
                            r for r in visible(db, user, 'assets')
                            if r.payload.get('draft_id') == draft_id
                            and r.payload.get('draft_version') == version
                            and r.payload.get('type') == 'image'
                        ]
                        if len(existing_imgs) >= 35:
                            raise HTTPException(422, '单篇稿件最多关联 35 张图文图片')
                        next_sort = int(sort_order) if sort_order is not None else len(existing_imgs)
                    row = Record(id=key, kind='assets', ip_id=draft.ip_id,
                                 owner_id=draft.owner_id if derivative or skill in SHORT_SKILLS else user.id, payload={
                        'draft_id': draft_id, 'draft_version': version, 'filename': filename,
                        'type': final_type, 'sort_order': next_sort, 'mime': detected_mime,
                        'hash': digest, 'bytes': total_bytes, 'storage_mode': 'server',
                        **oss_meta,
                    })
                    db.add(row)
                    db.flush()
                    if final_type == 'video' and skill in SHORT_SKILLS:
                        draft.payload = {**draft.payload, 'manual_media_version': version}
                    audit(db, user, '上传并明确关联媒体', key)
                    result = public_record(db, user, row)
                    db.commit()
                    return result
                except Exception:
                    db.rollback()
                    app.state.storage.delete_file(oss_meta, asset_path)
                    raise
        except Exception:
            asset_path.unlink(missing_ok=True)
            raise

    def _validate_direct_asset_meta(draft, *, filename: str, total_bytes: int, requested_type: str, media_role: str | None):
        max_bytes = 100 * 1024 * 1024
        if total_bytes <= 0 or total_bytes > max_bytes:
            raise HTTPException(422, '媒体文件上限100MB')
        ext = Path(filename or '').suffix.lower()
        is_video = ext in ('.mp4', '.mov')
        is_image = ext in ('.jpg', '.jpeg', '.png', '.webp')
        if not is_video and not is_image:
            raise HTTPException(422, '请上传有效 MP4/MOV 视频或 PNG/JPEG/WebP 图片')
        req_t = (requested_type or media_role or '').strip().lower()
        if req_t and req_t not in ('video', 'cover', 'cover2', 'image'):
            raise HTTPException(422, '素材类型仅支持 video / cover / cover2 / image')
        if is_video and (media_role is not None or req_t in ('cover', 'cover2', 'image')):
            raise HTTPException(422, '图片位置只接收 PNG / JPEG / WebP 图片')
        if is_image and req_t == 'video':
            raise HTTPException(422, '视频类型仅支持 MP4 / MOV 视频文件')
        derivative = draft.payload.get('publish_derivative')
        skill = draft.payload.get('skill')
        if derivative and is_video and skill in ('gzh-writer', 'tietu-writer'):
            raise HTTPException(422, '此文体只支持上传图片')
        if derivative and media_role == 'cover' and skill in ('tietu-writer', 'moments-writer'):
            raise HTTPException(422, '此文体请上传配图')
        if derivative and media_role == 'image' and skill == 'original-video-writer':
            raise HTTPException(422, '短视频图片请作为封面上传')
        default_image_type = 'image' if derivative and skill != 'original-video-writer' else 'cover'
        final_type = 'video' if is_video else (req_t or default_image_type)
        detected_mime = (
            ('video/quicktime' if ext == '.mov' else 'video/mp4')
            if is_video
            else ({'.png': 'image/png', '.webp': 'image/webp'}.get(ext, 'image/jpeg'))
        )
        return final_type, detected_mime

    @app.post('/api/assets/upload-url')
    def create_asset_direct_upload_url(data: dict, user=Depends(current), db=Depends(get_db)):
        draft_id = str(data.get('draft_id') or '').strip()
        if not draft_id:
            raise HTTPException(422, '请选择关联稿件')
        draft = row_for(db, user, draft_id, 'drafts', write=True)
        derivative = draft.payload.get('publish_derivative')
        version = draft.payload['version']
        req_ver = data.get('draft_version')
        if req_ver is not None and int(req_ver) != version:
            raise HTTPException(409, '稿件版本已变化，请刷新后重新选择上传')
        if draft.payload.get('approved_version') != version and not derivative:
            raise HTTPException(409, '请先批准当前稿件版本')
        if derivative and req_ver is None:
            raise HTTPException(422, '请选择媒体对应的子稿版本')

        cfg = app.state.storage.resolve_config(db)
        if not (cfg.is_active and cfg.direct_upload):
            return {'direct_upload_enabled': False}

        filename = Path(str(data.get('filename') or '')).name
        total_bytes = int(data.get('bytes') or 0)
        final_type, detected_mime = _validate_direct_asset_meta(
            draft,
            filename=filename,
            total_bytes=total_bytes,
            requested_type=str(data.get('asset_type') or ''),
            media_role=data.get('media_role'),
        )
        client = app.state.storage.active_client(db)
        if client is None:
            return {'direct_upload_enabled': False}
        asset_id = uid()
        object_key = client.build_key(f'assets/{asset_id}')
        upload_url = client.presign_url('PUT', object_key, expires=900, use_public=True)
        return {
            'direct_upload_enabled': True,
            'asset_id': asset_id,
            'object_key': object_key,
            'upload_url': upload_url,
            'content_type': detected_mime,
            'final_type': final_type,
        }

    @app.post('/api/assets/complete')
    def complete_asset_direct_upload(data: dict, user=Depends(current), db=Depends(get_db)):
        from .storage import ObjectStorageError
        draft_id = str(data.get('draft_id') or '').strip()
        asset_id = str(data.get('asset_id') or '').strip()
        if not draft_id or not asset_id or '/' in asset_id or '\\' in asset_id or '..' in asset_id:
            raise HTTPException(422, '直传参数不完整')
        draft = row_for(db, user, draft_id, 'drafts', write=True)
        derivative = draft.payload.get('publish_derivative')
        version = draft.payload['version']
        req_ver = data.get('draft_version')
        if req_ver is not None and int(req_ver) != version:
            raise HTTPException(409, '稿件版本已变化，请刷新后重新选择上传')
        if draft.payload.get('approved_version') != version and not derivative:
            raise HTTPException(409, '请先批准当前稿件版本')
        if db.get(Record, asset_id) is not None:
            raise HTTPException(409, '该媒体资产已登记')

        client = app.state.storage.read_client(db)
        if client is None:
            raise HTTPException(409, '对象存储未启用')
        expected_key = client.build_key(f'assets/{asset_id}')
        filename = Path(str(data.get('filename') or asset_id)).name
        declared_bytes = int(data.get('bytes') or 0)
        final_type, detected_mime = _validate_direct_asset_meta(
            draft,
            filename=filename,
            total_bytes=declared_bytes if declared_bytes > 0 else 1,
            requested_type=str(data.get('asset_type') or ''),
            media_role=data.get('media_role'),
        )
        db.rollback()
        try:
            head_meta = client.head_object(expected_key)
        except ObjectStorageError as exc:
            raise HTTPException(502, str(exc)) from exc
        if not head_meta.get('exists') or not (0 < int(head_meta.get('bytes') or 0) <= 100 * 1024 * 1024):
            raise HTTPException(422, '未检测到已上传至 OSS 的有效媒体对象，或文件超出 100MB 上限')

        actual_bytes = int(head_meta['bytes'])
        raw_hash = str(data.get('sha256') or data.get('hash') or head_meta.get('etag') or '').strip()
        sort_order = data.get('sort_order')

        db.connection().exec_driver_sql('BEGIN IMMEDIATE')
        draft = row_for(db, user, draft_id, 'drafts', write=True)
        skill = draft.payload.get('skill')
        next_sort = 0
        if final_type == 'image':
            existing_imgs = [
                r for r in visible(db, user, 'assets')
                if r.payload.get('draft_id') == draft_id
                and r.payload.get('draft_version') == version
                and r.payload.get('type') == 'image'
            ]
            if len(existing_imgs) >= 35:
                client.delete_object(expected_key)
                raise HTTPException(422, '单篇稿件最多关联 35 张图文图片')
            next_sort = int(sort_order) if sort_order is not None else len(existing_imgs)

        row = Record(
            id=asset_id,
            kind='assets',
            ip_id=draft.ip_id,
            owner_id=draft.owner_id if derivative or skill in SHORT_SKILLS else user.id,
            payload={
                'draft_id': draft_id,
                'draft_version': version,
                'filename': filename,
                'type': final_type,
                'sort_order': next_sort,
                'mime': detected_mime,
                'hash': raw_hash,
                'bytes': actual_bytes,
                'storage_mode': 'server',
                'storage_backend': 'oss',
                'object_key': expected_key,
            },
        )
        db.add(row)
        db.flush()
        if final_type == 'video' and skill in SHORT_SKILLS:
            draft.payload = {**draft.payload, 'manual_media_version': version}
        audit(db, user, '浏览器直传 OSS 并关联媒体', asset_id)
        return public_record(db, user, row)

    @app.post('/api/assets/register-local')
    def register_local_asset(data: dict, user=Depends(current), db=Depends(get_db)):
        draft_id = str(data.get('draft_id') or '').strip()
        if not draft_id:
            raise HTTPException(422, '必须先选择一条已批准稿件才能登记本机素材')
        draft = row_for(db, user, draft_id, 'drafts', write=True)
        derivative = draft.payload.get('publish_derivative')
        cur_ver = draft.payload['version']
        if data.get('draft_version') is not None and int(data['draft_version']) != cur_ver:
            raise HTTPException(409, '稿件版本已变化，请刷新后重新选择')
        if draft.payload.get('approved_version') != cur_ver and not derivative:
            raise HTTPException(409, '请先批准当前稿件版本')

        asset_type = str(data.get('asset_type') or 'video').strip().lower()
        if asset_type not in ('video', 'cover', 'cover2', 'image'):
            raise HTTPException(422, '素材类型仅支持 video / cover / cover2 / image')
        skill = draft.payload.get('skill')
        if derivative and asset_type == 'video' and skill in ('gzh-writer', 'tietu-writer'):
            raise HTTPException(422, '此文体只支持关联图片')

        from .operations.transport import get_current_local_node_id

        requested_node_id = str(data.get('owner_node_id') or '').strip() or (get_current_local_node_id() or '')
        node: ExecutorNode | None = None
        if requested_node_id:
            cand = db.get(ExecutorNode, requested_node_id)
            if cand and cand.revoked_at is None and cand.status != 'revoked' and (cand.owner_user_id == user.id or user.role == 'admin'):
                node = cand
        if node is None:
            node = db.scalar(
                select(ExecutorNode)
                .where(
                    ExecutorNode.owner_user_id == user.id,
                    ExecutorNode.revoked_at.is_(None),
                    ExecutorNode.status != 'revoked',
                )
                .order_by(ExecutorNode.is_default.desc(), ExecutorNode.last_heartbeat_at.desc(), ExecutorNode.created_at.desc())
            )
        if not node:
            raise HTTPException(409, '尚未配对本机执行端，无法登记本机路径素材，请先配对本机执行端')

        raw_items = data.get('items')
        if raw_items is None:
            if not data.get('local_path'):
                raise HTTPException(422, '请提供至少一个本机文件路径')
            raw_items = [{
                'local_path': data.get('local_path'),
                'filename': data.get('filename'),
                'bytes': data.get('bytes', 0),
                'mtime_ns': data.get('mtime_ns'),
                'hash': data.get('hash', ''),
                'sort_order': data.get('sort_order'),
            }]
        if not isinstance(raw_items, list) or not raw_items:
            raise HTTPException(422, '本机素材列表不能为空')
        if asset_type != 'image' and len(raw_items) > 1:
            raise HTTPException(422, f'素材类型 {asset_type} 每次仅支持登记 1 个文件')

        existing_imgs = [
            r for r in visible(db, user, 'assets')
            if r.payload.get('draft_id') == draft_id
            and r.payload.get('draft_version') == cur_ver
            and r.payload.get('type') == 'image'
        ]
        if asset_type == 'image' and len(existing_imgs) + len(raw_items) > 35:
            raise HTTPException(422, '单篇稿件最多关联 35 张图文图片')

        video_exts = {'.mp4', '.mov', '.m4v', '.mkv', '.avi', '.flv', '.webm'}
        image_exts = {'.jpg', '.jpeg', '.png', '.webp'}
        created = []
        base_order = len(existing_imgs)
        for idx, item in enumerate(raw_items):
            if not isinstance(item, dict):
                raise HTTPException(422, '本机素材条目格式无效')
            local_path = str(item.get('local_path') or '').strip()
            if not local_path or len(local_path) > 4096:
                raise HTTPException(422, '本机文件绝对路径无效')
            is_abs = local_path.startswith('/') or bool(re.match(r'^[A-Za-z]:[\\/]', local_path))
            if not is_abs:
                raise HTTPException(422, f'本机素材必须使用绝对路径：{local_path}')
            filename = str(item.get('filename') or Path(local_path.replace('\\', '/')).name).strip()
            ext = Path(filename).suffix.lower()
            if asset_type == 'video' and ext not in video_exts:
                raise HTTPException(422, f'不支持的视频扩展名：{ext or filename}')
            if asset_type in ('cover', 'cover2', 'image') and ext not in image_exts:
                raise HTTPException(422, f'不支持的图片扩展名：{ext or filename}')
            try:
                file_bytes = int(item.get('bytes') or 0)
                if file_bytes < 0:
                    raise ValueError()
            except (TypeError, ValueError):
                raise HTTPException(422, '文件大小必须为非负整数') from None
            mtime_ns = item.get('mtime_ns')
            if mtime_ns is not None:
                try:
                    mtime_ns = int(mtime_ns)
                except (TypeError, ValueError):
                    mtime_ns = None
            raw_hash = str(item.get('hash') or item.get('quick_hash') or '').strip()
            if not raw_hash:
                raw_hash = hashlib.sha256(f'local:{local_path}:{file_bytes}:{mtime_ns or 0}'.encode('utf-8')).hexdigest()
            sort_ord = (
                int(item['sort_order'])
                if item.get('sort_order') is not None
                else (base_order + idx if asset_type == 'image' else 0)
            )
            key = uid()
            row = Record(
                id=key,
                kind='assets',
                ip_id=draft.ip_id,
                owner_id=draft.owner_id if derivative or skill in SHORT_SKILLS else user.id,
                payload={
                    'draft_id': draft_id,
                    'draft_version': cur_ver,
                    'filename': filename,
                    'type': asset_type,
                    'storage_mode': 'local_path',
                    'local_path': local_path,
                    'owner_node_id': node.id,
                    'bytes': file_bytes,
                    'mtime_ns': mtime_ns,
                    'hash': raw_hash,
                    'sort_order': sort_ord,
                },
            )
            db.add(row)
            db.flush()
            if asset_type == 'video' and skill in SHORT_SKILLS:
                draft.payload = {**draft.payload, 'manual_media_version': cur_ver}
            audit(db, user, '零上传登记本机媒体路径', key)
            created.append(public_record(db, user, row))
        return created[0] if len(created) == 1 and data.get('items') is None else {'items': created, 'item': created[0]}

    @app.patch('/api/assets/reorder')
    def reorder_assets(data: dict, user=Depends(current), db=Depends(get_db)):
        draft_id = str(data.get('draft_id') or '').strip()
        asset_ids = data.get('asset_ids')
        if not draft_id or not isinstance(asset_ids, list) or not asset_ids:
            raise HTTPException(422, '请提供稿件 ID 与非空图片排序列表')
        if len(asset_ids) > 35:
            raise HTTPException(422, '单篇稿件最多支持 35 张图文图片')
        draft = row_for(db, user, draft_id, 'drafts', write=True)
        cur_ver = draft.payload['version']
        updated = []
        for idx, aid in enumerate(asset_ids):
            row = row_for(db, user, str(aid), 'assets', write=True)
            if row.payload.get('draft_id') != draft_id or row.payload.get('draft_version') != cur_ver or row.payload.get('type') != 'image':
                raise HTTPException(422, f'资产 {aid} 不属于当前稿件版本的图文图片')
            row.payload = {**row.payload, 'sort_order': idx}
            updated.append(public_record(db, user, row))
        audit(db, user, '调整图文素材顺序', draft_id)
        return {'items': updated}

    @app.delete('/api/assets/{key}')
    def delete_asset(key: str, user=Depends(current), db=Depends(get_db)):
        approver(user)
        row = row_for(db, user, key, 'assets', write=True)
        if row.payload.get('review_image'):
            raise HTTPException(409, '请到图文贴审核弹窗移除这张配图')
        schedules = [s for s in db.scalars(select(Record).where(Record.kind == 'schedules')) if live_record(s, 'schedules')]
        linked = any(
            key in (s.payload.get('asset_id'), s.payload.get('cover_asset_id'), s.payload.get('cover2_asset_id'))
            or key in (s.payload.get('image_asset_ids') or [])
            or key in (s.payload.get('snapshot', {}).get('image_asset_ids') or [])
            for s in schedules
        )
        if schedules and not linked:
            targets = select(PublishTarget).where(PublishTarget.schedule_id.in_([s.id for s in schedules]))
            for t in db.scalars(targets):
                snap = t.approved_snapshot_json or {}
                img_ids = [x.get('asset_id') for x in (snap.get('images') or []) if isinstance(x, dict)]
                if key in (snap.get('video_asset_id'), snap.get('cover_asset_id'), snap.get('cover2_asset_id')) or key in img_ids:
                    linked = True
                    break
        if linked:
            raise HTTPException(409, '媒体仍用于发布排期，请先删除关联排期')
        old_payload = dict(row.payload or {})
        res = delete_record(db, user, row, '媒体资产')
        app.state.storage.delete_file(old_payload, folder / 'assets' / key, db=db)
        return res

    @app.get('/api/assets/{key}/download')
    def download(key: str, user=Depends(current), db=Depends(get_db)):
        row = row_for(db, user, key, 'assets')
        if (row.payload or {}).get('storage_mode') == 'local_path':
            raise HTTPException(409, '本机路径素材保存在操作者电脑本地，未上传至服务端，无法从服务端下载')
        asset_path = folder / 'assets' / key
        return app.state.storage.serve_record_file(
            row.payload,
            asset_path,
            filename=row.payload.get('filename') or f'{key}.bin',
            inline=False,
            db=db,
            not_found_detail='媒体文件不存在或已被清理',
        )

    def ensure_draft_ready(db, user, draft):
        p = draft.payload
        if p.get('approved_version') != p['version'] or not p.get('approved_version'):
            raise HTTPException(409, '当前稿件批准已经失效')
        if any(not result['passed'] and result['blocking'] for result in draft_checks(db, p, setting_data(db).get('rules', {}))):
            raise HTTPException(409, '稿件不再满足当前审稿规则，请重新检查')
        acked_ids = {
            str(item.get('id') or '')
            for item in (p.get('approved_with_warnings') or [])
            if isinstance(item, dict)
        }
        manual_source_ids = set(p.get('source_ids') or [])
        for source_id in manual_source_ids:
            source = row_for(db, user, source_id, 'knowledge')
            if not verified_document(source) and f'source:{source_id}' not in acked_ids:
                raise HTTPException(409, '引用知识已失效或过期，稿件需要重新审核')
        for snap in (p.get('sources') or []):
            if not isinstance(snap, dict) or not snap.get('id'):
                continue
            source_id = str(snap['id'])
            if source_id in manual_source_ids:
                continue
            source = db.get(Record, source_id)
            if not verified_document(source) and f'source:{source_id}' not in acked_ids:
                raise HTTPException(409, '引用知识已失效或过期，稿件需要重新审核')

    def schedule_images(db, user, draft):
        rows = db.scalars(select(Record).where(
            Record.kind == 'assets',
            Record.payload['type'].as_string() == 'image',
            Record.payload['draft_id'].as_string() == draft.id,
            Record.payload['draft_version'].as_integer() == draft.payload['version'],
        ).order_by(Record.created_at, Record.id))
        valid = [row for row in rows if live_record(row, 'assets') and can_record(db, user, row)
                 and app.state.ops_service._asset_record_available(row)]
        valid.sort(key=lambda r: (int((r.payload or {}).get('sort_order') or 0), r.created_at or '', r.id))
        if not valid and (draft.payload or {}).get('skill') in ('tietu-writer', 'moments-writer'):
            cover_rows = db.scalars(select(Record).where(
                Record.kind == 'assets',
                Record.payload['type'].as_string() == 'cover',
                Record.payload['draft_id'].as_string() == draft.id,
                Record.payload['draft_version'].as_integer() == draft.payload['version'],
            ).order_by(Record.created_at.desc(), Record.id.desc()))
            valid = [row for row in cover_rows if live_record(row, 'assets') and can_record(db, user, row)
                     and app.state.ops_service._asset_record_available(row)][:1]
        return valid[:35]

    def _asset_option_meta(asset: Record | None) -> dict | None:
        if not asset:
            return None
        ap = asset.payload or {}
        return {
            'id': asset.id,
            'filename': ap.get('filename'),
            'storage_mode': ap.get('storage_mode') or ('local_path' if ap.get('local_path') else 'server'),
            'local_path': ap.get('local_path'),
            'owner_node_id': ap.get('owner_node_id'),
            'bytes': ap.get('bytes', 0),
            'sort_order': ap.get('sort_order', 0),
        }

    @app.get('/api/schedules')
    def schedules(user=Depends(current), db=Depends(get_db)):
        return [public_record(db, user, r) for r in visible(db, user, 'schedules')]

    @app.get('/api/schedules/options')
    def schedule_options(unlinked_only: bool = False, user=Depends(current), db=Depends(get_db)):
        rows = visible(db, user, 'schedules')
        fields = ('title', 'status', 'account', 'account_id', 'platform', 'planned_at', 'publish_task_id', 'content_type')
        if unlinked_only:
            if not has_feature(db, user, 'ops-tasks'):
                raise HTTPException(403, '当前角色没有发布任务权限')
            linked = set(db.scalars(select(PublishTarget.schedule_id).distinct()))
            rows = [row for row in rows if row.id not in linked and not row.payload.get('publish_task_id')]
            fields += ('draft_id', 'snapshot', 'evidence', 'published_at', 'execution_mode')
        return [{'id': row.id, 'ip_id': row.ip_id, 'read_only': not can_record(db, user, row, write=True),
                 **{field: row.payload.get(field) for field in fields}}
                for row in rows]

    @app.get('/api/schedules/content-options')
    def schedule_content_options(draft_id: str, user=Depends(current), db=Depends(get_db)):
        draft = row_for(db, user, draft_id, 'drafts', write=True)
        ensure_draft_ready(db, user, draft)
        assets = app.state.ops_service.schedule_media(db, user, draft)
        video = assets.get('video')
        cover = assets.get('cover')
        cover2 = assets.get('cover2')
        images = assets.get('images') or schedule_images(db, user, draft)
        publish_copy_text = video_publish_copy(draft.payload)
        if not publish_copy_text and draft.payload.get('skill') in ('tietu-writer', 'moments-writer', 'gzh-writer'):
            publish_copy_text = str(draft.payload.get('body') or '').strip()[:1000]
        return {
            'title': draft.payload['title'],
            'version': draft.payload['version'],
            'publish_copy': publish_copy_text,
            'video': video.payload['filename'] if video else None,
            'cover': cover.payload['filename'] if cover else None,
            'cover2': cover2.payload['filename'] if cover2 else None,
            'video_meta': _asset_option_meta(video),
            'cover_meta': _asset_option_meta(cover),
            'cover2_meta': _asset_option_meta(cover2),
            'images': [row.payload['filename'] for row in images],
            'image_metas': [_asset_option_meta(img) for img in images],
            'default_content_type': 'video' if video else ('pics' if images else 'video'),
            'wechat_layout': draft.payload.get('wechat_layout') if isinstance(draft.payload.get('wechat_layout'), dict) else None,
        }

    @app.post('/api/schedules')
    def create_schedule(data: dict, user=Depends(current), db=Depends(get_db)):
        draft = row_for(db, user, data.get('draft_id'), 'drafts', write=True)
        p = draft.payload
        ensure_draft_ready(db, user, draft)
        if 'draft_version' in data and data['draft_version'] != p['version']:
            raise HTTPException(409, '稿件版本已变化，请重新选择并核对内容')
        service = app.state.ops_service
        platform = data.get('platform')
        manual = data.get('mode') == 'manual'
        if manual and (p.get('skill') not in ('tietu-writer', 'moments-writer') or 'account_id' in data):
            raise HTTPException(422, '人工发布任务适用于图文贴或朋友圈稿件，请填写发布账号')
        if platform not in ('抖音', '视频号', '小红书', '哔哩哔哩', '公众号') and not (
            manual and platform == '朋友圈' and p.get('skill') == 'moments-writer'
        ):
            raise HTTPException(422, '请选择发布平台')
        account_id = data.get('account_id')
        if 'account_id' in data:
            if not isinstance(account_id, str) or not account_id.strip():
                raise HTTPException(422, '请选择发布账号')
            account = service.require_schedule_account(db, user, account_id, draft.ip_id, platform).nickname
        else:
            if not has_feature(db, user, 'ops-tasks'):
                raise HTTPException(403, '当前角色没有发布任务权限')
            account = data.get('account')
            if not isinstance(account, str) or not account.strip():
                raise HTTPException(422, '请选择发布账号')
            if manual:
                account = account.strip()
                if len(account) > 100:
                    raise HTTPException(422, '发布账号名称不能超过 100 字')
        try:
            planned = datetime.fromisoformat(data['planned_at'])
            if planned.tzinfo is None:
                raise ValueError()
            planned_utc = planned.astimezone(timezone.utc)
        except (ValueError, KeyError, TypeError, OverflowError):
            raise HTTPException(422, '排期时间必须包含时区')

        mode = data.get('mode', 'draft' if platform == '公众号' else 'publish')
        schedule_mode = data.get('schedule_mode')
        prepublish_lead_minutes = data.get('prepublish_lead_minutes')
        owner = data.get('schedule_owner', 'server')
        options = data.get('platform_options', {})
        raw_content_type = str(data.get('content_type') or '').strip().lower()
        tags = data.get('tags')
        comment = data.get('comment')
        if account_id:
            if not (has_feature(db, user, 'ops-tasks') or has_feature(db, user, 'ops-calendar')):
                raise HTTPException(403, '创建并入队需要发布任务或发布日历权限')
            if mode not in ('draft', 'publish') or owner not in ('server', 'platform'):
                raise HTTPException(422, '请选择有效的执行动作和定时调度方式')
            if schedule_mode is not None and schedule_mode not in ('auto_publish', 'scheduled_draft', 'immediate_draft'):
                raise HTTPException(422, '请选择有效的发布调度策略')
            if prepublish_lead_minutes is not None:
                try:
                    lead_val = int(prepublish_lead_minutes)
                    if lead_val < 0 or lead_val > 1440:
                        raise ValueError()
                    prepublish_lead_minutes = lead_val
                except (TypeError, ValueError):
                    raise HTTPException(422, '提前推草稿分钟数须为 0~1440 的整数')
            if (mode == 'draft' and owner != 'server') or (platform == '公众号' and owner != 'server'):
                raise HTTPException(422, '推送草稿箱与公众号官方接口均使用服务器定时调度')
            if not isinstance(options, dict) or len(json.dumps(options, ensure_ascii=False)) > 8000:
                raise HTTPException(422, '平台扩展参数须为不超过 8000 字的 JSON 对象')
            if platform == '公众号' and options:
                allowed_wx_opts = {
                    'author',
                    'digest',
                    'content_source_url',
                    'need_open_comment',
                    'only_fans_can_comment',
                    'theme_id',
                    'wechat_layout',
                    'article_type',
                    'extra_draft_ids',
                }
                unknown = set(options.keys()) - allowed_wx_opts
                if unknown:
                    raise HTTPException(422, '公众号仅支持作者、摘要、原文链接、留言开关、文章形态、次条打包及排版方案参数')
                if 'theme_id' in options and options['theme_id'] is not None and not isinstance(options['theme_id'], str):
                    raise HTTPException(422, '排版主题 ID 格式无效')
                if 'wechat_layout' in options and options['wechat_layout'] is not None and not isinstance(options['wechat_layout'], dict):
                    raise HTTPException(422, '文章排版方案格式无效')
                if 'article_type' in options and options['article_type'] not in (None, 'news', 'newspic'):
                    raise HTTPException(422, '公众号文章形态仅支持 news（长图文）或 newspic（小绿书）')
                if 'extra_draft_ids' in options and options['extra_draft_ids'] is not None:
                    ex_ids = options['extra_draft_ids']
                    if not isinstance(ex_ids, list) or len(ex_ids) > 7 or not all(isinstance(x, str) and x.strip() for x in ex_ids):
                        raise HTTPException(422, '多图文次条最多选择 7 篇有效稿件')
                    for ex_id in ex_ids:
                        if ex_id.strip() == draft.id:
                            raise HTTPException(422, '多图文次条不能重复选择当前主稿')
                        row_for(db, user, ex_id.strip(), 'drafts')
            if raw_content_type and raw_content_type not in ('video', 'pics', 'wechat_draft'):
                raise HTTPException(422, '内容形态仅支持 video / pics / wechat_draft')
            if raw_content_type == 'pics' and platform not in ('抖音', '小红书'):
                raise HTTPException(422, f'{platform}暂不支持图文(pics)形态，请选择视频形态')

        assets = service.schedule_media(db, user, draft)
        video, cover, cover2 = assets.get('video'), assets.get('cover'), assets.get('cover2')
        images = assets.get('images') or schedule_images(db, user, draft)
        content_type = (
            'wechat_draft'
            if platform == '公众号'
            else (raw_content_type or ('video' if video else ('pics' if (not manual and images and platform in ('抖音', '小红书')) else 'video')))
        )

        for existing in visible(db, user, 'schedules'):
            if existing.owner_id != user.id:
                continue
            ep = existing.payload
            same_account = ep.get('account_id') == account_id and (bool(account_id) or ep['account'] == account)
            if (ep['draft_id'] == draft.id and ep['version'] == p['version'] and ep['platform'] == platform
                    and (ep.get('execution_mode') == 'manual') == manual
                    and same_account and ep['status'] not in ('cancelled', 'needs_review')):
                if ep.get('publish_task_id') and (
                    (schedule_mode != 'immediate_draft' and datetime.fromisoformat(ep['planned_at']) != planned_utc)
                    or ep.get('execution_mode') != mode
                    or (schedule_mode is not None and ep.get('schedule_mode') != schedule_mode)
                    or ep.get('schedule_owner') != owner
                    or ep.get('content_type', 'video') != content_type
                    or ep['snapshot'].get('platform_options', {}) != options
                ):
                    raise HTTPException(409, '该稿件已为此账号创建排期，请先处理原发布任务')
                return public_record(db, user, existing)

        if (manual or (account_id and (mode == 'publish' or schedule_mode == 'scheduled_draft'))) and planned_utc <= datetime.now(timezone.utc):
            raise HTTPException(422, '计划时间需晚于当前时间')
        if manual:
            if not (images or video):
                raise HTTPException(409, '请关联当前批准版本的配图或视频')
        elif content_type == 'pics':
            if not images or len(images) > 35:
                raise HTTPException(409, '图文发布须关联 1～35 张当前批准版本的图片资产')
        elif content_type == 'wechat_draft':
            if cover and (cover.payload or {}).get('storage_mode') == 'local_path':
                raise HTTPException(422, '公众号封面图必须上传至服务端托管，不支持本机路径模式')
            if any((img.payload or {}).get('storage_mode') == 'local_path' for img in images):
                raise HTTPException(422, '公众号正文配图需上传至服务端托管，不支持本机路径模式')
        else:
            if not video and (not account_id or platform != '公众号'):
                raise HTTPException(409, '当前批准版本尚无视频资产')

        primary_asset = video if content_type != 'pics' else (images[0] if images else None)
        include_images = content_type in ('pics', 'wechat_draft') or manual
        payload = {
            'draft_id': draft.id, 'title': p['title'], 'version': p['version'], 'platform': platform,
            'content_type': content_type,
            'account': account, 'planned_at': planned_utc.isoformat(), 'status': 'planned',
            'asset_id': primary_asset.id if primary_asset else None,
            'image_asset_ids': [img.id for img in images] if include_images else [],
            'snapshot': {
                'publish_copy': video_publish_copy(p),
                'asset_hash': primary_asset.payload['hash'] if primary_asset else None,
                'video_filename': video.payload['filename'] if video else None,
                'cover_filename': cover.payload['filename'] if cover else None,
                'cover2_filename': cover2.payload['filename'] if cover2 else None,
                'images': [img.payload['filename'] for img in images] if include_images else [],
                'image_asset_ids': [img.id for img in images] if include_images else [],
            },
        }
        if account_id:
            payload.update(
                account_id=account_id,
                cover_asset_id=cover.id if cover else None,
                cover2_asset_id=cover2.id if (cover2 and platform in ('抖音', '视频号')) else None,
                execution_mode=mode,
                schedule_owner=owner,
            )
            payload['snapshot']['platform_options'] = options
            if tags:
                payload['snapshot']['tags'] = tags
            if comment:
                payload['snapshot']['comment'] = comment
        elif manual:
            payload.update(execution_mode='manual', cover_asset_id=cover.id if cover else None)
            payload['snapshot'].update(body=p.get('body', ''))
        row = Record(kind='schedules', ip_id=draft.ip_id, owner_id=user.id, payload=payload)
        db.add(row)
        db.flush()
        if account_id:
            task, _ = service.queue_schedule(
                db, user, row, account_id=account_id, mode=mode, content_type=content_type,
                schedule_owner=owner, platform_options=options, schedule_mode=schedule_mode,
                prepublish_lead_minutes=prepublish_lead_minutes, tags=tags, comment=comment,
            )
            row.payload = {
                **payload,
                'publish_task_id': task['id'],
                'schedule_mode': task.get('schedule_mode'),
                'prepublish_at_utc': task.get('prepublish_at_utc'),
            }
        audit(db, user, '创建发布排期', row.id)
        out = public_record(db, user, row)
        if account_id:
            out['target_id'] = task.get('target_id')
            out['prepublish_at_utc'] = task.get('prepublish_at_utc')
            out['immediate_prepublish'] = bool(
                task.get('schedule_mode') == 'auto_publish'
                and task.get('prepublish_at_utc')
                and task['prepublish_at_utc'] <= now()
            )
        return out

    @app.delete('/api/schedules/{key}')
    def delete_schedule(key: str, user=Depends(current), db=Depends(get_db)):
        approver(user)
        row = row_for(db, user, key, 'schedules', write=True)
        if row.payload.get('status') == 'unknown':
            raise HTTPException(409, '发布结果未知，请先核对并更新排期状态')
        app.state.ops_service.ensure_publish_removable(db, PublishTarget.schedule_id == key)
        return delete_record(db, user, row, '发布排期')

    @app.patch('/api/schedules/{key}')
    def update_schedule(key: str, data: dict, user=Depends(current), db=Depends(get_db)):
        row = row_for(db, user, key, 'schedules', write=True)
        status = data.get('status', row.payload['status'])
        if status not in ('planned', 'staged', 'published', 'unknown', 'cancelled'):
            raise HTTPException(422, '发布状态无效')
        old = row.payload['status']
        if old == 'published' and status != 'published':
            raise HTTPException(409, '已发布记录不能倒退')
        draft = db.get(Record, row.payload['draft_id'])
        if status in ('planned', 'staged', 'published'):
            if not live_record(draft, 'drafts'):
                raise HTTPException(409, '关联稿件不存在或已删除')
            if draft.payload.get('approved_version') != row.payload['version'] or draft.payload['version'] != row.payload['version']:
                raise HTTPException(409, '稿件批准版本已变化，请重新审核排期')
            ensure_draft_ready(db, user, draft)
        evidence_val = data.get('evidence', row.payload.get('evidence'))
        if evidence_val is not None and len(str(evidence_val)) > 2000:
            raise HTTPException(422, '发布凭证不能超过2000字符')
        if status == 'published' and not str(evidence_val or '').strip():
            raise HTTPException(422, '需要实际发表链接或人工核验凭证')
        if old == 'unknown' and status in ('planned', 'staged'):
            raise HTTPException(409, '结果未知需先核对，不允许直接重试')
        if row.payload.get('publish_task_id') and status in ('published', 'unknown', 'cancelled'):
            targets = list(db.scalars(select(PublishTarget).where(PublishTarget.schedule_id == key)))
            for target in targets:
                attempts = list(db.scalars(select(PublishAttempt).where(PublishAttempt.target_id == target.id)))
                if any(a.state in ('SUBMITTING', 'ACCEPTED', 'PUBLISHING', 'REVIEWING', 'UNKNOWN', 'PLATFORM_SCHEDULED') for a in attempts):
                    raise HTTPException(409, '请先在发布任务中核对或取消平台任务')
                cancel_states = ('QUEUED', 'WAITING_CLIENT_ONLINE', 'DRAFT_PUSHED') if status == 'cancelled' else ('QUEUED', 'WAITING_CLIENT_ONLINE')
                for attempt in attempts:
                    if attempt.state in cancel_states:
                        attempt.state = 'CANCELLED'
                        attempt.updated_at = now()
                        target.status = 'CANCELLED'
        row.payload = {**row.payload, 'status': status, 'evidence': evidence_val, 'published_at': (row.payload.get('published_at') or now()) if status == 'published' else None}
        audit(db, user, '记录发布状态与凭证', key)
        return public_record(db, user, row)

    def report_material(db, user, material_id, *, write=False):
        from .integrations.transcript import progress_view, supported_identity, transcript_key
        material = row_for(db, user, material_id, 'materials', write=write)
        p = material.payload or {}
        author_id = p.get('author_id')
        author_row = db.get(Record, author_id) if author_id else None
        is_own_or_manual = bool(
            is_manual_material(p)
            or p.get('is_own')
            or (live_record(author_row, 'authors') and (author_row.payload or {}).get('is_own'))
        )
        identity = supported_identity(p)
        transcript = db.get(Record, transcript_key(material.id, identity)) if identity else None
        has_transcript = bool(
            live_record(transcript, 'material_transcript')
            and progress_view(transcript.payload)['status'] == 'completed'
            and transcript.payload.get('text')
        )
        if has_transcript:
            return material, transcript.payload['text']
        if is_own_or_manual:
            return material, str(p.get('body') or '')
        raise HTTPException(409, '素材逐字稿提取完成后可查看复盘')

    def matches_metrics(row, material):
        if linked := row.payload.get('material_id'):
            return linked == material.id
        return (row.owner_id == material.owner_id and row.payload.get('platform') == material.payload.get('platform')
                and row.payload.get('work_id') in (material.id, material.payload.get('platform_id')))

    @app.post('/api/metrics/import')
    def import_metrics(ip_id: str | None = Form(None), platform: str = Form(...), file: UploadFile = File(...), preview: bool = Form(False),
                       material_id: str | None = Form(None), user=Depends(current), db=Depends(get_db)):
        material = report_material(db, user, material_id, write=True)[0] if material_id else None
        if material and platform != material.payload.get('platform'):
            raise HTTPException(422, '报表平台须与当前作品一致')
        if ip_id:
            require_ip(db, user, ip_id)
        metrics_max_file = 20 * 1024 * 1024
        raw = file.file.read(metrics_max_file + 1)
        if len(raw) > metrics_max_file:
            raise HTTPException(422, '报表上限20MB')
        if platform not in ('抖音', '视频号', '小红书', '哔哩哔哩', '公众号'):
            raise HTTPException(422, '不支持的平台')
        try:
            if (file.filename or '').lower().endswith('.xlsx'):
                import openpyxl
                import zipfile
                with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                    total_uncompressed = 0
                    for info in archive.infolist():
                        if info.is_dir():
                            continue
                        with archive.open(info) as stream:
                            while chunk := stream.read(65536):
                                total_uncompressed += len(chunk)
                                if total_uncompressed > 80 * 1024 * 1024:
                                    raise ValueError('解压大小超过限制')
                book = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
                rows = book.active.iter_rows(values_only=True)
                header = next(rows)
                entries = [dict(zip(header, r)) for r in rows]
            else:
                entries = list(csv.DictReader(raw.decode('utf-8-sig').splitlines()))
        except Exception:
            raise HTTPException(422, '报表无法读取，请使用UTF-8 CSV或XLSX')
        if len(entries) > 10000:
            raise HTTPException(422, '单批最多10000行')
        added, errors, normalized = 0, [], []
        for index, entry in enumerate(entries, 2):
            row = {str(k): str(v) if v is not None else '' for k, v in entry.items()}
            date = row.get('date', row.get('日期', ''))[:10]
            work = row.get('work_id', row.get('作品ID', ''))
            try:
                datetime.strptime(date, '%Y-%m-%d')
                if not work:
                    raise ValueError()
                metrics = {}
                for metric, cn in [('views', '播放量'), ('leads', '线索数'), ('likes', '点赞量')]:
                    val = row.get(metric, row.get(cn, ''))
                    metrics[metric] = int(val) if val != '' else None
                    if metrics[metric] is not None and metrics[metric] < 0:
                        raise ValueError()
            except (ValueError, TypeError):
                errors.append({'line': index, 'reason': '需要date日期、work_id作品ID和非负整数指标'})
                continue
            if material:
                if work not in (material.id, material.payload.get('platform_id')):
                    errors.append({'line': index, 'reason': '作品ID与当前素材不一致'})
                    continue
                work = str(material.payload.get('platform_id') or material.id)
            legacy_key = hashlib.sha256(f'{ip_id}|{platform}|{work}|{date}'.encode()).hexdigest()
            key = hashlib.sha256(f'{user.id}|{ip_id}|{platform}|{work}|{date}'.encode()).hexdigest()
            payload = {'date': date, 'work_id': work, 'platform': platform, **metrics, 'metric_type': 'cumulative_snapshot'}
            if material:
                payload['material_id'] = material.id
            normalized.append(payload)
            if preview:
                continue
            existing = db.get(Record, key)
            if existing is None:
                legacy = db.get(Record, legacy_key)
                if legacy and legacy.owner_id == user.id:
                    existing = legacy
            if existing:
                if not material and existing.payload.get('material_id'):
                    payload['material_id'] = existing.payload['material_id']
                existing.payload = payload
            else:
                db.add(Record(id=key, kind='metrics', ip_id=ip_id, owner_id=user.id, payload=payload))
                added += 1
        if preview:
            return {'preview': True, 'rows': len(entries), 'items': normalized[:100], 'valid_rows': len(normalized), 'errors': errors}
        batch = Record(kind='metric_batch', ip_id=ip_id, owner_id=user.id, payload={'filename': file.filename, 'hash': hashlib.sha256(raw).hexdigest(), 'rows': len(entries), 'added': added, 'errors': errors})
        db.add(batch)
        db.flush()
        return {'id': batch.id, 'added': added, 'errors': errors, 'rows': len(entries)}

    @app.get('/api/reports')
    def reports(ip_id: str = '', material_id: str = '', user=Depends(current), db=Depends(get_db)):
        if ip_id:
            require_ip(db, user, ip_id)
        def scoped(kind):
            return [r for r in visible(db, user, kind) if not ip_id or r.ip_id == ip_id]
        metrics = scoped('metrics')
        leads = scoped('leads')
        work = None
        if material_id:
            material, text = report_material(db, user, material_id)
            data = material.payload
            work = {key: data.get(key) for key in ('title', 'platform', 'platform_id', 'likes', 'comments_count', 'collects', 'shares')}
            work.update(id=material.id, transcript=text, read_only=not can_record(db, user, material, write=True))
            metrics = [row for row in metrics if matches_metrics(row, material)]
            leads = [row for row in leads if row.payload.get('material_id') == material.id]
        latest = {}
        for r in sorted(metrics, key=lambda x: (x.payload['date'], x.updated_at, x.id)):
            latest[(r.owner_id, r.payload['platform'], r.payload['work_id'])] = r.payload
        rows = list(latest.values())
        lead_rubric = get_user_eval_rubric(db, user)
        effective_count = sum(labels(r.payload, rubric=lead_rubric)['effective_demand'] for r in leads)
        contactable_count = sum(r.payload.get('contactable', True) is not False for r in leads)
        return {'material': work, 'metrics': [as_record(row) for row in metrics], 'works': len(rows), 'views': sum(r.get('views') or 0 for r in rows), 'leads': sum(r.get('leads') or 0 for r in rows), 'missing_views': sum(r.get('views') is None for r in rows), 'sections': [
            {'title': '本期概况', 'body': f'已导入{len(rows)}条独立平台作品，使用每条作品最后一个累计快照；不能当作本周新增。'},
            {'title': '内容表现', 'body': '按平台分开对比作品；缺失指标不替代为零。'},
            {'title': '客户需求', 'body': f'客户线索中有 {effective_count} 条有效需求，可查看原话和来源。'},
            {'title': '获客与转化', 'body': f'人工登记或已标记线索 {contactable_count} 条；平台指标与实际客户身份未核对时，不计算转化率。'},
            {'title': '下期动作', 'body': '选一个主要变量做内容实验；写手规则需独立证据与人工采纳。'}]}

    @app.get('/api/dashboard')
    def dashboard(ip_id: str = '', user=Depends(current), db=Depends(get_db)):
        if ip_id:
            require_ip(db, user, ip_id)
        def scoped(kind):
            return [r for r in visible(db, user, kind) if not ip_id or r.ip_id == ip_id]
        drafts = scoped('drafts')
        knowledge_rows = visible(db, user, 'knowledge')
        has_boss_manual = any(
            (r.payload or {}).get('category_id') == 'owner-manual'
            or str((r.payload or {}).get('category_path') or '').startswith('1-老板说明书')
            for r in knowledge_rows
        ) or bool(visible(db, user, 'writers'))
        materials_count = len(scoped('materials'))
        approved_drafts = sum(r.payload.get('status') == 'approved' for r in drafts)
        media_or_publish_count = len(scoped('assets')) + len(scoped('schedules'))
        from .crm import get_crm_dashboard_summary
        crm_summary = get_crm_dashboard_summary(db, user) if has_feature(db, user, 'crm-overview') else None
        return {
            'pending': sum(r.payload.get('status') != 'approved' for r in drafts),
            'shooting': approved_drafts,
            'knowledge': len(knowledge_rows),
            'leads': sum(r.payload.get('contactable', True) is not False for r in scoped('leads')),
            'jobs': len(scoped('jobs')),
            'integrations': '外部集成尚未真实验证',
            'worker': (folder / 'worker-heartbeat').read_text() if (folder / 'worker-heartbeat').exists() else None,
            'crm': crm_summary,
            'onboarding': {
                'has_boss_manual': has_boss_manual,
                'materials_count': materials_count,
                'drafts_count': len(drafts),
                'approved_drafts': approved_drafts,
                'media_or_publish_count': media_or_publish_count,
            },
            'career': career_growth.get_user_career_summary(db, user),
            'onboarding_seen': customer_corrections_mod.user_onboarding_seen(db, user),
        }

    from . import customer_corrections as customer_corrections_mod
    customer_corrections_mod.register(app, get_db, current, audit)
    from . import ai_usage as ai_usage_mod
    ai_usage_mod.register(app, get_db, current)

    from .integrations.routes import register
    register(app, get_db, current, audit)

    from .writer_profiles import register as register_writers
    register_writers(app, get_db, current, audit)
    career_growth.register(app, get_db, current, audit)
    from .writer_style import register as register_writer_style
    register_writer_style(app, authenticated_user, audit)
    from .demand_analysis import register as register_demands
    register_demands(app, get_db, current, audit)
    from .default_writers import register as register_defaults
    register_defaults(app, get_db, current, audit)
    from .material_writing import register as register_material_writing
    register_material_writing(app, get_db, current, audit)
    from .integrations.transcript import register as register_transcript
    register_transcript(app, audit, authenticated_user)
    from .rewrite import register as register_rewrite
    register_rewrite(app, get_db, current, audit)
    from .pending_publication import register as register_pending_publication
    register_pending_publication(app, get_db, current, audit, review_image_fields)
    from .notifications import register as register_notifications
    register_notifications(app, get_db, current)
    from .pixel_media import register as register_pixel_media
    register_pixel_media(app, get_db, current, audit)
    from .draft_media_ai import register as register_draft_media_ai
    register_draft_media_ai(app, get_db, current, audit)
    from .chanjing_person import register as register_chanjing_person
    register_chanjing_person(app, get_db, current, audit)
    from .chanjing_voice import register as register_chanjing_voice
    register_chanjing_voice(app, get_db, current, audit)
    from .minimax_voice import register as register_minimax_voice
    register_minimax_voice(app, get_db, current, audit)
    from .pixel_voice import register as register_pixel_voice
    register_pixel_voice(app, authenticated_user, audit)
    from .operations.routes import register_operations
    register_operations(app, authenticated_user)
    from .operations.agent_routes import register_agent_routes
    register_agent_routes(app)
    from .crm import register_crm
    register_crm(app, get_db, current, audit, authenticated_user)
    from .local_workshop import register_local_workshop
    register_local_workshop(app, get_db, current, audit)
    register_credit_routes(app, current=current, get_db=get_db, audit=audit)

    dist = Path(__file__).resolve().parents[2] / 'frontend' / 'dist'
    if dist.exists():
        app.mount('/assets', StaticFiles(directory=dist / 'assets', check_dir=False), name='frontend-assets')
        @app.get('/')
        def index():
            return FileResponse(dist / 'index.html')
    if 'PYTEST_CURRENT_TEST' in os.environ:
        import weakref
        _CREATED_APPS_FOR_TEST.append(weakref.ref(app))
    return app
