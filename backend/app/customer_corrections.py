"""Customer correction tracking & admin notifications for modifications to default-skill outputs.

Records whenever a customer modifies or customizes content/media produced by a default Skill
(copywriting drafts, rewrite adaptations, short-video generation parameters, social cards,
WeChat layout orchestration, AI covers) and surfaces unread alerts to administrators.
"""
from __future__ import annotations

from datetime import datetime, timezone
import html
from typing import Any

from fastapi import Depends
from pydantic import BaseModel, Field
from sqlalchemy import select

from .db import Record, User, live_record, now, uid
from .security import admin_only

KIND = 'customer_corrections'
ONBOARDING_KIND = 'user_onboarding'

SKILL_LABELS: dict[str, str] = {
    'ip-writer-skill-builder': '初始化通用写手',
    'default:ip-writer-skill-builder': '初始化通用写手',
    'viral-rewrite-writer': '复刻口播写手',
    'default:viral-rewrite-writer': '复刻口播写手',
    'original-video-writer': '原创口播写手',
    'default:original-video-writer': '原创口播写手',
    'gzh-writer': '公众号写手',
    'default:gzh-writer': '公众号写手',
    'tietu-writer': '图文贴写手',
    'default:tietu-writer': '图文贴写手',
    'moments-writer': '朋友圈写手',
    'default:moments-writer': '朋友圈写手',
    'pixel': '像素风视频 Skill',
    'lanshu': '蓝书动画视频 Skill',
    'framevideo': '数字人视频 Skill',
    'social_card': '一键排版卡片 Skill',
    'wechat_layout': '公众号智能排版 Skill',
    'ai_cover': 'AI 封面生成 Skill',
}

MODULE_LABELS: dict[str, str] = {
    'draft_edit': '文案审稿修改',
    'draft_rewrite': '文案改编改造',
    'video_media': '短视频生成改造',
    'social_card': '图文/朋友圈卡片改造',
    'wechat_layout': '公众号排版改造',
    'ai_cover': 'AI 封面改造',
}


def resolve_skill_label(skill_id: str | None, fallback: str = '') -> str:
    clean = str(skill_id or '').strip()
    if clean in SKILL_LABELS:
        return SKILL_LABELS[clean]
    if clean.startswith('default:') and clean[8:] in SKILL_LABELS:
        return SKILL_LABELS[clean[8:]]
    return fallback.strip() or clean or '默认生成 Skill'


def _clip(text: Any, limit: int = 800) -> str:
    raw = str(text if text is not None else '').strip()
    if len(raw) <= limit:
        return raw
    return raw[:limit] + f'…（共 {len(raw)} 字）'


def _parse_iso_seconds(ts: str | None) -> float | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(str(ts).replace('Z', '+00:00')).timestamp()
    except Exception:
        return None


def is_skill_generated_draft(payload: dict[str, Any] | None) -> bool:
    if not isinstance(payload, dict):
        return False
    return bool(
        payload.get('writer_snapshot')
        or payload.get('is_generic_draft')
        or payload.get('publish_derivative')
        or payload.get('parent_draft_id')
        or payload.get('material_id')
        or payload.get('skill')
    )


def draft_skill_identity(payload: dict[str, Any] | None) -> tuple[str, str]:
    p = payload or {}
    snap = p.get('writer_snapshot') if isinstance(p.get('writer_snapshot'), dict) else {}
    skill_id = str(p.get('skill') or snap.get('skill') or snap.get('id') or 'viral-rewrite-writer').strip()
    snap_name = str(snap.get('name') or p.get('writer_name') or '').strip()
    skill_name = resolve_skill_label(skill_id, snap_name)
    return skill_id, skill_name


def record_customer_correction(
    db,
    user: User | None,
    *,
    module: str,
    skill_id: str = '',
    skill_name: str = '',
    target_id: str = '',
    target_title: str = '',
    target_page: str = 'drafts',
    action_label: str = '',
    summary: str = '',
    changes: list[dict[str, Any]] | None = None,
    ip_id: str | None = None,
) -> Record | None:
    """Persist a customer correction log entry when default-skill output is modified/customized."""
    if user is None:
        return None
    clean_changes: list[dict[str, str]] = []
    for ch in (changes or []):
        if not isinstance(ch, dict):
            continue
        field_name = str(ch.get('field') or '').strip()
        before_val = _clip(ch.get('before', ''), 1200)
        after_val = _clip(ch.get('after', ''), 1200)
        if before_val == after_val and not ch.get('force'):
            continue
        clean_changes.append({
            'field': field_name or '内容',
            'before': before_val,
            'after': after_val,
        })
    if not clean_changes and not summary.strip():
        return None

    team_name = ''
    if getattr(user, 'team_id', None):
        team_row = db.get(Record, user.team_id)
        if team_row is not None and team_row.kind == 'teams':
            team_name = str((team_row.payload or {}).get('name') or '')

    resolved_skill_name = skill_name.strip() or resolve_skill_label(skill_id)
    module_label = MODULE_LABELS.get(module, module or '内容改造')
    ts_now = now()
    now_epoch = _parse_iso_seconds(ts_now) or datetime.now(timezone.utc).timestamp()

    # Coalesce rapid consecutive saves on the same target within 45s while still unread
    if target_id:
        recent_rows = db.scalars(
            select(Record)
            .where(Record.kind == KIND, Record.owner_id == user.id)
            .order_by(Record.updated_at.desc())
            .limit(8)
        ).all()
        for existing in recent_rows:
            if not live_record(existing, KIND):
                continue
            ep = existing.payload or {}
            if ep.get('module') != module or ep.get('target_id') != target_id:
                continue
            if ep.get('admin_read_by'):
                continue
            prev_epoch = _parse_iso_seconds(existing.updated_at or existing.created_at)
            if prev_epoch is not None and (now_epoch - prev_epoch) <= 45:
                merged_map: dict[str, dict[str, str]] = {
                    str(c.get('field') or ''): dict(c)
                    for c in (ep.get('changes') or [])
                    if isinstance(c, dict)
                }
                for ch in clean_changes:
                    fname = ch['field']
                    if fname in merged_map:
                        merged_map[fname] = {
                            'field': fname,
                            'before': merged_map[fname].get('before', ch['before']),
                            'after': ch['after'],
                        }
                    else:
                        merged_map[fname] = ch
                existing.payload = {
                    **ep,
                    'target_title': target_title.strip() or ep.get('target_title') or '未命名内容',
                    'action_label': action_label.strip() or ep.get('action_label') or module_label,
                    'summary': summary.strip() or ep.get('summary') or '',
                    'changes': list(merged_map.values()),
                    'updated_at': ts_now,
                }
                existing.updated_at = ts_now
                db.flush()
                return existing

    rec_id = uid()
    payload = {
        'user_id': user.id,
        'username': user.username,
        'user_name': user.name or user.username,
        'user_role': user.role,
        'team_id': getattr(user, 'team_id', None),
        'team_name': team_name,
        'module': module,
        'module_label': module_label,
        'skill_id': skill_id,
        'skill_name': resolved_skill_name,
        'target_id': target_id,
        'target_title': target_title.strip() or '未命名内容',
        'target_page': target_page,
        'action_label': action_label.strip() or module_label,
        'summary': summary.strip() or f'对「{resolved_skill_name}」生成结果进行了手动修改',
        'changes': clean_changes,
        'admin_read_by': [],
        'created_at': ts_now,
        'updated_at': ts_now,
    }
    row = Record(id=rec_id, kind=KIND, ip_id=ip_id, owner_id=user.id, payload=payload)
    db.add(row)
    db.flush()
    return row


def notification_id_for_correction(row: Record) -> str:
    ts = str((row.payload or {}).get('updated_at') or row.updated_at or row.created_at or '')[:19]
    return f'customer-correction:{row.id}:{ts}'


def is_correction_read_by_admin(row: Record, admin_id: str, read_ids: set[str] | None = None, read_all_before: str = '') -> bool:
    p = row.payload or {}
    read_by = p.get('admin_read_by') or []
    if isinstance(read_by, list) and admin_id in read_by:
        return True
    nid = notification_id_for_correction(row)
    if read_ids and nid in read_ids:
        return True
    ts = str(p.get('updated_at') or row.updated_at or row.created_at or '')
    if read_all_before and ts and ts <= read_all_before:
        return True
    return False


def unread_corrections_count(db, admin_user: User, read_ids: set[str] | None = None, read_all_before: str = '') -> int:
    if not admin_user or admin_user.role != 'admin':
        return 0
    rows = db.scalars(select(Record).where(Record.kind == KIND)).all()
    count = 0
    for r in rows:
        if not live_record(r, KIND):
            continue
        if not is_correction_read_by_admin(r, admin_user.id, read_ids=read_ids, read_all_before=read_all_before):
            count += 1
    return count


def user_onboarding_seen(db, user: User) -> bool:
    rec = db.get(Record, f'user-onboarding:{user.id}')
    if rec and isinstance(rec.payload, dict) and rec.payload.get('seen'):
        return True
    return False


def mark_user_onboarding_seen(db, user: User) -> dict[str, Any]:
    key = f'user-onboarding:{user.id}'
    rec = db.get(Record, key)
    payload = {'seen': True, 'seen_at': now(), 'user_id': user.id}
    if rec is None:
        rec = Record(id=key, kind=ONBOARDING_KIND, owner_id=user.id, payload=payload)
        db.add(rec)
    else:
        rec.payload = {**(rec.payload or {}), **payload}
        rec.updated_at = now()
    db.flush()
    return {'ok': True, 'onboarding_seen': True}


class MarkCorrectionsReadInput(BaseModel):
    ids: list[str] = Field(default_factory=list, max_length=200)
    all: bool = False


def build_svg_cover_placeholder(platform: str, title: str) -> str:
    plat = html.escape((platform or '精选笔记').strip()[:10])
    clean_title = (title or '精选内容').strip()
    lines: list[str] = []
    chunk = 11
    for i in range(0, min(len(clean_title), 44), chunk):
        lines.append(html.escape(clean_title[i:i + chunk]))
    if len(clean_title) > 44 and lines:
        lines[-1] = lines[-1][:-1] + '…'
    if not lines:
        lines = ['精选对标内容']

    palette = {
        '小红书': ('#fff1f2', '#ffe4e6', '#e11d48', '#881337'),
        '抖音': ('#eef2ff', '#e0e7ff', '#4338ca', '#1e1b4b'),
        '视频号': ('#ecfdf5', '#d1fae5', '#059669', '#064e3b'),
    }.get(platform, ('#f8fafc', '#e2e8f0', '#2563eb', '#0f172a'))
    bg1, bg2, accent, ink = palette

    text_nodes = ''.join(
        f'<text x="32" y="{170 + idx * 46}" fill="{ink}" font-size="28" font-weight="700" '
        f'font-family="-apple-system,BlinkMacSystemFont,PingFang SC,Microsoft YaHei,sans-serif">{line}</text>'
        for idx, line in enumerate(lines)
    )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="360" height="480" viewBox="0 0 360 480">'
        f'<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
        f'<stop offset="0%" stop-color="{bg1}"/><stop offset="100%" stop-color="{bg2}"/>'
        f'</linearGradient></defs>'
        f'<rect width="360" height="480" rx="20" fill="url(#g)"/>'
        f'<rect x="20" y="20" width="320" height="440" rx="16" fill="#ffffff" fill-opacity="0.78"/>'
        f'<rect x="32" y="44" width="{max(84, len(plat) * 22 + 28)}" height="36" rx="18" fill="{accent}"/>'
        f'<text x="46" y="68" fill="#ffffff" font-size="18" font-weight="700" '
        f'font-family="-apple-system,BlinkMacSystemFont,PingFang SC,Microsoft YaHei,sans-serif">{plat}</text>'
        f'{text_nodes}'
        f'<line x1="32" y1="406" x2="328" y2="406" stroke="{bg2}" stroke-width="2"/>'
        f'<text x="32" y="436" fill="#64748b" font-size="16" '
        f'font-family="-apple-system,BlinkMacSystemFont,PingFang SC,Microsoft YaHei,sans-serif">图文笔记封面预览</text>'
        f'</svg>'
    )


def register(app, get_db, current, audit):
    @app.post('/api/auth/onboarding-seen')
    def complete_onboarding(user=Depends(current), db=Depends(get_db)):
        return mark_user_onboarding_seen(db, user)

    @app.get('/api/ops/customer-corrections')
    def list_customer_corrections(
        module: str = '',
        user_id: str = '',
        skill: str = '',
        unread_only: bool = False,
        q: str = '',
        limit: int = 100,
        user=Depends(current),
        db=Depends(get_db),
    ):
        admin_only(user)
        from .notifications import _load_read_state

        read_ids, read_all_before = _load_read_state(db, user.id)
        bounded = max(1, min(int(limit or 100), 300))
        kw = (q or '').strip().lower()

        rows = [
            r for r in db.scalars(select(Record).where(Record.kind == KIND).order_by(Record.updated_at.desc()))
            if live_record(r, KIND)
        ]

        users_map: dict[str, dict[str, str]] = {}
        modules_count: dict[str, int] = {}
        skills_map: dict[str, str] = {}
        total_unread = 0
        filtered_items: list[dict[str, Any]] = []

        for r in rows:
            p = dict(r.payload or {})
            is_read = is_correction_read_by_admin(r, user.id, read_ids=read_ids, read_all_before=read_all_before)
            if not is_read:
                total_unread += 1
            uid_val = str(p.get('user_id') or r.owner_id or '')
            uname = str(p.get('user_name') or p.get('username') or uid_val)
            if uid_val and uid_val not in users_map:
                users_map[uid_val] = {
                    'id': uid_val,
                    'name': uname,
                    'username': str(p.get('username') or ''),
                    'role': str(p.get('user_role') or ''),
                    'team_name': str(p.get('team_name') or ''),
                }
            mod_val = str(p.get('module') or '')
            if mod_val:
                modules_count[mod_val] = modules_count.get(mod_val, 0) + 1
            sk_id = str(p.get('skill_id') or '')
            if sk_id and sk_id not in skills_map:
                skills_map[sk_id] = str(p.get('skill_name') or resolve_skill_label(sk_id))

            if module and mod_val != module:
                continue
            if user_id and uid_val != user_id:
                continue
            if skill and sk_id != skill:
                continue
            if unread_only and is_read:
                continue
            if kw:
                hay = ' '.join([
                    uname,
                    str(p.get('username') or ''),
                    str(p.get('team_name') or ''),
                    str(p.get('module_label') or ''),
                    str(p.get('skill_name') or ''),
                    str(p.get('target_title') or ''),
                    str(p.get('action_label') or ''),
                    str(p.get('summary') or ''),
                    ' '.join(f"{c.get('field','')} {c.get('before','')} {c.get('after','')}" for c in (p.get('changes') or []) if isinstance(c, dict)),
                ]).lower()
                if kw not in hay:
                    continue

            filtered_items.append({
                'id': r.id,
                **p,
                'read': is_read,
                'notification_id': notification_id_for_correction(r),
                'created_at': p.get('created_at') or r.created_at,
                'updated_at': p.get('updated_at') or r.updated_at or r.created_at,
            })

        return {
            'items': filtered_items[:bounded],
            'total': len(filtered_items),
            'all_count': len(rows),
            'unread_count': total_unread,
            'modules': [
                {'id': k, 'label': MODULE_LABELS.get(k, k), 'count': modules_count.get(k, 0)}
                for k in MODULE_LABELS
            ],
            'users': list(users_map.values()),
            'skills': [{'id': k, 'name': v} for k, v in skills_map.items()],
        }

    @app.post('/api/ops/customer-corrections/read')
    def mark_customer_corrections_read(
        data: MarkCorrectionsReadInput,
        user=Depends(current),
        db=Depends(get_db),
    ):
        admin_only(user)
        target_set = set(data.ids or [])
        marked_nids: list[str] = []
        rows = db.scalars(select(Record).where(Record.kind == KIND)).all()
        for r in rows:
            if not live_record(r, KIND):
                continue
            if not data.all and r.id not in target_set:
                continue
            p = dict(r.payload or {})
            read_by = list(p.get('admin_read_by') or [])
            if user.id not in read_by:
                read_by.append(user.id)
                r.payload = {**p, 'admin_read_by': read_by}
            marked_nids.append(notification_id_for_correction(r))

        if marked_nids:
            state_key = f'notification-state:{user.id}'
            s_row = db.get(Record, state_key)
            sp = dict(s_row.payload) if s_row and isinstance(s_row.payload, dict) else {'read_ids': [], 'read_all_before': ''}
            r_ids = list(sp.get('read_ids') or [])
            seen = set(r_ids)
            for nid in marked_nids:
                if nid not in seen:
                    r_ids.append(nid)
                    seen.add(nid)
            sp['read_ids'] = r_ids[-400:]
            if s_row is None:
                db.add(Record(id=state_key, kind='notification_state', owner_id=user.id, payload=sp))
            else:
                s_row.payload = sp
                s_row.updated_at = now()
        db.flush()
        audit(db, user, '标记客户纠错记录已读', 'all' if data.all else f'count={len(marked_nids)}')
        return {'ok': True, 'marked': len(marked_nids)}
