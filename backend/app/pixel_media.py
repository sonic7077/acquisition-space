"""Private, versioned pixel renders for the pending publication media drawer."""

import copy
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import inspect
import json
import logging
import os
from pathlib import Path
import random
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from typing import Any, Literal
import wave

from fastapi import Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError

from .chanjing_person import effective_chanjing_settings, official_person, person_binding
from .chanjing_voice import (
    effective_chanjing_audio_settings,
    official_voice,
    prewarm_chanjing_preview_async,
    resolve_chanjing_audio_credentials_for_job,
    voice_binding,
)
from .db import ExecutorNode, Record, User, live_record, now, uid
from .minimax_voice import (
    effective_minimax_settings,
    list_user_voices,
    minimax_settings,
    resolve_job_minimax_config,
    resolve_voice_for_user,
)
from .permissions import has_feature
import inspect
from . import pixel_voice
from .integrations import minimax_tts, video_covers
from .integrations.common import IntegrationError
from .integrations.transcript import ffmpeg_executable, pyav_available
from .security import admin_only, can_record, require_record
from .video_director import (
    analyze_video_for_calibration,
    append_owner_outro,
    audit_flat_canvas_preview_frames,
    audit_markmap_preview_frames,
    author_flat_canvas_js,
    author_lanshu_beats_js,
    build_owner_outro_line,
    direct_flat_blueprint,
    direct_flat_storyboard,
    direct_markmap_outline,
    direct_markmap_storyboard,
    direct_storyboard,
    extract_owner_persona,
    llm_director_ready,
    orchestrate_video_script,
)
from .video_runtime_setup import ensure_full_video_runtime_async, runtime_status as video_runtime_status
from scripts.video_schemes import (
    NARRATION_SPEED,
    STYLES,
    catalog,
    normalize_aspect_ratio,
    normalize_quality,
    render_options,
)

ROOT = Path(__file__).resolve().parents[2]
KIND = 'pixel_media_jobs'
MAX_SHORT_VIDEO_BODY_CHARS = 12000
SHORT_SKILLS = {'original-video-writer', 'viral-rewrite-writer'}
RUNNING = {'calibrating', 'narrating', 'presenting', 'rendering', 'covering'}
VOICE_DIR = Path.home() / '.local/share/acquisition-space/pixel-tts'
REFERENCE_LIMIT = 10 * 1024 * 1024
CUSTOM_AUDIO_LIMIT = 200 * 1024 * 1024
CUSTOM_SRT_LIMIT = 2 * 1024 * 1024
CUSTOM_AUDIO_EXTS = {'.mp3', '.wav', '.m4a', '.aac', '.flac'}
MEDIA_LIMIT = 500 * 1024 * 1024
OUTPUTS = {
    'video': ('video.mp4', 'video/mp4'),
    'portrait': ('cover-portrait.png', 'image/png'),
    'landscape': ('cover-landscape.png', 'image/png'),
}
MARKMAP_DELIVERABLES = {
    'mindmap_html': ('mindmap.html', 'text/html; charset=utf-8'),
    'mindmap_overview': ('mindmap-overview.png', 'image/png'),
    'markmap_outline': ('markmap_outline.md', 'text/markdown; charset=utf-8'),
    'narration_srt': ('narration.srt', 'text/plain; charset=utf-8'),
    'contact_sheet': ('contact-sheet-9.png', 'image/png'),
}
CALIBRATION_ARTIFACTS = (
    'narration.wav',
    'narration.mp3',
    'captions.json',
    'whisper_words.json',
    'storyboard.json',
    'flat_plan.json',
    'flat_blueprint.json',
    'flat_canvas_scene.js',
    'flat_canvas_qa_report.json',
    'markmap_outline.md',
    'markmap_storyboard_plan.json',
    'markmap_qa_report.json',
    'markmap-render.json',
    'mindmap.html',
    'mindmap-overview.png',
    'narration.srt',
    'custom_audio_meta.json',
    'custom_beats.js',
    'script_orchestration.json',
    'presenter-source.mp4',
    'explainer-source.mp4',
    'contact-sheet-9.png',
    'packaging-metrics.json',
    'compare_classic',
    'compare_enhanced',
)
FRAMEVIDEO_SOURCES = ('narration.wav', 'presenter-source.mp4')
TRANSITION_SOURCES = ('explainer-source.mp4', 'narration.wav', 'captions.json')
FRAMEVIDEO_RENDER_TIMEOUT = 4650
LANSHU_RENDER_TIMEOUT = 2400
MARKMAP_RENDER_TIMEOUT = 2400
FLAT_RENDER_TIMEOUT = 3600
DEFAULT_CLOUD_VIDEO_CONCURRENCY = 5
MAX_CLOUD_VIDEO_CONCURRENCY = 8
MAX_RESTART_RETRIES = 2
LANSHU_UNAVAILABLE = '请管理员启用视频生成，并检查蓝书 HyperFrames 运行环境和中文字体'
MARKMAP_UNAVAILABLE = '请管理员启用视频生成，并等待 Markmap 思维导图运行环境补齐完成'
FLAT_UNAVAILABLE = '请管理员启用视频生成，并等待平涂矢量运行环境补齐完成'
LOG = logging.getLogger(__name__)
_COMPOSE_THREAD_LOCK = __import__('threading').Lock()
_ACTIVE_STATE_LOCK = __import__('threading').Lock()
_ACTIVE_JOBS: dict[str, str] = {}
_ACTIVE_PROCS: set[subprocess.Popen] = set()
_JOB_CONTEXT = __import__('threading').local()


def _frames_detail(line: bytes) -> str:
    """`FRAMES <done> <total> <eta_seconds>` -> human readable render detail."""
    try:
        parts = line.decode('utf-8', 'replace').split()
        done, total = int(parts[1]), int(parts[2])
        eta = int(parts[3]) if len(parts) > 3 else -1
    except (IndexError, ValueError):
        return ''
    text = f'已渲染 {done}/{total} 帧'
    if eta >= 0 and done < total:
        text += f'，预计还需 {max(1, round(eta / 60))} 分钟' if eta >= 60 else f'，预计还需 {max(1, eta)} 秒'
    return text


def cloud_video_concurrency() -> int:
    raw = os.environ.get('ACQUISITION_CLOUD_VIDEO_CONCURRENCY', '').strip()
    try:
        val = int(raw) if raw else DEFAULT_CLOUD_VIDEO_CONCURRENCY
    except ValueError:
        val = DEFAULT_CLOUD_VIDEO_CONCURRENCY
    return max(1, min(MAX_CLOUD_VIDEO_CONCURRENCY, val))


def job_lane(payload: dict | None) -> Literal['cloud', 'local']:
    p = payload or {}
    if p.get('scheme') == 'framevideo':
        return 'cloud'
    if p.get('prefer_client_lane') and p.get('scheme') in ('flat', 'markmap', 'lanshu', 'pixel'):
        return 'cloud'
    return 'local'


def lane_slots(lane: Literal['cloud', 'local']) -> tuple[str, ...]:
    if lane == 'cloud':
        return tuple(f'cloud-{idx}' for idx in range(1, cloud_video_concurrency() + 1))
    return ('local',)


def _slot_lock_path(data_dir: Path, slot: str) -> Path:
    return data_dir / f'pixel-media-{slot}.lock'


def _lock_file_free(lock_path: Path) -> bool:
    """Non-blocking flock probe: True when no live worker holds this lock file."""
    with lock_path.open('a') as probe:
        try:
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        fcntl.flock(probe, fcntl.LOCK_UN)
        return True


COVER_KINDS = ('portrait', 'landscape')
CHANJING_AUDIO_VOICES = ('chanjing', 'chanjing_male', 'chanjing_female')


class AttachInput(BaseModel):
    cover: Literal['portrait', 'landscape'] | None = None
    covers: list[Literal['portrait', 'landscape']] | None = None


class CalibrateInput(BaseModel):
    feedback: str = Field(..., min_length=2, max_length=1200)
    keep_audio: bool = True
    keep_covers: bool = True
    scheme: Literal['pixel', 'lanshu', 'markmap', 'flat', 'framevideo'] | None = None
    variant: str | None = None
    quality: Literal['ai', 'refined'] | None = None
    focus_times: list[float] | None = None


def _link_or_copy(src: Path, dst: Path) -> None:
    if dst.exists():
        dst.unlink()
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


_OUTLINE_REWRITE_RE = re.compile(
    r'重写大纲|重新提炼|改大纲|改结构|导图结构|增删节点|新增章节|删除章节|删掉章节|重新分章|改卡片文字|卡片文字有误|节点文字|文字有错|重写导图'
)


def _calibration_requests_outline_rewrite(feedback: str) -> bool:
    return bool(_OUTLINE_REWRITE_RE.search(str(feedback or '')))


def _is_sqlite_lock_error(exc: BaseException) -> bool:
    msg = str(exc or '').lower()
    return 'locked' in msg or 'busy' in msg


def _run_db_write_with_retry(fn, *, label: str = 'db write', attempts: int = 6, base_delay: float = 0.15):
    """Execute a short SQLite write transaction with exponential backoff on transient database locks."""
    in_pytest = bool(os.environ.get('PYTEST_CURRENT_TEST'))
    max_tries = 2 if in_pytest else max(1, attempts)
    for attempt in range(1, max_tries + 1):
        try:
            return fn()
        except (OperationalError, sqlite3.OperationalError) as exc:
            if not _is_sqlite_lock_error(exc) or attempt >= max_tries:
                raise
            delay = 0.01 if in_pytest else min(2.5, base_delay * (2 ** (attempt - 1)) + random.uniform(0.02, 0.12))
            LOG.warning('Pixel media %s hit SQLite lock (attempt %d/%d); retrying in %.2fs', label, attempt, max_tries, delay)
            sleep(delay)


def _copy_previous_plan(source_work: Path, target_work: Path) -> None:
    for fname in ('markmap_storyboard_plan.json', 'flat_blueprint.json', 'flat_plan.json', 'storyboard.json'):
        src = source_work / fname
        if src.is_file():
            try:
                shutil.copy2(src, target_work / 'calibration_prev_plan.json')
                break
            except OSError:
                pass
    prev_canvas = source_work / 'flat_canvas_scene.js'
    if prev_canvas.is_file():
        try:
            shutil.copy2(prev_canvas, target_work / 'calibration_prev_canvas.js')
        except OSError:
            pass
    # Copy markmap_outline.md independently so calibration can reuse exact node IDs even when storyboard JSON exists!
    prev_outline = source_work / 'markmap_outline.md'
    if prev_outline.is_file():
        try:
            shutil.copy2(prev_outline, target_work / 'calibration_prev_plan.md')
        except OSError:
            pass
    # Also preserve whisper_words.json when reusing audio so calibration skips re-running Whisper!
    ww = source_work / 'whisper_words.json'
    if ww.is_file():
        try:
            shutil.copy2(ww, target_work / 'whisper_words.json')
        except OSError:
            pass


def _load_calibration_previous_plan(work: Path) -> dict | str | None:
    json_path = work / 'calibration_prev_plan.json'
    if json_path.is_file():
        try:
            data = json.loads(json_path.read_text(encoding='utf-8'))
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            pass
    md_path = work / 'calibration_prev_plan.md'
    if md_path.is_file():
        try:
            return md_path.read_text(encoding='utf-8')
        except OSError:
            pass
    return None


def normalize_cover_ratios(raw):
    if raw is None:
        return list(COVER_KINDS)
    if isinstance(raw, str):
        cleaned = raw.strip().lower()
        if cleaned in ('', 'none', '[]'):
            return []
        items = [part.strip() for part in raw.split(',') if part.strip()]
    else:
        items = [str(part).strip() for part in raw if str(part).strip()]
    invalid = [item for item in items if item not in COVER_KINDS]
    if invalid:
        raise HTTPException(422, '封面比例仅支持 3:4 竖版或 4:3 横版')
    return [kind for kind in COVER_KINDS if kind in items]


def job_cover_ratios(payload):
    raw = payload.get('cover_ratios')
    if raw is None:
        return list(COVER_KINDS)
    return [kind for kind in COVER_KINDS if kind in raw]


def attached_cover_list(payload):
    if 'covers' in payload and isinstance(payload['covers'], list):
        return [kind for kind in COVER_KINDS if kind in payload['covers']]
    if payload.get('cover') in COVER_KINDS:
        return [payload['cover']]
    return []


class RenderError(Exception):
    pass


def skill_dir():
    configured = os.environ.get('ACQUISITION_PIXEL_SKILL', '').strip()
    if configured:
        cand = Path(configured).expanduser()
        if (cand / 'scripts/pixkit.py').is_file():
            return cand
    bundled = ROOT / 'scripts' / 'pixkit.py'
    if bundled.is_file():
        return ROOT
    if configured:
        return Path(configured).expanduser()
    return Path.home() / '.codex/skills/pixel-explainer-video'


def voice_dir():
    configured = os.environ.get('ACQUISITION_PIXEL_TTS_DIR', '').strip()
    return Path(configured).expanduser().resolve() if configured else VOICE_DIR


def render_python():
    configured = os.environ.get('ACQUISITION_PIXEL_PYTHON', '').strip()
    if configured:
        cand = Path(configured).expanduser()
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    return sys.executable


def cleanup_obsolete_local_tts_files(data_dir: Path | None = None) -> list[str]:
    """Remove obsolete local Spark-TTS / Qwen3-TTS / Kokoro deployments to save disk space."""
    removed: list[str] = []
    targets: list[Path] = []
    if data_dir is not None:
        targets.append(Path(data_dir) / 'pixel-voices')
    home = Path.home()
    share = home / '.local' / 'share' / 'acquisition-space'
    targets.extend([
        share / 'spark-tts-test',
        share / 'qwen-tts',
        share / 'pixel-tts',
        home / '.cache' / 'huggingface' / 'hub' / 'models--hexgrad--Kokoro-82M-v1.1-zh',
    ])
    for target in targets:
        try:
            if target.is_symlink():
                target.unlink(missing_ok=True)
                removed.append(str(target))
            elif target.is_dir():
                shutil.rmtree(target, ignore_errors=True)
                if not target.exists():
                    removed.append(str(target))
        except OSError:
            continue
    return removed


def audio_ready():
    return bool(ffmpeg_executable() or pyav_available())


def audio_backend_name():
    try:
        from scripts.pyav_media import media_backend
        return media_backend()
    except Exception:
        return 'ffmpeg' if ffmpeg_executable() else 'none'


def render_ready():
    return audio_ready() and (skill_dir() / 'scripts/pixkit.py').is_file() and Path(render_python()).is_file()


def lanshu_engine_mode():
    from scripts.lanshu_runtime import runtime_ready
    from scripts.lanshu_video import cover_font

    if not audio_ready():
        return 'none'
    if runtime_ready() and cover_font():
        return 'hyperframes'
    return 'none'


def lanshu_runtime_ready():
    return lanshu_engine_mode() == 'hyperframes'


def markmap_runtime_ready():
    try:
        from scripts.markmap_runtime import runtime_ready as mm_ready
        return bool(audio_ready() and mm_ready())
    except Exception:
        return False


def flat_runtime_ready():
    try:
        from scripts.flat_runtime import runtime_ready as fl_ready
        return bool(audio_ready() and fl_ready())
    except Exception:
        return False


def jaycen_pixel_ready():
    try:
        from scripts.jaycen_bridge import jaycen_ready
        return bool(render_ready() and jaycen_ready())
    except Exception:
        return False


def pixel_word_align_ready():
    try:
        from scripts.pixel_video import word_align_ready
        return bool(word_align_ready(skill_dir()))
    except Exception:
        return False


def auto_demo_enabled():
    raw = os.environ.get('ACQUISITION_AUTO_DEMOS', '').strip().lower()
    if raw in ('0', 'false', 'no', 'off'):
        return False
    if raw in ('1', 'true', 'yes', 'on'):
        return True
    return not bool(os.environ.get('PYTEST_CURRENT_TEST'))


def framevideo_runtime_status():
    try:
        from scripts.framevideo_compositor import compositor_status
        return compositor_status()
    except (ImportError, OSError):
        return {'ready': False, 'mode': 'none', 'reason': '无法加载数字人合成组件'}


def framevideo_runtime_ready():
    return bool(framevideo_runtime_status().get('ready'))


def unified_chanjing_config(payload, *, agent=False):
    frame = dict(payload.get('framevideo') or {})
    agent_cfg = dict(payload.get('chanjing_agent') or {})
    has_frame_creds = bool(frame.get('app_id') or frame.get('secret_key_encrypted'))
    source = frame if has_frame_creds else agent_cfg
    result = {'enabled': bool(agent_cfg.get('enabled') if agent else frame.get('enabled'))}
    if 'app_id' in source:
        result['app_id'] = source['app_id']
    if source.get('secret_key_encrypted'):
        result['secret_key_encrypted'] = source['secret_key_encrypted']
    if not agent:
        for extra_key in (
            'voice_id', 'voice_name', 'voice_source',
            'audio_verified', 'audio_verified_app_id',
            'audio_common_count', 'audio_custom_count', 'audio_verified_at',
        ):
            if extra_key in frame:
                result[extra_key] = frame[extra_key]
    return result


def framevideo_settings(db, *, agent=False):
    row = db.get(Record, 'system-settings')
    return unified_chanjing_config(row.payload if row else {}, agent=agent)


def framevideo_credentials_for_config(secrets, config, *, agent=False):
    from .integrations.chanjing import ChanjingError, configured_credentials
    try:
        values = configured_credentials(config, secrets, fallback=True)
    except (ChanjingError, OSError):
        return ()
    return values if all(values) else ()


def framevideo_credentials(app, config, *, agent=False):
    return framevideo_credentials_for_config(app.state.secrets, config, agent=agent)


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
    saved = dict(row.payload.get('pixel_media') or {}) if (row and isinstance(row.payload, dict)) else {}
    saved.setdefault('enabled', True)
    return saved


def cover_settings(db):
    row = db.get(Record, 'system-settings')
    return row.payload.get('image_generation', {}) if row else {}


def job_root(app, job_id):
    return app.state.data_dir / 'pixel-media' / job_id


def completed_cloud_video(payload):
    if payload.get('cloud_pending') or not payload.get('video_task_id'):
        return False
    if payload.get('transition_person'):
        return payload.get('cloud_video_state') == 'completed'
    if payload.get('scheme') != 'framevideo':
        return False
    if payload.get('voice') in ('minimax', *CHANJING_AUDIO_VOICES):
        return payload.get('cloud_video_state') == 'completed'
    if not payload.get('audio_task_id'):
        return False
    if payload.get('cloud_video_state'):
        return payload['cloud_video_state'] == 'completed'
    # Older workers only reached local rendering after both media downloads.
    return payload.get('progress', 0) >= 75


def _is_admin(user) -> bool:
    return bool(user is not None and getattr(user, 'role', None) == 'admin')


def can_cancel_job(user, row) -> bool:
    payload = row.payload or {}
    if payload.get('status') not in RUNNING | {'queued'}:
        return False
    return _is_admin(user) or (user is not None and payload.get('requested_by') == user.id)


def queue_info_for_job(db, row, viewer=None) -> dict:
    """Compute per-lane FIFO queue rank and tasks ahead for a queued video generation job.

    `queue_ahead` keeps its legacy meaning (running blockers + queued jobs ahead that cannot start yet),
    while `queue_waiting_ahead` only counts queued jobs ahead and `queue_blocker` describes the job
    currently occupying the lane so the UI can say "waiting for the running task (63%)" instead of the
    contradictory "position 1 · 1 task ahead".
    """
    payload = row.payload or {}
    if payload.get('status') != 'queued':
        return {}
    lane = job_lane(payload)
    capacity = len(lane_slots(lane))
    queued_in_lane = [
        cand for cand in db.scalars(
            jobs().where(Record.payload['status'].as_string() == 'queued')
            .order_by(Record.created_at, Record.id)
        )
        if job_lane(cand.payload) == lane
    ]
    running_rows = [
        cand for cand in db.scalars(
            jobs().where(Record.payload['status'].as_string().in_(RUNNING))
            .order_by(Record.created_at, Record.id)
        )
        if job_lane(cand.payload) == lane
    ]
    running_in_lane = len(running_rows)
    pos = next((idx for idx, cand in enumerate(queued_in_lane, start=1) if cand.id == row.id), None)
    if pos is None:
        pos = len(queued_in_lane) + 1
    free_slots = max(0, capacity - running_in_lane)
    ahead = max(0, pos - free_slots)
    info = {
        'queue_position': pos,
        'queue_ahead': ahead,
        'queue_waiting_ahead': max(0, pos - 1),
        'queue_total': max(len(queued_in_lane), pos),
        'queue_lane': lane,
        'queue_running': running_in_lane,
        'queue_capacity': capacity,
    }
    if running_rows and free_slots == 0:
        blocker = running_rows[0]
        bp = blocker.payload or {}
        view = {
            'id': blocker.id,
            'status': bp.get('status'),
            'progress': int(bp.get('progress') or 0),
            'detail': bp.get('render_detail') or '',
            'mine': bool(viewer is not None and bp.get('requested_by') == getattr(viewer, 'id', None)),
        }
        if _is_admin(viewer):
            owner = db.get(User, bp.get('requested_by'))
            draft = db.get(Record, bp.get('draft_id')) if bp.get('draft_id') else None
            view['owner_name'] = (getattr(owner, 'name', '') or getattr(owner, 'username', '')) if owner else ''
            view['title'] = str(((draft.payload or {}).get('title') if draft else '') or '')[:60]
            view['updated_at'] = blocker.updated_at
        info['queue_blocker'] = view
        info['queue_can_cancel_blocker'] = bool(_is_admin(viewer) or view['mine'])
    return info


def job_view(row, *, db=None, viewer=None, app=None):
    fields = ('draft_id', 'version', 'status', 'progress', 'error', 'cover', 'covers', 'cover_ratios',
              'scheme', 'variant', 'aspect_ratio', 'quality', 'director_mode', 'render_engine', 'director_brief',
              'render_mode', 'render_node_name', 'render_metrics',
              'beats_source', 'word_timing', 'voice', 'prompt', 'replace_job_id',
              'transition_person', 'transition_gender', 'public_avatar_id', 'framevideo_self',
              'personal_voice_name', 'minimax_voice_name', 'minimax_voice_record_id',
              'chanjing_voice_name', 'cover_source', 'cover_error', 'render_detail', 'cancel_requested',
              'calibration_of', 'calibration_round', 'calibration_feedback',
              'calibration_diagnosis', 'calibration_history', 'reuse_audio', 'reused_covers',
              'markmap_style', 'markmap_badge_enabled', 'markmap_badge_org', 'markmap_badge_license',
              'markmap_qa', 'flat_canvas_qa', 'use_draft_script', 'custom_audio_name', 'custom_srt_name',
              'packaging_mode', 'enhance_options', 'accent_color', 'packaging_metrics',
              'compare_variants', 'active_variant', 'cloud_chanjing_sec')
    payload = row.payload
    view = {
        'id': row.id,
        'created_at': row.created_at,
        'updated_at': row.updated_at,
        'saved_voice': bool(payload.get('saved_voice')),
        **{field: payload[field] for field in fields if field in payload},
    }
    if payload.get('status') not in RUNNING:
        view.pop('render_detail', None)
    if viewer is not None and payload.get('requested_by') == viewer.id and payload.get('flat_lesson'):
        view['learning'] = {**payload.get('learning_stats', {}),
                            'tracks': len(payload['flat_lesson']['tracks']),
                            'components': len(payload['flat_lesson'].get('components', [])),
                            'disabled': bool(payload.get('learning_disabled'))}
    if viewer is not None:
        view['can_cancel'] = can_cancel_job(viewer, row)
    if app is not None and payload.get('status') in ('ready', 'attached'):
        work = job_root(app, row.id)
        view['can_calibrate'] = (work / 'video.mp4').is_file()
        view['can_reuse_audio'] = bool(_saved_narration_valid(work) and payload.get('scheme') != 'framevideo')
        view['has_presenter_source'] = (work / 'presenter-source.mp4').is_file()
        view['has_contact_sheet'] = (work / 'contact-sheet-9.png').is_file()
        if 'packaging_metrics' not in view and (work / 'packaging-metrics.json').is_file():
            try:
                view['packaging_metrics'] = json.loads((work / 'packaging-metrics.json').read_text(encoding='utf-8'))
            except (OSError, ValueError):
                pass
        ratios = job_cover_ratios(payload)
        view['can_reuse_covers'] = bool(ratios and all((work / OUTPUTS[c][0]).is_file() for c in ratios))
        if payload.get('scheme') == 'markmap':
            view['markmap_deliverables'] = {
                k: (work / fn).is_file()
                for k, (fn, _) in MARKMAP_DELIVERABLES.items()
            }
            if 'markmap_qa' not in view and (work / 'markmap-render.json').is_file():
                try:
                    mm_meta = json.loads((work / 'markmap-render.json').read_text(encoding='utf-8'))
                    if isinstance(mm_meta, dict) and isinstance(mm_meta.get('qa'), dict):
                        view['markmap_qa'] = mm_meta['qa']
                except (OSError, ValueError):
                    pass
    if db is not None and payload.get('status') == 'queued':
        view.update(queue_info_for_job(db, row, viewer))
    if payload['status'] == 'failed' and completed_cloud_video(payload):
        view.update(recoverable=True, video_task_id=payload['video_task_id'])
    return view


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


def manual_media(draft):
    return draft.payload.get('manual_media_version') == draft.payload['version']


def package_for(db, draft):
    if draft.payload.get('skill') not in SHORT_SKILLS or manual_media(draft):
        return None
    return db.scalar(jobs().where(
        Record.payload['draft_id'].as_string() == draft.id,
        Record.payload['version'].as_integer() == draft.payload['version'],
        Record.payload['asset_ids'][0].as_string().is_not(None),
    ).order_by(Record.updated_at.desc(), Record.id.desc()).limit(1))


def package_assets(db, app, user, draft, package):
    asset_ids = package.payload.get('asset_ids') or []
    if not asset_ids:
        return {}
    storage = getattr(app.state, 'storage', None)
    assets = {}
    for key in asset_ids:
        row = db.get(Record, key)
        local_p = app.state.data_dir / 'assets' / key
        exists = storage.record_file_exists(row.payload if row else None, local_p) if storage else local_p.is_file()
        if (live_record(row, 'assets') and row.payload.get('draft_id') == draft.id
                and row.payload.get('draft_version') == draft.payload['version']
                and row.payload.get('source_type') == 'ai_generated'
                and can_record(db, user, row) and exists):
            assets[row.payload['type']] = row
    return assets if 'video' in assets and len(assets) == len(asset_ids) else {}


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


_QUOTA_OR_AUTH_HINT_TOKENS = ('余额不足', '欠费', '配额', '额度', 'API Key', '认证', '鉴权', 'code=50000')


def _recent_audio_provider_warnings(
    db,
    user: User,
    minimax_cred_source: str,
    chanjing_audio_source: str,
) -> dict[str, str]:
    """Surface an early preflight warning if the most recent job on an audio provider hit quota/auth failure."""
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=12)).isoformat()
    rows = db.scalars(
        select(Record)
        .where(Record.kind == 'pixel_media_jobs', Record.created_at >= cutoff)
        .order_by(Record.created_at.desc())
        .limit(30)
    )
    seen: set[str] = set()
    warnings: dict[str, str] = {}
    for row in rows:
        if not live_record(row, 'pixel_media_jobs'):
            continue
        p = row.payload or {}
        st = str(p.get('status') or '')
        if st not in ('ready', 'attached', 'failed'):
            continue
        voice = str(p.get('voice') or '')
        prov = 'chanjing' if voice in CHANJING_AUDIO_VOICES else 'minimax'
        if prov in seen:
            continue
        # Match credential scope: personal credentials only inspect user's own jobs; system credentials inspect system jobs
        if prov == 'minimax':
            if minimax_cred_source == 'none':
                continue
            job_scope = p.get('minimax_credential_scope') or 'system'
            if minimax_cred_source == 'personal' and row.owner_id != user.id:
                continue
            if minimax_cred_source == 'system' and job_scope == 'personal' and row.owner_id != user.id:
                continue
        else:
            if chanjing_audio_source == 'none':
                continue
            if chanjing_audio_source == 'personal' and row.owner_id != user.id:
                continue
        seen.add(prov)
        if st == 'failed':
            err = str(p.get('error') or '').strip()
            if err and any(tok in err for tok in _QUOTA_OR_AUTH_HINT_TOKENS):
                warnings[prov] = err
        if len(seen) >= 2:
            break
    return warnings


def register(app, get_db, current, audit):
    @app.get('/api/assets/pixel/config')
    def config(user=Depends(current), db=Depends(get_db)):
        saved = settings(db)
        minimax_cfg, minimax_cred_source = effective_minimax_settings(db, user, app.state.secrets)
        minimax_enabled = minimax_cred_source != 'none'
        chanjing_audio_cfg, chanjing_audio_creds, chanjing_audio_source = effective_chanjing_audio_settings(
            db, user, app.state.secrets,
        )
        chanjing_audio_enabled = bool(chanjing_audio_source != 'none' and chanjing_audio_creds)
        any_audio_enabled = minimax_enabled or chanjing_audio_enabled
        pixel_env_ok = jaycen_pixel_ready()
        jaycen_env_ok = pixel_env_ok
        lanshu_env_ok = lanshu_runtime_ready()
        markmap_env_ok = markmap_runtime_ready()
        flat_env_ok = flat_runtime_ready()
        pixel = bool(saved.get('enabled') and pixel_env_ok and any_audio_enabled)
        lanshu = bool(saved.get('enabled') and lanshu_env_ok and any_audio_enabled)
        markmap = bool(saved.get('enabled') and markmap_env_ok and any_audio_enabled)
        flat = bool(saved.get('enabled') and flat_env_ok and any_audio_enabled)
        local = pixel or lanshu or markmap or flat
        frame_config, frame_credentials, chanjing_cred_source = effective_chanjing_settings(db, user, app.state.secrets)
        _, agent_credentials, _ = effective_chanjing_settings(db, user, app.state.secrets, agent=True)
        sys_frame_on = bool(framevideo_settings(db).get('enabled') or framevideo_settings(db, agent=True).get('enabled'))
        frame_on = chanjing_cred_source != 'none' or sys_frame_on
        runtime_ready = framevideo_runtime_ready()
        fv_status = framevideo_runtime_status() if not runtime_ready else {'ready': True, 'mode': framevideo_runtime_status().get('mode', 'builtin')}
        frame_ready = bool(runtime_ready and frame_credentials)
        agent_ready = bool(runtime_ready and agent_credentials)
        enabled = local or (frame_on and frame_ready and any_audio_enabled)
        frame_reason = (STYLES['framevideo']['presenter'][1] if frame_on and frame_ready and any_audio_enabled else
                        '请管理员先在「系统设置 → 音频配置」启用音频，或在「数字人」测试连接并开通禅境音频' if frame_on and frame_ready and not any_audio_enabled else
                        '数字人尚未填写有效凭证' if frame_on and not frame_credentials else
                        '缺少数字人服务端合成环境' if frame_on else '尚未启用数字人（可在「个人配置 → 禅境数字人」配置个人凭证或联系管理员启用）')
        schemes = catalog(framevideo_available=frame_on and frame_ready and any_audio_enabled, framevideo_description=frame_reason)
        for scheme in schemes:
            for variant in scheme['variants']:
                if scheme['id'] == 'pixel':
                    variant['available'] = pixel
                    if saved.get('enabled') and pixel_env_ok and not any_audio_enabled:
                        variant['description'] = '请管理员先在「系统设置 → 音频配置」启用音频，或在「数字人」测试连接并开通禅境音频'
                elif scheme['id'] == 'lanshu':
                    variant['available'] = lanshu
                    if not lanshu:
                        variant['description'] = (
                            '请管理员先在「系统设置 → 音频配置」启用音频，或在「数字人」测试连接并开通禅境音频'
                            if saved.get('enabled') and lanshu_env_ok and not any_audio_enabled
                            else LANSHU_UNAVAILABLE
                        )
                elif scheme['id'] == 'markmap':
                    variant['available'] = markmap
                    if not markmap:
                        variant['description'] = (
                            '请管理员先在「系统设置 → 音频配置」启用音频，或在「数字人」测试连接并开通禅境音频'
                            if saved.get('enabled') and markmap_env_ok and not any_audio_enabled
                            else MARKMAP_UNAVAILABLE
                        )
                elif scheme['id'] == 'flat':
                    variant['available'] = flat
                    if not flat:
                        variant['description'] = (
                            '请管理员先在「系统设置 → 音频配置」启用音频，或在「数字人」测试连接并开通禅境音频'
                            if saved.get('enabled') and flat_env_ok and not any_audio_enabled
                            else FLAT_UNAVAILABLE
                        )
                if style_demo_file(scheme['id'], variant['id']) or (
                    auto_demo_enabled()
                    and scheme['id'] in ('pixel', 'lanshu', 'markmap', 'flat')
                    and variant.get('available') is not False
                ):
                    url = str(app.url_path_for('style_demo', scheme=scheme['id'], variant=variant['id']))
                    if auto_demo_enabled():
                        from scripts.style_demos import demo_version_for
                        url = f'{url}?v={demo_version_for(scheme["id"])}'
                    variant['demo_url'] = url
        user_voices = list_user_voices(db, user) if minimax_enabled else []
        default_voice = next((v for v in user_voices if v.get('is_default')), user_voices[0] if user_voices else None)
        minimax_voice_id = (default_voice['voice_id'] if default_voice else '')
        minimax_voice_name = (default_voice['voice_name'] if default_voice else '')
        minimax_voice_record_id = (default_voice['id'] if default_voice else '')
        audio_ok = audio_ready()
        pixkit_ok = (skill_dir() / 'scripts/pixkit.py').is_file()
        py_ok = Path(render_python()).is_file()
        unavailable_reasons: list[str] = []
        if not any_audio_enabled:
            unavailable_reasons.append('系统级「音频配置」未启用，且「数字人」尚未通过 API 测试开通禅境音频')
        if not saved.get('enabled') and not frame_on:
            unavailable_reasons.append('系统视频生成未启用且数字人开关未开启')
        elif not enabled:
            if saved.get('enabled') and not pixel_env_ok and not lanshu_env_ok and not markmap_env_ok and not flat_env_ok:
                if not audio_ok:
                    unavailable_reasons.append('运行主机缺少音视频编解码组件（FFmpeg / PyAV）')
                if not pixkit_ok:
                    unavailable_reasons.append('运行主机缺少像素渲染引擎脚本（scripts/pixkit.py）')
                if not py_ok:
                    unavailable_reasons.append('运行主机像素渲染 Python 解释器不可用')
                if audio_ok and pixkit_ok and py_ok:
                    unavailable_reasons.append('运行主机像素渲染环境未就绪')
            if frame_on and not frame_ready:
                if not frame_credentials:
                    unavailable_reasons.append('数字人尚未配置有效的 App ID 与 Secret Key')
                if not runtime_ready:
                    detail = (fv_status.get('reason') or '').strip()
                    unavailable_reasons.append(f'数字人服务端合成环境未就绪（{detail}）' if detail else '数字人服务端合成环境未就绪')
        lanshu_mode = lanshu_engine_mode()
        word_align_ok = pixel_word_align_ready()
        director_ok = llm_director_ready(app)
        client_timeline_status = _inspect_user_timeline_client_status(db, user)
        client_timeline_node = client_timeline_status.get('client_info')
        rt_setup = video_runtime_status(app.state.data_dir, include_logs=(user.role == 'admin'))
        if user.role != 'admin':
            rt_setup = {**rt_setup, 'error': None}
        from scripts.markmap_runtime import markmap_environment_diagnostics
        mm_env = markmap_environment_diagnostics()
        user_persona = _resolve_owner_persona_for_draft(db, user, None)
        chanjing_preview_url = str(chanjing_audio_cfg.get('voice_preview_url') or '').strip() if chanjing_audio_enabled else ''
        if chanjing_preview_url:
            prewarm_chanjing_preview_async(app.state.data_dir, chanjing_preview_url)
        return {
            'enabled': enabled,
            'unavailable_reasons': unavailable_reasons,
            'using_system_media': user.role != 'admin',
            'lanshu_engine': lanshu_mode,
            'markmap_ready': markmap_env_ok,
            'markmap_env': mm_env,
            'custom_audio_available': True,
            'owner_persona': user_persona,
            'flat_ready': flat_env_ok,
            'jaycen_ready': jaycen_env_ok,
            'llm_director_ready': director_ok,
            'pixel_word_align_ready': word_align_ok,
            'client_timeline_node': client_timeline_node,
            'client_timeline_status': {
                'online': bool(client_timeline_status['online']),
                'reason': client_timeline_status['reason'],
                'paired_count': client_timeline_status['paired_count'],
                'offline_node_names': client_timeline_status['offline_node_names'],
                'node_name': client_timeline_status['node_name'],
                'message': client_timeline_status['message'],
            },
            'runtime_setup': rt_setup,
            'diagnostics': {
                'minimax_ready': minimax_enabled,
                'chanjing_audio_ready': chanjing_audio_enabled,
                'pixel_enabled': bool(saved.get('enabled')),
                'audio_backend': audio_backend_name(),
                'pixkit_ready': pixkit_ok,
                'jaycen_ready': jaycen_env_ok,
                'python_ready': py_ok,
                'pixel_ready': pixel,
                'lanshu_ready': lanshu,
                'markmap_ready': markmap,
                'flat_ready': flat,
                'lanshu_engine': lanshu_mode,
                'lanshu_hyperframes_ready': lanshu_mode == 'hyperframes',
                'markmap_engine_ready': markmap_env_ok,
                'flat_engine_ready': flat_env_ok,
                'pixel_word_align_ready': word_align_ok,
                'llm_director_ready': director_ok,
                'frame_enabled': frame_on,
                'frame_credentials_ready': bool(frame_credentials),
                'frame_runtime_mode': fv_status.get('mode', 'none') if runtime_ready else 'none',
                'frame_ready': frame_ready,
            },
            'schemes': schemes,
            'framevideo_runtime_ready': frame_ready,
            'chanjing_agent_runtime_ready': agent_ready,
            'transition_available': bool(local and frame_on and frame_credentials and transition_runtime_ready()),
            'image_cover_enabled': bool(cover_settings(db).get('enabled')),
            'narration_speed': NARRATION_SPEED,
            'personal_avatar': person_binding(
                db, user, frame_credentials, allow_system_fallback=(chanjing_cred_source == 'system'),
            ) if frame_on else None,
            'chanjing_credential_source': chanjing_cred_source,
            'personal_voice': None,
            'minimax_available': minimax_enabled,
            'minimax_credential_source': minimax_cred_source,
            'chanjing_audio_available': chanjing_audio_enabled,
            'chanjing_audio_credential_source': chanjing_audio_source,
            'chanjing_audio_voice_bound': bool(chanjing_audio_cfg.get('personal_voice_bound')) if chanjing_audio_enabled else False,
            'chanjing_audio_voice_id': str(chanjing_audio_cfg.get('voice_id') or '').strip() if chanjing_audio_enabled else '',
            'chanjing_audio_voice_name': str(chanjing_audio_cfg.get('voice_name') or '').strip() if chanjing_audio_enabled else '',
            'chanjing_audio_voice_source': (1 if int(chanjing_audio_cfg.get('voice_source') or 0) == 1 else 0) if chanjing_audio_enabled else 0,
            'chanjing_audio_voice_preview_url': str(chanjing_audio_cfg.get('voice_preview_url') or '').strip() if chanjing_audio_enabled else '',
            'chanjing_audio_voice_tts_supported': (
                not (str(chanjing_audio_cfg.get('voice_id') or '').strip() and int(chanjing_audio_cfg.get('voice_source') or 0) == 1)
            ) if chanjing_audio_enabled else False,
            'minimax_voice_configured': bool(minimax_voice_id),
            'minimax_voice_name': minimax_voice_name,
            'minimax_voice_record_id': minimax_voice_record_id,
            'minimax_voices': [
                {
                    'id': v['id'],
                    'voice_id': v['voice_id'],
                    'voice_name': v['voice_name'],
                    'is_default': bool(v.get('is_default')),
                }
                for v in user_voices
            ],
            'minimax_model': (minimax_cfg.get('model') or minimax_tts.DEFAULT_MODEL) if minimax_enabled else '',
            'audio_warnings': _recent_audio_provider_warnings(db, user, minimax_cred_source, chanjing_audio_source),
            'clone_available': False,
            'clone_unavailable_reason': None,
            'reference_configured': False,
        }

    @app.get('/api/assets/pixel/runtime-status')
    def get_runtime_status(user=Depends(current)):
        from scripts.style_demos import demos_status
        status_data = video_runtime_status(app.state.data_dir, include_logs=(user.role == 'admin'))
        if user.role != 'admin':
            status_data = {**status_data, 'error': None}
        return {
            **status_data,
            'llm_director_ready': llm_director_ready(app),
            'demos': demos_status(app.state.data_dir),
        }

    @app.post('/api/assets/pixel/runtime-install', status_code=202)
    def trigger_runtime_install(user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        started = ensure_full_video_runtime_async(app.state.data_dir, force=True)
        audit(db, user, '触发补齐视频完全体运行环境', 'video-runtime')
        db.commit()
        return {**video_runtime_status(app.state.data_dir, include_logs=True), 'started': started}

    @app.post('/api/assets/pixel/demos/refresh', status_code=202)
    def refresh_style_demos(user=Depends(current), db=Depends(get_db)):
        from scripts.style_demos import demos_status, ensure_all_style_demos_async
        admin_only(user)
        started = ensure_all_style_demos_async(app.state.data_dir, skill_dir=skill_dir(), force=True)
        audit(db, user, '触发更新视频风格 Demo', 'video-style-demos')
        db.commit()
        return {**demos_status(app.state.data_dir), 'started': started}

    @app.get('/api/assets/pixel/public-avatars')
    def public_avatars(user=Depends(current), db=Depends(get_db)):
        from .integrations.chanjing import ChanjingClient, ChanjingError

        if not has_feature(db, user, 'assets'):
            raise HTTPException(403, '无权访问待发布任务')
        _, credentials, cred_source = effective_chanjing_settings(db, user, app.state.secrets)
        if cred_source == 'none' or not credentials:
            raise HTTPException(409, '请先在「个人配置 → 禅境数字人」配置凭证或联系管理员启用数字人')
        db.commit()
        try:
            with ChanjingClient(*credentials) as client:
                return client.transition_people()
        except ChanjingError:
            raise HTTPException(502, '暂时无法读取公共数字人形象，请稍后重试') from None

    @app.post('/api/assets/pixel/chanjing-audition')
    def audition_chanjing_voice(data: dict, user=Depends(current), db=Depends(get_db)):
        from .integrations.chanjing import ChanjingClient, ChanjingError

        if not has_feature(db, user, 'assets'):
            raise HTTPException(403, '无权访问待发布任务')
        voice_kind = str((data or {}).get('voice') or 'chanjing').strip()
        if voice_kind not in CHANJING_AUDIO_VOICES:
            raise HTTPException(422, '不支持的禅境音色类型')
        cj_cfg, cj_creds, cj_src = effective_chanjing_audio_settings(db, user, app.state.secrets)
        if cj_src == 'none' or not cj_creds:
            raise HTTPException(409, '尚未开通禅境音频，请先在禅境数字人页面测试开通')
        cached_url = str(cj_cfg.get('voice_preview_url') or '').strip()
        bound_id = str(cj_cfg.get('voice_id') or '').strip()
        bound_name = str(cj_cfg.get('voice_name') or '').strip()
        bound_source = 1 if int(cj_cfg.get('voice_source') or 0) == 1 else 0
        db.commit()
        if voice_kind == 'chanjing' and cached_url:
            return {'preview_url': cached_url, 'voice_name': bound_name or '禅境音色'}
        try:
            with ChanjingClient(*cj_creds) as client:
                if voice_kind == 'chanjing' and bound_id:
                    if bound_id.startswith('C-'):
                        item = official_voice(client, bound_id, source=bound_source)
                        raw_url = str(item.get('audio_path') or item.get('audition') or item.get('preview_url') or '').strip()
                        if raw_url:
                            return {'preview_url': client._verify_url(raw_url), 'voice_name': bound_name or item.get('name') or bound_id}
                    common = client.list_common_voices()
                    hit = next((v for v in common if v.get('id') == bound_id and v.get('preview_url')), None)
                    if hit:
                        return {'preview_url': hit['preview_url'], 'voice_name': hit.get('name') or bound_name or bound_id}
                common = client.list_common_voices()
                want_gender = 'male' if voice_kind == 'chanjing_male' else ('female' if voice_kind == 'chanjing_female' else '')
                matched = next(
                    (v for v in common if v.get('preview_url') and (not want_gender or v.get('gender') == want_gender) and 'zh' in str(v.get('lang') or 'zh').lower()),
                    None,
                ) or next(
                    (v for v in common if v.get('preview_url') and (not want_gender or v.get('gender') == want_gender)),
                    None,
                ) or next((v for v in common if v.get('preview_url')), None)
                if matched:
                    return {'preview_url': matched['preview_url'], 'voice_name': matched.get('name') or '禅境公共音色'}
        except ChanjingError:
            raise HTTPException(502, '暂时无法获取禅境试听音频，请稍后重试') from None
        raise HTTPException(404, '当前音色暂无试听样例')

    def style_demo_file(scheme, variant):
        if variant not in STYLES.get(scheme, {}):
            return None
        path = app.state.data_dir / 'video-style-demos' / scheme / f'{variant}.mp4'
        if not path.is_file():
            return None
        if auto_demo_enabled():
            from scripts.style_demos import is_demo_fresh
            if not is_demo_fresh(app.state.data_dir, scheme, variant):
                return None
        return path

    @app.get('/api/assets/pixel/demos/{scheme}/{variant}')
    def style_demo(scheme: str, variant: str, user=Depends(current), db=Depends(get_db)):
        path = style_demo_file(scheme, variant)
        if path is None and auto_demo_enabled() and scheme in ('pixel', 'lanshu', 'markmap', 'flat') and variant in STYLES.get(scheme, {}):
            db.commit()
            try:
                from scripts.style_demos import ensure_style_demo
                path = ensure_style_demo(app.state.data_dir, scheme, variant, skill_dir=skill_dir())
            except Exception as exc:
                LOG.warning('Auto-generating style demo %s/%s failed: %s', scheme, variant, exc)
                path = None
        if path is None:
            raise HTTPException(404, '当前风格暂无 Demo')
        db.commit()
        return FileResponse(
            path,
            media_type='video/mp4',
            headers={'Cache-Control': 'public, max-age=86400'} if auto_demo_enabled() else None,
        )

    @app.get('/api/assets/pixel/demos/{scheme}/{variant}/poster')
    def style_demo_poster(scheme: str, variant: str, user=Depends(current), db=Depends(get_db)):
        path = style_demo_file(scheme, variant)
        if path is None and auto_demo_enabled() and scheme in ('pixel', 'lanshu', 'markmap', 'flat') and variant in STYLES.get(scheme, {}):
            db.commit()
            try:
                from scripts.style_demos import ensure_style_demo
                path = ensure_style_demo(app.state.data_dir, scheme, variant, skill_dir=skill_dir())
            except Exception as exc:
                LOG.warning('Auto-generating style demo %s/%s for poster failed: %s', scheme, variant, exc)
                path = None
        if path is None:
            raise HTTPException(404, '当前风格暂无 Demo 封面')
        from scripts.style_demos import ensure_style_demo_poster
        poster_path = ensure_style_demo_poster(app.state.data_dir, scheme, variant, mp4_path=path)
        if poster_path is None or not poster_path.is_file():
            raise HTTPException(404, '当前风格封面生成失败')
        db.commit()
        return FileResponse(
            poster_path,
            media_type='image/jpeg',
            headers={'Cache-Control': 'public, max-age=86400'},
        )

    @app.get('/api/assets/pixel')
    def status(draft_id: str, version: int, user=Depends(current), db=Depends(get_db)):
        from .integrations.writing_skills import prepare_tts_pronunciation
        from .local_workshop.media_tree import summarize_draft_tree
        from .writing import spoken_length
        draft = draft_for(db, user, draft_id, version)
        body_text = str((draft.payload or {}).get('body') or '')
        script_chars = spoken_length(body_text)
        estimated_duration_sec = max(15, round(script_chars / 4.2)) if script_chars > 0 else 0
        calibration = prepare_tts_pronunciation(body_text)
        tree_summary = summarize_draft_tree(db, draft_id, version, 'video')
        row = current_job(db, draft_id, version)
        if not row:
            return {
                'job': None,
                'versions': [],
                'tree_summary': tree_summary,
                'script_chars': script_chars,
                'estimated_duration_sec': estimated_duration_sec,
                'pronunciation_calibration': calibration,
            }
        job = job_view(row, db=db, viewer=user, app=app)
        if row.payload['status'] == 'attached' and not package_assets(db, app, user, draft, row):
            job = {**job, 'status': 'failed', 'error': '已关联媒体已被删除，可以重新生成'}
        previous = db.scalar(jobs().where(
            Record.id != row.id, Record.payload['draft_id'].as_string() == draft_id,
            Record.payload['version'].as_integer() == version,
            Record.payload['status'].as_string().in_(('ready', 'attached')),
        ).order_by(Record.created_at.desc(), Record.id.desc()).limit(1))
        completed_rows = list(db.scalars(jobs().where(
            Record.payload['draft_id'].as_string() == draft_id,
            Record.payload['version'].as_integer() == version,
            Record.payload['status'].as_string().in_(('ready', 'attached')),
        ).order_by(Record.created_at.desc(), Record.id.desc()).limit(20)))
        completed_rows.reverse()
        versions = []
        for idx, vrow in enumerate(completed_rows, start=1):
            if (job_root(app, vrow.id) / 'video.mp4').is_file():
                v_view = job_view(vrow, viewer=user, app=app)
                v_view['version_index'] = idx
                versions.append(v_view)
        return {
            'job': job,
            'versions': versions,
            'tree_summary': tree_summary,
            'script_chars': script_chars,
            'estimated_duration_sec': estimated_duration_sec,
            'pronunciation_calibration': calibration,
            **({'previous': job_view(previous, app=app)} if previous else {}),
        }

    @app.post('/api/assets/pixel/markmap-outline-preview')
    def preview_markmap_outline(data: dict, user=Depends(current), db=Depends(get_db)):
        draft_id = str((data or {}).get('draft_id') or '').strip()
        try:
            ver = int((data or {}).get('version') or 0)
        except (TypeError, ValueError):
            raise HTTPException(422, '稿件版本号无效')
        if not draft_id or ver <= 0:
            raise HTTPException(422, '缺少 draft_id 或 version')
        draft = draft_for(db, user, draft_id, ver)
        prompt_text = str((data or {}).get('prompt') or '').strip()[:600]
        owner_persona = _resolve_owner_persona_for_draft(db, user, draft)
        title = str(draft.payload.get('title') or '').strip()
        body = str(draft.payload.get('body') or '').strip()
        db.commit()
        if not llm_director_ready(app):
            raise HTTPException(409, '请先配置文字模型，无法自动提炼导图大纲')
        source = 'ai_markmap_outline'
        outline_md = direct_markmap_outline(
            app, title=title, body=body, captions=[], prompt=prompt_text, owner_persona=owner_persona,
        )
        if not outline_md:
            raise HTTPException(502, 'AI 导演提炼思维导图大纲失败，请稍后重试或检查模型配置')
        content_lines = [ln for ln in outline_md.splitlines() if ln.startswith(('#', '-', '  -'))]
        chapter_count = sum(1 for ln in content_lines if ln.startswith('## '))
        return {
            'outline_md': outline_md,
            'source': source,
            'node_count': len(content_lines),
            'chapter_count': chapter_count,
            'two_sided': 'layout: two-sided' in outline_md,
        }

    @app.post('/api/assets/pixel', status_code=202)
    def enqueue(draft_id: str = Form(...), version: int = Form(...),
                voice: Literal['male', 'female', 'clone', 'minimax', 'chanjing_self', 'chanjing', 'chanjing_male', 'chanjing_female', 'custom_audio'] = Form(...),
                reference_audio: UploadFile | None = File(None), reference_text: str = Form(''),
                authorized: bool = Form(False), use_saved_reference: bool = Form(False),
                voice_record_id: str = Form('', max_length=120),
                custom_audio: UploadFile | None = File(None),
                custom_srt: UploadFile | None = File(None),
                use_draft_script: bool = Form(True),
                markmap_style: Literal['clean', 'rich'] = Form('clean'),
                markmap_badge_enabled: bool = Form(False),
                markmap_badge_org: str = Form('', max_length=40),
                markmap_badge_license: str = Form('', max_length=48),
                custom_outline_md: str = Form('', max_length=20000),
                scheme: Literal['pixel', 'lanshu', 'markmap', 'flat', 'framevideo'] = Form('pixel'), variant: str = Form('', max_length=50),
                aspect_ratio: str = Form('', max_length=16),
                quality: Literal['ai', 'refined'] = Form('ai'),
                prompt: str = Form('', max_length=600), replace_job_id: str = Form('', max_length=100),
                transition_person: Literal['none', 'public', 'self'] = Form('none'),
                transition_gender: Literal['male', 'female'] | None = Form(None),
                public_avatar_id: str = Form('', max_length=128), framevideo_self: bool = Form(False),
                cover_ratios: str | None = Form(None),
                render_mode: Literal['auto', 'cloud_only'] | None = Form(None),
                packaging_mode: Literal['classic', 'enhanced'] = Form('enhanced'),
                enable_keypoint_callouts: bool = Form(True),
                enable_loudnorm_lufs16: bool = Form(True),
                enable_contact_sheet_9: bool = Form(True),
                accent_color: str = Form('#226448', max_length=16),
                user=Depends(current), db=Depends(get_db)):
        draft = draft_for(db, user, draft_id, version, write=True)
        existing = current_job(db, draft_id, version)
        if existing and (existing.payload.get('recovering')
                         or (existing.payload['status'] == 'failed' and completed_cloud_video(existing.payload))):
            if existing.payload['status'] in RUNNING | {'queued'}:
                return job_view(existing, db=db)
            if existing.payload['status'] == 'failed':
                raise HTTPException(409, '数字人已生成视频，请先恢复现有任务')
        saved = settings(db)
        minimax_cfg, minimax_cred_source = effective_minimax_settings(db, user, app.state.secrets)
        chanjing_audio_cfg, chanjing_audio_creds, chanjing_audio_source = effective_chanjing_audio_settings(
            db, user, app.state.secrets,
        )
        chanjing_audio_enabled = bool(chanjing_audio_source != 'none' and chanjing_audio_creds)
        using_chanjing_voice = voice in CHANJING_AUDIO_VOICES
        using_custom_audio = voice == 'custom_audio'
        variant = variant or next(iter(STYLES[scheme]))
        framevideo = scheme == 'framevideo'
        if variant not in STYLES[scheme]:
            raise HTTPException(422, '请选择当前方案支持的风格')
        if voice in ('clone', 'chanjing_self'):
            raise HTTPException(422, '本地音色克隆与独立数字人音色已下线，请统一使用「音频配置」「禅境音频」或「自录配音」')
        if using_custom_audio:
            if framevideo:
                raise HTTPException(422, '自录配音（MP3/SRT）适用于动画与思维导图方案，数字人口播请改选 MiniMax 或禅境音频')
            if not custom_audio:
                raise HTTPException(422, '请上传真人配音文件（支持 MP3、WAV、M4A、AAC、FLAC）')
        elif using_chanjing_voice:
            if not chanjing_audio_enabled:
                if user.role == 'admin':
                    raise HTTPException(409, '请先在「系统设置 → 数字人」启用配置并通过 API 测试确认有可用禅境音色')
                raise HTTPException(409, '请先在「个人配置 → 禅境数字人」启用并通过连通性测试，或联系管理员在「系统设置 → 数字人」测试开通禅境音频')
            if (
                voice == 'chanjing'
                and not framevideo
                and str(chanjing_audio_cfg.get('voice_id') or '').strip()
                and int(chanjing_audio_cfg.get('voice_source') or 0) == 1
            ):
                vlabel = str(chanjing_audio_cfg.get('voice_name') or chanjing_audio_cfg.get('voice_id') or '主站音色').strip()
                loc = '「系统设置 → 数字人」' if user.role == 'admin' else '「个人配置 → 禅境数字人」'
                raise HTTPException(
                    409,
                    f'当前绑定的禅境声音「{vlabel}」为蝉镜主站个人音色（source=1），蝉镜开放平台独立语音合成接口（/create_audio_task）不支持调用主站音色，仅可用于「数字人口播」方案。用于动画方案请改选「禅境公共男声 / 女声」，或在{loc}上传录音克隆 OpenAPI 定制音色。',
                )
        elif minimax_cred_source == 'none':
            if user.role == 'admin':
                raise HTTPException(409, '请管理员先在「系统设置 → 音频配置」启用并配置音频服务')
            raise HTTPException(409, '请先在「个人配置 → 声音克隆」配置你的个人音频 API Key，或联系管理员启用平台音频服务')
        if framevideo:
            agent = variant == 'agent'
            _, f_creds, f_source = effective_chanjing_settings(db, user, app.state.secrets, agent=agent)
            has_presenter_client = bool(
                render_mode != 'cloud_only'
                and _find_online_timeline_client_info(db, user, required_op='media.presenter_package')
            )
            if f_source == 'none' or not f_creds or (not framevideo_runtime_ready() and not has_presenter_client):
                raise HTTPException(409, '请先在「个人配置 → 禅境数字人」或「系统设置 → 数字人」启用凭证并检查渲染环境')
            if not transition_runtime_ready() and not has_presenter_client:
                raise HTTPException(409, '请管理员检查 FFmpeg 运行环境后再将音频接入数字人')
        transition = transition_person != 'none'
        if transition and framevideo:
            raise HTTPException(422, '数字人转场适用于动画方案，当前口播方案已使用数字人')
        if transition and not transition_runtime_ready():
            raise HTTPException(409, '请管理员检查 FFmpeg 运行环境后再使用数字人转场')
        if framevideo_self and (not framevideo or variant != 'presenter'):
            raise HTTPException(422, '本人形象请使用数字人方案')
        person_id = None
        personal_voice = None
        if transition or framevideo_self:
            _, credentials, c_source = effective_chanjing_settings(db, user, app.state.secrets)
            if c_source == 'none' or not credentials:
                raise HTTPException(409, '请先在「个人配置 → 禅境数字人」或「系统设置 → 数字人」启用并保存凭证')
            if transition_person == 'self' or framevideo_self:
                binding = person_binding(db, user, credentials, allow_system_fallback=(c_source == 'system'))
                if not binding:
                    raise HTTPException(409, '请先在「个人配置 → 禅境数字人」或系统设置中绑定审核通过的本人数字人形象')
                person_id = binding['id']
        if voice != 'minimax' and (reference_audio or reference_text or authorized or use_saved_reference or voice_record_id):
            raise HTTPException(422, '当前配音模式不需要上传参考音频')
        allow_transition_gender = (
            (transition_person == 'public' and voice in ('minimax', 'chanjing'))
            or (framevideo and not framevideo_self and voice in ('minimax', 'chanjing'))
        )
        if transition_gender and not allow_transition_gender:
            raise HTTPException(422, '公共数字人形象性别仅用于搭配克隆或禅境自定义配音')
        allow_public_avatar = transition_person == 'public' or (framevideo and not framevideo_self)
        if public_avatar_id and not allow_public_avatar:
            raise HTTPException(422, '所选形象仅适用于公共数字人')
        requested_covers = normalize_cover_ratios(cover_ratios)
        if scheme == 'lanshu' and (not saved.get('enabled') or not lanshu_runtime_ready()):
            raise HTTPException(409, LANSHU_UNAVAILABLE)
        if scheme == 'markmap' and (not saved.get('enabled') or not markmap_runtime_ready()):
            raise HTTPException(409, MARKMAP_UNAVAILABLE)
        if scheme == 'flat' and (not saved.get('enabled') or not flat_runtime_ready()):
            raise HTTPException(409, FLAT_UNAVAILABLE)
        if scheme == 'pixel' and (not saved.get('enabled') or not jaycen_pixel_ready()):
            raise HTTPException(409, '像素风 Jaycen v5 完整运行环境未就绪（严禁降级渲染），请管理员检查运行环境')
        body = (draft.payload.get('body') or '').strip()
        if not body or len(body) > MAX_SHORT_VIDEO_BODY_CHARS:
            raise HTTPException(422, f'请输入 1 至 {MAX_SHORT_VIDEO_BODY_CHARS} 字的短视频正文')
        prompt = prompt.strip()
        options = render_options(prompt)
        effective_aspect = normalize_aspect_ratio(scheme, aspect_ratio or options.get('aspect_ratio'))
        effective_quality = normalize_quality(quality)
        if framevideo:
            if prompt and (not options or options.keys() - {'tone', 'cover', 'large_captions'}):
                raise HTTPException(422, '数字人支持暖色、冷色、大字幕和自定义封面文案')
        if framevideo or transition:
            blocked = db.scalar(jobs().where(
                Record.payload['draft_id'].as_string() == draft_id,
                Record.payload['version'].as_integer() == version,
                Record.payload['status'].as_string() == 'failed',
                Record.payload['cloud_pending'].as_string().is_not(None),
            ).limit(1))
            if blocked:
                remote_id = blocked.payload.get('cloud_task_id')
                suffix = f'（任务 {remote_id}）' if remote_id else ''
                raise HTTPException(409, f'上一笔数字人任务状态待核对{suffix}，请管理员先核对，避免重复扣费')
        if replace_job_id:
            if existing and existing.payload.get('replace_job_id') == replace_job_id and existing.payload['status'] != 'failed':
                return job_view(existing, db=db)
            if not existing or existing.id != replace_job_id:
                raise HTTPException(409, '生成记录已更新，请刷新后重试')
            if existing.payload['status'] in RUNNING | {'queued'}:
                raise HTTPException(409, '当前视频仍在生成')
        elif existing and existing.payload['status'] != 'failed':
            if existing.payload['status'] != 'attached' or package_assets(db, app, user, draft, existing):
                return job_view(existing, db=db)
            finish(existing, 'failed', '已关联媒体已被删除')
        explicit_render_mode = render_mode
        effective_render_mode: Literal['auto', 'cloud_only'] = render_mode or 'auto'
        if db.scalar(jobs().where(
            Record.payload['status'].as_string() == 'queued',
            Record.payload['requested_by'].as_string() == user.id,
        ).limit(20).offset(19)):
            raise HTTPException(409, '当前账号视频生成任务较多，请稍后再试')
        timeline_client_info = None
        if scheme in ('flat', 'markmap', 'lanshu', 'pixel') and effective_render_mode != 'cloud_only':
            req_op = 'render.pixel_video' if scheme == 'pixel' else 'render.timeline_video'
            client_status = _inspect_user_timeline_client_status(db, user, required_op=req_op)
            if explicit_render_mode == 'auto' and not client_status['online']:
                raise HTTPException(409, client_status['message'])
            timeline_client_info = client_status.get('client_info')
        key = uid()
        work = job_root(app, key)
        payload = {'draft_id': draft_id, 'version': version, 'voice': voice, 'requested_by': user.id,
                   'status': 'queued', 'progress': 0, 'scheme': scheme, 'variant': variant,
                   'aspect_ratio': effective_aspect, 'quality': effective_quality,
                   'render_mode': effective_render_mode,
                   'prompt': prompt, 'saved_voice': use_saved_reference, 'cover_ratios': requested_covers}
        if timeline_client_info:
            payload['prefer_client_lane'] = True
        if framevideo or transition:
            from .local_workshop.presenter_pipeline import normalize_enhance_options, normalize_packaging_mode

            norm_pmode = normalize_packaging_mode(packaging_mode)
            payload['packaging_mode'] = norm_pmode
            payload['active_variant'] = norm_pmode
            payload['enhance_options'] = normalize_enhance_options(
                norm_pmode,
                keypoint_callouts=enable_keypoint_callouts,
                loudnorm_lufs16=enable_loudnorm_lufs16,
                contact_sheet_9=enable_contact_sheet_9,
            )
            if accent_color.strip():
                payload['accent_color'] = accent_color.strip()[:16]
            if render_mode != 'cloud_only' and _find_online_timeline_client_info(db, user, required_op='media.presenter_package'):
                payload['prefer_client_lane'] = True
        if transition:
            payload['transition_person'] = transition_person
        if allow_transition_gender:
            payload['transition_gender'] = transition_gender or 'male'
        if public_avatar_id:
            payload['public_avatar_id'] = public_avatar_id
        if framevideo_self:
            payload['framevideo_self'] = True
        if person_id:
            payload['personal_avatar_id'] = person_id
        if personal_voice:
            payload['personal_voice_id'] = personal_voice['id']
            payload['personal_voice_name'] = personal_voice['name']
            payload['personal_voice_source'] = personal_voice.get('source', 1)
        if replace_job_id:
            payload['replace_job_id'] = replace_job_id
        if use_saved_reference and (voice not in ('clone', 'minimax') or reference_audio or reference_text):
            raise HTTPException(422, '请选择一种参考音频来源')
        if using_chanjing_voice:
            payload['chanjing_audio_credential_scope'] = chanjing_audio_source
            if voice == 'chanjing':
                cj_vid = str(chanjing_audio_cfg.get('voice_id') or '').strip()
                cj_vname = str(chanjing_audio_cfg.get('voice_name') or '').strip()
                cj_vsrc = 1 if int(chanjing_audio_cfg.get('voice_source') or 0) == 1 else 0
                if cj_vid:
                    payload['chanjing_voice_id'] = cj_vid
                    payload['chanjing_voice_name'] = cj_vname or cj_vid
                    payload['chanjing_voice_source'] = cj_vsrc
                else:
                    payload['chanjing_voice_name'] = '禅境默认公共音色'
            else:
                payload['chanjing_voice_name'] = '禅境公共男声' if voice == 'chanjing_male' else '禅境公共女声'
        elif not using_custom_audio:
            payload['minimax_credential_scope'] = minimax_cred_source
        if scheme == 'markmap':
            payload['markmap_style'] = markmap_style
            payload['markmap_badge_enabled'] = bool(markmap_badge_enabled)
            if markmap_badge_org.strip():
                payload['markmap_badge_org'] = markmap_badge_org.strip()[:28]
            if markmap_badge_license.strip():
                payload['markmap_badge_license'] = markmap_badge_license.strip()[:36]
        if using_custom_audio:
            payload['use_draft_script'] = bool(use_draft_script)
        clip = b''
        custom_audio_bytes = b''
        custom_srt_bytes = b''
        clean_custom_outline = ''
        if using_custom_audio:
            ca_ext = Path(custom_audio.filename or '').suffix.lower()
            if ca_ext not in CUSTOM_AUDIO_EXTS:
                raise HTTPException(422, '自录配音支持 MP3、WAV、M4A、AAC、FLAC 格式')
            custom_audio_bytes = custom_audio.file.read(CUSTOM_AUDIO_LIMIT + 1)
            if not 0 < len(custom_audio_bytes) <= CUSTOM_AUDIO_LIMIT:
                raise HTTPException(422, '自录配音文件须大于 0 且不超过 200 MB')
            payload['custom_audio_file'] = 'custom-audio' + ca_ext
            payload['custom_audio_name'] = Path(custom_audio.filename or ('custom-audio' + ca_ext)).name[:80]
            if custom_srt is not None and (custom_srt.filename or ''):
                srt_ext = Path(custom_srt.filename or '').suffix.lower()
                if srt_ext != '.srt':
                    raise HTTPException(422, '配套字幕仅支持 .srt 文件')
                custom_srt_bytes = custom_srt.file.read(CUSTOM_SRT_LIMIT + 1)
                if not 0 < len(custom_srt_bytes) <= CUSTOM_SRT_LIMIT:
                    raise HTTPException(422, 'SRT 字幕文件须大于 0 且不超过 2 MB')
                payload['custom_srt_file'] = 'custom-subtitles.srt'
                payload['custom_srt_name'] = Path(custom_srt.filename or 'custom-subtitles.srt').name[:80]
        if scheme == 'markmap' and custom_outline_md.strip():
            from scripts.markmap_runtime import sanitize_outline_md
            clean_custom_outline = sanitize_outline_md(custom_outline_md, fallback_title=str(draft.payload.get('title') or ''))
            payload['custom_outline_provided'] = True
        if voice == 'minimax':
            if use_saved_reference:
                chosen_voice = resolve_voice_for_user(db, user, voice_record_id)
                if not chosen_voice:
                    if user.role == 'admin':
                        raise HTTPException(409, '尚未配置克隆音色，请先在「系统设置 → 音频配置」克隆并保存音色，或选择临时上传参考音频')
                    raise HTTPException(409, '你尚未配置个人克隆声音，请先在「个人配置 → 声音克隆」完成声音克隆，或选择临时上传参考音频')
                voice_scope = chosen_voice.get('credential_scope') or minimax_cred_source
                voice_cfg = resolve_job_minimax_config(db, user.id, voice_scope, app.state.secrets)
                if not minimax_tts.minimax_ready(voice_cfg, app.state.secrets):
                    if voice_scope == 'personal':
                        raise HTTPException(409, '该音色绑定了你的个人音频 API Key，请先在「个人配置 → 声音克隆」确认个人音频已启用且密钥有效')
                    raise HTTPException(409, '该音色绑定的平台音频服务已停用，请在「个人配置 → 声音克隆」重新克隆或联系管理员开启')
                payload['minimax_voice_id'] = chosen_voice['voice_id']
                payload['minimax_voice_name'] = chosen_voice['voice_name']
                payload['minimax_voice_record_id'] = chosen_voice['id']
                payload['minimax_credential_scope'] = voice_scope
            else:
                if not reference_audio or not authorized:
                    raise HTTPException(422, '请上传有权使用的参考音频并确认授权，或选择已配置的个人克隆声音')
                extension = Path(reference_audio.filename or '').suffix.lower()
                if extension not in minimax_tts.CLONE_MIME_TYPES:
                    raise HTTPException(422, '参考音频支持 MP3、M4A、WAV')
                clip = reference_audio.file.read(minimax_tts.CLONE_AUDIO_LIMIT + 1)
                if not 0 < len(clip) <= minimax_tts.CLONE_AUDIO_LIMIT:
                    raise HTTPException(422, '参考音频须大于 0 且不超过 20 MB')
                payload['reference_file'] = 'reference' + extension
        if ('reference_file' in payload) or ('custom_audio_file' in payload) or clean_custom_outline:
            work.mkdir(parents=True, exist_ok=True, mode=0o700)
            try:
                if 'reference_file' in payload:
                    (work / payload['reference_file']).write_bytes(clip)
                if 'custom_audio_file' in payload:
                    (work / payload['custom_audio_file']).write_bytes(custom_audio_bytes)
                if 'custom_srt_file' in payload and custom_srt_bytes:
                    (work / payload['custom_srt_file']).write_bytes(custom_srt_bytes)
                if clean_custom_outline:
                    (work / 'markmap_outline.md').write_text(clean_custom_outline, encoding='utf-8')
            except OSError:
                shutil.rmtree(work, ignore_errors=True)
                raise
        credits_svc = getattr(app.state, 'credits', None)
        if credits_svc is not None:
            video_action_key = 'biz_digital_human_video' if framevideo else 'biz_video_generate'
            is_personal_ch = (
                (f_source == 'personal')
                if framevideo
                else (chanjing_audio_source == 'personal' if using_chanjing_voice else minimax_cred_source == 'personal')
            )
            hold = credits_svc.reserve_credits(
                user_id=user.id,
                user_role=user.role,
                team_id=user.team_id,
                action_key=video_action_key,
                ref_kind='video_job',
                ref_id=key,
                channel_mode='personal_credential' if is_personal_ch else 'platform_official',
            )
            payload['credits_op_id'] = hold.op_id
        row = Record(id=key, kind=KIND, owner_id=draft.owner_id, ip_id=draft.ip_id, payload=payload)
        db.add(row)
        db.flush()
        if prompt or replace_job_id:
            from .customer_corrections import record_customer_correction, resolve_skill_label
            prev_p = dict(existing.payload or {}) if (replace_job_id and existing) else {}
            v_changes = []
            if prompt:
                v_changes.append({'field': '画面要求提示词', 'before': str(prev_p.get('prompt') or '（默认画面编排）'), 'after': prompt, 'force': True})
            if replace_job_id and prev_p:
                if prev_p.get('scheme') != scheme or prev_p.get('variant') != variant:
                    v_changes.append({
                        'field': '视频动画方案',
                        'before': f"{prev_p.get('scheme')}/{prev_p.get('variant')}",
                        'after': f'{scheme}/{variant}',
                    })
                if prev_p.get('voice') != voice:
                    v_changes.append({'field': '配音方案', 'before': str(prev_p.get('voice') or ''), 'after': str(voice)})
                if not v_changes:
                    v_changes.append({'field': '重新生成视频', 'before': f'旧任务 {replace_job_id[:8]}', 'after': f'{scheme}/{variant} · {effective_aspect}', 'force': True})
            record_customer_correction(
                db,
                user,
                module='video_media',
                skill_id=scheme,
                skill_name=resolve_skill_label(scheme),
                target_id=draft_id,
                target_title=str((draft.payload or {}).get('title') or '未命名短视频'),
                target_page='assets',
                action_label='重新生成并调整视频参数' if replace_job_id else '自定义画面要求生成视频',
                summary=(
                    f'重新改造了「{resolve_skill_label(scheme)}」视频参数'
                    if replace_job_id
                    else f'在「{resolve_skill_label(scheme)}」中添加了自定义画面要求：{prompt[:60]}'
                ),
                changes=v_changes,
                ip_id=draft.ip_id,
            )
        audit(db, user, '重新生成视频' if replace_job_id else '提交视频生成', draft_id)
        return job_view(row, db=db)

    def require_job(key, db, user, *, write=False):
        row = db.get(Record, key)
        if not live_record(row, KIND):
            raise HTTPException(404, '生成任务不存在')
        draft = draft_for(db, user, row.payload['draft_id'], row.payload['version'], write=write)
        return row, draft

    @app.post('/api/assets/pixel/{key}/covers', status_code=202)
    def request_covers(key: str, user=Depends(current), db=Depends(get_db)):
        row, draft = require_job(key, db, user, write=True)
        head = current_job(db, draft.id, row.payload['version'])
        if (not head or head.id != key or row.payload['status'] != 'ready'
                or not files_ready(job_root(app, key), ('video.mp4',))):
            raise HTTPException(409, '请先完成视频生成，再单独生成发布封面')
        if not job_cover_ratios(row.payload):
            raise HTTPException(409, '当前任务未勾选封面比例')
        if not cover_settings(db).get('enabled'):
            raise HTTPException(409, '请管理员先启用封面生图')
        cov_units = max(1, len(job_cover_ratios(row.payload)))
        next_payload = {
            **row.payload,
            'cover_only': True,
            'reused_covers': False,
            'cover_error': None,
            'status': 'queued',
            'progress': 0,
        }
        credits_svc = getattr(app.state, 'credits', None)
        if credits_svc is not None:
            hold = credits_svc.reserve_credits(
                user_id=user.id,
                user_role=user.role,
                team_id=user.team_id,
                action_key='biz_ai_image_generate',
                ref_kind='video_cover',
                ref_id=key,
                units=cov_units,
            )
            next_payload['cover_credits_op_id'] = hold.op_id
        row.payload = next_payload
        row.updated_at = now()
        audit(db, user, '提交高清封面生成', draft.id)
        db.commit()
        return job_view(row, db=db)

    @app.post('/api/assets/pixel/{key}/cancel')
    def cancel(key: str, user=Depends(current), db=Depends(get_db)):
        """Stop a queued/running video job (job owner or admin). Frees the render lane for the next user."""
        row = db.get(Record, key)
        if not live_record(row, KIND):
            raise HTTPException(404, '生成任务不存在')
        payload = row.payload or {}
        if not (_is_admin(user) or payload.get('requested_by') == user.id):
            raise HTTPException(403, '只有任务提交人或管理员可以终止该任务')
        status_now = payload.get('status')
        if status_now not in RUNNING | {'queued'}:
            return job_view(row, db=db, viewer=user)
        by_admin = _is_admin(user) and payload.get('requested_by') != user.id
        message = '任务已被管理员终止，可重新提交生成' if by_admin else '任务已手动终止，可重新提交生成'
        work = job_root(app, key)
        owner_slot = payload.get('worker_slot')
        lease_expired = str(payload.get('lease_until') or '') < now()
        worker_gone = status_now in RUNNING and (
            lease_expired
            or not payload.get('worker_lock')
            or (_lock_file_free(_slot_lock_path(app.state.data_dir, owner_slot)) if owner_slot else False)
        )
        op_id = None
        if status_now == 'queued' or worker_gone:
            op_id = payload.get('cover_credits_op_id' if payload.get('cover_only') else 'credits_op_id')
            fail_job(row, work, message)
        else:
            row.payload = {**payload, 'cancel_requested': True, 'cancel_message': message,
                           'cancel_by': user.id}
            row.updated_at = now()
        # Also send immediate skill_plan_cancel to any active thick-client AgentCommand for this job
        try:
            from .db import AgentCommand
            from .local_workshop.service import enqueue_agent_workshop_command

            active_cmds = db.scalars(
                select(AgentCommand).where(
                    (AgentCommand.action_id.like(f'pm-timeline-{key}-%'))
                    | (AgentCommand.action_id.like(f'pm-presenter-{key}-%')),
                    AgentCommand.status.in_(('queued', 'leased')),
                )
            ).all()
            for c_row in active_cmds:
                enqueue_agent_workshop_command(
                    app,
                    db,
                    node_id=c_row.node_id,
                    action_id=f'cancel-{c_row.action_id}',
                    tool_name='skill_plan_cancel',
                    arguments={'job_id': key, 'action_id': c_row.action_id},
                )
        except Exception:
            pass
        audit(db, user, '终止视频生成任务', payload.get('draft_id') or key)
        db.commit()
        credits_svc = getattr(app.state, 'credits', None)
        if op_id and credits_svc is not None:
            try:
                credits_svc.settle_by_op_id(op_id, success=False, error_message=message)
            except Exception as exc:  # pragma: no cover - credit settlement must not block the stop action
                LOG.warning('Credit settle on cancel failed for %s: %s', key, exc)
        return job_view(row, db=db, viewer=user)

    def _do_recover_job(row, draft, user, db, *, allow_non_head: bool = False):
        payload = row.payload
        if not allow_non_head and current_job(db, draft.id, payload['version']).id != row.id:
            raise HTTPException(409, '已有更新的生成任务，请刷新后查看')
        if payload['status'] in RUNNING | {'queued', 'ready', 'attached'} and payload.get('recovering'):
            return job_view(row, db=db)
        if payload['status'] != 'failed' or not completed_cloud_video(payload):
            raise HTTPException(409, '这条任务没有可恢复的数字人成片')
        if not still_writable(db, row):
            raise HTTPException(409, '原任务已失去当前稿件的写入权限')
        work = job_root(app, row.id)
        transition = bool(payload.get('transition_person'))
        if transition:
            if not files_ready(work, TRANSITION_SOURCES):
                raise HTTPException(409, '本地讲解原片或配音已缺失，请联系管理员核对原任务')
            if not transition_runtime_ready():
                raise HTTPException(409, '请管理员检查 FFmpeg 和 FFprobe 后再恢复')
        elif not framevideo_runtime_ready():
            raise HTTPException(409, '请管理员检查数字人服务端合成环境后再恢复')
        if not cloud_sources_ready(work, transition):
            agent = payload.get('variant') == 'agent'
            req_user = db.get(User, payload.get('requested_by')) or user
            _, credentials, c_source = effective_chanjing_settings(db, req_user, app.state.secrets, agent=agent)
            if c_source == 'none' or not credentials or payload.get('cloud_app_id', credentials[0]) != credentials[0]:
                raise HTTPException(409, '请恢复原任务的数字人应用配置后再试')
        row.payload = {**payload, 'cloud_video_state': 'completed', 'recovering': True,
                       'dismissed_in_tree': False,
                       'status': 'queued', 'progress': 0, 'error': None}
        row.updated_at = now()
        db.commit()
        return job_view(row, db=db)

    @app.post('/api/assets/pixel/{key}/recover', status_code=202)
    def recover(key: str, user=Depends(current), db=Depends(get_db)):
        row, draft = require_job(key, db, user, write=True)
        return _do_recover_job(row, draft, user, db, allow_non_head=False)

    def _retry_failed_job(key: str, user, db, *, force_cloud: bool = False, force_new: bool = False):
        row, draft = require_job(key, db, user, write=True)
        old_p = dict(row.payload or {})
        old_status = str(old_p.get('status') or '')
        if old_status not in ('failed', 'cancelled'):
            raise HTTPException(409, '只有失败或已终止的任务才支持重试')
        active_other = db.scalar(jobs().where(
            Record.id != row.id,
            Record.payload['draft_id'].as_string() == draft.id,
            Record.payload['version'].as_integer() == int(old_p['version']),
            Record.payload['status'].as_string().in_(tuple(RUNNING | {'queued'})),
        ).limit(1))
        if active_other is not None:
            raise HTTPException(409, '当前视频仍在生成，请等待完成后再重试')
        # Fast-path: recoverable digital-human video reuses existing cloud video (0 Chanjing credits)
        if not force_new and not force_cloud and completed_cloud_video(old_p):
            return _do_recover_job(row, draft, user, db, allow_non_head=True)

        scheme = str(old_p.get('scheme') or 'pixel')
        effective_render_mode: Literal['auto', 'cloud_only'] = (
            'cloud_only' if force_cloud else ('cloud_only' if old_p.get('render_mode') == 'cloud_only' else 'auto')
        )
        timeline_client_info = None
        if scheme in ('flat', 'markmap', 'lanshu', 'pixel') and effective_render_mode != 'cloud_only':
            req_op = 'render.pixel_video' if scheme == 'pixel' else 'render.timeline_video'
            client_status = _inspect_user_timeline_client_status(db, user, required_op=req_op)
            if not client_status['online']:
                raise HTTPException(409, client_status['message'])
            timeline_client_info = client_status.get('client_info')

        copy_fields = (
            'draft_id', 'version', 'voice', 'scheme', 'variant', 'aspect_ratio', 'quality',
            'prompt', 'saved_voice', 'cover_ratios', 'packaging_mode', 'active_variant',
            'enhance_options', 'accent_color', 'transition_person', 'transition_gender',
            'public_avatar_id', 'framevideo_self', 'personal_avatar_id', 'personal_voice_id',
            'personal_voice_name', 'personal_voice_source', 'chanjing_audio_credential_scope',
            'chanjing_voice_id', 'chanjing_voice_name', 'chanjing_voice_source',
            'minimax_credential_scope', 'minimax_voice_id', 'minimax_voice_name',
            'minimax_voice_record_id', 'markmap_style', 'markmap_badge_enabled',
            'markmap_badge_org', 'markmap_badge_license', 'use_draft_script',
            'custom_audio_file', 'custom_audio_name', 'custom_srt_file', 'custom_srt_name',
            'custom_outline_provided', 'reference_file', 'calibration_of', 'calibration_round',
            'calibration_feedback',
        )
        new_key = uid()
        new_payload = {k: copy.deepcopy(old_p[k]) for k in copy_fields if k in old_p}
        new_payload.update({
            'requested_by': user.id,
            'status': 'queued',
            'progress': 0,
            'render_mode': effective_render_mode,
            'retry_of': key,
        })
        if timeline_client_info:
            new_payload['prefer_client_lane'] = True
        elif scheme == 'framevideo' and effective_render_mode != 'cloud_only' and _find_online_timeline_client_info(
            db, user, required_op='media.presenter_package'
        ):
            new_payload['prefer_client_lane'] = True

        old_work = job_root(app, key)
        new_work = job_root(app, new_key)
        for fname_key in ('reference_file', 'custom_audio_file', 'custom_srt_file'):
            fname = str(new_payload.get(fname_key) or '').strip()
            if fname and (old_work / fname).is_file():
                new_work.mkdir(parents=True, exist_ok=True, mode=0o700)
                shutil.copy2(old_work / fname, new_work / fname)
        if new_payload.get('custom_outline_provided') and (old_work / 'markmap_outline.md').is_file():
            new_work.mkdir(parents=True, exist_ok=True, mode=0o700)
            shutil.copy2(old_work / 'markmap_outline.md', new_work / 'markmap_outline.md')
        if scheme != 'framevideo' and _saved_narration_valid(old_work):
            new_work.mkdir(parents=True, exist_ok=True, mode=0o700)
            copied_narration = False
            for af in ('narration.wav', 'narration.mp3', 'captions.json'):
                if (old_work / af).is_file():
                    shutil.copy2(old_work / af, new_work / af)
                    copied_narration = True
            if copied_narration:
                new_payload['reuse_audio'] = True

        credits_svc = getattr(app.state, 'credits', None)
        if credits_svc is not None:
            framevideo = scheme == 'framevideo'
            video_action_key = 'biz_digital_human_video' if framevideo else 'biz_video_generate'
            is_personal = (
                old_p.get('chanjing_audio_credential_scope') == 'personal'
                or old_p.get('minimax_credential_scope') == 'personal'
            )
            hold = credits_svc.reserve_credits(
                user_id=user.id,
                user_role=user.role,
                team_id=user.team_id,
                action_key=video_action_key,
                ref_kind='video_job',
                ref_id=new_key,
                channel_mode='personal_credential' if is_personal else 'platform_official',
            )
            new_payload['credits_op_id'] = hold.op_id

        ts = now()
        new_row = Record(
            id=new_key,
            kind=KIND,
            owner_id=draft.owner_id,
            ip_id=draft.ip_id,
            payload=new_payload,
            created_at=ts,
            updated_at=ts,
        )
        db.add(new_row)
        row.payload = {**old_p, 'dismissed_in_tree': True, 'retried_by_job_id': new_key}
        row.updated_at = ts
        audit(db, user, '重试失败视频任务', draft.id)
        db.commit()
        return job_view(new_row, db=db)

    @app.post('/api/assets/pixel/{key}/retry', status_code=202)
    def retry_pixel_job(key: str, data: dict | None = None, user=Depends(current), db=Depends(get_db)):
        body = data if isinstance(data, dict) else {}
        return _retry_failed_job(
            key,
            user,
            db,
            force_cloud=bool(body.get('force_cloud')),
            force_new=bool(body.get('force_new')),
        )

    @app.post('/api/assets/pixel/{key}/calibrate', status_code=202)
    def calibrate(key: str, data: CalibrateInput, user=Depends(current), db=Depends(get_db)):
        """Attach an existing rendered video + user adjustment prompt to start an iterative calibration round."""
        source_row, draft = require_job(key, db, user, write=True)
        src_p = dict(source_row.payload or {})
        if src_p.get('status') not in ('ready', 'attached'):
            raise HTTPException(409, '请等待当前视频生成完成后再进行视频校准')
        head = current_job(db, draft.id, src_p['version'])
        if head and head.payload.get('status') in RUNNING | {'queued'}:
            raise HTTPException(409, '当前已有视频生成或校准任务正在进行中，请等待完成后再提交')
        source_work = job_root(app, source_row.id)
        source_video = source_work / OUTPUTS['video'][0]
        if not source_video.is_file():
            raise HTTPException(409, '原视频文件已不可用，请使用重新生成')

        feedback = data.feedback.strip()
        if len(feedback) < 2:
            raise HTTPException(422, '请填写至少 2 个字的校准调整要求')

        saved = settings(db)
        target_scheme = data.scheme or src_p.get('scheme') or 'pixel'
        target_variant = (data.variant or '').strip()
        if not target_variant:
            target_variant = (
                src_p.get('variant')
                if target_scheme == src_p.get('scheme') and src_p.get('variant') in STYLES.get(target_scheme, {})
                else next(iter(STYLES[target_scheme]))
            )
        if target_variant not in STYLES.get(target_scheme, {}):
            raise HTTPException(422, '请选择当前方案支持的风格')
        target_quality = normalize_quality(data.quality or src_p.get('quality') or 'ai')
        target_aspect = normalize_aspect_ratio(target_scheme, src_p.get('aspect_ratio') or '16:9')
        framevideo = target_scheme == 'framevideo'
        transition = bool(src_p.get('transition_person')) and not framevideo
        voice = str(src_p.get('voice') or 'male')
        using_chanjing_voice = voice in CHANJING_AUDIO_VOICES

        if target_scheme == 'lanshu' and (not saved.get('enabled') or not lanshu_runtime_ready()):
            raise HTTPException(409, LANSHU_UNAVAILABLE)
        if target_scheme == 'markmap' and (not saved.get('enabled') or not markmap_runtime_ready()):
            raise HTTPException(409, MARKMAP_UNAVAILABLE)
        if target_scheme == 'flat' and (not saved.get('enabled') or not flat_runtime_ready()):
            raise HTTPException(409, FLAT_UNAVAILABLE)
        if target_scheme == 'pixel' and (not saved.get('enabled') or not jaycen_pixel_ready()):
            raise HTTPException(409, '像素风 Jaycen v5 完整运行环境未就绪（严禁降级渲染），请管理员检查运行环境')

        source_has_audio = _saved_narration_valid(source_work)
        effective_keep_audio = bool(data.keep_audio and source_has_audio and not framevideo)
        requested_covers = job_cover_ratios(src_p)
        source_has_covers = bool(
            requested_covers and all((source_work / OUTPUTS[kind][0]).is_file() for kind in requested_covers)
        )
        style_changed = (
            target_scheme != (src_p.get('scheme') or '')
            or target_variant != (src_p.get('variant') or '')
        )
        effective_keep_covers = bool(data.keep_covers and source_has_covers and not style_changed)

        minimax_cfg, minimax_cred_source = effective_minimax_settings(db, user, app.state.secrets)
        chanjing_audio_cfg, chanjing_audio_creds, chanjing_audio_source = effective_chanjing_audio_settings(
            db, user, app.state.secrets,
        )
        f_source = 'none'
        if framevideo or transition:
            agent = target_variant == 'agent'
            _, f_creds, f_source = effective_chanjing_settings(db, user, app.state.secrets, agent=agent)
            if f_source == 'none' or not f_creds or (framevideo and not framevideo_runtime_ready()):
                raise HTTPException(409, '请先在「个人配置 → 禅境数字人」或「系统设置 → 数字人」启用凭证并检查渲染环境')
            if not transition_runtime_ready():
                raise HTTPException(409, '请管理员检查 FFmpeg 运行环境后再提交')

        if not effective_keep_audio:
            if voice == 'custom_audio':
                raise HTTPException(409, '自录配音校准请保持勾选「保留当前配音与字幕时间轴」，或返回表单重新上传音频')
            if using_chanjing_voice:
                if chanjing_audio_source == 'none' or not chanjing_audio_creds:
                    raise HTTPException(409, '需要重新合成配音，但当前未开通可用的禅境音频')
            elif minimax_cred_source == 'none':
                raise HTTPException(409, '需要重新合成配音，但当前未配置可用的音频服务')

        if db.scalar(jobs().where(
            Record.payload['status'].as_string() == 'queued',
            Record.payload['requested_by'].as_string() == user.id,
        ).limit(20).offset(19)):
            raise HTTPException(409, '当前账号视频生成任务较多，请稍后再试')

        new_key = uid()
        work = job_root(app, new_key)
        work.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            _link_or_copy(source_video, work / 'calibration_source.mp4')
            _copy_previous_plan(source_work, work)
            if effective_keep_audio:
                _link_or_copy(source_work / 'narration.wav', work / 'narration.wav')
                shutil.copy2(source_work / 'captions.json', work / 'captions.json')
                for extra_audio_art in ('script_orchestration.json', 'custom_audio_meta.json', 'narration.srt', 'whisper_words.json'):
                    if (source_work / extra_audio_art).is_file():
                        shutil.copy2(source_work / extra_audio_art, work / extra_audio_art)
            if effective_keep_covers:
                for kind in requested_covers:
                    _link_or_copy(source_work / OUTPUTS[kind][0], work / OUTPUTS[kind][0])
        except OSError:
            shutil.rmtree(work, ignore_errors=True)
            raise HTTPException(500, '准备视频校准参考附件失败，请稍后重试')

        prev_round = int(src_p.get('calibration_round') or 0)
        next_round = prev_round + 1
        prev_history = list(src_p.get('calibration_history') or [])
        base_prompt = str(src_p.get('prompt') or '').strip()
        if framevideo:
            # Keep only recognized framevideo tokens in prompt while preserving full feedback separately
            merged_prompt = base_prompt
        else:
            merged_prompt = (f'{base_prompt}\n【第{next_round}轮校准】{feedback}' if base_prompt else feedback)[:1200]
        clean_focus = []
        for t in (data.focus_times or [])[:8]:
            try:
                val = float(t)
                if val >= 0:
                    clean_focus.append(round(val, 2))
            except (TypeError, ValueError):
                pass
        history_entry = {
            'round': next_round,
            'source_job_id': source_row.id,
            'feedback': feedback,
            'scheme': target_scheme,
            'variant': target_variant,
            'keep_audio': effective_keep_audio,
            'keep_covers': effective_keep_covers,
            'created_at': now(),
        }
        payload: dict = {
            'draft_id': draft.id,
            'version': src_p['version'],
            'voice': voice,
            'requested_by': user.id,
            'status': 'queued',
            'progress': 0,
            'scheme': target_scheme,
            'variant': target_variant,
            'aspect_ratio': target_aspect,
            'quality': target_quality,
            'prompt': merged_prompt,
            'saved_voice': bool(src_p.get('saved_voice')),
            'cover_ratios': requested_covers,
            'replace_job_id': source_row.id,
            'calibration_of': source_row.id,
            'calibration_round': next_round,
            'calibration_feedback': feedback,
            'calibration_focus_times': clean_focus,
            'calibration_history': [*prev_history, history_entry],
            'reuse_audio': effective_keep_audio,
            'reused_covers': effective_keep_covers,
        }
        if effective_keep_covers:
            payload['cover_source'] = src_p.get('cover_source') or 'image_api'
        for inherit_field in (
            'transition_gender', 'public_avatar_id', 'personal_avatar_id',
            'personal_voice_id', 'personal_voice_name', 'personal_voice_source',
            'minimax_voice_id', 'minimax_voice_name', 'minimax_voice_record_id',
            'minimax_credential_scope', 'chanjing_voice_id', 'chanjing_voice_name',
            'chanjing_voice_source', 'chanjing_audio_credential_scope',
            'markmap_style', 'markmap_badge_enabled', 'markmap_badge_org', 'markmap_badge_license',
            'use_draft_script', 'custom_audio_name', 'custom_srt_name',
        ):
            if inherit_field in src_p:
                payload[inherit_field] = src_p[inherit_field]
        if transition:
            payload['transition_person'] = src_p['transition_person']
        if framevideo and src_p.get('framevideo_self'):
            payload['framevideo_self'] = True
        if using_chanjing_voice and 'chanjing_audio_credential_scope' not in payload:
            payload['chanjing_audio_credential_scope'] = chanjing_audio_source
        elif not using_chanjing_voice and 'minimax_credential_scope' not in payload:
            payload['minimax_credential_scope'] = minimax_cred_source

        # Pure visual calibration reusing audio & covers avoids double-charging business credits;
        # paid cloud digital-human / re-TTS / re-cover regeneration still reserves credits normally.
        needs_paid_credits = framevideo or (not effective_keep_audio) or (bool(requested_covers) and not effective_keep_covers)
        credits_svc = getattr(app.state, 'credits', None)
        if credits_svc is not None and needs_paid_credits:
            video_action_key = 'biz_digital_human_video' if framevideo else 'biz_video_generate'
            is_personal_ch = (
                (f_source == 'personal')
                if framevideo
                else (chanjing_audio_source == 'personal' if using_chanjing_voice else minimax_cred_source == 'personal')
            )
            hold = credits_svc.reserve_credits(
                user_id=user.id,
                user_role=user.role,
                team_id=user.team_id,
                action_key=video_action_key,
                ref_kind='video_job',
                ref_id=new_key,
                channel_mode='personal_credential' if is_personal_ch else 'platform_official',
            )
            payload['credits_op_id'] = hold.op_id

        row = Record(id=new_key, kind=KIND, owner_id=draft.owner_id, ip_id=draft.ip_id, payload=payload)
        db.add(row)
        db.flush()
        from .customer_corrections import record_customer_correction, resolve_skill_label
        cal_changes = [
            {'field': f'第 {next_round} 轮视频校准提示词', 'before': f'附带参考视频 {source_row.id[:8]}', 'after': feedback, 'force': True},
        ]
        if src_p.get('scheme') != target_scheme or src_p.get('variant') != target_variant:
            cal_changes.append({
                'field': '视频动画方案',
                'before': f"{src_p.get('scheme')}/{src_p.get('variant')}",
                'after': f'{target_scheme}/{target_variant}',
            })
        record_customer_correction(
            db,
            user,
            module='video_media',
            skill_id=target_scheme,
            skill_name=resolve_skill_label(target_scheme),
            target_id=draft.id,
            target_title=str((draft.payload or {}).get('title') or '未命名短视频'),
            target_page='assets',
            action_label=f'第 {next_round} 轮视频校准',
            summary=f'对「{resolve_skill_label(target_scheme)}」生成视频发起第 {next_round} 轮校准：{feedback[:60]}',
            changes=cal_changes,
            ip_id=draft.ip_id,
        )
        audit(db, user, f'提交第 {next_round} 轮视频校准', draft.id)
        db.commit()
        return job_view(row, db=db, viewer=user, app=app)

    @app.post('/api/assets/pixel/{key}/learning')
    def set_learning(key: str, enabled: bool, user=Depends(current), db=Depends(get_db)):
        row, draft = require_job(key, db, user, write=True)
        if row.payload.get('requested_by') != user.id:
            raise HTTPException(403, '只可管理本人的学习记录')
        if not row.payload.get('flat_lesson') or row.payload.get('status') not in ('ready', 'attached'):
            raise HTTPException(409, '该版本无可用学习记录')
        row.payload = {**row.payload, 'learning_disabled': not enabled}
        audit(db, user, '恢复视频学习' if enabled else '撤销视频学习', draft.id)
        db.commit()
        return job_view(row, db=db, viewer=user, app=app)

    def _dismiss_job_in_tree(key: str, user, db):
        row, draft = require_job(key, db, user, write=True)
        p = dict(row.payload or {})
        if str(p.get('status') or '') not in ('failed', 'cancelled'):
            raise HTTPException(409, '仅支持移除失败或已终止的历史记录')
        row.payload = {**p, 'dismissed_in_tree': True}
        row.updated_at = now()
        db.commit()
        return {'ok': True, 'draft_id': draft.id, 'version': int(p.get('version') or 1)}

    def _create_from_studio(
        *,
        draft_id: str,
        version: int,
        scheme: str,
        variant: str,
        overlay: dict[str, Any],
        force_server_fallback: bool,
        user,
        db,
    ):
        from types import SimpleNamespace

        ov = dict(overlay or {})
        eff_scheme = scheme if scheme in ('pixel', 'lanshu', 'markmap', 'flat', 'framevideo') else 'pixel'
        is_fv = eff_scheme == 'framevideo'
        eff_variant = variant or next(iter(STYLES[eff_scheme]))
        raw_voice = str(ov.get('voice') or 'female').strip().lower()
        if raw_voice not in ('male', 'female', 'minimax', 'chanjing', 'chanjing_male', 'chanjing_female', 'custom_audio'):
            raw_voice = 'female'

        # Resolve saved MiniMax voice vs fallback to standard voice when user left "默认推荐音色" with no cloned voice
        voice_record_id = ''
        use_saved_ref = False
        if raw_voice == 'minimax':
            req_rec_id = str(ov.get('minimax_voice_record_id') or '').strip()
            req_vid = str(ov.get('minimax_voice_id') or '').strip()
            matched_v = resolve_voice_for_user(db, user, req_rec_id) if req_rec_id else None
            if matched_v is None and req_vid:
                matched_v = next((v for v in list_user_voices(db, user) if str(v.get('voice_id') or '') == req_vid), None)
            if matched_v is None and not req_rec_id and not req_vid:
                matched_v = resolve_voice_for_user(db, user, '')
            if matched_v:
                use_saved_ref = True
                voice_record_id = str(matched_v.get('id') or '')
            else:
                raw_voice = 'female'

        framevideo_self = bool(is_fv and ov.get('digital_person') == 'self')
        raw_tp = str(ov.get('transition_person') or 'none').strip().lower()
        eff_tp = 'none' if is_fv else (raw_tp if raw_tp in ('public', 'self') else 'none')
        allow_tg = (
            (eff_tp == 'public' and raw_voice in ('minimax', 'chanjing'))
            or (is_fv and not framevideo_self and raw_voice in ('minimax', 'chanjing'))
        )
        raw_tg = str(ov.get('transition_gender') or '').strip().lower()
        eff_tg = raw_tg if (allow_tg and raw_tg in ('male', 'female')) else None
        allow_pub_av = eff_tp == 'public' or (is_fv and not framevideo_self)
        eff_pub_av = str(ov.get('public_avatar_id') or '').strip() if allow_pub_av else ''
        cov_list = ov.get('cover_ratios') if isinstance(ov.get('cover_ratios'), list) else None
        cov_str = (','.join(str(x) for x in cov_list) if cov_list else 'none') if cov_list is not None else None
        raw_prompt = str(ov.get('prompt') or ov.get('custom_instructions') or '').strip()[:600]
        if is_fv and raw_prompt:
            # Classic framevideo only accepts tone/cover/large_captions directives in prompt; ignore generic freeform notes
            opts_parsed = render_options(raw_prompt)
            if not opts_parsed or (opts_parsed.keys() - {'tone', 'cover', 'large_captions'}):
                raw_prompt = ''

        opened_handles = []
        custom_audio_wrap = None
        custom_srt_wrap = None
        try:
            if raw_voice == 'custom_audio' and ov.get('audio_asset_id'):
                a_row = db.get(Record, str(ov['audio_asset_id']))
                a_path = app.state.data_dir / 'assets' / str(ov['audio_asset_id'])
                if a_path.is_file():
                    fh = a_path.open('rb')
                    opened_handles.append(fh)
                    fname = str((a_row.payload or {}).get('filename') or 'custom-audio.mp3') if a_row else 'custom-audio.mp3'
                    custom_audio_wrap = SimpleNamespace(filename=fname, file=fh)
            if raw_voice == 'custom_audio' and ov.get('custom_srt_asset_id'):
                s_row = db.get(Record, str(ov['custom_srt_asset_id']))
                s_path = app.state.data_dir / 'assets' / str(ov['custom_srt_asset_id'])
                if s_path.is_file():
                    sfh = s_path.open('rb')
                    opened_handles.append(sfh)
                    sfname = str((s_row.payload or {}).get('filename') or 'custom-subtitles.srt') if s_row else 'custom-subtitles.srt'
                    custom_srt_wrap = SimpleNamespace(filename=sfname, file=sfh)

            created = enqueue(
                draft_id=draft_id,
                version=version,
                voice=raw_voice,
                reference_audio=None,
                reference_text='',
                authorized=False,
                use_saved_reference=use_saved_ref,
                voice_record_id=voice_record_id,
                custom_audio=custom_audio_wrap,
                custom_srt=custom_srt_wrap,
                use_draft_script=bool(ov.get('use_draft_script', True)),
                markmap_style='rich' if ov.get('markmap_style') == 'rich' else 'clean',
                markmap_badge_enabled=bool(ov.get('markmap_badge_enabled', False)),
                markmap_badge_org=str(ov.get('markmap_badge_org') or '')[:40],
                markmap_badge_license=str(ov.get('markmap_badge_license') or '')[:48],
                custom_outline_md=str(ov.get('custom_outline_md') or '')[:20000],
                scheme=eff_scheme,
                variant=eff_variant,
                aspect_ratio=str(ov.get('aspect_ratio') or '16:9')[:16],
                quality='refined' if ov.get('quality') == 'refined' else 'ai',
                prompt=raw_prompt,
                replace_job_id='',
                transition_person=eff_tp,
                transition_gender=eff_tg,
                public_avatar_id=eff_pub_av,
                framevideo_self=framevideo_self,
                cover_ratios=cov_str,
                render_mode='cloud_only' if force_server_fallback else 'auto',
                packaging_mode='classic' if ov.get('packaging_mode') == 'classic' else 'enhanced',
                enable_keypoint_callouts=bool(ov.get('enable_keypoint_callouts', True)),
                enable_loudnorm_lufs16=bool(ov.get('enable_loudnorm_lufs16', True)),
                enable_contact_sheet_9=bool(ov.get('enable_contact_sheet_9', True)),
                accent_color=str(ov.get('brand_primary_color') or '#226448')[:16],
                user=user,
                db=db,
            )
            db.commit()
            return created
        finally:
            for fh in opened_handles:
                try:
                    fh.close()
                except Exception:
                    pass

    def _repackage_presenter_from_studio(
        *,
        key: str,
        packaging_mode: str = 'enhanced',
        enable_keypoint_callouts: bool | None = None,
        enable_loudnorm_lufs16: bool | None = None,
        enable_contact_sheet_9: bool | None = None,
        accent_color: str = '',
        force_server_fallback: bool = False,
        user,
        db,
    ):
        from .local_workshop.presenter_pipeline import normalize_enhance_options

        res = repackage_presenter_compare(
            key,
            {
                'packaging_mode': packaging_mode,
                'enable_keypoint_callouts': enable_keypoint_callouts,
                'enable_loudnorm_lufs16': enable_loudnorm_lufs16,
                'enable_contact_sheet_9': enable_contact_sheet_9,
                'accent_color': accent_color,
                'force_server_fallback': force_server_fallback,
            },
            user=user,
            db=db,
        )
        eff_mode = str(res.get('mode') or 'enhanced')
        select_presenter_compare_variant(key, {'mode': eff_mode}, user=user, db=db)
        row, _ = require_job(key, db, user, write=True)
        row.payload = {
            **row.payload,
            'enhance_options': normalize_enhance_options(
                eff_mode,
                keypoint_callouts=enable_keypoint_callouts,
                loudnorm_lufs16=enable_loudnorm_lufs16,
                contact_sheet_9=enable_contact_sheet_9,
            ),
            'accent_color': str(accent_color or row.payload.get('accent_color') or '#226448').strip()[:16] or '#226448',
        }
        row.updated_at = now()
        db.commit()
        return {**res, 'job': job_view(row, viewer=user, app=app)}

    def _cancel_job_from_studio(key: str, user, db, *, force_immediate_fail: bool = False):
        res = cancel(key, user=user, db=db)
        if force_immediate_fail:
            row = db.get(Record, key)
            if live_record(row, KIND) and str((row.payload or {}).get('status') or '') in (RUNNING | {'queued'}):
                fail_job(row, job_root(app, key), '任务已手动终止，准备重新提交')
                db.commit()
                res = job_view(row, db=db, viewer=user, app=app)
        return res

    app.state.pixel_media_ops = {
        'create_from_studio': _create_from_studio,
        'retry': _retry_failed_job,
        'cancel': _cancel_job_from_studio,
        'attach': lambda key, covers, user, db: attach(key, AttachInput(covers=covers), user=user, db=db),
        'dismiss_in_tree': _dismiss_job_in_tree,
        'repackage_presenter': _repackage_presenter_from_studio,
    }

    @app.post('/api/assets/pixel/{key}/attach')
    def attach(key: str, data: AttachInput, user=Depends(current), db=Depends(get_db)):
        row, draft = require_job(key, db, user, write=True)
        p = row.payload
        selected_covers = (
            [kind for kind in COVER_KINDS if kind in data.covers]
            if data.covers is not None
            else ([data.cover] if data.cover is not None else [])
        )
        if selected_covers and set(selected_covers) - set(job_cover_ratios(p)):
            raise HTTPException(409, '当前任务未生成所选比例的封面')
        if selected_covers and p['status'] != 'attached' and (p.get('cover_error') or (
                cover_settings(db).get('enabled') and p.get('cover_source') != 'image_api')):
            raise HTTPException(409, '请先生成高清封面，再关联发布媒体')
        if p['status'] == 'attached':
            if attached_cover_list(p) != selected_covers:
                raise HTTPException(409, '此任务已关联另一张封面')
            if package_assets(db, app, user, draft, row):
                return job_view(row, viewer=user, app=app)
            raise HTTPException(409, '已关联媒体已被删除')
        if p['status'] != 'ready':
            raise HTTPException(409, '请等待视频和封面生成完成')
        head = current_job(db, draft.id, p['version'])
        if head and head.id != row.id and head.payload.get('status') in RUNNING | {'queued'}:
            raise HTTPException(409, '当前有新版本正在生成，请等待完成后再关联')
        source_dir = job_root(app, row.id)
        label = {'framevideo': '数字人', 'lanshu': '蓝书', 'markmap': '思维导图', 'flat': '平涂矢量'}.get(p.get('scheme'), '像素')
        video_name = f'{label}口播.mp4' if p.get('scheme') == 'framevideo' else f'{label}短视频.mp4'
        media = [('video', 'video', video_name)]
        for index, cover_kind in enumerate(selected_covers):
            asset_kind = 'cover' if index == 0 else 'cover2'
            media.append((cover_kind, asset_kind,
                          f'{label}封面-' + ('3x4' if cover_kind == 'portrait' else '4x3') + '.png'))
        written: list[tuple[str, Path, dict]] = []
        storage = getattr(app.state, 'storage', None)
        try:
            for output, kind, name in media:
                filename, mime = OUTPUTS[output]
                source = source_dir / filename
                if not source.is_file() or not 0 < source.stat().st_size <= MEDIA_LIMIT:
                    raise HTTPException(409, '生成文件不可用，请联系管理员')
                asset_id = uid()
                target = app.state.data_dir / 'assets' / asset_id
                digest = file_digest(source)
                oss_meta: dict = {}
                if storage is not None:
                    oss_meta = storage.save_file(
                        f'assets/{asset_id}',
                        source,
                        local_target=target,
                        content_type=mime,
                        sha256_hex=digest,
                        keep_local=False,
                        link_local=True,
                        db=db,
                    )
                else:
                    os.link(source, target)
                written.append((asset_id, target, oss_meta))
                db.add(Record(id=asset_id, kind='assets', ip_id=draft.ip_id, owner_id=draft.owner_id, payload={
                    'draft_id': draft.id, 'draft_version': p['version'], 'type': kind, 'filename': name,
                    'mime': mime, 'bytes': source.stat().st_size, 'hash': digest, 'source_type': 'ai_generated',
                    **oss_meta,
                }))
            # Demote previously attached sibling versions back to `ready` so all generated
            # versions stay previewable/comparable and users can switch chosen versions freely.
            prev_attached = list(db.scalars(jobs().where(
                Record.id != row.id,
                Record.payload['draft_id'].as_string() == draft.id,
                Record.payload['version'].as_integer() == p['version'],
                Record.payload['status'].as_string() == 'attached',
            )))
            now_iso = now()
            for sib in prev_attached:
                sib_p = {k: v for k, v in (sib.payload or {}).items() if k != 'asset_ids'}
                sib_p['status'] = 'ready'
                sib.payload = sib_p
                sib.updated_at = now_iso
            row.payload = {**p, 'status': 'attached', 'cover': selected_covers[0] if selected_covers else None,
                           'covers': selected_covers, 'asset_ids': [aid for aid, _, _ in written]}
            row.updated_at = now_iso
            if manual_media(draft):
                draft.payload = {key: value for key, value in draft.payload.items() if key != 'manual_media_version'}
            audit(db, user, '预览并关联视频与封面' if selected_covers else '预览并关联视频', draft.id)
            db.commit()
        except Exception:
            for _, path, meta in written:
                if storage is not None:
                    storage.delete_file(meta, path)
                else:
                    path.unlink(missing_ok=True)
            raise
        return job_view(row, viewer=user, app=app)

    @app.get('/api/assets/pixel/{key}/{output}')
    def preview(key: str, output: Literal['video', 'portrait', 'landscape', 'mindmap_html', 'mindmap_overview', 'markmap_outline', 'narration_srt', 'contact_sheet'],
                download: bool = False,
                user=Depends(current), db=Depends(get_db)):
        row, _ = require_job(key, db, user)
        video_ready = output == 'video' and (row.payload.get('cover_only') or row.payload['status'] == 'covering')
        if row.payload['status'] not in ('ready', 'attached') and not video_ready:
            raise HTTPException(404, '预览文件尚未生成')
        if output in OUTPUTS:
            filename, mime = OUTPUTS[output]
        else:
            filename, mime = MARKMAP_DELIVERABLES[output]
        path = job_root(app, row.id) / filename
        if not path.is_file():
            raise HTTPException(404, '预览文件不可用')
        db.commit()
        download_names = {
            'mindmap_html': '思维导图.html',
            'mindmap_overview': '导图全览.png',
            'markmap_outline': '导图大纲.md',
            'narration_srt': '口播字幕.srt',
            'contact_sheet': '9格质检拼图.png',
        }
        return FileResponse(
            path,
            media_type=mime,
            filename=(download_names.get(output, filename) if download else None),
        )

    @app.post('/api/assets/pixel/{key}/repackage-compare')
    def repackage_presenter_compare(
        key: str,
        body: dict[str, Any],
        user=Depends(current),
        db=Depends(get_db),
    ):
        """Zero-Chanjing-Bean A/B comparison: reuse saved `presenter-source.mp4` to package classic vs enhanced variant."""
        from .local_workshop.presenter_pipeline import (
            normalize_enhance_options,
            normalize_packaging_mode,
            run_local_presenter_package,
        )

        row, _ = require_job(key, db, user, write=True)
        work = job_root(app, row.id)
        src_video = work / 'presenter-source.mp4'
        if not src_video.is_file():
            from .local_workshop.reusable_artifacts import (
                CLASSIC_PRESENTER_BINARY_FILENAMES,
                CLASSIC_PRESENTER_TEXT_FILENAMES,
                restore_scope_files_from_store,
            )

            restore_scope_files_from_store(
                app,
                db,
                scope_kind='classic_presenter',
                scope_id=row.id,
                work_dir=work,
                filenames=CLASSIC_PRESENTER_TEXT_FILENAMES + CLASSIC_PRESENTER_BINARY_FILENAMES,
            )
        if not src_video.is_file():
            raise HTTPException(409, '该任务未保留原始数字人底片 (presenter-source.mp4)，无法零成本重新包装对比')

        req_mode = normalize_packaging_mode(body.get('packaging_mode'), default='enhanced')
        enh_opts = normalize_enhance_options(
            req_mode,
            keypoint_callouts=body.get('enable_keypoint_callouts'),
            loudnorm_lufs16=body.get('enable_loudnorm_lufs16'),
            contact_sheet_9=body.get('enable_contact_sheet_9'),
        )
        accent = str(body.get('accent_color') or row.payload.get('accent_color') or '#226448').strip() or '#226448'
        force_server = bool(body.get('force_server_fallback', False))

        # Preserve original primary variant snapshot before comparison if not yet saved
        orig_mode = normalize_packaging_mode(row.payload.get('active_variant') or row.payload.get('packaging_mode') or 'classic', default='classic')
        compare_variants = dict(row.payload.get('compare_variants') or {})
        orig_dir = work / f'compare_{orig_mode}'
        if orig_mode not in compare_variants and (work / 'video.mp4').is_file():
            orig_dir.mkdir(parents=True, exist_ok=True)
            for src_fn in ('video.mp4', 'cover-portrait.png', 'cover-landscape.png', 'contact-sheet-9.png', 'packaging-metrics.json'):
                if (work / src_fn).is_file():
                    shutil.copy2(work / src_fn, orig_dir / src_fn)
            compare_variants[orig_mode] = {
                'mode': orig_mode,
                'has_video': (orig_dir / 'video.mp4').is_file(),
                'has_portrait': (orig_dir / 'cover-portrait.png').is_file(),
                'has_landscape': (orig_dir / 'cover-landscape.png').is_file(),
                'has_contact_sheet': (orig_dir / 'contact-sheet-9.png').is_file(),
                'packaging_metrics': row.payload.get('packaging_metrics') or {'packaging_mode': orig_mode},
                'updated_at': row.updated_at or now(),
            }

        target_dir = work / f'compare_{req_mode}'
        target_dir.mkdir(parents=True, exist_ok=True)

        client_info = None if force_server else _find_online_timeline_client_info(db, user, required_op='media.presenter_package')
        pkg_metrics: dict[str, Any] = {}
        if client_info:
            # Dispatch directly to user's online thick client (0 server CPU, 0 Chanjing beans)
            tmp_payload = {
                **row.payload,
                'packaging_mode': req_mode,
                'enhance_options': enh_opts,
                'accent_color': accent,
            }
            pkg_metrics = _dispatch_presenter_to_thick_client(
                app,
                work,
                tmp_payload,
                lambda _s, _p: None,
                client_info=client_info,
                target_dir=target_dir,
                has_explainer_transition=bool(row.payload.get('transition_person') and (work / 'explainer-source.mp4').is_file()),
            )
        elif force_server:
            narr = next((work / n for n in ('narration.mp3', 'narration.m4a', 'narration.wav') if (work / n).is_file()), None)
            expl = (work / 'explainer-source.mp4') if (row.payload.get('transition_person') and (work / 'explainer-source.mp4').is_file()) else None
            local_res = run_local_presenter_package(
                state_dir=app.state.data_dir / 'local-presenter-sandbox',
                job_id=f'cmp-{row.id}-{req_mode}',
                input_file=src_video,
                output_dir=target_dir,
                title=str(row.payload.get('title') or ''),
                body=str(row.payload.get('body') or ''),
                packaging_mode=req_mode,
                enhance_options=enh_opts,
                aspect_ratio=str(row.payload.get('aspect_ratio') or '9:16'),
                accent_color=accent,
                narration_file=narr,
                explainer_file=expl,
            )
            pkg_metrics = local_res['packaging_metrics']
        else:
            raise HTTPException(
                409,
                '本机执行端未在线，已禁止自动回落服务器重渲染。请启动本机执行端后重试，或显式勾选临时云端渲染过渡模式。',
            )

        compare_variants[req_mode] = {
            'mode': req_mode,
            'has_video': (target_dir / 'video.mp4').is_file(),
            'has_portrait': (target_dir / 'cover-portrait.png').is_file(),
            'has_landscape': (target_dir / 'cover-landscape.png').is_file(),
            'has_contact_sheet': (target_dir / 'contact-sheet-9.png').is_file(),
            'packaging_metrics': pkg_metrics,
            'updated_at': now(),
        }
        row.payload = {**row.payload, 'compare_variants': compare_variants}
        row.updated_at = now()
        audit(db, user, f'数字人零禅豆同底片生成对比版({req_mode})', row.id)
        db.commit()
        return {
            'ok': True,
            'job_id': row.id,
            'mode': req_mode,
            'variant': compare_variants[req_mode],
            'compare_variants': compare_variants,
            'job': job_view(row, viewer=user, app=app),
        }

    @app.get('/api/assets/pixel/{key}/compare/{mode}/{output}')
    def preview_compare_variant(
        key: str,
        mode: Literal['classic', 'enhanced'],
        output: Literal['video', 'portrait', 'landscape', 'contact_sheet'],
        user=Depends(current),
        db=Depends(get_db),
    ):
        row, _ = require_job(key, db, user)
        fname, mime = (OUTPUTS[output] if output in OUTPUTS else MARKMAP_DELIVERABLES[output])
        path = job_root(app, row.id) / f'compare_{mode}' / fname
        if not path.is_file():
            raise HTTPException(404, '对比版本文件尚未生成')
        db.commit()
        return FileResponse(path, media_type=mime)

    @app.post('/api/assets/pixel/{key}/select-variant')
    def select_presenter_compare_variant(
        key: str,
        body: dict[str, Any],
        user=Depends(current),
        db=Depends(get_db),
    ):
        """Promote `classic` or `enhanced` comparison variant to be the active published video of this job."""
        mode = str(body.get('mode') or '').strip().lower()
        if mode not in ('classic', 'enhanced'):
            raise HTTPException(422, 'mode 必须为 classic 或 enhanced')
        row, _ = require_job(key, db, user, write=True)
        work = job_root(app, row.id)
        src_dir = work / f'compare_{mode}'
        if not (src_dir / 'video.mp4').is_file():
            raise HTTPException(404, f'尚未生成 {mode} 对比版本')
        for fn in ('video.mp4', 'cover-portrait.png', 'cover-landscape.png', 'contact-sheet-9.png', 'packaging-metrics.json'):
            if (src_dir / fn).is_file():
                shutil.copy2(src_dir / fn, work / fn)
            elif fn == 'contact-sheet-9.png':
                (work / fn).unlink(missing_ok=True)
        variant_meta = (row.payload.get('compare_variants') or {}).get(mode) or {}
        row.payload = {
            **row.payload,
            'packaging_mode': mode,
            'active_variant': mode,
            'packaging_metrics': variant_meta.get('packaging_metrics') or row.payload.get('packaging_metrics'),
        }
        row.updated_at = now()
        audit(db, user, f'切换数字人发布成片版本({mode})', row.id)
        db.commit()
        return job_view(row, viewer=user, app=app)


def run_command(command, work, timeout, error, progress=None, *, exit_errors=None):
    # Kill the process group, including FFmpeg children of the renderer.
    env = {key: os.environ[key] for key in (
        'PATH', 'HOME', 'LANG', 'LC_ALL', 'TMPDIR', 'XDG_CACHE_HOME', 'XDG_CONFIG_HOME',
        'HF_HOME', 'HF_HUB_OFFLINE', 'PIXKIT_FONT', 'PIXKIT_FFMPEG', 'IMAGEIO_FFMPEG_EXE',
        'ACQUISITION_DATA_DIR', 'ACQUISITION_VIDEO_RUNTIME_DIR', 'ACQUISITION_WHISPER_LOCK',
        'HYPERFRAMES_FFMPEG_PATH', 'HYPERFRAMES_FFPROBE_PATH',
        'ACQUISITION_PRESENTER_FONT', 'ACQUISITION_LANSHU_RUNTIME', 'ACQUISITION_LANSHU_FONT',
        'ACQUISITION_MARKMAP_RUNTIME',
        'ACQUISITION_PIXEL_TTS_DIR', 'ACQUISITION_PIXEL_SKILL',
        'FRAMEVIDEO_RUNTIME_DIR', 'FRAMEVIDEO_BROWSER_PATH', 'PYTHONPATH',
    ) if key in os.environ}
    if 'ACQUISITION_WHISPER_LOCK' not in env and Path(work).parent.name == 'pixel-media':
        env['ACQUISITION_WHISPER_LOCK'] = str((Path(work).parent.parent / 'whisper.lock').resolve())
    runtime_dir = env.get('ACQUISITION_VIDEO_RUNTIME_DIR', '').strip()
    if runtime_dir:
        extra_bins = [str(p) for p in (Path(runtime_dir) / 'node' / 'bin', Path(runtime_dir) / 'bin') if p.is_dir()]
        if extra_bins:
            existing_path = env.get('PATH', '')
            env['PATH'] = os.pathsep.join([*extra_bins, *(p for p in existing_path.split(os.pathsep) if p and p not in extra_bins)])
    existing_pp = env.get('PYTHONPATH', '')
    env['PYTHONPATH'] = f'{ROOT}{os.pathsep}{existing_pp}' if existing_pp else str(ROOT)
    log_path = work / 'output.log'
    deadline = monotonic() + timeout
    ctx_cancel = getattr(_JOB_CONTEXT, 'cancel_check', None)
    ctx_detail = getattr(_JOB_CONTEXT, 'detail', None)
    poll = 3 if (progress or ctx_cancel or ctx_detail) else None
    with log_path.open('ab') as log, log_path.open('rb') as reader:
        reader.seek(0, os.SEEK_END)
        start_offset = reader.tell()
        proc = subprocess.Popen(command, cwd=work, env=env, stdout=log, stderr=log, start_new_session=True)
        with _ACTIVE_STATE_LOCK:
            _ACTIVE_PROCS.add(proc)
        try:
            while True:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise RenderError('生成超时，请缩短正文或检查生成环境')
                try:
                    code = proc.wait(timeout=min(remaining, poll) if poll else remaining)
                    if code:
                        reader.seek(0, os.SEEK_END)
                        reader.seek(max(start_offset, reader.tell() - 8192))
                        tail = reader.read().decode('utf-8', errors='replace')
                        reason = next((msg for marker, msg in (
                            ('static frames', '成片画面长时间静止，未通过动态检查，请调整分镜后重新生成'),
                            ('video duration differs', '成片与口播时长不一致，请检查配音和字幕时间轴'),
                            ('expected one video and one audio', '成片缺少有效的视频或音频轨道'),
                            ('unexpected canvas or frame rate', '成片画幅或帧率与所选规格不一致'),
                            ('未通过 HyperFrames', '蓝书动效未通过 HyperFrames 校验，请重新编排'),
                            ('Jaycen v5 官方预检', '像素分镜未通过动作或画面预检，请重新编排'),
                            ('Jaycen v5 官方成片 QA', '像素成片未通过画质检查，请调整镜头后重试'),
                            ('思维导图预览或视觉审片未通过', '思维导图预览或视觉审片未通过，请重新编排'),
                            ('No space left on device', '渲染空间不足，请释放磁盘空间后重试'),
                        ) if marker in tail), error)
                        LOG.warning('Media job %s: %s exited with status %s', work.name, Path(command[1]).name, code)
                        raise RenderError((exit_errors or {}).get(code, reason))
                    return
                except subprocess.TimeoutExpired:
                    if ctx_cancel is not None:
                        stop_message = ctx_cancel()
                        if stop_message:
                            raise RenderError(stop_message)
                    new_lines = reader.readlines()
                    if progress:
                        values = [int(line[9:]) for line in new_lines
                                  if line.startswith(b'PROGRESS ') and line[9:].strip().isdigit()]
                        if values:
                            progress(45 + min(100, max(values)) * 53 // 100)
                    if ctx_detail is not None:
                        frames = [line for line in new_lines if line.startswith(b'FRAMES ')]
                        if frames:
                            ctx_detail(_frames_detail(frames[-1]))
        finally:
            with _ACTIVE_STATE_LOCK:
                _ACTIVE_PROCS.discard(proc)
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait()


def generate_narration(work, payload):
    from scripts.pixel_narration import QWEN_SAMPLE_RATE, TEMPO_TIMEOUT_EXIT, prepare_reference

    if payload.get('clone_engine') == 'qwen':
        from .integrations import transcript

        reference_text = (payload.get('reference_text') or '').strip()
        whisper = transcript.local_whisper() if not reference_text else None
        if not reference_text and not whisper:
            raise RenderError('请填写参考录音逐字稿，或请管理员配置本机 Whisper 后重试')
        try:
            prepared = prepare_reference(payload, work, QWEN_SAMPLE_RATE)
        except (ValueError, OSError, subprocess.SubprocessError, wave.Error, EOFError):
            raise RenderError('无法读取参考录音，请重新上传至少 2 秒的清晰人声') from None
        if not reference_text:
            try:
                from scripts.whisper_lock import whisper_lock_dir
                with TemporaryDirectory(prefix='reference-asr-', dir=work) as folder:
                    lock_base = Path(work).parent.parent if Path(work).parent.name == 'pixel-media' else None
                    with whisper_lock_dir(lock_base):
                        reference_text = transcript.transcribe_locally(
                            whisper, prepared, Path(folder), lambda _: None, language='zh',
                        )
            except (IntegrationError, HTTPException):
                raise RenderError('本机 Whisper 未能转写参考录音，请填写参考录音逐字稿后重试') from None
            if len(reference_text) > 500:
                raise RenderError('参考录音转写超过 500 字，请缩短录音后重试')
        payload = {**payload, 'reference_audio': str(prepared), 'reference_text': reference_text}
    manifest = work / 'job.json'
    manifest.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
    run_command([sys.executable, str(ROOT / 'scripts/pixel_narration.py'), '--manifest', str(manifest)],
                work, 900, '配音生成失败，请检查音频或联系管理员核对语音环境',
                exit_errors={TEMPO_TIMEOUT_EXIT: '配音已合成，但本机 FFmpeg 调整语速超时，请稍后重试'})


def chanjing_session(client, credentials, stage, checkpoint):
    create_types = {'/create_audio_task': 'audio', '/create_video': 'video'}

    def report(event):
        path, code = event.get('path'), event.get('code')
        if 'retry' in event:
            LOG.warning('Chanjing %s %s interrupted (%s); retry %s in %ss, trace_id=%s',
                        event.get('method', 'GET'), path or event.get('host') or event.get('media'),
                        event.get('reason') or event.get('http_status'), event['retry'], event['retry_delay'],
                        event.get('trace_id') or '-')
            return
        if path in create_types:
            phase = create_types[path]
            if type(code) is int and code != 0:
                checkpoint(phase, 'rejected', None)
            elif code == 0 and event.get('task_id'):
                checkpoint(phase, 'submitted', event['task_id'])
            if phase == 'video' and code == 0:
                stage('presenting', 40)
        elif path == '/audio_task_state' and code == 0:
            if event.get('errMsg') or event.get('errReason'):
                checkpoint('audio', 'failed', None)
            elif event.get('status') == 9 and event.get('media_ready'):
                checkpoint('audio', 'completed', None)
        elif path == '/video' and code == 0:
            state = event.get('queue_status')
            if state == 'failed' or (state == 'completed' and event.get('media_ready')):
                checkpoint('video', state, None)
            percent = event.get('progress')
            if type(percent) is int:
                stage('presenting', 40 + max(0, min(100, percent)) * 30 // 100)

    return client(*credentials, report=report,
                  before_submit=lambda path: checkpoint(create_types[path], 'submitting', None))


def framevideo_client(payload):
    from .integrations.chanjing import ChanjingClient
    from .integrations.chanjing_agent import ChanjingAgentClient

    return ChanjingAgentClient if payload.get('variant') == 'agent' else ChanjingClient


def generate_minimax_narration(work, payload, config, secrets, stage=None):
    try:
        api_key = minimax_tts.configured_api_key(config, secrets)
        client = minimax_tts.MiniMaxTTSClient(
            api_key,
            config.get('base_url') or minimax_tts.DEFAULT_BASE_URL,
            group_id=config.get('group_id') or '',
            model=config.get('model') or minimax_tts.DEFAULT_MODEL,
        )
        with client:
            voice_id = (payload.get('minimax_voice_id') or '').strip()
            if not voice_id and payload.get('voice') in ('male', 'female'):
                voice_id = minimax_tts.default_system_voice(payload['voice'])
            if not voice_id:
                ref_file = payload.get('reference_file')
                if not ref_file:
                    raise RenderError('缺少克隆音色或参考音频')
                ref_path = work / ref_file
                file_id = client.upload_clone_audio(ref_path.name, ref_path.read_bytes())
                voice_id = f'acqtmp_{uid()[:16]}'
                client.clone_voice(file_id, voice_id)
            return client.synthesize_narration(
                work,
                payload['body'],
                voice_id,
                speed=NARRATION_SPEED,
                on_progress=(lambda done, total: stage('narrating', 10 + done * 28 // max(1, total))) if stage else None,
            )
    except IntegrationError as exc:
        raise RenderError(str(exc)) from exc


def prepare_presenter_wav(src, dst, work, error_msg):
    ff = ffmpeg_executable()
    if ff:
        run_command([ff, '-v', 'error', '-nostdin', '-i', str(src),
                     '-ac', '1', '-ar', '16000', '-c:a', 'pcm_s16le', str(dst)],
                    work, 30, error_msg)
        return
    try:
        from scripts.pyav_media import convert_audio_to_wav
        convert_audio_to_wav(src, dst, sample_rate=16000, channels=1)
    except Exception as exc:
        raise RenderError(error_msg) from exc


def generate_chanjing_narration(work, payload, credentials, stage=None):
    from .integrations.chanjing import ChanjingClient, ChanjingError, error_message

    if not credentials or not all(credentials):
        raise RenderError('缺少禅境音频服务凭证，请先在「系统设置 → 数字人」配置并通过 API 测试')
    voice = payload.get('voice') or 'chanjing'
    voice_id = str(payload.get('chanjing_voice_id') or '').strip() if voice == 'chanjing' else ''
    voice_source = 1 if int(payload.get('chanjing_voice_source') or 0) == 1 and voice_id else 0
    gender = 'male' if voice == 'chanjing_male' else ('female' if voice == 'chanjing_female' else None)
    try:
        with ChanjingClient(*credentials) as client:
            return client.synthesize_narration(
                work,
                payload['body'],
                voice_id=voice_id,
                voice_source=voice_source,
                gender=gender,
                speed=NARRATION_SPEED,
                on_progress=(lambda pct: stage('narrating', 10 + pct * 28 // 100)) if stage else None,
            )
    except ChanjingError as exc:
        raise RenderError(error_message(exc)) from exc


def generate_framevideo(work, payload, stage, checkpoint, *, credentials, minimax_config=None,
                        chanjing_audio_creds=None, secrets=None, app=None):
    from .integrations.chanjing import ChanjingError, error_message

    t_cloud0 = monotonic()
    voice = payload['voice']
    avatar_gender = (
        payload.get('transition_gender', 'male')
        if voice in ('chanjing_self', 'minimax', 'chanjing')
        else ('male' if voice == 'chanjing_male' else 'female' if voice == 'chanjing_female' else voice)
    )
    if voice in CHANJING_AUDIO_VOICES:
        cj_vid = str(payload.get('chanjing_voice_id') or '').strip() if voice == 'chanjing' else ''
        cj_vsrc = 1 if int(payload.get('chanjing_voice_source') or 0) == 1 and cj_vid else 0
        if cj_vid and cj_vsrc == 1:
            # Main-site cloned voice (source=1) MUST go directly through /create_video with audio_source=1
            # because Chanjing's standalone /create_audio_task does not accept source=1 voices.
            stage('presenting', 30)
            try:
                with chanjing_session(framevideo_client(payload), credentials, stage, checkpoint) as service:
                    options = {}
                    if person_id := payload.get('personal_avatar_id'):
                        options['personal_avatar'] = official_person(service, person_id)
                    elif public_id := payload.get('public_avatar_id'):
                        options['public_avatar_id'] = public_id
                    service.video_for_tts(
                        payload['body'],
                        cj_vid,
                        gender=avatar_gender,
                        work=work,
                        audio_source=1,
                        speed=NARRATION_SPEED,
                        **options,
                    )
            except ChanjingError as exc:
                raise RenderError(error_message(exc)) from exc
            prepare_presenter_wav(work / 'presenter-source.mp4', work / 'narration.wav', work, '无法从数字人成片提取配音轨道')
            payload['cloud_chanjing_sec'] = round(monotonic() - t_cloud0, 2)
            _call_with_optional_app(compose_framevideo, work, payload, stage, app=app)
            return
        seconds = generate_chanjing_narration(work, payload, chanjing_audio_creds or credentials, stage)
        narration = work / 'presenter.wav'
        prepare_presenter_wav(work / 'narration.wav', narration, work, '无法准备禅境配音供数字人口型同步')
        stage('presenting', 40)
        try:
            with chanjing_session(framevideo_client(payload), credentials, stage, checkpoint) as service:
                options = {}
                if person_id := payload.get('personal_avatar_id'):
                    options['personal_avatar'] = official_person(service, person_id)
                elif public_id := payload.get('public_avatar_id'):
                    options['public_avatar_id'] = public_id
                service.acceptance_with_audio(narration, seconds, gender=avatar_gender, work=work, **options)
        except ChanjingError as exc:
            raise RenderError(error_message(exc)) from exc
        payload['cloud_chanjing_sec'] = round(monotonic() - t_cloud0, 2)
        _call_with_optional_app(compose_framevideo, work, payload, stage, app=app)
        return

    if voice in ('minimax', 'male', 'female') and minimax_config and secrets:
        seconds = generate_minimax_narration(work, payload, minimax_config or {}, secrets, stage)
        narration = work / 'presenter.wav'
        prepare_presenter_wav(work / 'narration.wav', narration, work, '无法准备配音供数字人口型同步')
        stage('presenting', 40)
        try:
            with chanjing_session(framevideo_client(payload), credentials, stage, checkpoint) as service:
                options = {}
                if person_id := payload.get('personal_avatar_id'):
                    options['personal_avatar'] = official_person(service, person_id)
                elif public_id := payload.get('public_avatar_id'):
                    options['public_avatar_id'] = public_id
                service.acceptance_with_audio(narration, seconds, gender=avatar_gender, work=work, **options)
        except ChanjingError as exc:
            raise RenderError(error_message(exc)) from exc
        payload['cloud_chanjing_sec'] = round(monotonic() - t_cloud0, 2)
        _call_with_optional_app(compose_framevideo, work, payload, stage, app=app)
        return

    try:
        with chanjing_session(framevideo_client(payload), credentials, stage, checkpoint) as service:
            options = {}
            if person_id := payload.get('personal_avatar_id'):
                options['personal_avatar'] = official_person(service, person_id)
            elif public_id := payload.get('public_avatar_id'):
                options['public_avatar_id'] = public_id
            if voice_id := payload.get('personal_voice_id'):
                options['personal_voice'] = official_voice(
                    service, voice_id, source=payload.get('personal_voice_source', 1)
                )
            service.acceptance(payload['body'], gender=avatar_gender, work=work, **options)
    except ChanjingError as exc:
        raise RenderError(error_message(exc)) from exc

    payload['cloud_chanjing_sec'] = round(monotonic() - t_cloud0, 2)
    _call_with_optional_app(compose_framevideo, work, payload, stage, app=app)


def _call_with_optional_app(fn, *args, app=None, **kwargs):
    """Pass `app=` only when the target callable accepts it (keeps compatibility with monkeypatched doubles)."""
    if app is not None:
        try:
            sig = inspect.signature(fn)
            if 'app' in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            ):
                kwargs['app'] = app
        except (TypeError, ValueError):
            kwargs['app'] = app
    return fn(*args, **kwargs)


def files_ready(work, names):
    return all((work / name).is_file() and (work / name).stat().st_size > 0 for name in names)


def cloud_sources_ready(work, transition):
    return files_ready(work, ('presenter-source.mp4',) if transition else FRAMEVIDEO_SOURCES)


def transition_runtime_ready():
    return bool(ffmpeg_executable() or pyav_available())


def recover_framevideo(work, payload, stage, *, credentials, app=None):
    from .integrations.chanjing import ChanjingError, error_message

    if not cloud_sources_ready(work, False):
        stage('presenting', 40)
        try:
            with framevideo_client(payload)(*credentials) as service:
                if payload.get('voice') in ('minimax', 'male', 'female', *CHANJING_AUDIO_VOICES) or not payload.get('audio_task_id'):
                    if not files_ready(work, ('narration.wav',)):
                        raise RenderError('本地配音文件已缺失，请重新生成')
                    service.recover_video(
                        payload['video_task_id'], work / 'presenter-source.mp4',
                        on_progress=lambda p: stage('presenting', 40 + p * 34 // 100),
                    )
                else:
                    service.recover_media(
                        payload['audio_task_id'], payload['video_task_id'], work,
                        on_progress=lambda p: stage('presenting', 40 + p * 34 // 100),
                    )
        except ChanjingError as exc:
            raise RenderError(error_message(exc)) from exc
    _call_with_optional_app(compose_framevideo, work, payload, stage, app=app)


def _dispatch_presenter_to_thick_client(
    app,
    work: Path,
    payload: dict[str, Any],
    stage,
    *,
    client_info: dict[str, Any],
    target_dir: Path | None = None,
    has_explainer_transition: bool = False,
) -> dict[str, Any]:
    """Dispatch Digital Human / Presenter Stage 2 post-production to the user's online thick client."""
    from .db import AgentCommand
    from .local_workshop.presenter_pipeline import build_presenter_dispatch_payload
    from .local_workshop.service import enqueue_agent_workshop_command

    node_id = client_info['node_id']
    node_name = client_info['node_name']
    pm_id = Path(work).name
    action_id = f'pm-presenter-{pm_id}-{uid()[:6]}'
    write_detail = getattr(_JOB_CONTEXT, 'detail', None)
    cancel_check = getattr(_JOB_CONTEXT, 'cancel_check', None)

    platform_key = str((client_info.get('node_info') or {}).get('platform_key') or 'macos_arm64')
    plan, media_refs = build_presenter_dispatch_payload(
        data_dir=app.state.data_dir,
        job_id=pm_id,
        pm_id=pm_id,
        work_dir=work,
        title=str(payload.get('title') or ''),
        body=str(payload.get('body') or ''),
        aspect_ratio=str(payload.get('aspect_ratio') or '9:16'),
        accent_color=str(payload.get('accent_color') or '#226448'),
        packaging_mode=str(payload.get('packaging_mode') or 'enhanced'),
        enhance_options=payload.get('enhance_options') if isinstance(payload.get('enhance_options'), dict) else None,
        has_explainer_transition=has_explainer_transition,
        platform_key=platform_key,
    )
    cloud_upload = {
        'enabled': True,
        'targets': {
            'video': {
                'server_path': f'/internal/agents/pixel-media/{pm_id}/artifact/video',
                'content_type': 'video/mp4',
            },
            'portrait': {
                'server_path': f'/internal/agents/pixel-media/{pm_id}/artifact/portrait',
                'content_type': 'image/png',
            },
            'landscape': {
                'server_path': f'/internal/agents/pixel-media/{pm_id}/artifact/landscape',
                'content_type': 'image/png',
            },
            'contact_sheet': {
                'server_path': f'/internal/agents/pixel-media/{pm_id}/artifact/contact_sheet',
                'content_type': 'image/png',
            },
        },
    }
    with app.state.Session() as db:
        cmd = enqueue_agent_workshop_command(
            app,
            db,
            node_id=node_id,
            action_id=action_id,
            tool_name='skill_plan_run',
            arguments={
                'job_id': pm_id,
                'plan': plan,
                'ensure_packs': plan.get('ensure_packs') or [],
                'cloud_upload': cloud_upload,
            },
            media_refs=media_refs,
        )
        cmd_id = cmd.id
        row = db.get(Record, pm_id)
        if row and row.kind == KIND and target_dir is None:
            row.payload = {
                **row.payload,
                'render_node_name': node_name,
                'render_detail': f'数字人底片已就绪，已派发本机【{node_name}】进行后期包装...',
            }
            row.updated_at = now()
            db.commit()

    stage('rendering', 76)
    t0 = monotonic()
    while True:
        if callable(cancel_check):
            stop_msg = cancel_check()
            if stop_msg:
                raise RenderError(stop_msg)
        with app.state.Session() as db:
            cmd_row = db.get(AgentCommand, cmd_id)
            if not cmd_row:
                raise RenderError('本机执行端数字人后期包装指令中断，请重试')
            c_status = str(cmd_row.status or '')
            c_prog = dict(cmd_row.progress_json or {})
            c_res = dict(cmd_row.result_json or {})
        prog_msg = str(c_prog.get('detail') or c_prog.get('message') or '').strip()
        if callable(write_detail) and prog_msg:
            write_detail(f'本机后期（{node_name}）· {prog_msg}')
        if c_status == 'succeeded':
            video_out = work / 'video.mp4'
            if not video_out.is_file() or video_out.stat().st_size <= 0:
                raise RenderError('本机数字人后期包装已完成，但未收到成片回传（video.mp4 缺失），请检查本机执行端状态后重试')
            res_payload = c_res.get('payload') if isinstance(c_res.get('payload'), dict) else {}
            metrics = res_payload.get('metrics') if isinstance(res_payload.get('metrics'), dict) else {}
            pkg_metrics = dict(metrics.get('packaging_metrics') or {})
            pkg_metrics.setdefault('packaging_mode', str(payload.get('packaging_mode') or 'enhanced'))
            pkg_metrics['rendered_on'] = 'thick_client'
            pkg_metrics['render_node_name'] = node_name
            dest = target_dir or work
            dest.mkdir(parents=True, exist_ok=True)
            if target_dir is not None:
                for fn in ('video.mp4', 'cover-portrait.png', 'cover-landscape.png', 'contact-sheet-9.png'):
                    if (work / fn).is_file():
                        shutil.copy2(work / fn, target_dir / fn)
            (dest / 'packaging-metrics.json').write_text(
                json.dumps(pkg_metrics, ensure_ascii=False, indent=2),
                encoding='utf-8',
            )
            payload['packaging_metrics'] = pkg_metrics
            payload['render_node_name'] = node_name
            stage('rendering', 98)
            return pkg_metrics
        if c_status in ('failed', 'cancelled', 'expired'):
            err_msg = str(c_res.get('error_message') or c_res.get('error') or '本机数字人后期包装执行失败')
            raise RenderError(f'本机数字人后期包装失败: {err_msg}')
        if monotonic() - t0 > 900.0:
            raise RenderError('本机数字人后期包装超时，请检查本机执行端状态')
        sleep(0.8)


def compose_framevideo(work, payload, stage, *, app=None):
    stage('rendering', 75)
    if app is not None and (work / 'presenter-source.mp4').is_file():
        try:
            from .local_workshop.reusable_artifacts import (
                CLASSIC_PRESENTER_BINARY_FILENAMES,
                CLASSIC_PRESENTER_TEXT_FILENAMES,
                record_reusable_scope,
            )

            with app.state.Session() as adb:
                record_reusable_scope(
                    app,
                    adb,
                    scope_kind='classic_presenter',
                    scope_id=work.name,
                    work_dir=work,
                    text_filenames=CLASSIC_PRESENTER_TEXT_FILENAMES,
                    binary_filenames=CLASSIC_PRESENTER_BINARY_FILENAMES,
                    draft_id=str(payload.get('draft_id') or ''),
                    engine=str(payload.get('scheme') or 'framevideo'),
                    async_cos=True,
                )
                adb.commit()
        except Exception:
            pass
    # Prefer user's online thick client for Stage 2 post-production (0 server CPU, supports classic + enhanced modes)
    if app is not None and str(payload.get('render_mode') or 'auto') != 'cloud_only' and payload.get('requested_by'):
        with app.state.Session() as db:
            req_user = db.get(User, payload['requested_by'])
            client_info = _find_online_timeline_client_info(db, req_user, required_op='media.presenter_package')
        if client_info:
            _dispatch_presenter_to_thick_client(
                app, work, payload, stage, client_info=client_info, has_explainer_transition=False
            )
            return
    manifest = {key: payload[key] for key in ('title', 'cover', 'body', 'prompt', 'external_covers')}
    (work / 'job.json').write_text(json.dumps({**manifest, 'aspect_ratio': normalize_aspect_ratio('framevideo', payload.get('aspect_ratio'))}, ensure_ascii=False), encoding='utf-8')
    # Serialize only the brief local FFmpeg/PyAV mux step across concurrent cloud digital-human workers
    # so multiple cloud waits remain parallel without spiking local CPU/RAM.
    compose_lock_path = work.parent.parent / 'pixel-media-compose.lock' if work.parent.name == 'pixel-media' else None
    with _COMPOSE_THREAD_LOCK:
        if compose_lock_path is not None and compose_lock_path.parent.is_dir():
            with compose_lock_path.open('a') as lock_f:
                fcntl.flock(lock_f, fcntl.LOCK_EX)
                run_command([sys.executable, str(ROOT / 'scripts/framevideo_compositor.py'), 'render', '--job-dir', str(work)],
                            work, FRAMEVIDEO_RENDER_TIMEOUT, '数字人视频合成失败，请联系管理员检查运行环境',
                            progress=lambda percent: stage('rendering', 75 + (percent - 45) * 23 // 53))
        else:
            run_command([sys.executable, str(ROOT / 'scripts/framevideo_compositor.py'), 'render', '--job-dir', str(work)],
                        work, FRAMEVIDEO_RENDER_TIMEOUT, '数字人视频合成失败，请联系管理员检查运行环境',
                        progress=lambda percent: stage('rendering', 75 + (percent - 45) * 23 // 53))


def generate_transition(work, payload, stage, checkpoint, credentials, *, app=None):
    from .integrations.chanjing import ChanjingClient, ChanjingError, error_message

    with wave.open(str(work / 'narration.wav'), 'rb') as audio:
        length = audio.getnframes() / audio.getframerate()
    if length < 0.5:
        raise RenderError('配音太短，无法插入数字人转场')
    (work / 'video.mp4').replace(work / 'explainer-source.mp4')
    narration = work / 'presenter.wav'
    prepare_presenter_wav(work / 'narration.wav', narration, work, '无法准备数字人的全段配音')
    stage('presenting', 70)
    try:
        with chanjing_session(ChanjingClient, credentials,
                              lambda status, percent: stage(status, 70 + (percent - 40) * 19 // 30),
                              checkpoint) as service:
            person_id = payload.get('personal_avatar_id')
            voice = payload['voice']
            gender = (
                payload.get('transition_gender', 'male')
                if voice in ('clone', 'minimax', 'chanjing')
                else ('male' if voice == 'chanjing_male' else 'female' if voice == 'chanjing_female' else voice)
            )
            if person_id:
                person = official_person(service, person_id)
            elif public_id := payload.get('public_avatar_id'):
                person = service.selected_transition_person(public_id, gender)
            else:
                person = service._select_person(portrait=True, gender=gender)
            file_id = service.upload_transition_audio(narration)
            service.video_for_audio({'file_id': file_id}, person, length, work / 'presenter-source.mp4',
                                    personal=bool(person_id), transition=True)
    except ChanjingError as exc:
        raise RenderError(error_message(exc)) from exc
    _call_with_optional_app(compose_transition, work, payload, stage, app=app)


def recover_transition(work, payload, stage, credentials, *, app=None):
    from .integrations.chanjing import ChanjingClient, ChanjingError, error_message

    if not cloud_sources_ready(work, True):
        stage('presenting', 70)
        try:
            with ChanjingClient(*credentials) as service:
                service.recover_video(
                    payload['video_task_id'], work / 'presenter-source.mp4',
                    on_progress=lambda p: stage('presenting', 70 + p * 19 // 100),
                )
        except ChanjingError as exc:
            raise RenderError(error_message(exc)) from exc
    _call_with_optional_app(compose_transition, work, payload, stage, app=app)


def compose_transition(work, payload, stage, *, app=None):
    if app is not None and (work / 'presenter-source.mp4').is_file():
        try:
            from .local_workshop.reusable_artifacts import (
                CLASSIC_PRESENTER_BINARY_FILENAMES,
                CLASSIC_PRESENTER_TEXT_FILENAMES,
                record_reusable_scope,
            )

            with app.state.Session() as adb:
                record_reusable_scope(
                    app,
                    adb,
                    scope_kind='classic_presenter',
                    scope_id=work.name,
                    work_dir=work,
                    text_filenames=CLASSIC_PRESENTER_TEXT_FILENAMES,
                    binary_filenames=CLASSIC_PRESENTER_BINARY_FILENAMES,
                    draft_id=str(payload.get('draft_id') or ''),
                    engine=str(payload.get('scheme') or 'transition'),
                    async_cos=True,
                )
                adb.commit()
        except Exception:
            pass
    # Explainer + digital-human transition (`markmap` / `pixel` / `lanshu` / `flat` + `使用数字人转场`)
    # MUST preserve the full explainer animation canvas and composite the presenter as a
    # split-column -> circular corner badge via `scripts/chanjing_transition.py`.
    # Do NOT dispatch to the thick client's `media.presenter_package`, which is designed for
    # standalone FrameVideo digital-human packaging (top white header + callouts) and on
    # older/mismatched clients silently drops `explainer-source.mp4` into digital-human-only output.
    captions = json.loads((work / 'captions.json').read_text(encoding='utf-8'))
    hook_end = max(0.8, min(5, captions[0][1]))
    stage('rendering', 90)
    background = '#151e2a'
    if payload.get('scheme') == 'lanshu':
        from scripts.lanshu_runtime import style_background
        background = style_background(payload['variant'])
    elif payload.get('scheme') == 'markmap':
        background = '#ffffff'
    elif payload.get('scheme') == 'flat':
        background = '#f7f1e5'
    run_command([sys.executable, str(ROOT / 'scripts/chanjing_transition.py'), str(work), str(hook_end), background],
                work, 900, '数字人转场合成失败，请检查视频环境')


def _resolve_generic_title_for_draft(db, draft: Record) -> str:
    """Walk parent/root draft chain to obtain the current generic copy title as cover/video anchor."""
    cur = draft
    visited = set()
    generic_title = ''
    for _ in range(6):
        if not cur or cur.id in visited:
            break
        visited.add(cur.id)
        p = cur.payload or {}
        t = str(p.get('title') or '').strip()
        if not p.get('publish_derivative') and t:
            generic_title = t
        parent_id = p.get('parent_draft_id') or p.get('root_draft_id')
        if not parent_id:
            if t and not generic_title:
                generic_title = t
            break
        cur = db.get(Record, parent_id)
    return generic_title or str((draft.payload or {}).get('title') or '').strip()


def _resolve_owner_persona_for_draft(db, user: User | None, draft: Record) -> dict[str, str] | None:
    """Resolve fixed boss name & industry identity strictly from the current account's 老板说明书.

    Priority:
      1. Current account's own 老板说明书 profile (`writers` owned by `user.id`, non-archived).
      2. Current account's own `owner-manual` knowledge doc (`knowledge` owned by `user.id`,
         excluding any CRM customer archive docs).
      3. Only when current account has NO own 老板说明书 at all: draft's linked `owner-manual`
         knowledge doc owned by current user or system (`owner_id in (user.id, None)`), never
         another teammate's manual or any customer archive document.
    """
    from .knowledge import is_customer_archive_document, verified_document

    target_user = user
    if target_user is None and draft is not None and draft.owner_id:
        target_user = db.get(User, draft.owner_id)

    def _persona_from_writer(wrow: Record) -> dict[str, str] | None:
        wp = wrow.payload or {}
        w_name = str(wp.get('name') or '').strip()
        w_industry = str(wp.get('industry') or '').strip()
        w_text = str(wp.get('skill_text') or '')
        linked_id = wp.get('owner_manual_doc_id')
        if isinstance(linked_id, str) and linked_id:
            linked_doc = db.get(Record, linked_id)
            if (
                live_record(linked_doc, 'knowledge')
                and not is_customer_archive_document(linked_doc)
                and (target_user is None or linked_doc.owner_id in (target_user.id, None))
            ):
                ldp = linked_doc.payload or {}
                if not w_industry:
                    w_industry = str(ldp.get('industry') or '').strip()
                if not w_text:
                    w_text = str(ldp.get('text') or '')
        if not w_text:
            answers = wp.get('answers')
            if isinstance(answers, list) and answers and str(answers[0] or '').strip():
                w_text = f'### 1. 你是谁？\n{str(answers[0]).strip()}'
        return extract_owner_persona(w_name, w_text, industry=w_industry, fixed_name=w_name)

    def _persona_from_owner_doc(doc: Record) -> dict[str, str] | None:
        if not live_record(doc, 'knowledge') or is_customer_archive_document(doc):
            return None
        dp = doc.payload or {}
        if dp.get('category_id') != 'owner-manual':
            return None
        d_name = str(dp.get('source_writer_name') or '').strip()
        d_industry = str(dp.get('industry') or '').strip()
        src_wid = dp.get('source_writer_id')
        if isinstance(src_wid, str) and src_wid:
            src_w = db.get(Record, src_wid)
            if live_record(src_w, 'writers') and (target_user is None or src_w.owner_id == target_user.id):
                swp = src_w.payload or {}
                if not d_name:
                    d_name = str(swp.get('name') or '').strip()
                if not d_industry:
                    d_industry = str(swp.get('industry') or '').strip()
        return extract_owner_persona(
            str(dp.get('title') or ''),
            str(dp.get('text') or ''),
            industry=d_industry,
            fixed_name=d_name,
        )

    # 1. Current account's own 老板说明书 writer profile (direct name & industry)
    if target_user is not None:
        own_writers = [
            w for w in db.scalars(
                select(Record).where(Record.kind == 'writers', Record.owner_id == target_user.id)
            )
            if live_record(w, 'writers') and (w.payload or {}).get('status') != 'archived'
        ]
        own_writers.sort(
            key=lambda w: (
                1 if (w.payload or {}).get('status') == 'active' else 0,
                1 if (w.payload or {}).get('is_default') else 0,
                str(w.updated_at or w.created_at or ''),
                w.id,
            ),
            reverse=True,
        )
        for wrow in own_writers:
            persona = _persona_from_writer(wrow)
            if persona:
                return persona

        # 2. Current account's own owner-manual document in knowledge base
        own_docs = [
            d for d in db.scalars(
                select(Record).where(Record.kind == 'knowledge', Record.owner_id == target_user.id)
            )
            if live_record(d, 'knowledge')
            and not is_customer_archive_document(d)
            and (d.payload or {}).get('category_id') == 'owner-manual'
        ]
        own_docs.sort(
            key=lambda d: (
                1 if verified_document(d) else 0,
                str(d.updated_at or d.created_at or ''),
                d.id,
            ),
            reverse=True,
        )
        for doc in own_docs:
            persona = _persona_from_owner_doc(doc)
            if persona:
                return persona

    # 3. Fallback: draft's linked owner-manual ONLY if owned by current user or system (owner_id=None)
    cur = draft
    visited = set()
    for _ in range(5):
        if not cur or cur.id in visited:
            break
        visited.add(cur.id)
        p = cur.payload or {}
        om = p.get('owner_manual_integrated')
        if isinstance(om, dict):
            doc_id = om.get('id') or om.get('doc_id')
            if doc_id:
                doc = db.get(Record, doc_id)
                if (
                    doc is not None
                    and (target_user is None or doc.owner_id in (target_user.id, None))
                    and (user is None or can_record(db, user, doc))
                ):
                    persona = _persona_from_owner_doc(doc)
                    if persona:
                        return persona
        parent_id = p.get('parent_draft_id') or p.get('root_draft_id')
        if not parent_id:
            break
        cur = db.get(Record, parent_id)

    return None


def _call_video_covers(work, image_settings, secrets, title, body, requested_covers, *,
                       reference_title='', scheme='', variant='', user_prompt='', publish_copy=''):
    """Invoke video_covers.generate with style/title/prompt kwargs while staying compatible with positional test mocks."""
    fn = video_covers.generate
    kwargs: dict = {
        'reference_title': reference_title,
        'scheme': scheme,
        'variant': variant,
        'user_prompt': user_prompt,
        'publish_copy': publish_copy,
    }
    try:
        sig = inspect.signature(fn)
        accepts_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        if not accepts_kwargs:
            kwargs = {k: v for k, v in kwargs.items() if k in sig.parameters}
    except (TypeError, ValueError):
        kwargs = {}
    if len(requested_covers) == len(COVER_KINDS):
        return fn(work, image_settings, secrets, title, body, **kwargs)
    return fn(work, image_settings, secrets, title, body, requested_covers, **kwargs)


def _saved_narration_valid(work: Path) -> bool:
    """Return True when narration.wav and captions.json from a previous run are intact and reusable."""
    wav_path = work / 'narration.wav'
    cap_path = work / 'captions.json'
    if not (wav_path.is_file() and cap_path.is_file() and wav_path.stat().st_size > 1024 and cap_path.stat().st_size > 2):
        return False
    try:
        with wave.open(str(wav_path), 'rb') as wf:
            rate = wf.getframerate()
            frames = wf.getnframes()
            if not rate or (frames / rate) < 0.2:
                return False
        caps = json.loads(cap_path.read_text(encoding='utf-8'))
        return isinstance(caps, list) and len(caps) > 0
    except (OSError, ValueError, wave.Error, EOFError):
        return False


def _has_resume_checkpoint(work: Path) -> bool:
    """Return True when the job work directory holds any durable progress checkpoint worth resuming."""
    if not work.is_dir():
        return False
    if files_ready(work, ('video.mp4',)):
        return True
    if _saved_narration_valid(work):
        return True
    if (work / 'chanjing_audio_task.json').is_file() and (work / 'chanjing_audio_task.json').stat().st_size > 10:
        return True
    if (work / 'script_orchestration.json').is_file() and (work / 'script_orchestration.json').stat().st_size > 2:
        return True
    return False


def _can_auto_resume_job(job_payload: dict, work: Path, *, graceful: bool = False) -> bool:
    """Decide whether an interrupted video job can be safely re-queued without double-billing digital humans."""
    if int(job_payload.get('restart_retries') or 0) >= MAX_RESTART_RETRIES:
        return False
    # Never auto-requeue while an unknown paid cloud digital-human video task is in-flight
    if job_payload.get('cloud_pending'):
        return False
    if (job_payload.get('scheme') == 'framevideo' or job_payload.get('transition_person')) and job_payload.get('video_task_id'):
        return False
    if graceful or job_payload.get('graceful_restart'):
        return True
    return _has_resume_checkpoint(work)


def requeue_active_jobs_on_shutdown(app) -> int:
    """Gracefully re-queue active in-flight video jobs on worker SIGTERM and stop child renderers cleanly."""
    with _ACTIVE_STATE_LOCK:
        active_snapshot = list(_ACTIVE_JOBS.items())
        procs_snapshot = list(_ACTIVE_PROCS)
    requeued = 0
    settled_video_ops: list[str] = []
    if active_snapshot:
        try:
            with app.state.Session.begin() as db:
                db.connection().exec_driver_sql('BEGIN IMMEDIATE')
                for job_id, lease in active_snapshot:
                    row = db.get(Record, job_id)
                    if not row or row.payload.get('status') not in RUNNING or row.payload.get('lease_until') != lease:
                        continue
                    work = job_root(app, job_id)
                    is_cover_stage = row.payload.get('status') == 'covering' or bool(row.payload.get('cover_only'))
                    if is_cover_stage and files_ready(work, ('video.mp4',)) and int(row.payload.get('cover_restart_retries') or 0) < 1:
                        if not row.payload.get('cover_only') and row.payload.get('credits_op_id'):
                            settled_video_ops.append(row.payload['credits_op_id'])
                        next_payload = {
                            k: v for k, v in row.payload.items()
                            if k not in ('lease_until', 'worker_lock', 'worker_slot')
                        }
                        next_payload.update({
                            'status': 'queued',
                            'cover_only': True,
                            'cover_restart_retries': int(row.payload.get('cover_restart_retries') or 0) + 1,
                            'cover_error': None,
                            'error': None,
                        })
                        row.payload = next_payload
                        row.updated_at = now()
                        requeued += 1
                    elif completed_cloud_video(row.payload) and int(row.payload.get('restart_retries') or 0) < MAX_RESTART_RETRIES:
                        next_payload = {
                            k: v for k, v in row.payload.items()
                            if k not in ('lease_until', 'worker_lock', 'worker_slot')
                        }
                        next_payload.update({
                            'status': 'queued',
                            'progress': 0,
                            'recovering': True,
                            'restart_retries': int(row.payload.get('restart_retries') or 0) + 1,
                            'graceful_restart': True,
                            'error': None,
                        })
                        row.payload = next_payload
                        row.updated_at = now()
                        requeued += 1
                    elif _can_auto_resume_job(row.payload, work, graceful=True):
                        next_payload = {
                            k: v for k, v in row.payload.items()
                            if k not in ('lease_until', 'worker_lock', 'worker_slot')
                        }
                        next_payload.update({
                            'status': 'queued',
                            'progress': 0,
                            'restart_retries': int(row.payload.get('restart_retries') or 0) + 1,
                            'graceful_restart': True,
                            'error': None,
                        })
                        row.payload = next_payload
                        row.updated_at = now()
                        requeued += 1
        except Exception as exc:
            LOG.warning('Failed to gracefully requeue active video jobs on shutdown: %s', exc)
    credits_svc = getattr(app.state, 'credits', None)
    for sop_id in settled_video_ops:
        if credits_svc is not None:
            try:
                credits_svc.settle_by_op_id(sop_id, success=True)
            except Exception:
                pass
    # Terminate active renderer process groups AFTER DB leases are cleared so unwinding threads exit quietly.
    for proc in procs_snapshot:
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
    deadline = monotonic() + 2.0
    for proc in procs_snapshot:
        rem = deadline - monotonic()
        if proc.poll() is None and rem > 0:
            try:
                proc.wait(timeout=rem)
            except subprocess.TimeoutExpired:
                pass
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    return requeued


def _find_online_timeline_client_info(
    db,
    user: User | None,
    *,
    required_op: str = 'render.timeline_video',
) -> dict[str, Any] | None:
    """Return online thick client info supporting `required_op` for this user, or None."""
    if user is None:
        return None
    from .local_workshop.service import list_workshop_nodes

    nodes = list_workshop_nodes(db, user=user)
    for n in nodes:
        if not n.get('workshop_ready'):
            continue
        # Only pick nodes owned by the user (or shared/unowned) that explicitly declare required_op
        if n.get('owner_user_id') and n.get('owner_user_id') != user.id:
            continue
        node_row = db.get(ExecutorNode, n['id']) if n.get('id') else None
        caps = dict((node_row.capabilities_json if node_row else None) or {})
        supported_ops = caps.get('supported_ops') or []
        if required_op in supported_ops:
            engines = list(caps.get('timeline_video_engines') or ('flat', 'markmap', 'lanshu'))
            if 'render.pixel_video' in supported_ops and 'pixel' not in engines:
                engines.append('pixel')
            return {
                'online': True,
                'node_id': n['id'],
                'node_name': n['name'],
                'platform_key': n.get('platform_key') or '',
                'engines': engines,
                'node_info': n,
            }
    return None


_NO_CLIENT_FALLBACK_MSG = (
    '当前未检测到在线本机执行端（已关闭自动回落服务器渲染以保护线上稳定）。'
    '请先启动或配对本机执行端后重试；如需临时过渡请手动切换「仅服务器渲染」。'
)


def _inspect_user_timeline_client_status(
    db,
    user: User | None,
    *,
    required_op: str = 'render.timeline_video',
) -> dict[str, Any]:
    """Inspect user's thick-client availability with actionable diagnosis for UI & 409 preflight."""
    client_info = _find_online_timeline_client_info(db, user, required_op=required_op)
    if client_info is not None:
        return {
            'online': True,
            'reason': 'online',
            'paired_count': 1,
            'offline_node_names': [],
            'node_name': str(client_info.get('node_name') or ''),
            'message': '',
            'client_info': client_info,
        }
    if user is None:
        return {
            'online': False,
            'reason': 'no_paired_node',
            'paired_count': 0,
            'offline_node_names': [],
            'node_name': '',
            'message': _NO_CLIENT_FALLBACK_MSG,
            'client_info': None,
        }
    from .local_workshop.service import list_workshop_nodes

    nodes = list_workshop_nodes(db, user=user)
    candidate_nodes = [
        n for n in nodes
        if not n.get('owner_user_id') or n.get('owner_user_id') == user.id
    ]
    if not candidate_nodes:
        return {
            'online': False,
            'reason': 'no_paired_node',
            'paired_count': 0,
            'offline_node_names': [],
            'node_name': '',
            'message': (
                '当前账号尚未配对本机执行端（已关闭自动回落服务器渲染以保护线上稳定）。'
                '请先安装并配对本机执行端后再试；如需临时过渡，可勾选「本次仅使用云端渲染」。'
            ),
            'client_info': None,
        }
    ready_nodes = [n for n in candidate_nodes if n.get('workshop_ready')]
    names = [str(n.get('name') or '未命名节点').strip() for n in candidate_nodes[:3]]
    names_text = '、'.join(f'「{nm}」' for nm in names if nm)
    if ready_nodes:
        return {
            'online': False,
            'reason': 'missing_capability',
            'paired_count': len(candidate_nodes),
            'offline_node_names': names,
            'node_name': names[0] if names else '',
            'message': (
                f'已配对的本机执行端{names_text}暂不支持当前视频渲染能力，请先升级客户端版本后重试；'
                '如需临时过渡，可勾选「本次仅使用云端渲染」。'
            ),
            'client_info': None,
        }
    return {
        'online': False,
        'reason': 'nodes_offline',
        'paired_count': len(candidate_nodes),
        'offline_node_names': names,
        'node_name': names[0] if names else '',
        'message': (
            f'已配对的本机执行端{names_text}当前离线或未就绪（已关闭自动回落服务器渲染以保护线上稳定）。'
            '请先在电脑上启动本机执行端后再试；如需临时过渡，可勾选「本次仅使用云端渲染」。'
        ),
        'client_info': None,
    }


def _try_render_timeline_via_client(
    app,
    work: Path,
    payload: dict[str, Any],
    stage,
) -> bool:
    """Render flat/markmap/lanshu via online thick client.

    Returns False ONLY when explicit `render_mode == 'cloud_only'` or when called without a live app (CLI/unit).
    Never silently falls back to server rendering when thick client is offline, failed, or timed out.
    """
    scheme = str(payload.get('scheme') or '').strip().lower()
    if scheme not in ('flat', 'markmap', 'lanshu', 'pixel'):
        return False
    if payload.get('render_mode') == 'cloud_only' or app is None or not hasattr(app, 'state') or not hasattr(app.state, 'Session'):
        return False
    requested_by = str(payload.get('requested_by') or '').strip()
    if not requested_by:
        raise RenderError(_NO_CLIENT_FALLBACK_MSG)

    from .db import AgentCommand
    from .local_workshop.service import enqueue_agent_workshop_command
    from .local_workshop.timeline_bundler import build_timeline_dispatch_payload, prepare_timeline_bundle
    from scripts.video_validation import verify_render

    required_op = 'render.pixel_video' if scheme == 'pixel' else 'render.timeline_video'
    with app.state.Session() as db:
        req_user = db.get(User, requested_by)
        client_info = _find_online_timeline_client_info(db, req_user, required_op=required_op)
    if not client_info:
        raise RenderError(_NO_CLIENT_FALLBACK_MSG)

    node_id = client_info['node_id']
    node_name = client_info['node_name']
    job_id = Path(work).name
    action_id = f'pm-timeline-{job_id}-{uid()[:6]}'
    write_detail = getattr(_JOB_CONTEXT, 'detail', None)
    cancel_check = getattr(_JOB_CONTEXT, 'cancel_check', None)

    def _cleanup_tmp() -> None:
        for tmp_name in ('timeline-bundle.tar.gz', 'mix.m4a', 'video.mp4', 'cover-portrait.png', 'cover-landscape.png'):
            (work / tmp_name).unlink(missing_ok=True)

    try:
        stage('rendering', 43)
        if callable(write_detail):
            write_detail(f'云端正在准备舞台渲染包，即将派发本机【{node_name}】加速渲染...')
        bundle_info = prepare_timeline_bundle(scheme, work, payload, node_info=client_info['node_info'])
        dispatch = build_timeline_dispatch_payload(
            data_dir=app.state.data_dir,
            job_id=job_id,
            bundle_info=bundle_info,
            node_info=client_info['node_info'],
            generate_covers=not bool(payload.get('external_covers')),
            upload_to_server=True,
        )
        with app.state.Session() as db:
            cmd = enqueue_agent_workshop_command(
                app,
                db,
                node_id=node_id,
                action_id=action_id,
                tool_name='skill_plan_run',
                arguments={
                    'job_id': job_id,
                    'plan': dispatch['plan'],
                    'ensure_packs': dispatch['ensure_packs'],
                    'cloud_upload': dispatch['cloud_upload'],
                },
                media_refs=dispatch['media_refs'],
            )
            cmd_id = cmd.id
            row = db.get(Record, job_id)
            if row and row.kind == KIND:
                row.payload = {
                    **row.payload,
                    'render_node_name': node_name,
                    'render_detail': f'已派发本机【{node_name}】加速渲染...',
                }
                row.updated_at = now()
                db.commit()

        stage('rendering', 45)
        t_start = monotonic()
        last_activity = t_start
        last_prog_sig = ''
        stall_limit = 180.0
        total_limit = 2400.0

        while True:
            if callable(cancel_check):
                stop_msg = cancel_check()
                if stop_msg:
                    try:
                        with app.state.Session() as db:
                            enqueue_agent_workshop_command(
                                app, db, node_id=node_id, action_id=f'cancel-{action_id}',
                                tool_name='skill_plan_cancel', arguments={'job_id': job_id},
                            )
                    except Exception:
                        pass
                    raise RenderError(stop_msg)

            with app.state.Session() as db:
                cmd_row = db.get(AgentCommand, cmd_id)
                if not cmd_row:
                    LOG.warning('Client timeline render command %s disappeared; refusing server fallback', cmd_id)
                    _cleanup_tmp()
                    raise RenderError('本机执行端渲染指令异常中断（已关闭自动回落服务器渲染），请重新发起。')
                c_status = str(cmd_row.status or '')
                c_prog = dict(cmd_row.progress_json or {})
                c_res = dict(cmd_row.result_json or {})

            prog_sig = f"{c_status}:{c_prog.get('percent')}:{c_prog.get('message')}:{c_prog.get('updated_at')}"
            if prog_sig != last_prog_sig:
                last_prog_sig = prog_sig
                last_activity = monotonic()
                msg = str(c_prog.get('message') or '').strip()
                raw_pct = int(c_prog.get('percent') or 0)
                mapped_pct = min(97, max(45, 45 + int(raw_pct * 52 / 100)))
                stage('rendering', mapped_pct)
                if callable(write_detail) and msg:
                    write_detail(f'本机加速（{node_name}）· {msg}')

            if c_status == 'succeeded':
                res_payload = c_res.get('payload') if isinstance(c_res.get('payload'), dict) else {}
                metrics = res_payload.get('metrics') if isinstance(res_payload.get('metrics'), dict) else {}
                expected_dur = float(bundle_info['duration_sec'])
                verify_render(
                    work,
                    scheme,
                    expected_dur,
                    covers=not bool(payload.get('external_covers')),
                    aspect_ratio=str(payload.get('aspect_ratio') or '16:9'),
                )
                meta = {
                    **bundle_info['render_meta'],
                    'render_node_name': node_name,
                    'render_metrics': metrics,
                }
                (work / f'{scheme}-render.json').write_text(
                    json.dumps(meta, ensure_ascii=False, indent=2), encoding='utf-8'
                )
                for tmp_name in ('timeline-bundle.tar.gz', 'pixel-bundle.tar.gz', 'mix.m4a', 'narration.m4a'):
                    (work / tmp_name).unlink(missing_ok=True)
                stage('rendering', 98)
                return True

            if c_status in ('failed', 'expired', 'unknown'):
                err_msg = str(c_res.get('error_message') or c_status)[:180]
                LOG.warning('Client timeline render %s failed (%s); refusing server fallback', job_id, err_msg)
                _cleanup_tmp()
                raise RenderError(f'本机执行端渲染失败：{err_msg}（已关闭自动回落服务器渲染，请检查本机执行端后重试）')

            now_m = monotonic()
            if (now_m - last_activity) > stall_limit or (now_m - t_start) > total_limit:
                LOG.warning('Client timeline render %s stalled/timed out on node %s; refusing server fallback', job_id, node_name)
                try:
                    with app.state.Session() as db:
                        enqueue_agent_workshop_command(
                            app, db, node_id=node_id, action_id=f'cancel-{action_id}',
                            tool_name='skill_plan_cancel', arguments={'job_id': job_id},
                        )
                except Exception:
                    pass
                _cleanup_tmp()
                raise RenderError(f'本机执行端（{node_name}）渲染超时未响应（已关闭自动回落服务器渲染，请检查本机执行端后重试）')
            sleep(1.5)
    except RenderError:
        raise
    except Exception as exc:
        LOG.warning('Client timeline render failed for %s (%s): %s; refusing server fallback', job_id, type(exc).__name__, str(exc)[:200])
        _cleanup_tmp()
        raise RenderError(f'本机执行端渲染异常：{str(exc)[:180]}（已关闭自动回落服务器渲染，请重试）') from None


def _inspect_narration(path):
    """Read complete PCM frames once per compilation, never on progress polling."""
    digest = hashlib.sha256()
    try:
        with wave.open(str(path), 'rb') as wf:
            rate, frames = wf.getframerate(), wf.getnframes()
            stride = wf.getsampwidth() * wf.getnchannels()
            if not rate or frames <= 0:
                raise RenderError('配音时长无效，请检查音频文件')
            first_frame, varying = None, False
            remaining = frames
            while remaining:
                count = min(remaining, 32768)
                chunk = wf.readframes(count)
                if len(chunk) != count * stride:
                    raise RenderError('配音文件不完整，请重新上传或生成配音')
                digest.update(chunk)
                if not varying:
                    first_frame = first_frame or chunk[:stride]
                    varying = chunk != first_frame * count
                remaining -= count
            if not varying:
                raise RenderError('配音全程静音或没有有效波形，请重新上传或生成配音')
            return frames / rate, digest.hexdigest()
    except (OSError, EOFError, wave.Error):
        raise RenderError('配音文件缺失或损坏，请重新上传或生成配音') from None


def _director_outputs(payload):
    scheme = payload.get('scheme')
    if scheme == 'markmap':
        return ['markmap_outline.md', 'markmap_storyboard_plan.json', 'markmap_qa_report.json',
                'markmap-project/dist/mindmap.html', 'markmap-project/assets/audio/demo_tts.wav',
                *('markmap-project/video/' + name for name in (
                    'timeline.json', 'player.html', 'storyboard.json', 'stage_meta.json', 'layout.json', 'timing.json'))]
    if scheme == 'flat':
        if payload.get('quality') == 'refined':
            return ['flat_blueprint.json', 'flat_canvas_scene.js']
        return ['flat_plan.json']
    if scheme == 'lanshu' and payload.get('quality') == 'refined':
        return ['storyboard.json', 'custom_beats.js']
    return ['storyboard.json']


def _director_checkpoint(work, payload, signature):
    outputs = {}
    for name in _director_outputs(payload):
        path = work / name
        if not path.stat().st_size:
            raise ValueError('分镜或渲染文件为空')
        digest = hashlib.sha256()
        with path.open('rb') as stream:
            for block in iter(lambda: stream.read(262144), b''):
                digest.update(block)
        outputs[name] = digest.hexdigest()
    return {'version': 1, 'inputs': signature, 'outputs': outputs}


def _can_resume_director(work, payload, checkpoint, signature):
    try:
        previous = json.loads(checkpoint.read_text(encoding='utf-8'))
        return (isinstance(previous, dict) and previous.get('inputs') == signature
                and previous == _director_checkpoint(work, payload, signature))
    except (OSError, ValueError):
        return False


def _verified_markmap_plan(work):
    try:
        qa = json.loads((work / 'markmap_qa_report.json').read_text(encoding='utf-8'))
        plan = json.loads((work / 'markmap_storyboard_plan.json').read_text(encoding='utf-8'))
        from scripts.markmap_runtime import valid_preview_report
        return (valid_preview_report(qa) and isinstance(plan, dict)
                and isinstance(plan.get('shots'), list) and bool(plan['shots'])
                and (work / 'markmap_outline.md').is_file())
    except (OSError, ValueError):
        return False


def require_video_director(app, payload):
    if not llm_director_ready(app):
        raise RenderError('请在系统设置中启用文字模型，AI 导演就绪后再生成视频')
    if payload.get('scheme') == 'lanshu' and not lanshu_runtime_ready():
        raise RenderError(LANSHU_UNAVAILABLE)
    payload['strict_ai_director'] = True


def direct_video_inputs(app, work, payload, stage):
    resuming = bool(payload.get('_resuming'))
    is_calibration = bool(payload.get('calibration_of'))
    captions_path = work / 'captions.json'
    if not captions_path.is_file():
        raise RenderError('缺少口播字幕时间轴，无法编排分镜')
    if app is not None:
        try:
            from scripts.video_story import caption_intervals
            audio_duration, audio_digest = _inspect_narration(work / 'narration.wav')
            try:
                captions = json.loads(captions_path.read_text(encoding='utf-8'))
                caption_intervals(captions, audio_duration)
            except (ValueError, TypeError, OverflowError):
                raise RenderError('配音字幕时间轴无效，请检查字幕顺序和音频时长') from None
            inputs = {key: payload.get(key) for key in (
                'title', 'generic_title', 'body', 'scheme', 'variant', 'quality', 'prompt', 'owner_persona',
                'aspect_ratio', 'markmap_style', 'markmap_badge_enabled', 'custom_outline_provided',
                'calibration_of', 'calibration_feedback', 'calibration_round', 'calibration_history',
                'calibration_focus_times',
            )}
            if payload.get('scheme') == 'flat':
                inputs['flat_scene_policy'] = 'canvas-2d-v1' if payload.get('quality') == 'refined' else 'drawn-scenes-2'
            signature = hashlib.sha256(json.dumps(
                [inputs, captions, audio_duration, audio_digest], sort_keys=True, allow_nan=False,
            ).encode()).hexdigest()
            checkpoint = work / 'director-checkpoint.json'
            resuming = resuming and _can_resume_director(work, payload, checkpoint, signature)
            if not resuming:
                checkpoint.unlink(missing_ok=True)
                (work / 'markmap_qa_report.json').unlink(missing_ok=True)
            calibration_context = None
            if is_calibration:
                diag_path = work / 'calibration_diagnosis.json'
                diagnosis = None
                if resuming and diag_path.is_file():
                    try:
                        parsed_diag = json.loads(diag_path.read_text(encoding='utf-8'))
                        if isinstance(parsed_diag, dict):
                            diagnosis = parsed_diag
                    except (OSError, ValueError):
                        diagnosis = None
                previous_plan = _load_calibration_previous_plan(work)
                if diagnosis is None:
                    stage('calibrating', 24)
                    detail_cb = getattr(_JOB_CONTEXT, 'detail', None)
                    if detail_cb:
                        detail_cb('正在附带原视频抽帧审片，定位内容与进度偏差…')
                    diagnosis = analyze_video_for_calibration(
                        app,
                        video_path=(work / 'calibration_source.mp4') if (work / 'calibration_source.mp4').is_file() else None,
                        scheme=payload.get('scheme', 'pixel'),
                        variant=payload.get('variant', 'arcade'),
                        title=payload.get('title') or '',
                        body=payload.get('body') or '',
                        captions=captions,
                        previous_plan=previous_plan,
                        feedback=payload.get('calibration_feedback') or payload.get('prompt') or '',
                        history=payload.get('calibration_history') or [],
                        duration=audio_duration,
                        focus_times=payload.get('calibration_focus_times') or [],
                        calibration_round=int(payload.get('calibration_round') or 1),
                    )
                    diag_path.write_text(json.dumps(diagnosis, ensure_ascii=False), encoding='utf-8')
                    on_diag = getattr(_JOB_CONTEXT, 'on_diagnosis', None)
                    if on_diag:
                        on_diag(diagnosis)
                calibration_context = {
                    'round': int(payload.get('calibration_round') or 1),
                    'feedback': payload.get('calibration_feedback') or payload.get('prompt') or '',
                    'history': payload.get('calibration_history') or [],
                    'focus_times': payload.get('calibration_focus_times') or [],
                    'diagnosis': diagnosis,
                    'previous_plan': previous_plan,
                }
                stage('calibrating', 36)
                detail_cb = getattr(_JOB_CONTEXT, 'detail', None)
                if detail_cb:
                    detail_cb('已完成审片诊断，正在重排校准分镜…')
            stage('rendering', 40)
            if payload.get('scheme') == 'markmap':
                mm_style = str(payload.get('markmap_style') or 'clean').strip().lower()
                if mm_style not in ('clean', 'rich'):
                    mm_style = 'clean'
                mm_badge_enabled = payload.get('markmap_badge_enabled')
                outline_path = work / 'markmap_outline.md'
                prev_outline_path = work / 'calibration_prev_plan.md'
                outline_reused = False
                if (
                    is_calibration
                    and not payload.get('custom_outline_provided')
                    and not (resuming and outline_path.is_file())
                    and prev_outline_path.is_file()
                    and not _calibration_requests_outline_rewrite(
                        payload.get('calibration_feedback') or payload.get('prompt') or ''
                    )
                ):
                    try:
                        prev_md = prev_outline_path.read_text(encoding='utf-8').strip()
                        prev_lines = [ln for ln in prev_md.splitlines() if ln.strip().startswith(('#', '-', '  -'))]
                        prev_h2 = [ln for ln in prev_lines if ln.strip().startswith('## ')]
                        if len(prev_lines) >= 5 and len(prev_h2) >= 2:
                            outline_path.write_text(prev_md + '\n', encoding='utf-8')
                            outline_reused = True
                            LOG.info('Markmap calibration job %s: reusing previous markmap_outline.md to preserve node IDs', work.name)
                    except OSError:
                        outline_reused = False
                if calibration_context is not None:
                    calibration_context['outline_reused'] = outline_reused
                keep_existing_outline = bool(
                    (resuming and outline_path.is_file())
                    or (payload.get('custom_outline_provided') and outline_path.is_file())
                    or (outline_reused and outline_path.is_file())
                )
                if not keep_existing_outline:
                    mm_outline = direct_markmap_outline(
                        app,
                        title=payload.get('title') or '',
                        body=payload.get('body') or '',
                        captions=captions,
                        prompt=payload.get('prompt', ''),
                        owner_persona=payload.get('owner_persona'),
                        calibration_context=calibration_context,
                    )
                    if not mm_outline:
                        raise RenderError('思维导图 AI 大纲提炼失败（已禁止静默降级为规则模式），请重试或检查 AI 模型配置')
                    outline_path.write_text(mm_outline, encoding='utf-8')
                sb_plan_path = work / 'markmap_storyboard_plan.json'
                if not (resuming and _verified_markmap_plan(work)):
                    from scripts.markmap_runtime import (
                        build_markmap_player_and_preview,
                        prepare_markmap_stage,
                    )
                    detail_cb = getattr(_JOB_CONTEXT, 'detail', None)
                    if detail_cb:
                        detail_cb('正在执行离线语音句级对齐与导图坐标测量…')
                    mm_layout, mm_timing, _ = prepare_markmap_stage(
                        work, allow_rule_fallback=False,
                        title=payload.get('title') or '',
                        body=payload.get('body') or '',
                        captions=captions,
                    )
                    stage('rendering', 42)
                    if detail_cb:
                        detail_cb('AI 导演正在按对齐时间轴编排思维导图镜头与手绘笔迹…')
                    mm_sb = direct_markmap_storyboard(
                        app,
                        layout=mm_layout,
                        timing=mm_timing,
                        title=payload.get('title') or '',
                        body=payload.get('body') or '',
                        prompt=payload.get('prompt', ''),
                        owner_persona=payload.get('owner_persona'),
                        calibration_context=calibration_context,
                        markmap_style=mm_style,
                    )
                    if not mm_sb:
                        raise RenderError('思维导图 AI 分镜编排失败（已禁止静默降级为规则模式），请重试或检查 AI 模型配置')
                    sb_plan_path.write_text(json.dumps(mm_sb, ensure_ascii=False), encoding='utf-8')

                    # Pre-render strict 0-warning timeline + preview.mjs extraction + VLM visual QA loop!
                    from scripts.markmap_runtime import prune_markmap_storyboard_clutter

                    def _safe_audit_markmap(cur_frames, cur_sb):
                        try:
                            return audit_markmap_preview_frames(
                                app,
                                preview_frames=cur_frames,
                                layout=mm_layout,
                                timing=mm_timing,
                                storyboard=cur_sb,
                                title=payload.get('title') or '',
                                markmap_style=mm_style,
                            )
                        except Exception as vlm_exc:
                            LOG.warning('Markmap VLM audit unavailable (%s); continuing with 0-warning preview verification', str(vlm_exc)[:180])
                            return {
                                'vision_used': False,
                                'model': '',
                                'passed': True,
                                'transient_error': True,
                                'summary': '视觉审片服务暂不可用，已完成时间轴 0 警告与关键帧非空校验。',
                                'issues': [],
                                'global_adjustments': [],
                                'segment_instructions': [],
                            }

                    if detail_cb:
                        detail_cb('正在执行时间轴 0 警告校验与 preview.mjs 关键帧视觉验收…')
                    solved_sb, _tl, preview_frames = build_markmap_player_and_preview(
                        work,
                        mm_layout,
                        mm_timing,
                        ai_plan=mm_sb,
                        owner_persona=payload.get('owner_persona'),
                        prompt=payload.get('prompt', ''),
                        markmap_style=mm_style,
                        badge_enabled=mm_badge_enabled,
                        allow_rule_fallback=False,
                        max_preview_frames=7,
                    )
                    vlm_qa = _safe_audit_markmap(preview_frames, solved_sb)
                    candidates: list[dict[str, Any]] = [{
                        'label': 'initial',
                        'ai_plan': mm_sb,
                        'style': mm_style,
                        'solved_sb': solved_sb,
                        'preview_frames': preview_frames,
                        'vlm_qa': vlm_qa,
                    }]
                    auto_repaired = False
                    if vlm_qa.get('vision_used') and not vlm_qa.get('passed'):
                        if detail_cb:
                            detail_cb('视觉抽帧发现排版问题，AI 导演正在自动返修分镜…')
                        qa_cal_ctx = {
                            'round': int((calibration_context or {}).get('round') or 1),
                            'feedback': f"成片前视觉抽帧 QA 发现问题：{vlm_qa.get('summary') or ''}",
                            'diagnosis': vlm_qa,
                            'previous_plan': solved_sb,
                        }
                        repaired_sb = direct_markmap_storyboard(
                            app,
                            layout=mm_layout,
                            timing=mm_timing,
                            title=payload.get('title') or '',
                            body=payload.get('body') or '',
                            prompt=payload.get('prompt', ''),
                            owner_persona=payload.get('owner_persona'),
                            calibration_context=qa_cal_ctx,
                            markmap_style=mm_style,
                            max_attempts=1,
                        )
                        if repaired_sb:
                            solved_sb, _tl, preview_frames = build_markmap_player_and_preview(
                                work,
                                mm_layout,
                                mm_timing,
                                ai_plan=repaired_sb,
                                owner_persona=payload.get('owner_persona'),
                                prompt=payload.get('prompt', ''),
                                markmap_style=mm_style,
                                badge_enabled=mm_badge_enabled,
                                allow_rule_fallback=False,
                                max_preview_frames=7,
                            )
                            auto_repaired = True
                            vlm_qa = _safe_audit_markmap(preview_frames, solved_sb)
                            candidates.append({
                                'label': 'ai_repaired',
                                'ai_plan': repaired_sb,
                                'style': mm_style,
                                'solved_sb': solved_sb,
                                'preview_frames': preview_frames,
                                'vlm_qa': vlm_qa,
                            })
                    # Round 3: if VLM still flags overlap/clutter after AI repair, run deterministic
                    # outer-annotation pruning targeting flagged timecodes (converting dense outer
                    # annotations into zero-collision in-card highlights/underlines) and re-verify.
                    if vlm_qa.get('vision_used') and not vlm_qa.get('passed'):
                        if detail_cb:
                            detail_cb('正在自动精简外侧重叠批注并复检关键帧…')
                        pruned_plan = prune_markmap_storyboard_clutter(
                            solved_sb,
                            mm_layout,
                            mm_timing,
                            issues=vlm_qa.get('issues'),
                            segments=vlm_qa.get('segment_instructions'),
                            strip_all_outer=(mm_style == 'clean'),
                        )
                        pruned_style = 'clean' if mm_style == 'clean' else mm_style
                        solved_sb, _tl, preview_frames = build_markmap_player_and_preview(
                            work,
                            mm_layout,
                            mm_timing,
                            ai_plan=pruned_plan,
                            owner_persona=payload.get('owner_persona'),
                            prompt=payload.get('prompt', ''),
                            markmap_style=pruned_style,
                            badge_enabled=mm_badge_enabled,
                            allow_rule_fallback=False,
                            max_preview_frames=7,
                        )
                        auto_repaired = True
                        vlm_qa = _safe_audit_markmap(preview_frames, solved_sb)
                        candidates.append({
                            'label': 'pruned_targeted',
                            'ai_plan': pruned_plan,
                            'style': pruned_style,
                            'solved_sb': solved_sb,
                            'preview_frames': preview_frames,
                            'vlm_qa': vlm_qa,
                        })
                    # Round 4 (rich mode only): if dense outer clutter STILL triggered VLM issues,
                    # fall back to 100% card-internal strokes (zero outer collision guaranteed) so the
                    # user gets a clean playable video instead of losing the whole render job!
                    if mm_style == 'rich' and vlm_qa.get('vision_used') and not vlm_qa.get('passed'):
                        if detail_cb:
                            detail_cb('正在切换卡内零碰撞标注方案并最终复检…')
                        clean_plan = prune_markmap_storyboard_clutter(
                            solved_sb,
                            mm_layout,
                            mm_timing,
                            strip_all_outer=True,
                        )
                        solved_sb, _tl, preview_frames = build_markmap_player_and_preview(
                            work,
                            mm_layout,
                            mm_timing,
                            ai_plan=clean_plan,
                            owner_persona=payload.get('owner_persona'),
                            prompt=payload.get('prompt', ''),
                            markmap_style='clean',
                            badge_enabled=mm_badge_enabled,
                            allow_rule_fallback=False,
                            max_preview_frames=7,
                        )
                        auto_repaired = True
                        vlm_qa = _safe_audit_markmap(preview_frames, solved_sb)
                        candidates.append({
                            'label': 'pruned_in_card',
                            'ai_plan': clean_plan,
                            'style': 'clean',
                            'solved_sb': solved_sb,
                            'preview_frames': preview_frames,
                            'vlm_qa': vlm_qa,
                        })

                    # Pick the best verified 0-warning candidate (passing candidate first, else fewest issues)
                    passing = [c for c in candidates if c['vlm_qa'].get('passed')]
                    if passing:
                        best = passing[-1]
                    else:
                        best = min(
                            candidates,
                            key=lambda c: (len(c['vlm_qa'].get('issues') or []), -candidates.index(c)),
                        )
                    if best is not candidates[-1]:
                        solved_sb, _tl, preview_frames = build_markmap_player_and_preview(
                            work,
                            mm_layout,
                            mm_timing,
                            ai_plan=best['ai_plan'],
                            owner_persona=payload.get('owner_persona'),
                            prompt=payload.get('prompt', ''),
                            markmap_style=best['style'],
                            badge_enabled=mm_badge_enabled,
                            allow_rule_fallback=False,
                            max_preview_frames=7,
                        )
                        vlm_qa = best['vlm_qa']
                    else:
                        solved_sb = best['solved_sb']
                        preview_frames = best['preview_frames']
                        vlm_qa = best['vlm_qa']

                    qa_best_effort = bool(vlm_qa.get('vision_used') and not vlm_qa.get('passed'))
                    if qa_best_effort:
                        auto_repaired = True
                        LOG.warning(
                            'Markmap VLM QA did not fully pass after %d candidate passes (%s); proceeding with cleanest 0-warning candidate (%s, issues=%d)',
                            len(candidates),
                            str(vlm_qa.get('summary') or '')[:120],
                            best['label'],
                            len(vlm_qa.get('issues') or []),
                        )
                    (work / 'markmap_qa_report.json').write_text(
                        json.dumps({
                            'pre_render_qa_done': True,
                            'timeline_warnings': 0,
                            'preview_frames': [{'time': f['time'], 'mean_luma': f['mean_luma']} for f in preview_frames],
                            'vlm_qa_used': bool(vlm_qa.get('vision_used')),
                            'vlm_qa_passed': bool(vlm_qa.get('vision_used') and vlm_qa.get('passed')),
                            'qa_best_effort': qa_best_effort,
                            'selected_candidate': best['label'],
                            'vlm_qa_summary': str(vlm_qa.get('summary') or ''),
                            'vlm_qa_issues': vlm_qa.get('issues') or [],
                            'auto_repaired': auto_repaired,
                        }, ensure_ascii=False, indent=2),
                        encoding='utf-8',
                    )
            elif payload.get('scheme') == 'flat':
                if payload.get('quality') == 'refined':
                    from scripts.flat_canvas_sandbox import smoke_check_flat_canvas, validate_flat_canvas_js

                    bp_path = work / 'flat_blueprint.json'
                    scene_path = work / 'flat_canvas_scene.js'
                    qa_path = work / 'flat_canvas_qa_report.json'
                    detail_cb = getattr(_JOB_CONTEXT, 'detail', None)
                    cached_refined = False
                    if resuming and bp_path.is_file() and scene_path.is_file():
                        try:
                            json.loads(bp_path.read_text(encoding='utf-8'))
                            if validate_flat_canvas_js(scene_path.read_text(encoding='utf-8'))[0]:
                                cached_refined = True
                        except (OSError, ValueError):
                            cached_refined = False
                    if not cached_refined:
                        (work / 'flat_plan.json').unlink(missing_ok=True)
                        if detail_cb:
                            detail_cb('正在以高推理强度规划全片世界观、统一隐喻与微镜头蓝图…')
                        blueprint = direct_flat_blueprint(
                            app,
                            title=payload.get('title') or '',
                            body=payload.get('body') or '',
                            captions=captions,
                            duration=audio_duration,
                            prompt=payload.get('prompt', ''),
                            owner_persona=payload.get('owner_persona'),
                            calibration_context=calibration_context,
                        )
                        bp_path.write_text(json.dumps(blueprint, ensure_ascii=False, indent=2), encoding='utf-8')

                        stage('rendering', 42)
                        if detail_cb:
                            detail_cb('正在编写本集专属 Canvas 2D 动效程序（沙箱隔离执行）…')
                        prev_canvas_file = work / 'calibration_prev_canvas.js'
                        prev_canvas_code = ''
                        if calibration_context and prev_canvas_file.is_file():
                            try:
                                prev_canvas_code = prev_canvas_file.read_text(encoding='utf-8')
                            except OSError:
                                prev_canvas_code = ''
                        scene_js = author_flat_canvas_js(
                            app,
                            title=payload.get('title') or '',
                            body=payload.get('body') or '',
                            blueprint=blueprint,
                            captions=captions,
                            duration=audio_duration,
                            prompt=payload.get('prompt', ''),
                            owner_persona=payload.get('owner_persona'),
                            calibration_context=calibration_context,
                            previous_code=prev_canvas_code,
                        )
                        preview_dir = work / '_flat_canvas_previews'
                        shutil.rmtree(preview_dir, ignore_errors=True)
                        smoke = smoke_check_flat_canvas(
                            scene_js,
                            duration=audio_duration,
                            subtitles=captions,
                            title=blueprint.get('title') or payload.get('title') or '',
                            chapters=blueprint.get('chapters') or [],
                            cuts=blueprint.get('cuts') or [],
                            owner_persona=payload.get('owner_persona'),
                            out_dir=preview_dir,
                        )
                        auto_repaired = False
                        if not smoke.get('ok'):
                            if detail_cb:
                                detail_cb(f"浏览器预检发现问题（{smoke.get('reason', '脚本异常')}），正在自动定向修复…")
                            scene_js = author_flat_canvas_js(
                                app,
                                title=payload.get('title') or '',
                                body=payload.get('body') or '',
                                blueprint=blueprint,
                                captions=captions,
                                duration=audio_duration,
                                prompt=payload.get('prompt', ''),
                                owner_persona=payload.get('owner_persona'),
                                calibration_context=calibration_context,
                                repair_feedback=f"浏览器安全或渲染预检未通过：{smoke.get('reason')}",
                                previous_code=scene_js,
                            )
                            shutil.rmtree(preview_dir, ignore_errors=True)
                            smoke = smoke_check_flat_canvas(
                                scene_js,
                                duration=audio_duration,
                                subtitles=captions,
                                title=blueprint.get('title') or payload.get('title') or '',
                                chapters=blueprint.get('chapters') or [],
                                cuts=blueprint.get('cuts') or [],
                                owner_persona=payload.get('owner_persona'),
                                out_dir=preview_dir,
                            )
                            auto_repaired = True
                        if not smoke.get('ok'):
                            shutil.rmtree(preview_dir, ignore_errors=True)
                            raise RenderError(f"平涂深度画布预检未通过：{smoke.get('reason') or '脚本校验失败'}")

                        stage('rendering', 44)
                        if detail_cb:
                            detail_cb('正在对 5 张真实渲染关键帧进行视觉构图抽检…')
                        vlm_qa = audit_flat_canvas_preview_frames(
                            app,
                            preview_frames=smoke.get('frames') or [],
                            blueprint=blueprint,
                            title=blueprint.get('title') or payload.get('title') or '',
                            duration=audio_duration,
                        )
                        if vlm_qa.get('vision_used') and not vlm_qa.get('passed') and vlm_qa.get('fix_prompt'):
                            if detail_cb:
                                detail_cb('视觉抽检发现构图或遮挡问题，正在执行定向修复与复检…')
                            repaired_js = author_flat_canvas_js(
                                app,
                                title=payload.get('title') or '',
                                body=payload.get('body') or '',
                                blueprint=blueprint,
                                captions=captions,
                                duration=audio_duration,
                                prompt=payload.get('prompt', ''),
                                owner_persona=payload.get('owner_persona'),
                                calibration_context=calibration_context,
                                repair_feedback=str(vlm_qa['fix_prompt']),
                                previous_code=scene_js,
                            )
                            shutil.rmtree(preview_dir, ignore_errors=True)
                            repaired_smoke = smoke_check_flat_canvas(
                                repaired_js,
                                duration=audio_duration,
                                subtitles=captions,
                                title=blueprint.get('title') or payload.get('title') or '',
                                chapters=blueprint.get('chapters') or [],
                                cuts=blueprint.get('cuts') or [],
                                owner_persona=payload.get('owner_persona'),
                                out_dir=preview_dir,
                            )
                            if repaired_smoke.get('ok'):
                                scene_js = repaired_js
                                smoke = repaired_smoke
                                auto_repaired = True
                                vlm_qa = audit_flat_canvas_preview_frames(
                                    app,
                                    preview_frames=smoke.get('frames') or [],
                                    blueprint=blueprint,
                                    title=blueprint.get('title') or payload.get('title') or '',
                                    duration=audio_duration,
                                )
                        scene_path.write_text(scene_js, encoding='utf-8')
                        qa_path.write_text(
                            json.dumps({
                                'smoke_ok': True,
                                'frames': [{'time': f['time'], 'mean_luma': f['mean_luma'], 'std_luma': f['std_luma']} for f in (smoke.get('frames') or [])],
                                'vlm_qa_used': bool(vlm_qa.get('vision_used')),
                                'vlm_qa_passed': bool(vlm_qa.get('passed', True)),
                                'vlm_qa_summary': str(vlm_qa.get('summary') or ''),
                                'vlm_qa_issues': vlm_qa.get('issues') or [],
                                'auto_repaired': auto_repaired,
                            }, ensure_ascii=False, indent=2),
                            encoding='utf-8',
                        )
                        shutil.rmtree(preview_dir, ignore_errors=True)
                else:
                    (work / 'flat_canvas_scene.js').unlink(missing_ok=True)
                    (work / 'flat_blueprint.json').unlink(missing_ok=True)
                    flat_plan_path = work / 'flat_plan.json'
                    from scripts.flat_runtime import require_flat_plan
                    cached_plan = None
                    if resuming and flat_plan_path.is_file():
                        try:
                            from .video_director import validate_flat_creation
                            candidate = require_flat_plan(json.loads(flat_plan_path.read_text(encoding='utf-8')), audio_duration)
                            validate_flat_creation(candidate, payload.get('body'))
                            cached_plan = candidate
                        except (OSError, ValueError, TypeError):
                            LOG.info('Discarding invalid flat plan for %s', work.name)
                    if not cached_plan:
                        flat_plan = direct_flat_storyboard(
                            app, requester=payload.get('requested_by'), draft_id=payload.get('draft_id'),
                            title=payload.get('title') or '',
                            body=payload.get('body') or '',
                            captions=captions,
                            duration=audio_duration,
                            prompt=payload.get('prompt', ''),
                            owner_persona=payload.get('owner_persona'),
                            calibration_context=calibration_context,
                        )
                        require_flat_plan(flat_plan, audio_duration)
                        flat_plan_path.write_text(json.dumps(flat_plan, ensure_ascii=False), encoding='utf-8')
            else:
                from scripts.video_story import require_directed_storyboard
                storyboard_path = work / 'storyboard.json'
                directed = None
                if resuming and storyboard_path.is_file():
                    try:
                        cached_sb = json.loads(storyboard_path.read_text(encoding='utf-8'))
                        require_directed_storyboard(cached_sb, audio_duration, payload.get('quality'))
                        if cached_sb:
                            if payload.get('owner_persona'):
                                cached_sb['persona'] = dict(payload['owner_persona'])
                            else:
                                cached_sb.pop('persona', None)
                            directed = cached_sb
                            LOG.info('Resuming pixel media job %s: reusing saved storyboard.json', Path(work).name)
                    except (OSError, ValueError):
                        directed = None
                if directed is None:
                    directed = direct_storyboard(
                        app,
                        title=payload.get('title') or '',
                        body=payload.get('body') or '',
                        captions=captions,
                        scheme=payload.get('scheme', 'pixel'),
                        variant=payload.get('variant', 'arcade'),
                        aspect_ratio=normalize_aspect_ratio(payload.get('scheme', 'pixel'), payload.get('aspect_ratio')),
                        prompt=payload.get('prompt', ''),
                        quality=payload.get('quality', 'ai'),
                        owner_persona=payload.get('owner_persona'),
                        generic_title=payload.get('generic_title') or '',
                        audio_duration=audio_duration,
                        calibration_context=calibration_context,
                        requester=payload.get('requested_by'),
                        draft_id=payload.get('draft_id'),
                    )
                    require_directed_storyboard(directed, audio_duration, payload.get('quality'))
                    (work / 'custom_beats.js').unlink(missing_ok=True)
                    storyboard_path.write_text(json.dumps(directed, ensure_ascii=False), encoding='utf-8')
                custom_file = work / 'custom_beats.js'
                if payload.get('scheme') == 'lanshu' and payload.get('quality') == 'refined':
                    from .video_director import validate_custom_beats_js
                    if resuming and custom_file.is_file() and validate_custom_beats_js(custom_file.read_text())[0]:
                        return
                    stage('rendering', 43)
                    custom_js = author_lanshu_beats_js(
                        app,
                        title=payload.get('title') or '',
                        variant=payload.get('variant', 'editorial'),
                        storyboard=directed,
                        captions=captions,
                        prompt=payload.get('prompt', ''),
                        owner_persona=payload.get('owner_persona'),
                        calibration_context=calibration_context,
                    )
                    if not custom_js:
                        raise RenderError('蓝书精修动效脚本未生成或多次校验未通过，可重试或切换「标准智能编排」')
                    ok_js, js_reason = validate_custom_beats_js(custom_js)
                    if not ok_js:
                        raise RenderError(f'蓝书精修动效脚本校验失败（{js_reason}），已停止生成')
                    custom_file.write_text(custom_js, encoding='utf-8')
            if payload.get('scheme') == 'markmap' and not _verified_markmap_plan(work):
                raise RenderError('导图未通过预览和时间轴校验，请重新编排')
            record = _director_checkpoint(work, payload, signature)
            temporary = checkpoint.with_suffix('.tmp')
            temporary.write_text(json.dumps(record), encoding='utf-8')
            temporary.replace(checkpoint)
        except RenderError:
            raise
        except Exception as exc:
            LOG.warning('AI video director failed for %s (%s)', work.name, type(exc).__name__)
            reason = str(exc).splitlines()[0][:160] if isinstance(exc, ValueError) and str(exc) else type(exc).__name__
            if isinstance(exc, RuntimeError):
                reason = str(exc).split('：', 1)[0][:80] if str(exc).startswith(('导图', '思维导图', 'Markmap ', '缺少')) else '渲染准备失败，请检查运行环境'
            if any(part in reason.lower() for part in ('http', 'token', 'api_key', 'authorization', 'secret')):
                reason = '模型请求失败，请检查模型配置和连接'
            raise RenderError(f'AI 导演编排失败：{reason}') from None


def generate(work, payload, stage, *, minimax_config=None, chanjing_audio_creds=None, secrets=None, app=None):
    if app is not None:
        require_video_director(app, payload)
        # Fail fast before spending TTS / LLM tokens if client rendering is required and no thick client is online
        if (
            hasattr(app, 'state')
            and hasattr(app.state, 'Session')
            and payload.get('render_mode') != 'cloud_only'
            and payload.get('scheme') in ('flat', 'markmap', 'lanshu', 'pixel')
            and payload.get('requested_by')
        ):
            req_op = 'render.pixel_video' if payload.get('scheme') == 'pixel' else 'render.timeline_video'
            with app.state.Session() as db:
                req_user = db.get(User, str(payload.get('requested_by') or '').strip())
                if not _find_online_timeline_client_info(db, req_user, required_op=req_op):
                    raise RenderError(_NO_CLIENT_FALLBACK_MSG)
    resuming = bool(payload.get('_resuming'))
    is_calibration = bool(payload.get('calibration_of'))
    saved_audio = (resuming or payload.get('reuse_audio')) and _saved_narration_valid(work)
    if payload.get('reuse_audio') and not saved_audio:
        raise RenderError('已选复用的配音或字幕损坏，未重新扣费合成，请检查原任务')
    if saved_audio:
        LOG.info(
            '%s pixel media job %s: reusing saved narration.wav & captions.json',
            'Calibrating' if is_calibration else 'Resuming',
            Path(work).name,
        )
        stage('calibrating' if is_calibration else 'rendering', 20 if is_calibration else 40)
    elif payload.get('voice') == 'custom_audio':
        from scripts.markmap_runtime import ingest_custom_audio_and_srt
        stage('narrating', 18)
        detail_cb = getattr(_JOB_CONTEXT, 'detail', None)
        if detail_cb:
            detail_cb('正在解析自录配音与字幕时间轴（优先以当前审批稿件为基准）…')
        audio_file = work / str(payload.get('custom_audio_file') or '')
        srt_file = (work / str(payload['custom_srt_file'])) if payload.get('custom_srt_file') else None
        try:
            ingest_custom_audio_and_srt(
                audio_file,
                srt_path=srt_file,
                draft_body=payload.get('body') or '',
                use_draft_script=bool(payload.get('use_draft_script', True)),
                work_dir=work,
            )
        except Exception as exc:
            raise RenderError(str(exc) or '自录配音解析失败') from None
        stage('narrating', 34)
    elif payload.get('voice') in CHANJING_AUDIO_VOICES:
        generate_chanjing_narration(work, payload, chanjing_audio_creds, stage)
    else:
        generate_minimax_narration(work, payload, minimax_config or {}, secrets, stage)
    if app is not None:
        direct_video_inputs(app, work, payload, stage)
    manifest = work / 'job.json'
    manifest.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
    if payload.get('scheme') in ('lanshu', 'markmap', 'flat', 'pixel'):
        if _try_render_timeline_via_client(app, work, payload, stage):
            return

    def _run_server_renderer():
        narration_sec = 0.0
        try:
            with wave.open(str(work / 'narration.wav'), 'rb') as wf:
                if wf.getframerate() > 0:
                    narration_sec = wf.getnframes() / float(wf.getframerate())
        except (OSError, EOFError, wave.Error):
            narration_sec = 0.0
        if payload.get('scheme') == 'lanshu':
            stage('rendering', 45)
            run_command([sys.executable, str(ROOT / 'scripts/lanshu_video.py'), '--manifest', str(manifest)],
                        work, max(LANSHU_RENDER_TIMEOUT, int(narration_sec * 12) + 300),
                        '蓝书完整渲染失败，请联系管理员检查 HyperFrames 运行环境',
                        progress=lambda percent: stage('rendering', percent))
        elif payload.get('scheme') == 'markmap':
            stage('rendering', 45)
            run_command([sys.executable, str(ROOT / 'scripts/markmap_video.py'), '--manifest', str(manifest)],
                        work, max(MARKMAP_RENDER_TIMEOUT, int(narration_sec * 12) + 300),
                        '思维导图视频渲染失败，请联系管理员检查 Markmap 运行环境',
                        progress=lambda percent: stage('rendering', percent))
        elif payload.get('scheme') == 'flat':
            stage('rendering', 45)
            run_command([sys.executable, str(ROOT / 'scripts/flat_video.py'), '--manifest', str(manifest)],
                        work, max(FLAT_RENDER_TIMEOUT, int(narration_sec * 15) + 300),
                        '平涂矢量视频渲染失败，请联系管理员检查平涂渲染环境',
                        progress=lambda percent: stage('rendering', percent))
        else:
            stage('rendering', 45)
            run_command([render_python(), str(ROOT / 'scripts/pixel_video.py'), '--manifest', str(manifest),
                         '--skill-dir', str(skill_dir())], work, max(1800, int(narration_sec * 10) + 300),
                        '视频渲染失败，请联系管理员',
                        progress=lambda percent: stage('rendering', percent))

    _run_server_renderer()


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
                                  'lease_until', 'worker_lock', 'worker_slot', 'graceful_restart')}
    row.payload = {**row.payload, 'status': status, 'error': error,
                   'progress': 100 if status == 'ready' else row.payload['progress']}
    row.updated_at = now()


def clean_job_files(work, keep=()):
    if not work.is_dir():
        return
    if not keep:
        shutil.rmtree(work, ignore_errors=True)
        return
    for path in work.iterdir():
        if path.name not in keep:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink()


def fail_job(row, work, error):
    if (row.payload.get('cover_only') or row.payload['status'] == 'covering') and files_ready(work, ('video.mp4',)):
        row.payload = {**row.payload, 'cover_only': False, 'cover_error': error}
        clean_job_files(work, {filename for filename, _ in OUTPUTS.values()} | set(CALIBRATION_ARTIFACTS))
        finish(row, 'ready')
        return
    if completed_cloud_video(row.payload):
        keep = ((*TRANSITION_SOURCES, 'presenter-source.mp4', 'cover-portrait.png', 'cover-landscape.png')
                if row.payload.get('transition_person') else (*FRAMEVIDEO_SOURCES, 'captions.json'))
        clean_job_files(work, keep)
    else:
        clean_job_files(work)
    finish(row, 'failed', error)


def run_once(app, *, lane: Literal['cloud', 'local'] | None = None, slot: str | None = None):
    """Claim and run one queued video job in decoupled lanes.

    - `lane='local'` (`pixel` / `lanshu`): strictly 1 concurrent local renderer (`pixel-media-local.lock`).
    - `lane='cloud'` (`framevideo`): up to `cloud_video_concurrency()` concurrent cloud waits
      (`pixel-media-cloud-1.lock`, `pixel-media-cloud-2.lock`, ...) fully decoupled from local rendering.
    - `lane=None` (default, backwards-compatible): probes lanes with queued/running jobs in FIFO order.
    """
    if lane is not None:
        slots = (slot,) if slot else lane_slots(lane)
        for cand_slot in slots:
            with _slot_lock_path(app.state.data_dir, cand_slot).open('a') as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    continue
                return run_locked(app, lane=lane, slot=cand_slot)
        return False

    # lane=None: discover which lanes have queued or running work (preserving FIFO across lanes)
    candidate_lanes: list[Literal['cloud', 'local']] = []
    with app.state.Session() as db:
        for row in db.scalars(jobs().where(Record.payload['status'].as_string() == 'queued')
                              .order_by(Record.created_at, Record.id)):
            row_lane = job_lane(row.payload)
            if row_lane not in candidate_lanes:
                candidate_lanes.append(row_lane)
        for row in db.scalars(jobs().where(Record.payload['status'].as_string().in_(RUNNING))):
            row_lane = job_lane(row.payload)
            if row_lane not in candidate_lanes:
                candidate_lanes.append(row_lane)
    if not candidate_lanes:
        return False

    for cand_lane in candidate_lanes:
        for cand_slot in lane_slots(cand_lane):
            with _slot_lock_path(app.state.data_dir, cand_slot).open('a') as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    continue
                if run_locked(app, lane=cand_lane, slot=cand_slot):
                    return True
                # Slot was free and checked this lane (e.g. reclaimed dead job or no queued item in lane)
                break
    return False


def run_locked(app, *, lane: Literal['cloud', 'local'] | None = None, slot: str = 'local'):
    # Lock-free read pre-check using literal json_extract expression so SQLite hits ix_records_kind_status (<0.1ms).
    with app.state.Session() as probe_db:
        has_work = probe_db.scalar(
            select(Record.id)
            .where(
                Record.kind == KIND,
                text("json_extract(payload, '$.status') IN ('queued', 'calibrating', 'narrating', 'presenting', 'rendering', 'covering')"),
            )
            .limit(1)
        )
    if not has_work:
        return False
    credits_svc = getattr(app.state, 'credits', None)
    stale_video_ops = []
    settled_video_ops = []
    early_failed = False
    early_fail_op = None
    active_credits_op_id = None
    with app.state.Session.begin() as db:
        db.connection().exec_driver_sql('BEGIN IMMEDIATE')
        lane_blocked = False
        for running in db.scalars(jobs().where(Record.payload['status'].as_string().in_(RUNNING))):
            running_lane = job_lane(running.payload)
            owner_slot = running.payload.get('worker_slot')
            lease_expired = running.payload.get('lease_until', '') < now()
            is_dead = False
            if lease_expired:
                is_dead = True
            elif owner_slot == slot:
                # We hold exclusive flock on `slot`, so any running job owned by `slot` crashed/restarted.
                is_dead = True
            elif running.payload.get('worker_lock'):
                if owner_slot:
                    # Only probe another slot when checking the same lane or general recovery
                    if lane is None or running_lane == lane:
                        is_dead = _lock_file_free(_slot_lock_path(app.state.data_dir, owner_slot))
                else:
                    # Legacy pre-slot job used global pixel-media.lock
                    is_dead = _lock_file_free(app.state.data_dir / 'pixel-media.lock')

            if is_dead and running.payload.get('cancel_requested'):
                running_work = job_root(app, running.id)
                op_key = 'cover_credits_op_id' if running.payload.get('cover_only') else 'credits_op_id'
                if running.payload.get(op_key):
                    stale_video_ops.append(running.payload.get(op_key))
                fail_job(running, running_work, running.payload.get('cancel_message') or '任务已被终止')
                continue
            if is_dead:
                running_work = job_root(app, running.id)
                is_cover_stage = running.payload.get('status') == 'covering' or bool(running.payload.get('cover_only'))
                if (
                    is_cover_stage
                    and files_ready(running_work, ('video.mp4',))
                    and int(running.payload.get('cover_restart_retries') or 0) < 1
                ):
                    # Video already finished before restart; settle video credits (if full job) and auto-resume cover once
                    if not running.payload.get('cover_only') and running.payload.get('credits_op_id'):
                        settled_video_ops.append(running.payload.get('credits_op_id'))
                    next_payload = {
                        k: v for k, v in running.payload.items()
                        if k not in ('lease_until', 'worker_lock', 'worker_slot', 'graceful_restart')
                    }
                    next_payload.update({
                        'status': 'queued',
                        'cover_only': True,
                        'cover_restart_retries': int(running.payload.get('cover_restart_retries') or 0) + 1,
                        'cover_error': None,
                        'error': None,
                    })
                    running.payload = next_payload
                    running.updated_at = now()
                    continue
                if (
                    completed_cloud_video(running.payload)
                    and int(running.payload.get('restart_retries') or 0) < MAX_RESTART_RETRIES
                ):
                    next_retries = int(running.payload.get('restart_retries') or 0) + 1
                    next_payload = {
                        k: v for k, v in running.payload.items()
                        if k not in ('lease_until', 'worker_lock', 'worker_slot', 'graceful_restart')
                    }
                    next_payload.update({
                        'status': 'queued',
                        'progress': 0,
                        'recovering': True,
                        'restart_retries': next_retries,
                        'error': None,
                    })
                    running.payload = next_payload
                    running.updated_at = now()
                    LOG.warning('Auto-requeued completed cloud video job %s after restart (attempt %d/%d)',
                                running.id, next_retries, MAX_RESTART_RETRIES)
                    continue
                if _can_auto_resume_job(running.payload, running_work):
                    next_retries = int(running.payload.get('restart_retries') or 0) + 1
                    next_payload = {
                        k: v for k, v in running.payload.items()
                        if k not in ('lease_until', 'worker_lock', 'worker_slot', 'graceful_restart')
                    }
                    next_payload.update({
                        'status': 'queued',
                        'progress': 0,
                        'restart_retries': next_retries,
                        'error': None,
                    })
                    running.payload = next_payload
                    running.updated_at = now()
                    LOG.warning('Auto-requeued interrupted video job %s from checkpoint (attempt %d/%d)',
                                running.id, next_retries, MAX_RESTART_RETRIES)
                    continue
                op_key = 'cover_credits_op_id' if running.payload.get('cover_only') else 'credits_op_id'
                if running.payload.get(op_key):
                    stale_video_ops.append(running.payload.get(op_key))
                fail_msg = (
                    '服务重启导致封面生成中断，视频已完整保存，点击「重试生成高清封面」即可补生成'
                    if is_cover_stage and files_ready(running_work, ('video.mp4',))
                    else (
                        '服务多次重启导致视频生成中断，请点击重新生成'
                        if int(running.payload.get('restart_retries') or 0) >= MAX_RESTART_RETRIES
                        else '生成进程已中断'
                    )
                )
                fail_job(running, running_work, fail_msg)
            elif not running.payload.get('worker_lock') and (lane is None or running_lane == lane):
                # Legacy lease-only deployment without flock still active in this lane
                lane_blocked = True
        if lane_blocked:
            return False

        queued_rows = list(db.scalars(
            jobs().where(Record.payload['status'].as_string() == 'queued')
            .order_by(Record.created_at, Record.id)
        ))
        row = next(
            (cand for cand in queued_rows if lane is None or job_lane(cand.payload) == lane),
            None,
        )
        if not row:
            return False
        key = row.id
        work = job_root(app, key)
        draft = still_writable(db, row)
        saved = settings(db)
        minimax_job_owner = row.payload.get('requested_by')
        minimax_job_scope = row.payload.get('minimax_credential_scope')
        minimax_config = resolve_job_minimax_config(db, minimax_job_owner, minimax_job_scope, app.state.secrets)
        image_settings = cover_settings(db)
        cover_only = row.payload.get('cover_only', False)
        api_covers = bool(image_settings.get('enabled'))
        scheme = row.payload.get('scheme', 'pixel')
        framevideo = scheme == 'framevideo'
        transition = bool(row.payload.get('transition_person'))
        recovering = row.payload.get('recovering') and completed_cloud_video(row.payload)
        local_recovery = recovering and cloud_sources_ready(work, transition)
        is_calibration = bool(row.payload.get('calibration_of'))
        reuse_audio = bool(row.payload.get('reuse_audio') and _saved_narration_valid(work) and not framevideo)
        reused_covers = bool(row.payload.get('reused_covers'))
        personal_id = row.payload.get('personal_avatar_id')
        personal_voice_id = row.payload.get('personal_voice_id')
        using_chanjing_audio = not (recovering or cover_only or reuse_audio) and row.payload.get('voice') in CHANJING_AUDIO_VOICES
        using_minimax = not (recovering or cover_only or reuse_audio) and row.payload.get('voice') in ('minimax', 'male', 'female')
        chanjing_audio_job_scope = row.payload.get('chanjing_audio_credential_scope')
        chanjing_audio_creds = (
            resolve_chanjing_audio_credentials_for_job(db, minimax_job_owner, chanjing_audio_job_scope, app.state.secrets)
            if using_chanjing_audio else ()
        )
        agent = framevideo and row.payload.get('variant') == 'agent'
        ready = saved.get('enabled') and not recovering and not framevideo and (
            lanshu_runtime_ready() if scheme == 'lanshu'
            else flat_runtime_ready() if scheme == 'flat'
            else markmap_runtime_ready() if scheme == 'markmap'
            else jaycen_pixel_ready() if scheme == 'pixel' else render_ready()
        )
        chanjing_cred_source = 'none'
        job_requester = db.get(User, row.payload.get('requested_by'))
        if (framevideo or transition) and not cover_only:
            frame_config, credentials, chanjing_cred_source = effective_chanjing_settings(
                db, job_requester, app.state.secrets, agent=agent,
            )
            frame_enabled = chanjing_cred_source != 'none'
            ready = frame_enabled and credentials and (
                framevideo_runtime_ready() if framevideo else ready and transition_runtime_ready())
            if personal_id and not recovering:
                binding = person_binding(
                    db, job_requester, credentials, allow_system_fallback=(chanjing_cred_source == 'system'),
                ) if job_requester else None
                ready = ready and binding and binding['id'] == personal_id
            if personal_voice_id and not recovering:
                v_binding = voice_binding(db, job_requester, credentials) if job_requester else None
                ready = ready and v_binding and v_binding['id'] == personal_voice_id
        if using_minimax:
            ready = ready and minimax_tts.minimax_ready(minimax_config, app.state.secrets)
            if framevideo:
                ready = ready and transition_runtime_ready()
        if using_chanjing_audio:
            ready = ready and bool(chanjing_audio_creds)
            if framevideo:
                ready = ready and transition_runtime_ready()
        if recovering and not cover_only:
            ready = (framevideo_runtime_ready() if framevideo else
                     transition_runtime_ready() and files_ready(work, TRANSITION_SOURCES)) and (
                local_recovery or (frame_config.get('enabled') and credentials
                                   and row.payload.get('cloud_app_id', credentials[0]) == credentials[0]))
        if cover_only:
            ready = api_covers and files_ready(work, ('video.mp4',))
        cloning = not (recovering or cover_only) and row.payload['voice'] == 'clone'
        engine = row.payload.get('clone_engine', 'spark')
        runtime = clone_runtime(engine) if cloning and engine == clone_engine(saved) else {}
        if not draft or not ready or (cloning and not runtime):
            reason = '稿件版本、权限或生成配置已变更，请核对后重试'
            if draft and not ready and scheme == 'lanshu' and not (transition or recovering):
                reason = LANSHU_UNAVAILABLE
            early_failed = True
            early_fail_op = row.payload.get('cover_credits_op_id' if cover_only else 'credits_op_id')
            fail_job(row, work, reason)
            # Fall through cleanly to settle after commit
        else:
            active_credits_op_id = None if recovering else row.payload.get('cover_credits_op_id' if cover_only else 'credits_op_id')
            requested_covers = job_cover_ratios(row.payload)
            generic_title = _resolve_generic_title_for_draft(db, draft)
            owner_persona = _resolve_owner_persona_for_draft(db, job_requester, draft)
            if row.payload.get('markmap_badge_org') or row.payload.get('markmap_badge_license'):
                owner_persona = dict(owner_persona or {})
                if row.payload.get('markmap_badge_org'):
                    owner_persona['org'] = str(row.payload['markmap_badge_org'])[:28]
                if row.payload.get('markmap_badge_license'):
                    owner_persona['license_no'] = str(row.payload['markmap_badge_license'])[:36]
            payload = {'title': draft.payload['title'], 'generic_title': generic_title, 'draft_id': draft.id,
                       'body': draft.payload['body'],
                       'cover': draft.payload.get('cover') or '',
                       'publish_copy': draft.payload.get('publish_copy') or '',
                       'voice': row.payload['voice'],
                       'requested_by': row.payload.get('requested_by'),
                       'render_mode': row.payload.get('render_mode', 'auto'),
                       'prefer_client_lane': bool(row.payload.get('prefer_client_lane')),
                       'scheme': row.payload.get('scheme', 'pixel'), 'variant': row.payload.get('variant', 'arcade'),
                       'aspect_ratio': normalize_aspect_ratio(row.payload.get('scheme', 'pixel'), row.payload.get('aspect_ratio')),
                       'quality': normalize_quality(row.payload.get('quality')),
                       'prompt': row.payload.get('prompt', ''),
                       'owner_persona': owner_persona,
                       'external_covers': (not requested_covers) or api_covers}
            for field in ('transition_gender', 'public_avatar_id', 'personal_voice_id', 'personal_voice_name',
                          'personal_voice_source', 'minimax_voice_id', 'reference_file',
                          'chanjing_voice_id', 'chanjing_voice_name', 'chanjing_voice_source',
                          'calibration_of', 'calibration_round', 'calibration_feedback',
                          'calibration_focus_times', 'calibration_history', 'reuse_audio', 'reused_covers',
                          'markmap_style', 'markmap_badge_enabled', 'markmap_badge_org', 'markmap_badge_license',
                          'custom_outline_provided', 'use_draft_script',
                          'custom_audio_file', 'custom_srt_file', 'custom_audio_name', 'custom_srt_name'):
                if field in row.payload:
                    payload[field] = row.payload[field]
            if personal_id:
                payload['personal_avatar_id'] = personal_id
            if recovering:
                payload.update(video_task_id=row.payload['video_task_id'], audio_task_id=row.payload.get('audio_task_id'))
            work.mkdir(parents=True, exist_ok=True, mode=0o700)
            if cloning:
                if row.payload.get('reference_digest'):
                    reference = matching_reference(app, db, row)
                    if not reference:
                        early_failed = True
                        early_fail_op = row.payload.get('cover_credits_op_id' if cover_only else 'credits_op_id')
                        finish(row, 'failed', '个人参考音频已删除或更换，请重新提交')
                        shutil.rmtree(work, ignore_errors=True)
                    else:
                        audio, transcript = reference
                        path = work / 'reference.wav'
                        path.write_bytes(audio)
                        payload.update(runtime, clone_engine=engine, reference_audio=str(path), reference_text=transcript)
                else:
                    path = work / row.payload['reference_file']
                    transcript = row.payload['reference_text']
                    payload.update(runtime, clone_engine=engine, reference_audio=str(path), reference_text=transcript)
            if not early_failed:
                resuming_job = int(row.payload.get('restart_retries') or 0) > 0
                payload['_resuming'] = resuming_job
                init_status = 'covering' if cover_only else ('calibrating' if is_calibration else 'narrating')
                row.payload = {**row.payload, 'status': init_status, 'progress': 10,
                               'worker_lock': True, 'worker_slot': slot,
                               'lease_until': (datetime.now(timezone.utc) + timedelta(minutes=105 if framevideo or transition
                                                                                    else 65 if scheme in ('lanshu', 'flat') else 50)).isoformat()}
                lease = row.payload['lease_until']
                row.updated_at = now()

    def stage(status, progress):
        stop_message = None

        def _write():
            nonlocal stop_message
            stop_message = None
            with app.state.Session.begin() as db:
                db.connection().exec_driver_sql('BEGIN IMMEDIATE')
                row = db.get(Record, key)
                if row.payload.get('cancel_requested'):
                    stop_message = row.payload.get('cancel_message') or '任务已被终止'
                elif row.payload.get('lease_until') == lease and row.payload['progress'] < progress:
                    row.payload = {**row.payload, 'status': status, 'progress': progress}
                    row.updated_at = now()

        _run_db_write_with_retry(_write, label=f'stage({key[:8]},{status}:{progress})')
        if stop_message:
            raise RenderError(stop_message)

    cancel_state = {'at': 0.0}

    def cancel_check():
        if monotonic() - cancel_state['at'] < 3:
            return None
        cancel_state['at'] = monotonic()
        with app.state.Session() as db:
            row = db.get(Record, key)
            if row is None or row.payload.get('lease_until') != lease:
                return '生成任务已被更新或终止'
            if row.payload.get('cancel_requested'):
                return row.payload.get('cancel_message') or '任务已被终止'
        return None

    detail_state = {'at': 0.0, 'text': ''}

    def write_detail(text):
        if not text or text == detail_state['text'] or monotonic() - detail_state['at'] < 8:
            return
        detail_state.update(at=monotonic(), text=text)

        def _write():
            with app.state.Session.begin() as db:
                db.connection().exec_driver_sql('BEGIN IMMEDIATE')
                row = db.get(Record, key)
                if row is not None and row.payload.get('lease_until') == lease:
                    row.payload = {**row.payload, 'render_detail': text}
                    row.updated_at = now()

        try:
            _run_db_write_with_retry(_write, label=f'detail({key[:8]})', attempts=3, base_delay=0.1)
        except (OperationalError, sqlite3.OperationalError) as exc:
            if _is_sqlite_lock_error(exc):
                LOG.warning('Skipping cosmetic render_detail update for %s due to transient SQLite lock', key[:8])
                return
            raise

    def save_diagnosis(diag: dict):
        if not isinstance(diag, dict):
            return

        def _write():
            with app.state.Session.begin() as db:
                db.connection().exec_driver_sql('BEGIN IMMEDIATE')
                row = db.get(Record, key)
                if row is not None and row.payload.get('lease_until') == lease:
                    hist = list(row.payload.get('calibration_history') or [])
                    if hist and isinstance(hist[-1], dict):
                        hist[-1] = {**hist[-1], 'summary': diag.get('summary') or ''}
                    row.payload = {
                        **row.payload,
                        'calibration_diagnosis': diag,
                        'calibration_history': hist,
                    }
                    row.updated_at = now()

        _run_db_write_with_retry(_write, label=f'save_diagnosis({key[:8]})')

    def checkpoint(phase, state, task_id):
        def _write():
            with app.state.Session.begin() as db:
                db.connection().exec_driver_sql('BEGIN IMMEDIATE')
                row = db.get(Record, key)
                if row.payload.get('lease_until') != lease:
                    raise RenderError('生成任务已被更新，请核对数字人任务状态')
                if state == 'submitting':
                    req_u = db.get(User, row.payload.get('requested_by'))
                    cur_cfg, _, _ = effective_chanjing_settings(db, req_u, app.state.secrets, agent=agent)
                    if not still_writable(db, row) or cur_cfg != frame_config:
                        raise RenderError('稿件版本、权限或配置已变更，数字人服务未接收新的任务')
                    if personal_id:
                        binding = person_binding(
                            db, req_u, credentials, allow_system_fallback=(chanjing_cred_source == 'system'),
                        ) if req_u else None
                        if not binding or binding['id'] != personal_id:
                            raise RenderError('数字人形象绑定已变更，数字人服务未接收新的任务')
                    if personal_voice_id:
                        v_binding = voice_binding(db, req_u, credentials) if req_u else None
                        if not v_binding or v_binding['id'] != personal_voice_id:
                            raise RenderError('本人声音绑定已变更，数字人服务未接收新的任务')
                values = dict(row.payload)
                if state in ('submitting', 'submitted'):
                    values['cloud_pending'] = phase
                    values['cloud_task_id'] = task_id
                else:
                    values.pop('cloud_pending', None)
                    values.pop('cloud_task_id', None)
                if task_id:
                    values[phase + '_task_id'] = task_id
                if (framevideo or transition) and state in ('submitting', 'submitted'):
                    values['cloud_app_id'] = credentials[0]
                if (framevideo or transition) and phase == 'video' and state in ('completed', 'failed'):
                    values['cloud_video_state'] = state
                row.payload = values
                row.updated_at = now()

        _run_db_write_with_retry(_write, label=f'checkpoint({key[:8]},{phase}:{state})')

    for sop_id in settled_video_ops:
        if credits_svc is not None:
            credits_svc.settle_by_op_id(sop_id, success=True)
    for sop_id in stale_video_ops:
        if credits_svc is not None:
            credits_svc.settle_by_op_id(sop_id, success=False, error_message='生成进程已中断')
    if early_failed:
        if credits_svc is not None and early_fail_op:
            credits_svc.settle_by_op_id(early_fail_op, success=False, error_message='生成配置或权限已变更')
        return True

    op_state = credits_svc.recorder.bind_op_id(active_credits_op_id) if (credits_svc is not None and active_credits_op_id) else None
    op_cm = credits_svc.recorder.use_op(op_state) if (credits_svc is not None and op_state is not None) else None
    if op_cm is not None:
        op_cm.__enter__()
    with _ACTIVE_STATE_LOCK:
        _ACTIVE_JOBS[key] = lease
    error = None
    cover_error = None
    _JOB_CONTEXT.cancel_check = cancel_check
    _JOB_CONTEXT.detail = write_detail
    _JOB_CONTEXT.on_diagnosis = save_diagnosis
    covers_reused_ready = False
    try:
        if not cover_only:
            using_custom_rec = payload.get('voice') == 'custom_audio'
            orch_path = work / 'script_orchestration.json'
            if not recovering and not using_custom_rec and (payload.get('_resuming') or reuse_audio) and orch_path.is_file():
                try:
                    cached_orch = json.loads(orch_path.read_text(encoding='utf-8'))
                    if isinstance(cached_orch, dict):
                        if cached_orch.get('applied') and cached_orch.get('body'):
                            payload['raw_body'] = payload['body']
                            payload['body'] = cached_orch['body']
                        LOG.info('Pixel media job %s: reusing saved script_orchestration.json', work.name)
                except (OSError, ValueError):
                    pass
            elif not recovering and not reuse_audio and not using_custom_rec and llm_director_ready(app):
                try:
                    stage('narrating', 12)
                    orch = orchestrate_video_script(
                        app,
                        title=payload.get('title') or '',
                        body=payload.get('body') or '',
                        generic_title=payload.get('generic_title') or '',
                        scheme=payload.get('scheme', 'pixel'),
                        variant=payload.get('variant', 'arcade'),
                        prompt=payload.get('prompt', ''),
                        owner_persona=payload.get('owner_persona'),
                    )
                    orch_path.write_text(
                        json.dumps(orch, ensure_ascii=False), encoding='utf-8',
                    )
                    if orch.get('applied') and orch.get('body'):
                        payload['raw_body'] = payload['body']
                        payload['body'] = orch['body']
                except Exception as exc:
                    LOG.warning('Video script orchestration skipped for %s (%s): %s', work.name, type(exc).__name__, str(exc)[:180])
            outro_line = build_owner_outro_line(payload.get('owner_persona'))
            if outro_line:
                payload['outro_line'] = outro_line
                if not recovering and not reuse_audio and not using_custom_rec:
                    payload['body'] = append_owner_outro(payload.get('body') or '', payload.get('owner_persona'))
            if is_calibration and framevideo and not recovering:
                try:
                    stage('calibrating', 18)
                    write_detail('正在附带原视频审片诊断…')
                    diag = analyze_video_for_calibration(
                        app,
                        video_path=(work / 'calibration_source.mp4') if (work / 'calibration_source.mp4').is_file() else None,
                        scheme=payload.get('scheme', 'framevideo'),
                        variant=payload.get('variant', 'presenter'),
                        title=payload.get('title') or '',
                        body=payload.get('body') or '',
                        captions=[],
                        previous_plan=None,
                        feedback=payload.get('calibration_feedback') or '',
                        history=payload.get('calibration_history') or [],
                        focus_times=payload.get('calibration_focus_times') or [],
                        calibration_round=int(payload.get('calibration_round') or 1),
                    )
                    save_diagnosis(diag)
                except Exception as exc:
                    LOG.warning('Framevideo calibration diagnosis skipped (%s): %s', type(exc).__name__, str(exc)[:140])
            if recovering:
                if transition:
                    _call_with_optional_app(recover_transition, work, payload, stage, credentials, app=app)
                else:
                    _call_with_optional_app(recover_framevideo, work, payload, stage, credentials=credentials, app=app)
            elif framevideo:
                if using_chanjing_audio:
                    _call_with_optional_app(
                        generate_framevideo,
                        work, payload, stage, checkpoint,
                        credentials=credentials, chanjing_audio_creds=chanjing_audio_creds, secrets=app.state.secrets, app=app,
                    )
                elif using_minimax:
                    _call_with_optional_app(
                        generate_framevideo,
                        work, payload, stage, checkpoint,
                        credentials=credentials, minimax_config=minimax_config, secrets=app.state.secrets, app=app,
                    )
                else:
                    _call_with_optional_app(
                        generate_framevideo,
                        work, payload, stage, checkpoint, credentials=credentials, app=app,
                    )
            else:
                if using_chanjing_audio:
                    generate(
                        work, payload,
                        (lambda status, percent: stage(status, percent * 2 // 3)) if transition else stage,
                        chanjing_audio_creds=chanjing_audio_creds, secrets=app.state.secrets, app=app,
                    )
                elif using_minimax:
                    generate(
                        work, payload,
                        (lambda status, percent: stage(status, percent * 2 // 3)) if transition else stage,
                        minimax_config=minimax_config, secrets=app.state.secrets, app=app,
                    )
                else:
                    generate(
                        work, payload,
                        (lambda status, percent: stage(status, percent * 2 // 3)) if transition else stage,
                        app=app,
                    )
                if transition:
                    _call_with_optional_app(generate_transition, work, payload, stage, checkpoint, credentials, app=app)
        video = work / 'video.mp4'
        if not video.is_file() or not 0 < video.stat().st_size <= MEDIA_LIMIT:
            raise RenderError('生成文件缺失或超过 100 MB')
        covers_reused_ready = bool(
            reused_covers
            and requested_covers
            and all((work / OUTPUTS[kind][0]).is_file() for kind in requested_covers)
        )
        if covers_reused_ready:
            pass
        elif requested_covers and api_covers:
            stage('covering', 99)
            generic_title_ref = str(payload.get('generic_title') or payload.get('title') or '').strip()
            title = (
                render_options(payload['prompt']).get('cover')
                or str(payload.get('title') or '').strip()
                or generic_title_ref
                or str(payload.get('cover') or '').strip()
            )
            try:
                _call_video_covers(
                    work,
                    image_settings,
                    app.state.secrets,
                    title,
                    payload['body'],
                    requested_covers,
                    reference_title=generic_title_ref,
                    scheme=payload.get('scheme', ''),
                    variant=payload.get('variant', ''),
                    user_prompt=payload.get('prompt', ''),
                    publish_copy=payload.get('publish_copy', ''),
                )
            except IntegrationError as exc:
                cover_error = str(exc)
        elif requested_covers and payload['external_covers']:
            cover_error = '视频已生成，请管理员启用封面生图后补生成高清封面'
        required_files = [OUTPUTS['video'][0], *(OUTPUTS[kind][0] for kind in requested_covers)]
        if not cover_error and any(not (work / filename).is_file() or not 0 < (work / filename).stat().st_size <= MEDIA_LIMIT
                                   for filename in required_files):
            raise RenderError('生成文件缺失或超过 100 MB')
    except RenderError as exc:
        error = str(exc)
    except Exception as exc:
        LOG.warning('Pixel media task %s failed (%s)', key, type(exc).__name__)
        error = '视频生成遇到错误，请检查运行环境后重试'
    finally:
        _JOB_CONTEXT.cancel_check = None
        _JOB_CONTEXT.detail = None
        _JOB_CONTEXT.on_diagnosis = None
        with _ACTIVE_STATE_LOCK:
            if _ACTIVE_JOBS.get(key) == lease:
                _ACTIVE_JOBS.pop(key, None)
        if op_cm is not None:
            op_cm.__exit__(None, None, None)

    def _finalize_job():
        nonlocal error
        with app.state.Session.begin() as db:
            db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            row = db.get(Record, key)
            if row.payload.get('lease_until') != lease:
                return False
            if row.payload.get('cancel_requested'):
                error = row.payload.get('cancel_message') or '任务已被终止'
            req_u_end = db.get(User, row.payload.get('requested_by'))
            end_frame_cfg, _, end_frame_source = effective_chanjing_settings(
                db, req_u_end, app.state.secrets, agent=agent,
            ) if (framevideo or transition) else ({}, (), 'none')
            generation_enabled = ((end_frame_source != 'none') if framevideo else settings(db).get('enabled'))
            if (not still_writable(db, row) or (not cover_only and not local_recovery and not generation_enabled)
                    or ((framevideo or transition) and not (cover_only or local_recovery) and end_frame_cfg != frame_config)
                    or (using_minimax and not minimax_tts.minimax_ready(
                        resolve_job_minimax_config(db, minimax_job_owner, minimax_job_scope, app.state.secrets),
                        app.state.secrets,
                    ))
                    or (using_chanjing_audio and not resolve_chanjing_audio_credentials_for_job(
                        db, minimax_job_owner, chanjing_audio_job_scope, app.state.secrets,
                    ))
                    or (cloning and clone_engine(settings(db)) != engine)):
                error = '生成期间稿件版本、权限或配置已变化，请重新提交'
            elif row.payload.get('reference_digest') and not matching_reference(app, db, row):
                error = '个人参考音频已删除或更换，请重新提交'
            if row.payload.get('cancel_requested'):
                error = row.payload.get('cancel_message') or '任务已被终止'
            if error:
                row.payload = {k: v for k, v in row.payload.items() if k not in ('render_detail', 'cancel_requested', 'cancel_message', 'cancel_by')}
                fail_job(row, work, error)
            else:
                render_meta = {}
                for meta_name in ('flat-render.json', 'markmap-render.json', 'lanshu-render.json', 'pixel-render.json'):
                    meta_file = work / meta_name
                    if meta_file.is_file():
                        try:
                            parsed_meta = json.loads(meta_file.read_text(encoding='utf-8'))
                            if isinstance(parsed_meta, dict):
                                render_meta = parsed_meta
                                break
                        except (OSError, ValueError):
                            pass
                keep = {filename for filename, _ in OUTPUTS.values()} | set(CALIBRATION_ARTIFACTS)
                if cover_error:
                    keep.add(video_covers.CACHE_DIR)
                clean_job_files(work, keep)
                extra_meta = {}
                if scheme in ('flat', 'pixel', 'lanshu') and not cover_only:
                    plan_file = (
                        (work / 'flat_blueprint.json')
                        if (scheme == 'flat' and (work / 'flat_blueprint.json').is_file())
                        else (work / ('flat_plan.json' if scheme == 'flat' else 'storyboard.json'))
                    )
                    if plan_file.is_file():
                        try:
                            plan_data = json.loads(plan_file.read_text(encoding='utf-8'))
                            if scheme == 'flat' and plan_file.name == 'flat_plan.json' and isinstance(plan_data, dict) and 'learning_stats' in plan_data:
                                from .flat_learning import lesson_from_plan
                                extra_meta['flat_lesson'] = lesson_from_plan(plan_data)
                                extra_meta['learning_stats'] = plan_data['learning_stats']
                            elif scheme in ('pixel', 'lanshu') and isinstance(plan_data, dict):
                                from .video_learning import extract_storyboard_lesson
                                sb_lesson = extract_storyboard_lesson(plan_data, scheme)
                                if sb_lesson:
                                    extra_meta['storyboard_lesson'] = sb_lesson
                                if isinstance(plan_data.get('learning_stats'), dict):
                                    extra_meta['learning_stats'] = plan_data['learning_stats']
                            brief = plan_data.get('brief') if isinstance(plan_data, dict) else None
                            keys = ('question', 'point', 'thread')
                            if isinstance(brief, dict) and all(isinstance(brief.get(k), str) and brief[k] for k in keys):
                                extra_meta['director_brief'] = {k: brief[k][:300] for k in keys}
                        except (OSError, ValueError):
                            LOG.info('Director brief unavailable for %s', work.name)
                    if scheme == 'flat' and (work / 'flat_canvas_qa_report.json').is_file():
                        try:
                            extra_meta['flat_canvas_qa'] = json.loads((work / 'flat_canvas_qa_report.json').read_text(encoding='utf-8'))
                        except (OSError, ValueError):
                            pass
                if render_meta:
                    if render_meta.get('storyboard_source'):
                        extra_meta['director_mode'] = render_meta['storyboard_source']
                    if render_meta.get('lanshu_engine'):
                        extra_meta['render_engine'] = render_meta['lanshu_engine']
                    elif render_meta.get('pixel_engine'):
                        extra_meta['render_engine'] = f"{render_meta['pixel_engine']}_{render_meta.get('aspect_ratio', '16:9')}"
                        if 'jaycen_coverage' in render_meta:
                            extra_meta['jaycen_coverage'] = render_meta['jaycen_coverage']
                    elif render_meta.get('resolution'):
                        extra_meta['render_engine'] = f"pixkit_{render_meta.get('aspect_ratio', '16:9')}"
                    if render_meta.get('beats_source'):
                        extra_meta['beats_source'] = render_meta['beats_source']
                    if render_meta.get('timing'):
                        extra_meta['word_timing'] = render_meta['timing']
                    if render_meta.get('render_node_name'):
                        extra_meta['render_node_name'] = render_meta['render_node_name']
                    if render_meta.get('render_metrics'):
                        extra_meta['render_metrics'] = render_meta['render_metrics']
                    if isinstance(render_meta.get('qa'), dict):
                        extra_meta['markmap_qa'] = render_meta['qa']
                if not requested_covers:
                    row.payload = {**row.payload, **extra_meta, 'cover_only': False, 'cover_error': None, 'cover_source': 'none'}
                elif covers_reused_ready:
                    row.payload = {
                        **row.payload,
                        **extra_meta,
                        'cover_only': False,
                        'cover_error': None,
                        'cover_source': row.payload.get('cover_source') or 'image_api',
                    }
                elif payload['external_covers']:
                    row.payload = {**row.payload, **extra_meta, 'cover_only': False, 'cover_error': cover_error,
                                   'cover_source': None if cover_error else 'image_api'}
                elif extra_meta:
                    row.payload = {**row.payload, **extra_meta}
                row.payload = {k: v for k, v in row.payload.items() if k != 'render_detail'}
                finish(row, 'ready')
            return True

    if not _run_db_write_with_retry(_finalize_job, label=f'finalize({key[:8]})'):
        return True
    if credits_svc is not None and active_credits_op_id:
        credits_svc.settle_by_op_id(
            active_credits_op_id,
            success=(error is None),
            actual_units=(len(requested_covers) if cover_only else None),
            error_message=error or '',
        )
    return True
