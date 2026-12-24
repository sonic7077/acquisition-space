"""CRM domain service: customers, follow-ups, medical reports, policies, proposals, WeChat/WorkBuddy sync, and shared KB filing."""
from __future__ import annotations

from datetime import date, timedelta
import hashlib
import hmac
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
from typing import Any

from fastapi import HTTPException
import httpx
from sqlalchemy import select

from ..db import Record, User, as_record, business_today, live_record, mark_deleted, now, uid
from ..knowledge import shared_documents, text_from
from ..knowledge_categories import (
    CUSTOMER_ROOT_ID,
    ensure_customer_category,
    get_user_tree,
    is_customer_category,
    sanitize_customer_dir_name,
    save_user_tree,
)
from ..security import can_record
from .ai_pipeline import (
    DEFAULT_SOURCE_TAG_RULES,
    DEFAULT_SUMMARY_SKILL_PROMPT,
    EXCHANGE_FILE_CATEGORIES,
    EXCHANGE_FILE_CATEGORY_MAP,
    MEDIA_IMAGE_EXTENSIONS,
    analyze_customer_mindset_and_daily_logs,
    classify_customer_exchange_file,
    extract_chat_media_references,
    generate_product_recommendation,
    get_owner_manual_context,
    infer_source_from_tags,
    normalize_conversation_item,
    parse_media_filename_meta,
    process_wechat_conversation,
    split_chat_text_by_day,
    summarize_medical_report,
)
from .file_extractor import (
    EXTRACTABLE_FILE_EXTENSIONS,
    EXTRACT_METHOD_LABELS,
    extract_attachment_text,
)
from .archive_dispatcher import (
    dispatch_single_file_to_crm_modules,
    infer_member_hint_from_path,
    unpack_and_dispatch_zip_archive,
)

FOLLOW_LEVELS = ('A-高意向', 'B-持续跟进', 'C-潜在培育', 'D-已成交老客', 'E-暂缓')
CUSTOMER_SOURCES = ('抖音', '小红书', '视频号', '公众号', '转介绍', '缘故', '老客复购', '微信私域', '其他')
DEAL_STATUSES = ('潜在沟通', '需求调研', '已出方案', '核保中', '已成交', '已流失')
POLICY_CATEGORIES = ('医疗险', '重疾险', '意外险', '定期寿险', '终身寿险', '年金险', '护理险', '财产险', '其他')

ALLOWED_CRM_FILE_EXTS = {
    '.pdf', '.docx', '.doc', '.xlsx', '.xls', '.pptx', '.ppt',
    '.csv', '.md', '.txt', '.rtf', '.ofd',
    '.png', '.jpg', '.jpeg', '.webp', '.gif',
    '.mp4', '.mov', '.mp3', '.m4a', '.wav',
    '.zip', '.rar', '.7z',
}
MAX_CRM_FILE_BYTES = 20 * 1024 * 1024
DUPLICATE_CHAT_KB_DOC_TYPES = frozenset({'wechat_daily', 'customer_intent_insight'})


def visible_crm(db, user, kind: str) -> list[Record]:
    rows = db.scalars(select(Record).where(Record.kind == kind).order_by(Record.updated_at.desc()))
    return [r for r in rows if live_record(r, kind) and can_record(db, user, r)]


# --- Incremental chat sync helpers (per-customer second-precision watermark + lossless per-day merge) ---
_CHAT_MSG_START_RE = re.compile(r'^\*\*(.+?)\*\*\s+`(\d{1,2}:\d{2}(?::\d{2})?)`')
_CHAT_INLINE_TS_RE = re.compile(r'^\[?\s*20\d{2}[-/.]\d{1,2}[-/.]\d{1,2}[ T](\d{1,2}:\d{2}(?::\d{2})?)')


def local_now_seconds() -> str:
    """Current Asia/Shanghai wall-clock time with second precision (`YYYY-MM-DD HH:MM:SS`)."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    return datetime.now(ZoneInfo('Asia/Shanghai')).strftime('%Y-%m-%d %H:%M:%S')


def _norm_hms(t: str) -> str:
    parts = t.split(':')
    if len(parts) == 2:
        parts.append('00')
    return ':'.join(p.zfill(2) for p in parts[:3])


def split_day_message_blocks(day: str, raw: str) -> list[tuple[str, str]]:
    """Split one day's chat text into `[("YYYY-MM-DD HH:MM:SS", block_text)]` keeping continuation lines with their message."""
    blocks: list[list[Any]] = []
    cur: list[Any] | None = None
    for ln in (raw or '').splitlines():
        s = ln.strip()
        if not s:
            continue
        m = _CHAT_MSG_START_RE.match(s) or _CHAT_INLINE_TS_RE.match(s)
        if m:
            t = m.group(m.lastindex or 1)
            cur = [f'{day} {_norm_hms(t)}', [s]]
            blocks.append(cur)
        elif cur is None:
            cur = [f'{day} 00:00:00', [s]]
            blocks.append(cur)
        else:
            cur[1].append(s)
    return [(k, '\n'.join(lines)) for k, lines in blocks]


def merge_day_chat_text(day: str, prev_raw: str, new_raw: str) -> str:
    """Losslessly union a stored day transcript with a newly exported one (dedupe identical messages, keep time order)."""
    seen: set[tuple[str, str]] = set()
    merged: list[tuple[str, str]] = []
    for key_t, txt in [*split_day_message_blocks(day, prev_raw), *split_day_message_blocks(day, new_raw)]:
        sig = (key_t, re.sub(r'\s+', ' ', txt))
        if sig in seen:
            continue
        seen.add(sig)
        merged.append((key_t, txt))
    merged.sort(key=lambda kv: kv[0])
    return '\n'.join(t for _, t in merged)


def latest_message_time(day: str, raw: str) -> str:
    keys = [k for k, _ in split_day_message_blocks(day, raw) if not k.endswith(' 00:00:00')]
    return max(keys) if keys else f'{day} 00:00:00'


def _day_hash(day: str, text: str) -> str:
    return hashlib.sha256(f'{day}\n{text}'.encode('utf-8')).hexdigest()


def require_crm_row(db, user, key: str, kind: str, *, write: bool = False) -> Record:
    row = db.get(Record, key)
    if not live_record(row, kind):
        raise HTTPException(404, '记录不存在或已删除')
    if not can_record(db, user, row, write=write):
        raise HTTPException(403, '没有此记录的操作权限' if write else '没有此记录的访问权限')
    return row


def upsert_customer_kb_doc(
    db,
    user,
    *,
    wechat_name: str,
    doc_title: str,
    doc_path: str,
    text: str,
    status: str = 'pending',
    crm_customer_id: str | None = None,
    crm_doc_type: str = 'wechat_summary',
    extra_meta: dict[str, Any] | None = None,
) -> tuple[Record, dict[str, Any]]:
    """Ensure `7-客户档案/<wechat_name>` exists in shared KB and create/update a document inside it."""
    dest = ensure_customer_category(db, user, wechat_name)
    clean_text = (text or '').strip()
    if not clean_text:
        raise HTTPException(422, '归档知识内容不能为空')
    content_hash = hashlib.sha256(clean_text.encode('utf-8')).hexdigest()
    meta = dict(extra_meta or {})
    existing_docs = [
        d for d in shared_documents(db, user)
        if d.owner_id == user.id
        and (d.payload or {}).get('category_id') == dest['category_id']
        and (d.payload or {}).get('path') == doc_path
    ]
    ts = now()
    if existing_docs:
        row = existing_docs[0]
        old_payload = dict(row.payload or {})
        meta_changed = any(old_payload.get(k) != v for k, v in meta.items() if v is not None)
        if old_payload.get('hash') == content_hash and not meta_changed:
            if status == 'verified' and old_payload.get('status') != 'verified':
                row.payload = {**old_payload, 'status': 'verified'}
                row.updated_at = ts
                db.flush()
            return row, dest
        history = list(old_payload.get('history') or [])
        if old_payload.get('text') and old_payload.get('hash') != content_hash:
            history.append({
                'text': old_payload['text'],
                'hash': old_payload.get('hash', ''),
                'changed_at': ts,
            })
        row.payload = {
            **old_payload,
            'title': doc_title,
            'path': doc_path,
            'text': clean_text,
            'hash': content_hash,
            'bytes': len(clean_text.encode('utf-8')),
            'status': status,
            'category_id': dest['category_id'],
            'category_path': dest['category_path'],
            'crm_customer_id': crm_customer_id or old_payload.get('crm_customer_id'),
            'crm_doc_type': crm_doc_type,
            'crm_wechat_name': dest['name'],
            'history': history[-20:],
            **meta,
        }
        row.updated_at = ts
        db.flush()
        return row, dest

    payload = {
        'title': doc_title,
        'path': doc_path,
        'text': clean_text,
        'hash': content_hash,
        'bytes': len(clean_text.encode('utf-8')),
        'status': status,
        'valid_until': None,
        'category_id': dest['category_id'],
        'category_path': dest['category_path'],
        'crm_customer_id': crm_customer_id,
        'crm_doc_type': crm_doc_type,
        'crm_wechat_name': dest['name'],
        'history': [],
        **meta,
    }
    row = Record(kind='knowledge', ip_id=None, owner_id=user.id, payload=payload)
    db.add(row)
    db.flush()
    return row, dest


def purge_duplicate_chat_kb_docs(
    db,
    user,
    *,
    customer_id: str | None = None,
    category_id: str | None = None,
) -> int:
    """Remove legacy duplicate pure-chat text docs (`wechat_daily` / `customer_intent_insight`) from `7-客户档案`.

    Daily chat logs & AI mindset/intent summaries live exclusively in `跟进与沟通纪要` (`crm_followup`),
    while `7-客户档案/<客户名>` focuses on files & images exchanged between the user and the customer.
    """
    removed_ids: set[str] = set()
    for d in shared_documents(db, user):
        if not can_record(db, user, d, write=True):
            continue
        dp = d.payload or {}
        if not is_customer_category(dp.get('category_id'), dp.get('category_path')):
            continue
        if customer_id and dp.get('crm_customer_id') != customer_id and (not category_id or dp.get('category_id') != category_id):
            continue
        dtype = str(dp.get('crm_doc_type') or '')
        dpath = str(dp.get('path') or '')
        is_dup_chat = (
            dtype in DUPLICATE_CHAT_KB_DOC_TYPES
            or dpath.startswith('微信按天记录_')
            or dpath.endswith('_客户想法与意图分析.md')
        )
        if is_dup_chat and not dp.get('crm_file_id'):
            mark_deleted(d, user.id)
            removed_ids.add(d.id)
    if removed_ids:
        for frow in visible_crm(db, user, 'crm_followup'):
            fp = frow.payload or {}
            if fp.get('kb_doc_id') in removed_ids and can_record(db, user, frow, write=True):
                frow.payload = {**fp, 'kb_doc_id': None}
        db.flush()
    return len(removed_ids)


def is_tag_sourced_customer(payload: dict[str, Any] | None) -> bool:
    """Return True iff the customer is a personal contact carrying at least one WeChat Contact Label."""
    p = payload or {}
    wxid = str(p.get('wechat_id') or '').strip().lower()
    if wxid.endswith('@chatroom'):
        return False
    tags = [str(t).strip() for t in (p.get('wechat_tags') or []) if str(t).strip()]
    return len(tags) > 0


def _remove_customer_kb_tree_nodes(
    db,
    user,
    *,
    remove_ids: set[str],
    remove_names_low: set[str],
) -> list[str]:
    """Remove specified child folder nodes under `7-客户档案` in `knowledge_tree` (keeping `customers-unassigned`)."""
    if not remove_ids and not remove_names_low:
        return []
    tree = get_user_tree(db, user)
    removed: list[str] = []
    changed = False
    for top in tree:
        if top.get('id') != CUSTOMER_ROOT_ID:
            continue
        kept_children = []
        for child in top.get('children') or []:
            cid = str(child.get('id') or '')
            cname_low = str(child.get('name') or '').strip().lower()
            if cid != 'customers-unassigned' and (cid in remove_ids or cname_low in remove_names_low):
                removed.append(cid)
                changed = True
                continue
            kept_children.append(child)
        if changed:
            top['children'] = kept_children
    if changed:
        save_user_tree(db, user, tree)
    return removed


def _is_safe_dedicated_export_root(root: Path) -> bool:
    try:
        resolved = root.resolve()
    except OSError:
        return False
    home_res = Path.home().resolve()
    if resolved in (Path('/'), home_res, home_res / 'Documents', home_res / 'Desktop', home_res / 'Downloads'):
        return False
    return resolved.exists() and resolved.is_dir()


def _recycle_dir_for(export_root: Path) -> Path:
    """Recoverable recycle area inside the export root (dot-prefixed so sync scanners ignore it)."""
    stamp = now().replace(':', '').replace('-', '')[:15]
    return export_root / '.crm_recycle' / stamp


def _move_to_recycle(item: Path, export_root: Path) -> bool:
    """Move a file/folder into `<export_root>/.crm_recycle/<ts>/` instead of permanently deleting it."""
    try:
        dest_dir = _recycle_dir_for(export_root)
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / item.name
        k = 2
        while dest.exists():
            dest = dest_dir / f'{item.name}_{k}'
            k += 1
        shutil.move(str(item), str(dest))
        return True
    except OSError:
        return False


def _remove_local_export_customer_artifacts(export_root: Path, names: set[str]) -> list[str]:
    """Move `<export_root>/<name>` folders and `与<name>聊天记录.*` root files of deleted customers into the recoverable recycle area."""
    if not _is_safe_dedicated_export_root(export_root):
        return []
    root_res = export_root.resolve()
    removed_paths: list[str] = []
    variants: set[str] = set()
    for raw in names:
        s = str(raw or '').strip()
        if not s:
            continue
        variants.add(s)
        variants.add(sanitize_customer_dir_name(s))
        variants.add(re.sub(r'[\\/:*?"<>|]', '_', s))

    for v in sorted(variants):
        if not v or v in ('.', '..') or '/' in v or '\\' in v:
            continue
        for sub_cand in (export_root / v, export_root / '个人' / v, export_root / '群聊' / v):
            try:
                sub_res = sub_cand.resolve()
            except OSError:
                continue
            if sub_res != root_res and sub_res.is_relative_to(root_res) and sub_cand.is_dir():
                if _move_to_recycle(sub_cand, export_root):
                    removed_paths.append(str(sub_cand))
        for ext in ('md', 'csv', 'html', 'txt'):
            for f_cand in (export_root / f'与{v}聊天记录.{ext}', export_root / f'{v}.{ext}'):
                try:
                    f_res = f_cand.resolve()
                except OSError:
                    continue
                if f_res != root_res and f_res.is_relative_to(root_res) and f_cand.is_file():
                    if _move_to_recycle(f_cand, export_root):
                        removed_paths.append(str(f_cand))
    return removed_paths


def delete_customer_cascade(
    app,
    db,
    user,
    cust: Record,
    *,
    remove_local_export_dir: bool = True,
) -> dict[str, Any]:
    """Delete a customer AND cascade-delete all associated follow-up texts, medical/policy/proposal records,
    KB documents, `7-客户档案/<客户名>` KB folder, `crm_file` binaries on disk, and local export folder/files.
    """
    cp = dict(cust.payload or {})
    cust_id = cust.id
    wname = str(cp.get('wechat_name') or cp.get('name') or '').strip()
    cname = str(cp.get('name') or wname).strip()
    clean_wname = sanitize_customer_dir_name(wname) if wname else ''
    kb_cat_id = str(cp.get('kb_category_id') or '').strip()
    kb_cat_path = str(cp.get('kb_category_path') or (f'7-客户档案/{clean_wname}' if clean_wname else '')).strip()

    counts = {
        'followups_deleted': 0,
        'kb_docs_deleted': 0,
        'kb_dirs_deleted': 0,
        'files_deleted': 0,
        'medical_deleted': 0,
        'policies_deleted': 0,
        'proposals_deleted': 0,
        'reviews_deleted': 0,
        'local_paths_deleted': [],
    }
    referenced_file_ids: set[str] = set()

    for kind, stat_key in (
        ('crm_followup', 'followups_deleted'),
        ('crm_medical_report', 'medical_deleted'),
        ('crm_policy', 'policies_deleted'),
        ('crm_proposal', 'proposals_deleted'),
    ):
        for row in visible_crm(db, user, kind):
            rp = row.payload or {}
            if rp.get('customer_id') == cust_id and can_record(db, user, row, write=True):
                if rp.get('file_id'):
                    referenced_file_ids.add(str(rp['file_id']))
                mark_deleted(row, user.id)
                counts[stat_key] += 1

    for rrow in visible_crm(db, user, 'crm_review_item'):
        rp = rrow.payload or {}
        if (
            rp.get('matched_customer_id') == cust_id
            or (wname and str(rp.get('wechat_name') or '').strip().lower() == wname.lower())
        ) and can_record(db, user, rrow, write=True):
            mark_deleted(rrow, user.id)
            counts['reviews_deleted'] += 1

    for drow in list(shared_documents(db, user)):
        dp = drow.payload or {}
        d_cat_id = str(dp.get('category_id') or '')
        d_cat_path = str(dp.get('category_path') or '')
        matches_cust = (
            dp.get('crm_customer_id') == cust_id
            or (kb_cat_id and d_cat_id == kb_cat_id)
            or (kb_cat_path and (d_cat_path == kb_cat_path or d_cat_path.startswith(kb_cat_path + '/')))
        )
        if matches_cust and can_record(db, user, drow, write=True):
            if dp.get('crm_file_id'):
                referenced_file_ids.add(str(dp['crm_file_id']))
            mark_deleted(drow, user.id)
            counts['kb_docs_deleted'] += 1

    # Soft-delete `crm_file` records and unlink physical binary files when unreferenced
    deleted_disk_names: set[str] = set()
    for frow in visible_crm(db, user, 'crm_file'):
        fp = frow.payload or {}
        if (fp.get('customer_id') == cust_id or frow.id in referenced_file_ids) and can_record(db, user, frow, write=True):
            if fp.get('disk_name'):
                deleted_disk_names.add(str(fp['disk_name']))
            mark_deleted(frow, user.id)
            counts['files_deleted'] += 1

    mark_deleted(cust, user.id)
    db.flush()

    if deleted_disk_names and app is not None and hasattr(app.state, 'data_dir'):
        still_used_disk = {
            str((r.payload or {}).get('disk_name') or '')
            for r in db.scalars(select(Record).where(Record.kind == 'crm_file'))
            if live_record(r, 'crm_file')
        }
        files_dir = Path(app.state.data_dir) / 'crm-files'
        storage = getattr(app.state, 'storage', None)
        for dname in deleted_disk_names - still_used_disk:
            if dname and '/' not in dname and '\\' not in dname:
                p_disk = files_dir / dname
                if p_disk.is_file():
                    try:
                        p_disk.unlink()
                    except OSError:
                        pass
                if storage is not None:
                    client = storage.read_client(db)
                    if client is not None:
                        client.delete_object(client.build_key(f'crm-files/{dname}'))

    # Remove `7-客户档案/<客户名>` directory node from `knowledge_tree`
    rem_ids = {kb_cat_id} if kb_cat_id else set()
    rem_names = {clean_wname.lower()} if clean_wname else set()
    removed_tree_ids = _remove_customer_kb_tree_nodes(db, user, remove_ids=rem_ids, remove_names_low=rem_names)
    counts['kb_dirs_deleted'] = len(removed_tree_ids)

    # Clean `synced_hashes` entry in `crm_wechat_sync_config`
    cfg_row = get_sync_config_row(db, user)
    cfg_p = dict(cfg_row.payload or {})
    sh = dict(cfg_p.get('synced_hashes') or {})
    sh_changed = False
    for k in list(sh.keys()):
        if k.strip().lower() in {x.lower() for x in (wname, cname, clean_wname) if x}:
            sh.pop(k, None)
            sh_changed = True
    if sh_changed:
        cfg_p['synced_hashes'] = sh
        cfg_row.payload = cfg_p
        cfg_row.updated_at = now()

    if remove_local_export_dir:
        local_dir = str(cfg_p.get('local_export_dir') or '').strip()
        if local_dir:
            counts['local_paths_deleted'] = _remove_local_export_customer_artifacts(
                Path(local_dir).expanduser(),
                {x for x in (wname, cname, clean_wname) if x},
            )

    db.flush()
    return {'deleted': cust_id, 'wechat_name': wname or cname, **counts}


def purge_untagged_customers(
    app,
    db,
    user,
    *,
    remove_local_export_dir: bool = True,
    audit_fn=None,
) -> dict[str, Any]:
    """Purge ALL customers that were not recognized via WeChat Contact Labels (group chats or untagged contacts),
    along with all their follow-up texts, KB docs, `7-客户档案/<名称>` folders, binary attachments, and local export folders.
    """
    all_writable = [r for r in visible_crm(db, user, 'crm_customer') if can_record(db, user, r, write=True)]
    untagged_rows = [r for r in all_writable if not is_tag_sourced_customer(r.payload)]
    kept_rows = [r for r in all_writable if is_tag_sourced_customer(r.payload)]

    removed_names: list[str] = []
    totals = {
        'customers_deleted': 0,
        'followups_deleted': 0,
        'kb_docs_deleted': 0,
        'kb_dirs_deleted': 0,
        'files_deleted': 0,
        'local_paths_deleted': [],
    }
    for urow in untagged_rows:
        res = delete_customer_cascade(app, db, user, urow, remove_local_export_dir=remove_local_export_dir)
        removed_names.append(res['wechat_name'])
        totals['customers_deleted'] += 1
        totals['followups_deleted'] += res['followups_deleted']
        totals['kb_docs_deleted'] += res['kb_docs_deleted']
        totals['kb_dirs_deleted'] += res['kb_dirs_deleted']
        totals['files_deleted'] += res['files_deleted']
        totals['local_paths_deleted'].extend(res['local_paths_deleted'])

    # Also prune any orphan `7-客户档案/<目录>` nodes & orphan KB docs that don't belong to any remaining tagged customer
    kept_cat_ids = {str((r.payload or {}).get('kb_category_id') or '').strip() for r in kept_rows} - {''}
    kept_names_low = {
        sanitize_customer_dir_name(str((r.payload or {}).get('wechat_name') or (r.payload or {}).get('name') or '')).lower()
        for r in kept_rows
    } - {''}

    tree = get_user_tree(db, user)
    orphan_cat_ids: set[str] = set()
    for top in tree:
        if top.get('id') != CUSTOMER_ROOT_ID:
            continue
        for child in top.get('children') or []:
            cid = str(child.get('id') or '')
            cname_low = str(child.get('name') or '').strip().lower()
            if cid != 'customers-unassigned' and cid not in kept_cat_ids and cname_low not in kept_names_low:
                orphan_cat_ids.add(cid)

    if orphan_cat_ids:
        for drow in list(shared_documents(db, user)):
            dp = drow.payload or {}
            if str(dp.get('category_id') or '') in orphan_cat_ids and can_record(db, user, drow, write=True):
                mark_deleted(drow, user.id)
                totals['kb_docs_deleted'] += 1
        pruned = _remove_customer_kb_tree_nodes(db, user, remove_ids=orphan_cat_ids, remove_names_low=set())
        totals['kb_dirs_deleted'] += len(pruned)

    # Clean remaining untagged / `@chatroom` folders & loose root chat files inside `local_export_dir`
    if remove_local_export_dir:
        cfg_row = get_sync_config_row(db, user)
        local_dir = str((cfg_row.payload or {}).get('local_export_dir') or '').strip()
        if local_dir:
            export_root = Path(local_dir).expanduser()
            if _is_safe_dedicated_export_root(export_root):
                root_res = export_root.resolve()
                kept_raw_names_low = kept_names_low | {
                    str((r.payload or {}).get('wechat_name') or '').strip().lower() for r in kept_rows
                }
                for item in sorted(export_root.iterdir()):
                    if item.name.startswith('.'):
                        continue
                    try:
                        ires = item.resolve()
                    except OSError:
                        continue
                    if ires == root_res or not ires.is_relative_to(root_res):
                        continue
                    if item.is_dir():
                        low_dir = item.name.strip().lower()
                        if low_dir in kept_raw_names_low:
                            continue
                        # Scratch root folders from flat group exports (`images`, `voice_days`, `voice_wav`, `群聊`)
                        if low_dir in {'images', 'voice_days', 'voice_wav', '群聊', '公众号'}:
                            if _move_to_recycle(item, export_root):
                                totals['local_paths_deleted'].append(str(item))
                            continue
                        # Check whether this customer subfolder has a `> 微信标签：` header on a personal contact
                        has_valid_tag = False
                        for md_fp in item.glob('*.md'):
                            try:
                                head_txt = md_fp.read_text(encoding='utf-8', errors='replace')[:1800]
                            except OSError:
                                continue
                            if '@chatroom' in head_txt:
                                has_valid_tag = False
                                break
                            if re.search(r'^>\s*(?:微信)?标签[：:]\s*\S+', head_txt, flags=re.M):
                                has_valid_tag = True
                        if not has_valid_tag:
                            if _move_to_recycle(item, export_root):
                                totals['local_paths_deleted'].append(str(item))
                    elif item.is_file():
                        low_fn = item.name.lower()
                        if low_fn == '转写统计.txt' or (item.name.startswith('与') and '聊天记录.' in item.name):
                            if _move_to_recycle(item, export_root):
                                totals['local_paths_deleted'].append(str(item))

    db.flush()
    if audit_fn:
        audit_fn(db, user, f'清理非微信标签来源客户及关联目录文件（共 {totals["customers_deleted"]} 位）', user.id)
    return {
        'ok': True,
        'removed_customers': removed_names,
        'remaining_tagged_customers': len(kept_rows),
        **totals,
    }


def find_customer_by_wechat(db, user, wechat_name: str, wechat_id: str = '') -> Record | None:
    target_name = (wechat_name or '').strip().lower()
    target_id = (wechat_id or '').strip().lower()
    for row in visible_crm(db, user, 'crm_customer'):
        if not can_record(db, user, row, write=True):
            continue
        p = row.payload or {}
        if target_id and str(p.get('wechat_id') or '').strip().lower() == target_id:
            return row
        if target_name and (
            str(p.get('wechat_name') or '').strip().lower() == target_name
            or str(p.get('name') or '').strip().lower() == target_name
        ):
            return row
    return None


def create_customer(db, user, data: dict[str, Any]) -> Record:
    name = str(data.get('name') or data.get('wechat_name') or '').strip()
    wechat_name = str(data.get('wechat_name') or name).strip()
    if not name:
        raise HTTPException(422, '请填写客户姓名或微信名称')
    kb_dest = ensure_customer_category(db, user, wechat_name)
    raw_tags = data.get('wechat_tags') or []
    if isinstance(raw_tags, str):
        wechat_tags = [t.strip() for t in raw_tags.replace('，', ',').split(',') if t.strip()]
    elif isinstance(raw_tags, list):
        wechat_tags = [str(t).strip() for t in raw_tags if str(t).strip()]
    else:
        wechat_tags = []
    family_members = data.get('family_members')
    if not isinstance(family_members, list) or not family_members:
        family_members = [{
            'id': uid(),
            'name': name,
            'relation': '本人',
            'age': str(data.get('age') or '').strip(),
            'occupation': str(data.get('occupation') or '').strip(),
            'health_notes': str(data.get('health_notes') or '').strip(),
        }]
    payload = {
        'name': name[:60],
        'wechat_name': wechat_name[:60],
        'wechat_remark': str(data.get('wechat_remark') or '').strip()[:80],
        'wechat_id': str(data.get('wechat_id') or '').strip()[:64],
        'phone': str(data.get('phone') or '').strip()[:30],
        'source': str(data.get('source') or '微信私域').strip()[:30],
        'wechat_tags': wechat_tags[:20],
        'follow_level': str(data.get('follow_level') or 'B-持续跟进').strip()[:30],
        'deal_status': str(data.get('deal_status') or '潜在沟通').strip()[:30],
        'has_proposal': bool(data.get('has_proposal', False)),
        'next_follow_up_at': str(data.get('next_follow_up_at') or '').strip()[:20] or None,
        'last_contact_at': str(data.get('last_contact_at') or business_today()).strip()[:20],
        'budget': str(data.get('budget') or '').strip()[:60],
        'summary': str(data.get('summary') or '').strip()[:2000],
        'family_members': family_members,
        'kb_category_id': kb_dest['category_id'],
        'kb_category_path': kb_dest['category_path'],
        'auto_synced': bool(data.get('auto_synced', False)),
        'source_channel': str(data.get('source_channel') or 'manual'),
    }
    row = Record(kind='crm_customer', ip_id=None, owner_id=user.id, payload=payload)
    db.add(row)
    db.flush()
    initial_note = str(data.get('initial_followup') or '').strip()
    if initial_note:
        create_followup(
            db,
            user,
            row,
            {
                'record_type': 'manual',
                'contact_date': business_today(),
                'summary': initial_note,
                'next_follow_up_at': payload['next_follow_up_at'],
            },
        )
    return row


def update_customer(db, user, customer_row: Record, data: dict[str, Any]) -> Record:
    p = dict(customer_row.payload or {})
    allowed = (
        'name', 'wechat_name', 'wechat_remark', 'wechat_id', 'phone', 'source',
        'follow_level', 'deal_status', 'has_proposal', 'next_follow_up_at',
        'last_contact_at', 'budget', 'summary', 'family_members', 'ai_insight',
    )
    for k in allowed:
        if k in data:
            p[k] = data[k]
    if 'wechat_tags' in data:
        raw_tags = data['wechat_tags']
        if isinstance(raw_tags, str):
            p['wechat_tags'] = [t.strip() for t in raw_tags.replace('，', ',').split(',') if t.strip()][:20]
        elif isinstance(raw_tags, list):
            p['wechat_tags'] = [str(t).strip() for t in raw_tags if str(t).strip()][:20]
    if not p.get('kb_category_id') and (p.get('wechat_name') or p.get('name')):
        dest = ensure_customer_category(db, user, p.get('wechat_name') or p.get('name'))
        p['kb_category_id'] = dest['category_id']
        p['kb_category_path'] = dest['category_path']
    customer_row.payload = p
    customer_row.updated_at = now()
    db.flush()
    return customer_row


def create_followup(db, user, customer_row: Record, data: dict[str, Any]) -> Record:
    summary = str(data.get('summary') or '').strip()
    raw_content = str(data.get('raw_content') or '').strip()
    if not summary and not raw_content:
        raise HTTPException(422, '请填写跟进总结或沟通纪要内容')
    record_type = str(data.get('record_type') or 'manual').strip()
    if record_type not in ('manual', 'wechat_ai', 'wechat_daily', 'meeting_minutes', 'proposal_comm'):
        record_type = 'manual'
    contact_date = str(data.get('contact_date') or business_today()).strip()[:20]
    next_follow_up = str(data.get('next_follow_up_at') or '').strip()[:20] or None
    kb_doc_id = data.get('kb_doc_id')
    if bool(data.get('sync_to_kb', False)) and not kb_doc_id:
        wechat_name = (customer_row.payload or {}).get('wechat_name') or (customer_row.payload or {}).get('name') or '微信客户'
        label = '沟通纪要' if record_type == 'meeting_minutes' else ('微信按天记录' if record_type == 'wechat_daily' else '跟进记录')
        thought_txt = str(data.get('thought_analysis') or '').strip()
        intent_txt = str(data.get('intent_analysis') or '').strip()
        extra_insight = ''
        if thought_txt or intent_txt:
            extra_insight = (
                '## 客户想法与意图分析\n'
                + (f'- **客户想法与思路**：{thought_txt}\n' if thought_txt else '')
                + (f'- **当日沟通意图**：{intent_txt}\n' if intent_txt else '')
                + '\n'
            )
        md_body = (
            f"# {label} — {wechat_name}（{contact_date}）\n\n"
            f"## 沟通总结\n{summary or '详见沟通原文'}\n\n"
            + extra_insight
            + (f"## 原始记录 / 聊天全文\n{raw_content}\n" if raw_content else '')
        )
        doc_path = f'微信按天记录_{contact_date}.md' if record_type == 'wechat_daily' else f'{label}_{contact_date}_{uid()[:6]}.md'
        kb_doc, dest = upsert_customer_kb_doc(
            db,
            user,
            wechat_name=wechat_name,
            doc_title=f'{wechat_name}-{label}-{contact_date}',
            doc_path=doc_path,
            text=md_body,
            status='verified',
            crm_customer_id=customer_row.id,
            crm_doc_type=record_type,
        )
        kb_doc_id = kb_doc.id
        if not (customer_row.payload or {}).get('kb_category_id'):
            customer_row.payload = {**(customer_row.payload or {}), 'kb_category_id': dest['category_id'], 'kb_category_path': dest['category_path']}

    payload = {
        'customer_id': customer_row.id,
        'record_type': record_type,
        'contact_date': contact_date,
        'summary': summary or raw_content[:260],
        'thought_analysis': str(data.get('thought_analysis') or '').strip()[:400],
        'intent_analysis': str(data.get('intent_analysis') or '').strip()[:400],
        'message_count': int(data.get('message_count') or 0),
        'day_hash': str(data.get('day_hash') or '').strip()[:80],
        'raw_content': raw_content,
        'next_action': str(data.get('next_action') or '').strip()[:300],
        'next_follow_up_at': next_follow_up,
        'source_ref': str(data.get('source_ref') or '').strip()[:120],
        'attachments': data.get('attachments') if isinstance(data.get('attachments'), list) else [],
        'kb_doc_id': kb_doc_id,
    }
    row = Record(kind='crm_followup', ip_id=None, owner_id=user.id, payload=payload)
    db.add(row)

    # Update customer's last_contact_at and next_follow_up_at
    cp = dict(customer_row.payload or {})
    if contact_date >= str(cp.get('last_contact_at') or ''):
        cp['last_contact_at'] = contact_date
    if next_follow_up:
        cp['next_follow_up_at'] = next_follow_up
    customer_row.payload = cp
    customer_row.updated_at = now()
    db.flush()
    return row


def save_crm_binary_file(app, db, user, *, filename: str, raw: bytes, customer_id: str, category: str) -> dict[str, Any]:
    if not raw:
        raise HTTPException(422, '上传文件不能为空')
    if len(raw) > MAX_CRM_FILE_BYTES:
        raise HTTPException(422, '附件大小不能超过 20MB')
    safe_name = PurePosixPath(filename.replace('\\', '/')).name or 'attachment.bin'
    ext = PurePosixPath(safe_name).suffix.lower()
    if ext not in ALLOWED_CRM_FILE_EXTS:
        raise HTTPException(422, f'不支持的附件格式：{ext}，支持 PDF/Word/Excel/PPT/CSV/MD/TXT/ZIP/图片')
    digest = hashlib.sha256(raw).hexdigest()
    folder = Path(app.state.data_dir) / 'crm-files'
    folder.mkdir(parents=True, exist_ok=True)
    storage = getattr(app.state, 'storage', None)
    # Deduplicate identical binary files for the same customer so repeated syncs never duplicate files on disk
    for existing in visible_crm(db, user, 'crm_file'):
        ep = existing.payload or {}
        if ep.get('customer_id') == customer_id and ep.get('sha256') == digest:
            existing_disk = folder / str(ep.get('disk_name') or '')
            exists = storage.record_file_exists(ep, existing_disk) if storage is not None else existing_disk.is_file()
            if exists:
                return {
                    'file_id': existing.id,
                    'file_name': str(ep.get('file_name') or safe_name),
                    'bytes': int(ep.get('bytes') or len(raw)),
                    'ext': str(ep.get('ext') or ext),
                    'sha256': digest,
                    'reused': True,
                    'extracted_text': ep.get('extracted_text'),
                    'extract_method': ep.get('extract_method'),
                    'inner_files': ep.get('inner_files') or [],
                }
    file_id = uid()
    disk_name = f'{file_id}{ext}'
    import mimetypes
    crm_mime = mimetypes.guess_type(safe_name)[0] or 'application/octet-stream'
    oss_meta: dict[str, Any] = {}
    if storage is not None:
        oss_meta = storage.save_bytes(
            f'crm-files/{disk_name}',
            raw,
            local_path=folder / disk_name,
            content_type=crm_mime,
            db=db,
        )
    else:
        (folder / disk_name).write_bytes(raw)
    meta_row = Record(
        id=file_id,
        kind='crm_file',
        ip_id=None,
        owner_id=user.id,
        payload={
            'customer_id': customer_id,
            'category': category,
            'file_name': safe_name,
            'disk_name': disk_name,
            'ext': ext,
            'bytes': len(raw),
            'sha256': digest,
            **oss_meta,
        },
    )
    db.add(meta_row)
    db.flush()
    return {
        'file_id': file_id,
        'file_name': safe_name,
        'bytes': len(raw),
        'ext': ext,
        'sha256': digest,
        'reused': False,
        'extracted_text': None,
        'extract_method': None,
        'inner_files': [],
    }


def cache_crm_file_extraction(
    db,
    file_id: str | None,
    *,
    text: str,
    method: str,
    inner_files: list[str] | None = None,
) -> None:
    """Persist OCR / file text extraction onto the `crm_file` record to avoid redundant re-extraction."""
    if not file_id:
        return
    row = db.get(Record, file_id)
    if not live_record(row, 'crm_file'):
        return
    p = dict(row.payload or {})
    p['extracted_text'] = (text or '')[:12000]
    p['extract_method'] = str(method or '')
    if inner_files:
        p['inner_files'] = list(inner_files)[:50]
    row.payload = p
    row.updated_at = now()
    db.flush()


def enrich_kb_doc_category(dp: dict[str, Any]) -> dict[str, str]:
    """Resolve `(file_category, file_category_label)` for any customer KB record (stored or legacy fallback)."""
    stored_key = str(dp.get('file_category') or '').strip()
    if stored_key in EXCHANGE_FILE_CATEGORY_MAP:
        return {
            'file_category': stored_key,
            'file_category_label': str(dp.get('file_category_label') or EXCHANGE_FILE_CATEGORY_MAP[stored_key]),
        }
    cat_key, cat_label = classify_customer_exchange_file(
        str(dp.get('file_name') or dp.get('title') or ''),
        crm_doc_type=str(dp.get('crm_doc_type') or ''),
        media_kind=str(dp.get('media_kind') or ''),
        rel_path=str(dp.get('path') or ''),
        extracted_text=str(dp.get('text') or '')[:800],
        context_note=str(dp.get('context_note') or ''),
    )
    return {'file_category': cat_key, 'file_category_label': cat_label}


def archive_customer_exchange_media(
    app,
    db,
    user,
    cust: Record,
    *,
    file_name: str,
    raw_bytes: bytes | None = None,
    existing_file_meta: dict[str, Any] | None = None,
    doc_type: str = 'wechat_file',
    sender_role: str = 'customer',
    sender_label: str = '客户发送',
    sent_at: str = '',
    context_note: str = '',
    doc_path_override: str = '',
    category_hint: str = '',
    rel_path_hint: str = '',
) -> tuple[Record, dict[str, Any]]:
    """Archive an exchanged file or image between user and customer into Shared KB `7-客户档案/<客户名>` with automatic categorization."""
    cp = cust.payload or {}
    wname = str(cp.get('wechat_name') or cp.get('name') or '微信客户')
    safe_fname = PurePosixPath(file_name.replace('\\', '/')).name or '往来附件'
    ext = PurePosixPath(safe_fname).suffix.lower()
    is_img = ext in MEDIA_IMAGE_EXTENSIONS and 'files/' not in rel_path_hint.replace('\\', '/') and doc_type == 'wechat_image'
    media_kind = 'image' if (ext in MEDIA_IMAGE_EXTENSIONS) else 'file'

    file_meta = existing_file_meta
    if file_meta is None and raw_bytes:
        file_meta = save_crm_binary_file(
            app,
            db,
            user,
            filename=safe_fname,
            raw=raw_bytes,
            customer_id=cust.id,
            category=doc_type,
        )

    extracted_excerpt = ''
    extract_method = ''
    inner_files: list[str] = []
    cached_method = str((file_meta or {}).get('extract_method') or '').strip()
    if cached_method:
        extracted_excerpt = str((file_meta or {}).get('extracted_text') or '').strip()[:12000]
        extract_method = cached_method
        inner_files = list((file_meta or {}).get('inner_files') or [])
    elif raw_bytes and ext in EXTRACTABLE_FILE_EXTENSIONS:
        ex_res = extract_attachment_text(
            app,
            db,
            filename=safe_fname,
            raw_bytes=raw_bytes,
            enable_vision=True,
            max_chars=12000,
        )
        extracted_excerpt = str(ex_res.get('text') or '').strip()[:12000]
        extract_method = str(ex_res.get('method') or '').strip()
        inner_files = list(ex_res.get('inner_files') or [])
        if file_meta and file_meta.get('file_id') and extract_method:
            cache_crm_file_extraction(
                db,
                file_meta['file_id'],
                text=extracted_excerpt,
                method=extract_method,
                inner_files=inner_files,
            )

    cat_key, cat_label = classify_customer_exchange_file(
        safe_fname,
        crm_doc_type=doc_type,
        media_kind='image' if is_img else 'file',
        rel_path=rel_path_hint or doc_path_override,
        category_hint=category_hint,
        extracted_text=extracted_excerpt,
        context_note=context_note,
    )

    time_part = sent_at or business_today()
    kind_cn = '往来图片' if cat_key == 'image' else f'往来文件 · {cat_label}'
    title_tag = f'{sender_label}·{cat_label}' if cat_key != 'image' else sender_label
    title = f'[{title_tag}] {safe_fname}' + (f'（{sent_at[:10]}）' if sent_at else '')
    sent_slug = (sent_at.replace(':', '').replace(' ', '_') + '_') if sent_at else ''
    doc_path = doc_path_override or f"{'images' if cat_key == 'image' else f'files/{cat_label}'}/{sent_slug}{safe_fname}.md"

    size_kb = f"{round((file_meta['bytes'] if file_meta else len(raw_bytes or b'')) / 1024, 1)} KB" if (file_meta or raw_bytes) else '待缓存原件'
    body_lines = [
        f'# {kind_cn} — {safe_fname}',
        '',
        f'- **客户微信**：{wname}',
        f'- **归档分类**：{cat_label}',
        f'- **发送方向**：{sender_label}',
        f'- **发送时间**：{time_part}',
        f'- **文件类型**：{ext.lstrip(".").upper() or "FILE"}（{size_kb}）',
    ]
    if extract_method and extract_method not in ('unsupported', 'empty'):
        body_lines.append(f'- **内容解析方式**：{EXTRACT_METHOD_LABELS.get(extract_method, extract_method)}')
    if context_note:
        body_lines.append(f'- **关联聊天上下文**：{context_note}')
    if not file_meta:
        body_lines.append('- **原件状态**：微信聊天记录中已识别并分类该文件记录（本机微信未缓存原文件，可随时在客户档案补传原件）')
    if extracted_excerpt:
        heading = '## 图片文字识别（OCR / 视觉理解）' if media_kind == 'image' else '## 文件内容摘录'
        body_lines.extend(['', heading, extracted_excerpt])

    kb_doc, dest = upsert_customer_kb_doc(
        db,
        user,
        wechat_name=wname,
        doc_title=title[:120],
        doc_path=doc_path[:180],
        text='\n'.join(body_lines),
        status='verified',
        crm_customer_id=cust.id,
        crm_doc_type=doc_type,
        extra_meta={
            'media_kind': media_kind,
            'file_category': cat_key,
            'file_category_label': cat_label,
            'crm_file_id': file_meta['file_id'] if file_meta else None,
            'has_binary': bool(file_meta),
            'file_name': safe_fname[:120],
            'file_ext': ext[:16],
            'file_bytes': int(file_meta['bytes']) if file_meta else 0,
            'sender_role': sender_role,
            'sender_label': sender_label,
            'sent_at': sent_at[:30],
            'context_note': context_note[:200],
            'extract_method': extract_method[:40],
            'has_extracted_text': bool(extracted_excerpt),
            'extracted_excerpt': extracted_excerpt[:4000],
            'inner_files': inner_files[:30],
        },
    )
    return kb_doc, {
        **dest,
        'file_category': cat_key,
        'file_category_label': cat_label,
        'extract_method': extract_method,
        'has_extracted_text': bool(extracted_excerpt),
        'file_meta': file_meta,
        'extracted_excerpt': extracted_excerpt,
    }


def archive_and_dispatch_exchange_media(
    app,
    db,
    user,
    cust: Record,
    *,
    file_name: str,
    raw_bytes: bytes | None = None,
    doc_type: str = 'wechat_file',
    sender_role: str = 'customer',
    sender_label: str = '客户发送',
    sent_at: str = '',
    context_note: str = '',
    category_hint: str = '',
    rel_path_hint: str = '',
) -> tuple[Record, dict[str, Any], dict[str, Any]]:
    """Archive an exchanged file/image into Shared KB, unpack ZIP archives into per-category inner files,
    and automatically dispatch policies, medical reports & proposals into the customer's structured CRM modules.
    """
    dispatch_stats: dict[str, Any] = {
        'unpacked_files': 0,
        'policies_created': 0,
        'medical_reports_created': 0,
        'proposals_created': 0,
        'categories': {},
    }
    safe_fname = PurePosixPath(file_name.replace('\\', '/')).name or '往来附件'
    ext_low = PurePosixPath(safe_fname).suffix.lower()

    if ext_low == '.zip' and raw_bytes:
        zip_file_meta = save_crm_binary_file(
            app,
            db,
            user,
            filename=safe_fname,
            raw=raw_bytes,
            customer_id=cust.id,
            category=doc_type,
        )
        parent_cat_key, _ = classify_customer_exchange_file(
            safe_fname,
            crm_doc_type=doc_type,
            media_kind='file',
            rel_path=rel_path_hint,
            category_hint=category_hint,
            context_note=context_note,
        )
        zip_res = unpack_and_dispatch_zip_archive(
            app,
            db,
            user,
            cust,
            zip_name=safe_fname,
            zip_bytes=raw_bytes,
            zip_file_meta=zip_file_meta,
            parent_category=parent_cat_key,
            sender_role=sender_role,
            sender_label=sender_label,
            sent_at=sent_at,
            context_note=context_note,
            allowed_exts=ALLOWED_CRM_FILE_EXTS,
            save_binary_fn=save_crm_binary_file,
            cache_extract_fn=cache_crm_file_extraction,
            archive_media_fn=archive_customer_exchange_media,
            visible_crm_fn=visible_crm,
            upsert_customer_kb_doc_fn=upsert_customer_kb_doc,
        )
        dispatch_stats['unpacked_files'] = int(zip_res.get('unpacked_files') or 0)
        dispatch_stats['policies_created'] = int(zip_res.get('policies_created') or 0)
        dispatch_stats['medical_reports_created'] = int(zip_res.get('medical_reports_created') or 0)
        dispatch_stats['proposals_created'] = int(zip_res.get('proposals_created') or 0)
        dispatch_stats['categories'] = dict(zip_res.get('categories') or {})

        combined_excerpt = str(zip_res.get('combined_excerpt') or '').strip()
        inner_files = list(zip_res.get('inner_files') or [])
        if combined_excerpt or inner_files:
            cache_crm_file_extraction(
                db,
                zip_file_meta['file_id'],
                text=combined_excerpt,
                method='zip_extract',
                inner_files=inner_files,
            )
            zip_file_meta['extracted_text'] = combined_excerpt
            zip_file_meta['extract_method'] = 'zip_extract'
            zip_file_meta['inner_files'] = inner_files

        dispatch_bits: list[str] = []
        if dispatch_stats['unpacked_files']:
            dispatch_bits.append(f'已自动解压 {dispatch_stats["unpacked_files"]} 份文件')
        if dispatch_stats['policies_created']:
            dispatch_bits.append(f'归入家庭保单 {dispatch_stats["policies_created"]} 条')
        if dispatch_stats['medical_reports_created']:
            dispatch_bits.append(f'归入体检报告 {dispatch_stats["medical_reports_created"]} 份')
        if dispatch_stats['proposals_created']:
            dispatch_bits.append(f'归入方案 {dispatch_stats["proposals_created"]} 份')
        enriched_note = context_note
        if dispatch_bits:
            suffix = '；'.join(dispatch_bits)
            enriched_note = f'{context_note}（{suffix}）' if context_note else suffix

        kb_doc, arch_dest = archive_customer_exchange_media(
            app,
            db,
            user,
            cust,
            file_name=safe_fname,
            raw_bytes=raw_bytes,
            existing_file_meta=zip_file_meta,
            doc_type=doc_type,
            sender_role=sender_role,
            sender_label=sender_label,
            sent_at=sent_at,
            context_note=enriched_note,
            category_hint=category_hint,
            rel_path_hint=rel_path_hint,
        )
        return kb_doc, arch_dest, dispatch_stats

    kb_doc, arch_dest = archive_customer_exchange_media(
        app,
        db,
        user,
        cust,
        file_name=safe_fname,
        raw_bytes=raw_bytes,
        doc_type=doc_type,
        sender_role=sender_role,
        sender_label=sender_label,
        sent_at=sent_at,
        context_note=context_note,
        category_hint=category_hint,
        rel_path_hint=rel_path_hint,
    )
    cat_key = str(arch_dest.get('file_category') or '')
    if raw_bytes and cat_key in ('policy', 'medical', 'proposal') and doc_type == 'wechat_file':
        mem_hint, rel_hint = infer_member_hint_from_path(rel_path_hint or safe_fname, safe_fname)
        sub = dispatch_single_file_to_crm_modules(
            app,
            db,
            user,
            cust,
            file_name=safe_fname,
            file_category=cat_key,
            extracted_text=str(arch_dest.get('extracted_excerpt') or ''),
            file_meta=arch_dest.get('file_meta'),
            kb_doc_id=kb_doc.id,
            sent_at=sent_at,
            member_hint=mem_hint,
            relation_hint=rel_hint,
            visible_crm_fn=visible_crm,
            upsert_customer_kb_doc_fn=upsert_customer_kb_doc,
        )
        dispatch_stats['policies_created'] = sub['policies']
        dispatch_stats['medical_reports_created'] = sub['medical_reports']
        dispatch_stats['proposals_created'] = sub['proposals']
    return kb_doc, arch_dest, dispatch_stats


def _extract_excerpt_from_kb_doc_payload(dp: dict[str, Any]) -> str:
    direct = str(dp.get('extracted_excerpt') or '').strip()
    if direct:
        return direct
    dtype = str(dp.get('crm_doc_type') or '').strip()
    full_txt = str(dp.get('text') or '').strip()
    if not full_txt:
        return ''
    for marker in ('## 图片文字识别（OCR / 视觉理解）', '## 文件内容摘录'):
        if marker in full_txt:
            return full_txt.split(marker, 1)[1].strip()
    if dtype in ('medical_report', 'proposal'):
        return full_txt[:2500]
    return ''


def collect_customer_kb_media_excerpts(
    db,
    user,
    *,
    customer_id: str,
    category_id: str | None = None,
    limit: int = 12,
) -> list[dict[str, str]]:
    """Gather extracted file & OCR'd image texts from a customer's `7-客户档案/<客户名>` KB folder for intent analysis."""
    priority_cats = {'medical': 0, 'policy': 1, 'proposal': 2, 'identity_cert': 3, 'contract_finance': 4, 'spreadsheet': 5, 'image': 6}
    candidates: list[tuple[int, str, dict[str, str]]] = []
    for d in shared_documents(db, user):
        dp = d.payload or {}
        if dp.get('crm_doc_type') in DUPLICATE_CHAT_KB_DOC_TYPES or dp.get('crm_doc_type') == 'wechat_raw':
            continue
        if dp.get('crm_customer_id') != customer_id and (not category_id or dp.get('category_id') != category_id):
            continue
        excerpt = _extract_excerpt_from_kb_doc_payload(dp)
        if not excerpt:
            continue
        cat_info = enrich_kb_doc_category(dp)
        cat_key = cat_info['file_category']
        sent_at = str(dp.get('sent_at') or d.updated_at or '')
        candidates.append((
            priority_cats.get(cat_key, 8),
            sent_at,
            {
                'title': str(dp.get('title') or ''),
                'file_name': str(dp.get('file_name') or dp.get('title') or '附件'),
                'file_category': cat_key,
                'file_category_label': cat_info['file_category_label'],
                'sender_label': str(dp.get('sender_label') or ''),
                'sent_at': str(dp.get('sent_at') or ''),
                'excerpt': excerpt[:2000],
            },
        ))
    # Prefer high-signal categories (medical/policy/proposal) and newest items first
    candidates.sort(key=lambda x: (x[0], x[1]), reverse=False)
    # Within same priority bucket, sort newest first
    by_prio: dict[int, list[tuple[str, dict[str, str]]]] = {}
    for prio, sent_at, item in candidates:
        by_prio.setdefault(prio, []).append((sent_at, item))
    ordered: list[dict[str, str]] = []
    for prio in sorted(by_prio.keys()):
        bucket = sorted(by_prio[prio], key=lambda x: x[0], reverse=True)
        for _, item in bucket:
            ordered.append(item)
            if len(ordered) >= limit:
                return ordered
    return ordered


def backfill_customer_media_extractions(app, db, user, cust: Record, *, max_items: int = 20) -> int:
    """For legacy KB images/files archived prior to OCR/universal extraction, extract text on demand and cache it."""
    cp = cust.payload or {}
    cat_id = cp.get('kb_category_id')
    folder = Path(app.state.data_dir) / 'crm-files'
    updated_count = 0
    for d in shared_documents(db, user):
        if updated_count >= max_items:
            break
        dp = dict(d.payload or {})
        if dp.get('crm_customer_id') != cust.id and (not cat_id or dp.get('category_id') != cat_id):
            continue
        if dp.get('crm_doc_type') in DUPLICATE_CHAT_KB_DOC_TYPES or dp.get('crm_doc_type') == 'wechat_raw':
            continue
        if dp.get('extract_method') or dp.get('extracted_excerpt'):
            continue
        file_id = dp.get('crm_file_id')
        if not file_id:
            continue
        frow = db.get(Record, str(file_id))
        if not live_record(frow, 'crm_file'):
            continue
        fp = frow.payload or {}
        fname = str(dp.get('file_name') or fp.get('file_name') or '')
        ext = PurePosixPath(fname).suffix.lower()
        if ext not in EXTRACTABLE_FILE_EXTENSIONS:
            continue

        cached_method = str(fp.get('extract_method') or '').strip()
        if cached_method:
            extracted_excerpt = str(fp.get('extracted_text') or '').strip()[:12000]
            extract_method = cached_method
            inner_files = list(fp.get('inner_files') or [])
        else:
            disk_path = folder / str(fp.get('disk_name') or '')
            storage = getattr(app.state, 'storage', None)
            try:
                raw_b = storage.read_record_bytes(fp, disk_path, db=db) if storage is not None else disk_path.read_bytes()
            except Exception:
                continue
            ex_res = extract_attachment_text(
                app,
                db,
                filename=fname,
                raw_bytes=raw_b,
                enable_vision=True,
                max_chars=12000,
            )
            extracted_excerpt = str(ex_res.get('text') or '').strip()[:12000]
            extract_method = str(ex_res.get('method') or '').strip()
            inner_files = list(ex_res.get('inner_files') or [])
            if extract_method:
                cache_crm_file_extraction(
                    db,
                    frow.id,
                    text=extracted_excerpt,
                    method=extract_method,
                    inner_files=inner_files,
                )

        if not extract_method:
            continue
        dp['extract_method'] = extract_method[:40]
        dp['has_extracted_text'] = bool(extracted_excerpt)
        dp['extracted_excerpt'] = extracted_excerpt[:4000]
        if inner_files:
            dp['inner_files'] = inner_files[:30]
        body_txt = str(dp.get('text') or '')
        if extracted_excerpt and '## 图片文字识别' not in body_txt and '## 文件内容摘录' not in body_txt:
            heading = '## 图片文字识别（OCR / 视觉理解）' if dp.get('media_kind') == 'image' else '## 文件内容摘录'
            method_line = f'\n- **内容解析方式**：{EXTRACT_METHOD_LABELS.get(extract_method, extract_method)}'
            dp['text'] = f'{body_txt.rstrip()}{method_line}\n\n{heading}\n{extracted_excerpt}'
            dp['hash'] = hashlib.sha256(dp['text'].encode('utf-8')).hexdigest()
        d.payload = dp
        d.updated_at = now()
        updated_count += 1
    if updated_count:
        db.flush()
    return updated_count


def get_sync_config_row(db, user) -> Record:
    key = f'crm-wechat-sync-config-{user.id}'
    row = db.get(Record, key)
    if row is None:
        row = Record(
            id=key,
            kind='crm_wechat_sync_config',
            ip_id=None,
            owner_id=user.id,
            payload={
                'sync_token_hash': '',
                'sync_token_prefix': '',
                'local_export_dir': '',
                'filter_mode': 'ai_business',
                'whitelist_tags': ['保险', '咨询', '客户', '抖音', '小红书', '视频号'],
                'source_tag_rules': DEFAULT_SOURCE_TAG_RULES,
                'auto_approve': False,
                'auto_scan_enabled': False,
                'auto_scan_interval_minutes': 360,
                'include_groups': False,
                'summary_skill_prompt': DEFAULT_SUMMARY_SKILL_PROMPT,
                'synced_hashes': {},
                'last_sync_at': None,
            },
        )
        db.add(row)
        db.flush()
    return row


def public_sync_config(row: Record) -> dict[str, Any]:
    p = dict(row.payload or {})
    p.pop('sync_token_hash', None)
    p.pop('sync_token_encrypted', None)
    synced_hashes = p.pop('synced_hashes', {})
    auto_fps = p.pop('auto_import_fingerprints', {})
    return {
        **p,
        'has_sync_token': bool((row.payload or {}).get('sync_token_hash')),
        'tracked_contacts_count': len(synced_hashes) if isinstance(synced_hashes, dict) else 0,
        'auto_import_tracked_count': len(auto_fps) if isinstance(auto_fps, dict) else 0,
        'updated_at': row.updated_at,
    }


def rotate_sync_token(db, user, app=None) -> dict[str, Any]:
    row = get_sync_config_row(db, user)
    token = 'crmwx_' + secrets.token_urlsafe(28)
    token_hash = hashlib.sha256(token.encode('utf-8')).hexdigest()
    encrypted = ''
    if app is not None and hasattr(app.state, 'secrets'):
        try:
            encrypted = app.state.secrets.encrypt(token)
        except Exception:
            encrypted = ''
    row.payload = {
        **(row.payload or {}),
        'sync_token_hash': token_hash,
        'sync_token_encrypted': encrypted,
        'sync_token_prefix': token[:12],
    }
    row.updated_at = now()
    db.flush()
    return {'sync_token': token, 'sync_token_prefix': token[:12]}


def ensure_sync_token(app, db, user) -> dict[str, Any]:
    """Return existing decrypted sync token for one-click install/commander, or auto-generate one."""
    row = get_sync_config_row(db, user)
    p = row.payload or {}
    enc = str(p.get('sync_token_encrypted') or '')
    if enc and hasattr(app.state, 'secrets'):
        try:
            plain = app.state.secrets.decrypt(enc)
            if plain and hashlib.sha256(plain.encode('utf-8')).hexdigest() == str(p.get('sync_token_hash') or ''):
                return {'sync_token': plain, 'sync_token_prefix': str(p.get('sync_token_prefix') or plain[:12]), 'rotated': False}
        except Exception:
            pass
    created = rotate_sync_token(db, user, app=app)
    return {**created, 'rotated': True}


def resolve_user_by_sync_token(db, raw_token: str | None) -> User | None:
    token = str(raw_token or '').strip()
    if not token:
        return None
    digest = hashlib.sha256(token.encode('utf-8')).hexdigest()
    for row in db.scalars(select(Record).where(Record.kind == 'crm_wechat_sync_config')):
        stored = str((row.payload or {}).get('sync_token_hash') or '')
        if stored and hmac.compare_digest(stored, digest):
            user = db.get(User, row.owner_id)
            if user and user.active:
                return user
    return None


def approve_review_item(db, user, review_row: Record, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    overrides = overrides or {}
    p = dict(review_row.payload or {})
    if p.get('status') == 'approved' and p.get('approved_followup_id'):
        return {'review': as_record(review_row), 'customer_id': p.get('matched_customer_id')}

    wechat_name = str(overrides.get('wechat_name') or p.get('wechat_name') or '微信客户').strip()
    summary = str(overrides.get('ai_summary') or overrides.get('summary') or p.get('ai_summary') or '').strip()
    source = str(overrides.get('source') or p.get('source_guess') or '微信私域').strip()
    follow_level = str(overrides.get('follow_level') or p.get('suggested_follow_level') or 'B-持续跟进').strip()
    next_follow_up = str(overrides.get('next_follow_up_at') or p.get('suggested_next_follow_up') or '').strip() or None
    customer_needs = str(overrides.get('customer_needs') or p.get('customer_needs') or '').strip()
    health_mentions = str(overrides.get('health_mentions') or p.get('health_mentions') or '').strip()

    cust = None
    if p.get('matched_customer_id'):
        maybe = db.get(Record, p['matched_customer_id'])
        if live_record(maybe, 'crm_customer') and can_record(db, user, maybe, write=True):
            cust = maybe
    if cust is None:
        cust = find_customer_by_wechat(db, user, wechat_name, p.get('wechat_id', ''))

    if cust is None:
        cust = create_customer(
            db,
            user,
            {
                'name': p.get('wechat_remark') or wechat_name,
                'wechat_name': wechat_name,
                'wechat_remark': p.get('wechat_remark') or '',
                'wechat_id': p.get('wechat_id') or '',
                'source': source,
                'wechat_tags': p.get('wechat_tags') or [],
                'follow_level': follow_level,
                'deal_status': '已成交' if follow_level == 'D-已成交老客' else '潜在沟通',
                'next_follow_up_at': next_follow_up,
                'summary': customer_needs or summary,
                'health_notes': health_mentions,
                'auto_synced': True,
                'source_channel': p.get('channel') or 'wechat_sync',
            },
        )
    else:
        cp = dict(cust.payload or {})
        merged_tags = list(dict.fromkeys([*(cp.get('wechat_tags') or []), *(p.get('wechat_tags') or [])]))
        merged_summary = cp.get('summary') or ''
        if customer_needs and customer_needs not in merged_summary:
            merged_summary = (merged_summary + '\n' + customer_needs).strip() if merged_summary else customer_needs
        # Update primary family member's health_notes if new health_mentions detected
        members = list(cp.get('family_members') or [])
        if health_mentions and members:
            first = dict(members[0])
            old_h = str(first.get('health_notes') or '')
            if health_mentions not in old_h:
                first['health_notes'] = (old_h + '；' + health_mentions).strip('；') if old_h else health_mentions
                members[0] = first
        update_customer(
            db,
            user,
            cust,
            {
                'source': cp.get('source') if cp.get('source') not in ('', '微信私域', None) else source,
                'wechat_tags': merged_tags,
                'follow_level': follow_level or cp.get('follow_level'),
                'next_follow_up_at': next_follow_up or cp.get('next_follow_up_at'),
                'summary': merged_summary[:2000],
                'family_members': members,
            },
        )

    # Mark linked KB summary doc verified and link crm_customer_id
    summary_kb_id = p.get('summary_kb_doc_id')
    if summary_kb_id:
        kb_row = db.get(Record, summary_kb_id)
        if live_record(kb_row, 'knowledge') and can_record(db, user, kb_row, write=True):
            kb_row.payload = {
                **(kb_row.payload or {}),
                'status': 'verified',
                'crm_customer_id': cust.id,
            }
            kb_row.updated_at = now()

    fu = create_followup(
        db,
        user,
        cust,
        {
            'record_type': 'wechat_ai',
            'contact_date': business_today(),
            'summary': summary,
            'raw_content': p.get('raw_excerpt') or '',
            'next_action': p.get('next_action') or '',
            'next_follow_up_at': next_follow_up,
            'source_ref': f"微信自动归纳（{p.get('chat_date_range') or business_today()}，{p.get('message_count') or 0}条消息）",
            'kb_doc_id': summary_kb_id,
            'sync_to_kb': False,
        },
    )

    review_row.payload = {
        **p,
        'status': 'approved',
        'matched_customer_id': cust.id,
        'approved_followup_id': fu.id,
        'approved_at': now(),
        'ai_summary': summary,
        'source_guess': source,
        'suggested_follow_level': follow_level,
        'suggested_next_follow_up': next_follow_up,
    }
    review_row.updated_at = now()
    db.flush()
    return {'review': as_record(review_row), 'customer': as_record(cust), 'followup': as_record(fu)}


def ingest_wechat_conversations(
    app,
    db,
    user,
    raw_conversations: list[dict[str, Any]],
    *,
    channel: str,
    force: bool = False,
    skip_filter: bool = False,
    audit_fn=None,
) -> dict[str, Any]:
    """Run the 3-step WeChat/WorkBuddy ingestion pipeline -> Shared KB `7-客户档案/<微信名称>` + CRM review queue."""
    cfg_row = get_sync_config_row(db, user)
    cfg = dict(cfg_row.payload or {})
    effective_cfg = {**cfg, 'filter_mode': 'all'} if skip_filter else cfg
    synced_hashes = dict(cfg.get('synced_hashes') or {})
    owner_manual = get_owner_manual_context(db, user)

    run_id = uid()
    stats = {
        'run_id': run_id,
        'channel': channel,
        'scanned': len(raw_conversations),
        'skipped_duplicate': 0,
        'skipped_irrelevant': 0,
        'business_matched': 0,
        'kb_docs_written': 0,
        'kb_dirs_created': 0,
        'review_items_created': 0,
        'auto_approved': 0,
        'details': [],
    }

    for raw_item in raw_conversations:
        conv = normalize_conversation_item(raw_item)
        if not conv['raw_text']:
            continue
        dedup_key = conv['wechat_name'].strip().lower()
        if not force and synced_hashes.get(dedup_key) == conv['content_hash']:
            stats['skipped_duplicate'] += 1
            stats['details'].append({
                'wechat_name': conv['wechat_name'],
                'result': 'skipped_duplicate',
                'reason': '内容哈希未变化，已跳过重复导入',
            })
            continue

        existing_cust = find_customer_by_wechat(db, user, conv['wechat_name'], conv.get('wechat_id', ''))
        existing_followups = []
        if existing_cust:
            existing_followups = [
                r.payload for r in visible_crm(db, user, 'crm_followup')
                if (r.payload or {}).get('customer_id') == existing_cust.id
            ][:5]

        result = process_wechat_conversation(
            app,
            db,
            user,
            conv,
            effective_cfg,
            owner_manual_text=owner_manual,
            existing_customer=existing_cust.payload if existing_cust else None,
            existing_followups=existing_followups,
        )

        if not result.get('business_relevant'):
            stats['skipped_irrelevant'] += 1
            stats['details'].append({
                'wechat_name': conv['wechat_name'],
                'result': 'skipped_irrelevant',
                'reason': result.get('relevance_reason') or '非业务相关会话',
            })
            continue

        stats['business_matched'] += 1
        # Step 2: File into Shared Knowledge Base `7-客户档案 / <微信名称>`
        summary_doc, dest = upsert_customer_kb_doc(
            db,
            user,
            wechat_name=conv['wechat_name'],
            doc_title=f"{conv['wechat_name']}-微信沟通归纳",
            doc_path=f"{conv['wechat_name']}_微信沟通归纳.md",
            text=result['summary_markdown'],
            status='verified' if cfg.get('auto_approve') else 'pending',
            crm_customer_id=existing_cust.id if existing_cust else None,
            crm_doc_type='wechat_summary',
        )
        if dest.get('created'):
            stats['kb_dirs_created'] += 1
        stats['kb_docs_written'] += 1

        # Archive raw excerpt / chat text into the same customer directory
        raw_archive_md = (
            f"# 微信原始聊天归档：{conv['wechat_name']}（{conv['chat_date_range']}）\n\n"
            f"- 同步来源：{channel}\n"
            f"- 源文件：{conv['file_name']}\n"
            f"- 消息条数：{conv['message_count']}\n\n---\n\n"
            f"{conv['raw_text']}\n"
        )
        raw_doc, _ = upsert_customer_kb_doc(
            db,
            user,
            wechat_name=conv['wechat_name'],
            doc_title=f"{conv['wechat_name']}-微信聊天记录({conv['chat_date_range']})",
            doc_path=f"微信聊天记录_{conv['content_hash'][:10]}.md",
            text=raw_archive_md,
            status='pending',
            crm_customer_id=existing_cust.id if existing_cust else None,
            crm_doc_type='wechat_raw',
        )
        stats['kb_docs_written'] += 1

        review_row = Record(
            kind='crm_review_item',
            ip_id=None,
            owner_id=user.id,
            payload={
                'status': 'pending',
                'channel': channel,
                'sync_run_id': run_id,
                'wechat_name': conv['wechat_name'],
                'wechat_remark': conv.get('wechat_remark') or '',
                'wechat_id': conv.get('wechat_id') or '',
                'wechat_tags': conv.get('wechat_tags') or [],
                'matched_customer_id': existing_cust.id if existing_cust else None,
                'source_guess': result.get('source_guess') or '微信私域',
                'chat_date_range': conv['chat_date_range'],
                'message_count': conv['message_count'],
                'relevance_reason': result.get('relevance_reason') or '',
                'ai_mode': result.get('ai_mode') or 'heuristic',
                'ai_summary': result.get('summary') or '',
                'customer_needs': result.get('customer_needs') or '',
                'health_mentions': result.get('health_mentions') or '',
                'family_mentions': result.get('family_mentions') or '',
                'suggested_follow_level': result.get('suggested_follow_level') or 'B-持续跟进',
                'suggested_next_follow_up': result.get('suggested_next_follow_up') or business_today(),
                'next_action': result.get('next_action') or '',
                'key_quotes': result.get('key_quotes') or [],
                'summary_kb_doc_id': summary_doc.id,
                'raw_kb_doc_id': raw_doc.id,
                'kb_category_id': dest['category_id'],
                'kb_category_path': dest['category_path'],
                'raw_excerpt': conv['raw_text'][:2500],
                'content_hash': conv['content_hash'],
            },
        )
        db.add(review_row)
        db.flush()
        stats['review_items_created'] += 1

        if cfg.get('auto_approve'):
            approve_review_item(db, user, review_row)
            stats['auto_approved'] += 1

        synced_hashes[dedup_key] = conv['content_hash']
        stats['details'].append({
            'wechat_name': conv['wechat_name'],
            'result': 'auto_approved' if cfg.get('auto_approve') else 'queued_for_review',
            'kb_category_path': dest['category_path'],
            'source_guess': result.get('source_guess'),
            'summary': (result.get('summary') or '')[:120],
            'review_id': review_row.id,
        })

    ts = now()
    cfg_row.payload = {**cfg, 'synced_hashes': synced_hashes, 'last_sync_at': ts}
    cfg_row.updated_at = ts

    run_row = Record(
        id=run_id,
        kind='crm_wechat_sync_run',
        ip_id=None,
        owner_id=user.id,
        payload={
            'channel': channel,
            'scanned': stats['scanned'],
            'skipped_duplicate': stats['skipped_duplicate'],
            'skipped_irrelevant': stats['skipped_irrelevant'],
            'business_matched': stats['business_matched'],
            'kb_docs_written': stats['kb_docs_written'],
            'kb_dirs_created': stats['kb_dirs_created'],
            'review_items_created': stats['review_items_created'],
            'auto_approved': stats['auto_approved'],
            'details': stats['details'][:50],
            'synced_at': ts,
        },
    )
    db.add(run_row)
    db.flush()
    if audit_fn:
        audit_fn(db, user, f'微信聊天同步入库（{channel}，命中 {stats["business_matched"]} 位客户）', run_id)
    return stats


def _format_customer_insight_kb_md(wechat_name: str, insight: dict[str, Any]) -> str:
    concerns = insight.get('key_concerns') or []
    concern_lines = '\n'.join(f'- {c}' for c in concerns) if concerns else '- 暂无明显卡点'
    return (
        f"# {wechat_name} — 客户想法思路与沟通意图洞察\n\n"
        f"- **意图阶段**：{insight.get('intent_level') or '持续跟进'}\n"
        f"- **建议跟进等级**：{insight.get('suggested_follow_level') or 'B-持续跟进'}\n"
        f"- **涵盖天数 / 消息量**：{insight.get('total_days', 0)} 天 / {insight.get('total_messages', 0)} 条消息\n"
        f"- **分析更新时间**：{insight.get('analyzed_at') or ''}\n\n"
        f"## 一、客户真实想法与决策思路\n{insight.get('thought_process') or ''}\n\n"
        f"## 二、沟通意图与购买信号\n{insight.get('intent_signals') or ''}\n\n"
        f"## 三、核心顾虑与决策卡点\n{concern_lines}\n\n"
        f"## 四、下一步跟进切入策略\n{insight.get('recommended_strategy') or ''}\n"
    )


def ingest_wechat_daily_to_followups(
    app,
    db,
    user,
    raw_conversations: list[dict[str, Any]],
    *,
    channel: str = 'folder_daily_sync',
    since_date: str = '',
    contact_filter: str = '',
    required_tags: list[str] | None = None,
    strict_tag_only: bool = False,
    force: bool = False,
    audit_fn=None,
    progress_cb=None,
) -> dict[str, Any]:
    """Split exported customer chats by calendar day (`YYYY-MM-DD`), analyze mindset/intent, and import directly into Customer Follow-ups + Shared KB `7-客户档案`."""
    cfg_row = get_sync_config_row(db, user)
    cfg = dict(cfg_row.payload or {})
    owner_manual = get_owner_manual_context(db, user)
    contact_kw = (contact_filter or '').strip().lower()
    wanted_tag_set = {str(t).strip().lower() for t in (required_tags or []) if str(t).strip()}
    enforce_tags = bool(strict_tag_only or wanted_tag_set)

    def _emit(payload: dict[str, Any]) -> None:
        if callable(progress_cb):
            try:
                progress_cb(payload)
            except Exception:
                pass

    # Pre-filter & split conversations upfront so we know exact `total_customers` for accurate percentage!
    prepared_items: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
    for raw_item in raw_conversations:
        conv = normalize_conversation_item(raw_item)
        wname = conv['wechat_name'].strip()
        if not wname or not conv['raw_text']:
            continue
        wxid_low = str(conv.get('wechat_id') or '').strip().lower()
        if enforce_tags and wxid_low.endswith('@chatroom'):
            continue
        if contact_kw and contact_kw not in wname.lower() and contact_kw not in str(conv.get('file_name') or '').lower():
            continue
        conv_tags = [str(t).strip() for t in (conv.get('wechat_tags') or []) if str(t).strip()]
        existing_for_tag = find_customer_by_wechat(db, user, wname, conv.get('wechat_id', ''))
        existing_tags = (
            [str(t).strip() for t in ((existing_for_tag.payload or {}).get('wechat_tags') or []) if str(t).strip()]
            if (existing_for_tag and is_tag_sourced_customer(existing_for_tag.payload))
            else []
        )
        effective_tags = list(dict.fromkeys([*conv_tags, *existing_tags]))
        if wanted_tag_set:
            # Match personal contacts whose WeChat Contact Label contains any requested tag keyword (case-insensitive)
            if not effective_tags or not any(
                any(w in t.lower() for w in wanted_tag_set)
                for t in effective_tags
            ):
                continue
        elif strict_tag_only and not effective_tags:
            continue
        if effective_tags and not conv_tags:
            conv['wechat_tags'] = effective_tags
        daily_buckets = split_chat_text_by_day(conv['raw_text'], since_date=since_date)
        if not daily_buckets:
            continue
        prepared_items.append((conv, daily_buckets))

    total_customers = len(prepared_items)
    run_id = uid()
    stats: dict[str, Any] = {
        'ok': True,
        'run_id': run_id,
        'channel': channel,
        'scanned': len(raw_conversations),
        'customers_synced': 0,
        'customers_created': 0,
        'days_created': 0,
        'days_updated': 0,
        'days_unchanged': 0,
        'kb_docs_written': 0,
        'kb_dirs_created': 0,
        'zip_unpacked_files': 0,
        'policies_imported': 0,
        'medical_reports_imported': 0,
        'proposals_imported': 0,
        'file_categories': {},
        'customers': [],
        'customers_unchanged': 0,
        'unchanged_customers': [],
        'sync_started_at': local_now_seconds(),
        'previous_sync_at': str(cfg.get('last_sync_local_at') or ''),
    }

    _emit({
        'percent': 10 if total_customers > 0 else 100,
        'target_percent': 15 if total_customers > 0 else 100,
        'stage': 'prepared',
        'message': (
            f'已识别 {total_customers} 位客户/群会话，准备逐一按天切分并剖析客户想法与意图…'
            if total_customers > 0
            else '未筛选到符合条件的聊天记录'
        ),
        'current_customer': '',
        'current_index': 0,
        'total_customers': total_customers,
        'completed_customers': 0,
        'days_processed': 0,
    })

    for idx, (conv, daily_buckets) in enumerate(prepared_items, start=1):
        wname = conv['wechat_name'].strip()
        total_msgs = sum(b['message_count'] for b in daily_buckets)
        slice_start = 10 + int(85 * (idx - 1) / max(1, total_customers))
        slice_end = 10 + int(85 * idx / max(1, total_customers))
        media_pct = min(slice_end - 2, slice_start + max(1, int((slice_end - slice_start) * 0.35)))
        mid_pct = min(slice_end - 1, slice_start + max(2, int((slice_end - slice_start) * 0.72)))

        existing_cust = find_customer_by_wechat(db, user, wname, conv.get('wechat_id', ''))
        is_new_customer = existing_cust is None
        latest_day = daily_buckets[-1]['date']
        ts_now = now()
        conv_tag_list = [str(t).strip() for t in (conv.get('wechat_tags') or []) if str(t).strip()]
        initial_source = infer_source_from_tags(conv_tag_list, cfg.get('source_tag_rules')) if conv_tag_list else '微信私域'

        if existing_cust is None:
            cust = create_customer(
                db,
                user,
                {
                    'name': wname,
                    'wechat_name': wname,
                    'wechat_remark': conv.get('wechat_remark') or '',
                    'wechat_id': conv.get('wechat_id') or '',
                    'wechat_tags': conv_tag_list,
                    'source': initial_source,
                    'follow_level': 'B-持续跟进',
                    'last_contact_at': latest_day,
                },
            )
            stats['customers_created'] += 1
        else:
            cust = existing_cust

        # Incremental plan: index this customer's stored per-day follow-ups, then decide which days really changed.
        existing_by_day: dict[str, Record] = {}
        if not is_new_customer:
            for frow in visible_crm(db, user, 'crm_followup'):
                fp = frow.payload or {}
                if fp.get('customer_id') == cust.id and fp.get('record_type') in ('wechat_daily', 'wechat_ai'):
                    cdate = str(fp.get('contact_date') or '').strip()
                    if cdate and cdate not in existing_by_day:
                        existing_by_day[cdate] = frow
        prev_cp = dict(cust.payload or {})
        watermark = '' if (force or is_new_customer) else str(prev_cp.get('last_chat_msg_at') or '').strip()
        wm_date = watermark[:10] if re.fullmatch(r'20\d{2}-\d{2}-\d{2}.*', watermark) else ''
        day_plan: list[tuple[dict[str, Any], Record | None]] = []
        cust_days_unchanged = 0
        for bucket in daily_buckets:
            day_str = bucket['date']
            prev_fu = existing_by_day.get(day_str)
            if wm_date and day_str < wm_date and prev_fu is not None:
                # Days fully before the last synced message were already imported -> never re-process / overwrite them
                cust_days_unchanged += 1
                continue
            if prev_fu is not None:
                prev_p = prev_fu.payload or {}
                prev_raw = str(prev_p.get('raw_content') or '')
                merged_raw = merge_day_chat_text(day_str, prev_raw, bucket['raw_text']) if prev_raw else bucket['raw_text']
                new_hash = _day_hash(day_str, merged_raw)
                if not force and (merged_raw == prev_raw or new_hash == prev_p.get('day_hash')):
                    cust_days_unchanged += 1
                    continue
                merged_cnt = len([k for k, _ in split_day_message_blocks(day_str, merged_raw) if not k.endswith(' 00:00:00')])
                day_plan.append((
                    {
                        **bucket,
                        'raw_text': merged_raw[:60_000],
                        'day_hash': new_hash,
                        'message_count': max(int(bucket.get('message_count') or 0), merged_cnt, int(prev_p.get('message_count') or 0)),
                    },
                    prev_fu,
                ))
            else:
                day_plan.append((bucket, None))

        sync_clock = local_now_seconds()
        if not day_plan:
            # Nothing new since the last synced message -> skip media unpacking & AI analysis entirely (no repeated fetching)
            cust.payload = {**prev_cp, 'last_chat_sync_at': sync_clock}
            cust.updated_at = now()
            stats['customers_unchanged'] += 1
            stats['days_unchanged'] += cust_days_unchanged
            stats['unchanged_customers'].append(wname)
            _emit({
                'percent': slice_end,
                'target_percent': min(98, slice_end + 2),
                'stage': 'customer_done',
                'message': f'「{wname}」自上次同步以来没有新聊天，已跳过（{idx}/{total_customers}）',
                'current_customer': wname,
                'current_index': idx,
                'total_customers': total_customers,
                'completed_customers': idx,
                'days_processed': stats['days_created'] + stats['days_updated'] + stats['days_unchanged'],
            })
            continue

        # Full history (stored days overlaid by changed days) for consistent customer-level intent analysis
        hist_map: dict[str, dict[str, Any]] = {}
        for d_key, frow in existing_by_day.items():
            fp = frow.payload or {}
            raw_c = str(fp.get('raw_content') or '')
            if raw_c:
                hist_map[d_key] = {
                    'date': d_key,
                    'message_count': int(fp.get('message_count') or 1),
                    'raw_text': raw_c,
                    'day_hash': str(fp.get('day_hash') or ''),
                }
        for b in daily_buckets:
            hist_map.setdefault(b['date'], b)
        for b, _ in day_plan:
            hist_map[b['date']] = b
        analysis_buckets = [hist_map[k] for k in sorted(hist_map.keys())]
        latest_day = analysis_buckets[-1]['date']
        total_msgs = sum(int(b.get('message_count') or 0) for b in analysis_buckets)

        # Ensure customer directory exists under `7-客户档案/<微信名称>` and purge any legacy duplicate pure-chat text docs
        dest = ensure_customer_category(db, user, wname)
        if dest.get('created'):
            stats['kb_dirs_created'] += 1
        if not (cust.payload or {}).get('kb_category_id'):
            cust.payload = {**(cust.payload or {}), 'kb_category_id': dest['category_id'], 'kb_category_path': dest['category_path']}
        purge_duplicate_chat_kb_docs(db, user, customer_id=cust.id, category_id=dest['category_id'])

        _emit({
            'percent': max(10, slice_start + 1),
            'target_percent': max(slice_start + 2, media_pct),
            'stage': 'extracting_media',
            'message': f'正在归档并识别第 {idx}/{total_customers} 位「{wname}」的往来文件正文与图片 OCR…',
            'current_customer': wname,
            'current_index': idx,
            'total_customers': total_customers,
            'completed_customers': idx - 1,
            'days_processed': stats['days_created'] + stats['days_updated'] + stats['days_unchanged'],
        })

        # Step 1: Archive exchanged images & files (with multi-format extraction + OCR/Vision) BEFORE intent analysis!
        earliest_day = daily_buckets[0]['date']
        eff_min_date = max(earliest_day, since_date) if (since_date and re.fullmatch(r'20\d{2}-\d{2}-\d{2}', since_date)) else earliest_day
        media_refs = extract_chat_media_references(conv['raw_text'])
        ref_by_rel = media_refs['by_rel']
        archived_filenames: set[str] = set()
        cust_media_archived = 0

        raw_media_list = list(conv.get('media_files') or [])
        selected_media: list[tuple[dict[str, Any], dict[str, str]]] = []
        for m_entry in raw_media_list:
            rel_p = str(m_entry.get('rel_path') or '').replace('\\', '/')
            fname = str(m_entry.get('file_name') or PurePosixPath(rel_p).name)
            ref_hit = ref_by_rel.get(rel_p) or ref_by_rel.get(fname)
            fn_meta = parse_media_filename_meta(fname)
            item_date = (ref_hit.get('day') if ref_hit else '') or fn_meta['date']
            is_in_files_dir = rel_p.startswith('files/') or '/files/' in rel_p
            if wm_date and item_date and item_date < wm_date:
                # Already archived during an earlier sync (before the last synced message) -> don't re-unpack/re-archive
                continue
            # Include if explicitly referenced in the exported chat window, in `files/`, or dated within active chat window
            if ref_hit is None and not is_in_files_dir:
                if item_date and item_date < eff_min_date:
                    continue
            merged_meta = {
                'display_name': (ref_hit.get('file_name') if ref_hit and is_in_files_dir else '') or fn_meta['display_name'],
                'category_label': (ref_hit.get('category_label') if ref_hit else '') or '',
                'sent_at': (ref_hit.get('sent_at') if ref_hit else '') or fn_meta['sent_at'],
                'sender_role': (ref_hit.get('sender_role') if ref_hit else '') or fn_meta['sender_role'],
                'sender_label': (ref_hit.get('sender_label') if ref_hit else '') or fn_meta['sender_label'],
                'context_note': (ref_hit.get('context_note') if ref_hit else '') or '',
            }
            selected_media.append((m_entry, merged_meta))

        cust_file_categories: dict[str, int] = {}
        cust_zip_unpacked = 0
        cust_policies_imported = 0
        cust_medical_imported = 0
        cust_proposals_imported = 0
        # Keep up to 60 newest exchanged media items per customer sync so large folders sync briskly
        for m_entry, m_meta in selected_media[-60:]:
            raw_b = m_entry.get('raw_bytes')
            if raw_b is None and m_entry.get('abs_path'):
                try:
                    raw_b = Path(str(m_entry['abs_path'])).read_bytes()
                except OSError:
                    continue
            if not raw_b or len(raw_b) > MAX_CRM_FILE_BYTES:
                continue
            disp_name = m_meta['display_name']
            ext_low = PurePosixPath(disp_name).suffix.lower()
            if ext_low not in ALLOWED_CRM_FILE_EXTS:
                continue
            rel_key = str(m_entry.get('rel_path') or disp_name).replace('\\', '/')
            is_in_files = rel_key.startswith('files/') or '/files/' in rel_key
            dtype = 'wechat_image' if (ext_low in MEDIA_IMAGE_EXTENSIONS and not is_in_files) else 'wechat_file'
            if ext_low == '.zip':
                _emit({
                    'percent': max(10, slice_start + 1),
                    'target_percent': max(slice_start + 2, media_pct),
                    'stage': 'unpacking_zip',
                    'message': f'正在解压并智能归类「{wname}」的压缩包「{disp_name}」（自动分派保单/体检报告/方案）…',
                    'current_customer': wname,
                    'current_index': idx,
                    'total_customers': total_customers,
                    'completed_customers': idx - 1,
                    'days_processed': stats['days_created'] + stats['days_updated'] + stats['days_unchanged'],
                })
            _, arch_dest, disp_stats = archive_and_dispatch_exchange_media(
                app,
                db,
                user,
                cust,
                file_name=disp_name,
                raw_bytes=raw_b,
                doc_type=dtype,
                sender_role=m_meta['sender_role'],
                sender_label=m_meta['sender_label'],
                sent_at=m_meta['sent_at'],
                context_note=m_meta['context_note'],
                category_hint=m_meta.get('category_label') or '',
                rel_path_hint=rel_key,
            )
            cat_lbl = arch_dest.get('file_category_label') or '往来资料'
            cust_file_categories[cat_lbl] = cust_file_categories.get(cat_lbl, 0) + 1
            stats['file_categories'][cat_lbl] = stats['file_categories'].get(cat_lbl, 0) + 1
            for sub_cat, sub_cnt in (disp_stats.get('categories') or {}).items():
                cust_file_categories[sub_cat] = cust_file_categories.get(sub_cat, 0) + int(sub_cnt)
                stats['file_categories'][sub_cat] = stats['file_categories'].get(sub_cat, 0) + int(sub_cnt)
            unpacked_n = int(disp_stats.get('unpacked_files') or 0)
            pol_n = int(disp_stats.get('policies_created') or 0)
            med_n = int(disp_stats.get('medical_reports_created') or 0)
            prop_n = int(disp_stats.get('proposals_created') or 0)
            cust_zip_unpacked += unpacked_n
            cust_policies_imported += pol_n
            cust_medical_imported += med_n
            cust_proposals_imported += prop_n
            stats['zip_unpacked_files'] += unpacked_n
            stats['policies_imported'] += pol_n
            stats['medical_reports_imported'] += med_n
            stats['proposals_imported'] += prop_n
            stats['kb_docs_written'] += 1 + unpacked_n
            archived_filenames.add(disp_name.lower())
            archived_filenames.add(PurePosixPath(rel_key).name.lower())
            cust_media_archived += 1 + unpacked_n

        # Also record `[文件] xxx.pdf` mentions from chat text if WeChat hadn't cached the raw file on disk yet
        for f_mention in media_refs['file_mentions'][-30:]:
            if since_date and f_mention.get('day') and f_mention['day'] < since_date:
                continue
            if wm_date and f_mention.get('day') and f_mention['day'] < wm_date:
                continue
            fm_name = f_mention['file_name']
            if fm_name.lower() in archived_filenames:
                continue
            fm_ext = PurePosixPath(fm_name).suffix.lower()
            if fm_ext and fm_ext not in ALLOWED_CRM_FILE_EXTS:
                continue
            _, arch_dest = archive_customer_exchange_media(
                app,
                db,
                user,
                cust,
                file_name=fm_name,
                raw_bytes=None,
                doc_type='wechat_file',
                sender_role=f_mention['sender_role'],
                sender_label=f_mention['sender_label'],
                sent_at=f_mention['sent_at'],
                context_note=f_mention['context_note'],
                category_hint=f_mention.get('category_label') or '',
            )
            cat_lbl = arch_dest.get('file_category_label') or '往来资料'
            cust_file_categories[cat_lbl] = cust_file_categories.get(cat_lbl, 0) + 1
            stats['file_categories'][cat_lbl] = stats['file_categories'].get(cat_lbl, 0) + 1
            archived_filenames.add(fm_name.lower())
            cust_media_archived += 1
            stats['kb_docs_written'] += 1

        media_excerpts = collect_customer_kb_media_excerpts(
            db,
            user,
            customer_id=cust.id,
            category_id=dest['category_id'],
        )

        _emit({
            'percent': max(slice_start + 2, media_pct),
            'target_percent': max(slice_start + 3, mid_pct),
            'stage': 'analyzing',
            'message': (
                f'正在结合 {len(analysis_buckets)} 天聊天与 {len(media_excerpts)} 份文件/图片内容剖析「{wname}」的想法与意图…'
                if media_excerpts
                else f'正在分析第 {idx}/{total_customers} 位「{wname}」（{len(analysis_buckets)} 天 / {total_msgs} 条消息）的想法思路与意图…'
            ),
            'current_customer': wname,
            'current_index': idx,
            'total_customers': total_customers,
            'completed_customers': idx - 1,
            'days_processed': stats['days_created'] + stats['days_updated'] + stats['days_unchanged'],
        })

        # Step 2: Analyze customer mindset, intent & per-day summaries using BOTH chat logs AND extracted file/OCR contents
        analysis = analyze_customer_mindset_and_daily_logs(
            app,
            db,
            user,
            wechat_name=wname,
            daily_buckets=analysis_buckets,
            config=cfg,
            owner_manual_text=owner_manual,
            existing_customer=cust.payload if not is_new_customer else None,
            wechat_tags=conv.get('wechat_tags') or [],
            media_excerpts=media_excerpts,
        )

        _emit({
            'percent': max(slice_start + 3, mid_pct),
            'target_percent': slice_end,
            'stage': 'writing_daily',
            'message': f'正在按天导入「{wname}」的 {len(day_plan)} 天新增/变化跟进记录…',
            'current_customer': wname,
            'current_index': idx,
            'total_customers': total_customers,
            'completed_customers': idx - 1,
            'days_processed': stats['days_created'] + stats['days_updated'] + stats['days_unchanged'],
        })
        insight_obj = {
            'ai_mode': analysis.get('ai_mode') or 'heuristic',
            'thought_process': analysis['thought_process'],
            'intent_level': analysis['intent_level'],
            'intent_signals': analysis['intent_signals'],
            'key_concerns': analysis['key_concerns'],
            'recommended_strategy': analysis['recommended_strategy'],
            'customer_needs': analysis.get('customer_needs') or '',
            'health_mentions': analysis.get('health_mentions') or '',
            'family_mentions': analysis.get('family_mentions') or '',
            'total_days': len(analysis_buckets),
            'total_messages': total_msgs,
            'analyzed_media_count': int(analysis.get('analyzed_media_count') or 0),
            'date_range': f"{analysis_buckets[0]['date']} ~ {latest_day}" if len(analysis_buckets) > 1 else latest_day,
            'analyzed_at': ts_now,
        }

        tag_derived_source = (
            infer_source_from_tags(conv_tag_list, cfg.get('source_tag_rules'))
            if conv_tag_list
            else (analysis.get('source_guess') or '微信私域')
        )

        cp = dict(cust.payload or {})
        if is_new_customer:
            cp['source'] = tag_derived_source
            cp['follow_level'] = analysis.get('suggested_follow_level') or 'B-持续跟进'
            cp['next_follow_up_at'] = analysis.get('suggested_next_follow_up') or None
            cp['summary'] = analysis['thought_process'][:300]
            cp['last_contact_at'] = latest_day
        else:
            merged_tags = list(dict.fromkeys([*(cp.get('wechat_tags') or []), *conv_tag_list]))
            cp['wechat_tags'] = merged_tags[:20]
            if merged_tags and cp.get('source') in ('', None, '微信私域'):
                cp['source'] = infer_source_from_tags(merged_tags, cfg.get('source_tag_rules'))
            if conv.get('wechat_id') and not cp.get('wechat_id'):
                cp['wechat_id'] = conv['wechat_id']
            if latest_day >= str(cp.get('last_contact_at') or ''):
                cp['last_contact_at'] = latest_day
            if not cp.get('summary'):
                cp['summary'] = analysis['thought_process'][:300]
        cp['ai_insight'] = insight_obj
        cust.payload = cp
        cust.updated_at = ts_now
        db.flush()

        cust_days_created = 0
        cust_days_updated = 0
        daily_notes = analysis.get('daily_notes') or {}
        stats['days_unchanged'] += cust_days_unchanged

        for bucket, prev_fu in day_plan:
            day_str = bucket['date']
            d_note = daily_notes.get(day_str) or {}
            d_summary = str(d_note.get('summary') or f'{day_str} 微信沟通（{bucket["message_count"]} 条消息）').strip()
            d_thought = str(d_note.get('thought_analysis') or '').strip()
            d_intent = str(d_note.get('intent_analysis') or '').strip()
            d_next = str(d_note.get('next_action') or '').strip()
            source_ref = f'微信按天导入（{day_str} · {bucket["message_count"]}条消息）'

            if prev_fu is not None:
                prev_p = dict(prev_fu.payload or {})
                # Same day received new messages -> update that day's follow-up in place (NO duplicate chat text written to KB!)
                prev_p.update({
                    'record_type': 'wechat_daily',
                    'contact_date': day_str,
                    'summary': d_summary,
                    'thought_analysis': d_thought,
                    'intent_analysis': d_intent,
                    'next_action': d_next,
                    'message_count': bucket['message_count'],
                    'day_hash': bucket['day_hash'],
                    'raw_content': bucket['raw_text'],
                    'source_ref': source_ref,
                    'kb_doc_id': None,
                })
                prev_fu.payload = prev_p
                prev_fu.updated_at = ts_now
                cust_days_updated += 1
                stats['days_updated'] += 1
            else:
                create_followup(
                    db,
                    user,
                    cust,
                    {
                        'record_type': 'wechat_daily',
                        'contact_date': day_str,
                        'summary': d_summary,
                        'thought_analysis': d_thought,
                        'intent_analysis': d_intent,
                        'next_action': d_next,
                        'next_follow_up_at': analysis.get('suggested_next_follow_up') if day_str == latest_day else '',
                        'message_count': bucket['message_count'],
                        'day_hash': bucket['day_hash'],
                        'raw_content': bucket['raw_text'],
                        'source_ref': source_ref,
                        'sync_to_kb': False,
                    },
                )
                cust_days_created += 1
                stats['days_created'] += 1

        # Record per-customer sync clock (second precision) + watermark of the latest imported message
        new_wm = max([watermark, *(latest_message_time(b['date'], b['raw_text']) for b, _ in day_plan)])
        cust.payload = {**(cust.payload or {}), 'last_chat_sync_at': sync_clock, 'last_chat_msg_at': new_wm}
        cust.updated_at = now()
        db.flush()

        stats['customers_synced'] += 1
        stats['customers'].append({
            'customer_id': cust.id,
            'wechat_name': wname,
            'is_new': is_new_customer,
            'kb_category_path': (cust.payload or {}).get('kb_category_path') or dest['category_path'],
            'days': [b['date'] for b, _ in day_plan],
            'days_created': cust_days_created,
            'days_updated': cust_days_updated,
            'days_unchanged': cust_days_unchanged,
            'media_archived': cust_media_archived,
            'zip_unpacked_files': cust_zip_unpacked,
            'policies_imported': cust_policies_imported,
            'medical_reports_imported': cust_medical_imported,
            'proposals_imported': cust_proposals_imported,
            'file_categories': cust_file_categories,
            'message_count': total_msgs,
            'ai_insight': insight_obj,
        })
        _emit({
            'percent': slice_end,
            'target_percent': min(98, slice_end + 2),
            'stage': 'customer_done',
            'message': f'已完成 {idx}/{total_customers}：「{wname}」（{insight_obj["intent_level"]}）',
            'current_customer': wname,
            'current_index': idx,
            'total_customers': total_customers,
            'completed_customers': idx,
            'days_processed': stats['days_created'] + stats['days_updated'] + stats['days_unchanged'],
        })

    ts_end = now()
    cfg_row.payload = {**(cfg_row.payload or {}), 'last_sync_at': ts_end, 'last_sync_local_at': stats['sync_started_at']}
    cfg_row.updated_at = ts_end
    if stats['customers_synced'] == 0 and stats['customers_unchanged'] > 0:
        prev_txt = f'上次同步 {stats["previous_sync_at"]}' if stats['previous_sync_at'] else '上次同步'
        stats['message'] = (
            f'自{prev_txt}以来没有新的聊天内容，已跳过 {stats["customers_unchanged"]} 位客户（本次同步时间 {stats["sync_started_at"]}）'
        )

    run_row = Record(
        id=run_id,
        kind='crm_wechat_sync_run',
        ip_id=None,
        owner_id=user.id,
        payload={
            'channel': channel,
            'scanned': stats['scanned'],
            'business_matched': stats['customers_synced'],
            'kb_docs_written': stats['kb_docs_written'],
            'kb_dirs_created': stats['kb_dirs_created'],
            'skipped_duplicate': stats['days_unchanged'],
            'skipped_irrelevant': 0,
            'review_items_created': 0,
            'auto_approved': stats['days_created'] + stats['days_updated'],
            'days_created': stats['days_created'],
            'days_updated': stats['days_updated'],
            'synced_at': ts_end,
        },
    )
    db.add(run_row)
    db.flush()
    if audit_fn:
        audit_fn(
            db,
            user,
            f'微信聊天按天导入客户跟进（{stats["customers_synced"]} 位客户，新增 {stats["days_created"]} 天 / 更新 {stats["days_updated"]} 天）',
            run_id,
        )
    extra_dispatch_bits: list[str] = []
    if stats['zip_unpacked_files']:
        extra_dispatch_bits.append(f'解压拆解 {stats["zip_unpacked_files"]} 份压缩包文件')
    if stats['policies_imported']:
        extra_dispatch_bits.append(f'新增家庭保单 {stats["policies_imported"]} 条')
    if stats['medical_reports_imported']:
        extra_dispatch_bits.append(f'归入体检报告 {stats["medical_reports_imported"]} 份')
    if stats['proposals_imported']:
        extra_dispatch_bits.append(f'归入方案 {stats["proposals_imported"]} 份')
    extra_suffix = ('；' + '、'.join(extra_dispatch_bits)) if extra_dispatch_bits else ''
    _emit({
        'percent': 100,
        'target_percent': 100,
        'stage': 'done',
        'message': f'同步完成！共分析 {stats["customers_synced"]} 位客户，按天新增 {stats["days_created"]} 天 / 更新 {stats["days_updated"]} 天跟进记录{extra_suffix}。',
        'current_customer': '',
        'current_index': total_customers,
        'total_customers': total_customers,
        'completed_customers': total_customers,
        'days_processed': stats['days_created'] + stats['days_updated'] + stats['days_unchanged'],
    })
    return stats


def reanalyze_customer_intent(app, db, user, customer_row: Record, *, audit_fn=None) -> dict[str, Any]:
    """Re-analyze a customer's thought process, mindset & true intent across all their follow-up & chat records."""
    followups = [
        r for r in visible_crm(db, user, 'crm_followup')
        if (r.payload or {}).get('customer_id') == customer_row.id
    ]
    if not followups:
        raise HTTPException(422, '该客户暂无聊天或跟进记录，请先同步微信聊天记录或添加一条沟通记录')
    followups.sort(key=lambda r: ((r.payload or {}).get('contact_date') or '', r.created_at or ''))

    by_day: dict[str, list[str]] = {}
    msg_by_day: dict[str, int] = {}
    for r in followups:
        fp = r.payload or {}
        day = str(fp.get('contact_date') or business_today())[:10]
        body = str(fp.get('raw_content') or fp.get('summary') or '').strip()
        if body:
            by_day.setdefault(day, []).append(body)
            msg_by_day[day] = msg_by_day.get(day, 0) + max(1, int(fp.get('message_count') or 1))

    daily_buckets = [
        {
            'date': d,
            'message_count': msg_by_day.get(d, 1),
            'raw_text': '\n'.join(txts)[:60_000],
            'day_hash': hashlib.sha256('\n'.join(txts).encode('utf-8')).hexdigest(),
        }
        for d, txts in sorted(by_day.items())
    ]
    cp = dict(customer_row.payload or {})
    wname = str(cp.get('wechat_name') or cp.get('name') or '微信客户')
    cfg = dict(get_sync_config_row(db, user).payload or {})
    owner_manual = get_owner_manual_context(db, user)

    # Backfill OCR / multi-format extraction on any legacy archived files/images before collecting excerpts
    backfill_customer_media_extractions(app, db, user, customer_row)
    media_excerpts = collect_customer_kb_media_excerpts(
        db,
        user,
        customer_id=customer_row.id,
        category_id=cp.get('kb_category_id'),
    )

    analysis = analyze_customer_mindset_and_daily_logs(
        app,
        db,
        user,
        wechat_name=wname,
        daily_buckets=daily_buckets,
        config=cfg,
        owner_manual_text=owner_manual,
        existing_customer=cp,
        wechat_tags=cp.get('wechat_tags') or [],
        media_excerpts=media_excerpts,
    )
    ts_now = now()
    insight_obj = {
        'ai_mode': analysis.get('ai_mode') or 'heuristic',
        'thought_process': analysis['thought_process'],
        'intent_level': analysis['intent_level'],
        'intent_signals': analysis['intent_signals'],
        'key_concerns': analysis['key_concerns'],
        'recommended_strategy': analysis['recommended_strategy'],
        'customer_needs': analysis.get('customer_needs') or '',
        'health_mentions': analysis.get('health_mentions') or '',
        'family_mentions': analysis.get('family_mentions') or '',
        'total_days': len(daily_buckets),
        'total_messages': sum(b['message_count'] for b in daily_buckets),
        'analyzed_media_count': int(analysis.get('analyzed_media_count') or 0),
        'date_range': f"{daily_buckets[0]['date']} ~ {daily_buckets[-1]['date']}" if len(daily_buckets) > 1 else daily_buckets[0]['date'],
        'analyzed_at': ts_now,
    }
    cp['ai_insight'] = insight_obj
    customer_row.payload = cp
    customer_row.updated_at = ts_now
    purge_duplicate_chat_kb_docs(db, user, customer_id=customer_row.id, category_id=cp.get('kb_category_id'))
    db.flush()
    if audit_fn:
        audit_fn(db, user, f'刷新客户「{wname}」想法思路与沟通意图分析', customer_row.id)
    return {'ok': True, 'ai_insight': insight_obj, 'customer': as_record(customer_row)}


def get_crm_dashboard_summary(db, user) -> dict[str, Any]:
    """Compute lightweight CRM metrics for both Workbench parallel entry card and CRM overview."""
    purge_duplicate_chat_kb_docs(db, user)
    today = business_today()
    soon_cutoff = (date.fromisoformat(today) + timedelta(days=30)).isoformat()
    customers = visible_crm(db, user, 'crm_customer')
    policies = visible_crm(db, user, 'crm_policy')
    reviews = visible_crm(db, user, 'crm_review_item')
    kb_docs = [
        d for d in shared_documents(db, user)
        if is_customer_category((d.payload or {}).get('category_id'), (d.payload or {}).get('category_path'))
    ]

    due_followups = []
    source_counts: dict[str, int] = {}
    level_counts: dict[str, int] = {}
    deal_counts: dict[str, int] = {}
    cust_by_id = {c.id: c.payload or {} for c in customers}

    for c in customers:
        p = c.payload or {}
        src = str(p.get('source') or '微信私域')
        source_counts[src] = source_counts.get(src, 0) + 1
        lvl = str(p.get('follow_level') or 'B-持续跟进')
        level_counts[lvl] = level_counts.get(lvl, 0) + 1
        ds = str(p.get('deal_status') or '潜在沟通')
        deal_counts[ds] = deal_counts.get(ds, 0) + 1
        nf = str(p.get('next_follow_up_at') or '').strip()
        if nf and nf <= today and ds not in ('已成交', '已流失'):
            due_followups.append({
                'id': c.id,
                'name': p.get('name') or p.get('wechat_name'),
                'wechat_name': p.get('wechat_name'),
                'follow_level': lvl,
                'source': src,
                'next_follow_up_at': nf,
                'overdue': nf < today,
                'summary': (p.get('summary') or '')[:100],
            })
    due_followups.sort(key=lambda x: x['next_follow_up_at'])

    renewals = []
    total_annual_premium = 0.0
    for pol in policies:
        p = pol.payload or {}
        try:
            total_annual_premium += float(p.get('annual_premium') or 0)
        except (TypeError, ValueError):
            pass
        rdate = str(p.get('renewal_date') or '').strip()
        if rdate and today <= rdate <= soon_cutoff and p.get('status', '生效中') == '生效中':
            cp = cust_by_id.get(p.get('customer_id'), {})
            renewals.append({
                'id': pol.id,
                'customer_id': p.get('customer_id'),
                'customer_name': cp.get('name') or cp.get('wechat_name') or '客户',
                'member_name': p.get('member_name') or '本人',
                'product_name': p.get('product_name') or p.get('category') or '保单',
                'insurer': p.get('insurer') or '',
                'annual_premium': p.get('annual_premium') or 0,
                'renewal_date': rdate,
            })
    renewals.sort(key=lambda x: x['renewal_date'])

    pending_reviews = [r for r in reviews if (r.payload or {}).get('status') == 'pending']
    high_intent_count = int(level_counts.get('A-高意向', 0))
    return {
        'total_customers': len(customers),
        'due_followups_count': len(due_followups),
        'high_intent_count': high_intent_count,
        'pending_reviews_count': len(pending_reviews),
        'renewals_30d_count': len(renewals),
        'total_policies': len(policies),
        'total_annual_premium': round(total_annual_premium, 2),
        'customer_kb_docs_count': len(kb_docs),
        'source_breakdown': sorted(
            [{'source': k, 'count': v} for k, v in source_counts.items()],
            key=lambda x: -x['count'],
        ),
        'level_breakdown': sorted(
            [{'level': k, 'count': v} for k, v in level_counts.items()],
            key=lambda x: x['level'],
        ),
        'deal_breakdown': [{'status': k, 'count': v} for k, v in deal_counts.items()],
        'due_followups': due_followups[:12],
        'upcoming_renewals': renewals[:12],
    }


def send_wecom_crm_reminders(app, db, user) -> dict[str, Any]:
    """Send today's CRM follow-up & renewal alert summary via existing WeCom webhook config."""
    settings_row = db.get(Record, 'system-settings')
    wecom_cfg = (settings_row.payload or {}).get('wecom', {}) if settings_row and isinstance(settings_row.payload, dict) else {}
    enc = wecom_cfg.get('webhook_url_encrypted') or ''
    webhook_url = ''
    if enc and hasattr(app.state, 'secrets'):
        try:
            webhook_url = app.state.secrets.decrypt(enc)
        except Exception:
            webhook_url = ''
    if not webhook_url:
        webhook_url = str(wecom_cfg.get('webhook_url') or '').strip()

    summary = get_crm_dashboard_summary(db, user)
    lines = [
        f"【客户关系管理 CRM 每日主动提醒 · {business_today()}】",
        f"• 客户总数：{summary['total_customers']} 位｜A级高意向客户：{summary['high_intent_count']} 位",
        f"• 今日/逾期需跟进：{summary['due_followups_count']} 位｜30天内续保预警：{summary['renewals_30d_count']} 单",
    ]
    if summary['due_followups']:
        lines.append('\n待跟进客户：')
        for item in summary['due_followups'][:6]:
            tag = '【已逾期】' if item['overdue'] else '【今日】'
            lines.append(f"- {tag}{item['name']}（{item['follow_level']}，{item['next_follow_up_at']}）")
    if summary['upcoming_renewals']:
        lines.append('\n即将续保保单：')
        for r in summary['upcoming_renewals'][:6]:
            lines.append(f"- {r['customer_name']}/{r['member_name']} · {r['product_name']}（到期：{r['renewal_date']}）")
    message = '\n'.join(lines)

    if not webhook_url:
        return {
            'sent': False,
            'configured': False,
            'message': '尚未在「系统设置」配置企业微信 Webhook，已生成今日提醒预览',
            'preview': message,
        }

    transport = getattr(app.state, 'integration_transport', None)
    try:
        with httpx.Client(transport=transport, timeout=10.0, follow_redirects=False, trust_env=False) as client:
            resp = client.post(webhook_url, json={'msgtype': 'text', 'text': {'content': message}})
            ok = resp.is_success
            return {
                'sent': ok,
                'configured': True,
                'status_code': resp.status_code,
                'message': '已推送至企业微信提醒群' if ok else f'企微推送返回 HTTP {resp.status_code}',
                'preview': message,
            }
    except Exception as exc:
        return {
            'sent': False,
            'configured': True,
            'message': f'企微 Webhook 推送失败：{exc}',
            'preview': message,
        }


# ---------------------------------------------------------------------------
# Scheme 1 + Scheme 3: WorkBuddy Command Queue (MCP pull) & Scheduled Rules
# ---------------------------------------------------------------------------

_HHMM_RE = re.compile(r'^([01]\d|2[0-3]):([0-5]\d)$')
_DATE_RE = re.compile(r'^20\d{2}-\d{2}-\d{2}$')


def _clean_tags_list(raw: Any) -> list[str]:
    if isinstance(raw, str):
        return [t.strip() for t in re.split(r'[,，、;；]+', raw) if t.strip()][:20]
    if isinstance(raw, list):
        return [str(t).strip() for t in raw if str(t).strip()][:20]
    return []


def _build_default_wb_prompt(
    *,
    target_mode: str,
    tags: list[str],
    contact_name: str,
    since_date: str,
    include_groups: bool,
    save_dir: str,
    command_id: str = '',
) -> str:
    try:
        from executor import workbuddy_bridge as _wb
        base = _wb.build_workbuddy_command_prompt(
            target_mode=target_mode,
            tags=tags,
            contact_name=contact_name,
            since_date=since_date,
            include_groups=include_groups,
            save_dir=save_dir,
        )
    except Exception:
        out_dir = save_dir or '~/wx_archive'
        base = f'请导出微信聊天记录到 "{out_dir}" 并通过 crm-wechat-sync 同步到 CRM 共享知识库「7-客户档案」。'
    if command_id:
        base += f'（完成后请通过 crm-wechat-sync MCP 的 crm_report_command_result 回报任务 {command_id} 的结果）'
    return base


def _owner_crm_records(db, user, kind: str) -> list[Record]:
    rows = db.scalars(
        select(Record)
        .where(Record.kind == kind, Record.owner_id == user.id)
        .order_by(Record.created_at.desc())
    )
    return [r for r in rows if live_record(r, kind)]


def list_wb_commands(db, user, *, limit: int = 40) -> dict[str, Any]:
    rows = _owner_crm_records(db, user, 'crm_wb_command')
    counts = {'pending': 0, 'running': 0, 'succeeded': 0, 'failed': 0, 'cancelled': 0}
    items = []
    for r in rows:
        st = str((r.payload or {}).get('status') or 'pending')
        if st in counts:
            counts[st] += 1
        if len(items) < limit:
            items.append(as_record(r))
    return {'items': items, 'counts': counts, 'total': len(rows)}


def create_wb_command(db, user, data: dict[str, Any], *, audit_fn=None) -> dict[str, Any]:
    dispatch_via = str(data.get('dispatch_via') or 'workbuddy_mcp').strip()
    if dispatch_via not in ('workbuddy_mcp', 'local_agent', 'hybrid'):
        dispatch_via = 'workbuddy_mcp'
    target_mode = str(data.get('target_mode') or 'all').strip()
    if target_mode not in ('all', 'tags', 'contact'):
        target_mode = 'all'
    tags = _clean_tags_list(data.get('tags'))
    contact_name = str(data.get('contact_name') or '').strip()[:120]
    since_date = str(data.get('since_date') or '').strip()
    if since_date and not _DATE_RE.match(since_date):
        raise HTTPException(422, '起始日期格式需为 YYYY-MM-DD')
    include_groups = bool(data.get('include_groups', False))
    save_dir = str(data.get('save_dir') or '').strip()[:500]
    custom_prompt = str(data.get('custom_prompt') or '').strip()[:2000]
    schedule_id = str(data.get('schedule_id') or '').strip()[:80]
    schedule_name = str(data.get('schedule_name') or '').strip()[:120]
    initial_status = str(data.get('status') or 'pending').strip()
    if initial_status not in ('pending', 'running', 'succeeded', 'failed', 'cancelled'):
        initial_status = 'pending'

    if target_mode == 'tags' and not tags and not custom_prompt:
        raise HTTPException(422, '按标签导出时请至少选择一个微信标签或填写自定义提示词')
    if target_mode == 'contact' and not contact_name and not custom_prompt:
        raise HTTPException(422, '按指定客户/群导出时请填写微信名或群名')

    cmd_id = uid()
    prompt = custom_prompt or _build_default_wb_prompt(
        target_mode=target_mode,
        tags=tags,
        contact_name=contact_name,
        since_date=since_date,
        include_groups=include_groups,
        save_dir=save_dir,
        command_id=cmd_id,
    )
    ts = now()
    payload = {
        'status': initial_status,
        'dispatch_via': dispatch_via,
        'target_mode': target_mode,
        'tags': tags,
        'contact_name': contact_name,
        'since_date': since_date,
        'include_groups': include_groups,
        'save_dir': save_dir,
        'prompt': prompt,
        'custom_prompt': custom_prompt,
        'schedule_id': schedule_id,
        'schedule_name': schedule_name,
        'executor_source': str(data.get('executor_source') or '').strip()[:60],
        'result_summary': str(data.get('result_summary') or '').strip()[:1500],
        'error_message': str(data.get('error_message') or '').strip()[:800],
        'synced_contacts': int(data.get('synced_contacts') or 0),
        'kb_docs_written': int(data.get('kb_docs_written') or 0),
        'claimed_at': ts if initial_status == 'running' else None,
        'finished_at': ts if initial_status in ('succeeded', 'failed', 'cancelled') else None,
    }
    row = Record(id=cmd_id, kind='crm_wb_command', ip_id=None, owner_id=user.id, payload=payload, created_at=ts, updated_at=ts)
    db.add(row)
    db.flush()
    if audit_fn:
        audit_fn(db, user, f'下发WorkBuddy/执行端同步指令（{dispatch_via}）', cmd_id)
    return as_record(row)


def cancel_wb_command(db, user, cmd_id: str) -> dict[str, Any]:
    row = db.get(Record, cmd_id)
    if not live_record(row, 'crm_wb_command') or row.owner_id != user.id:
        raise HTTPException(404, '指令不存在或无权操作')
    p = dict(row.payload or {})
    if p.get('status') in ('succeeded', 'cancelled'):
        return as_record(row)
    p['status'] = 'cancelled'
    p['finished_at'] = now()
    p['result_summary'] = p.get('result_summary') or '已由用户手动取消'
    row.payload = p
    row.updated_at = now()
    db.flush()
    return as_record(row)


def pull_wb_commands_for_bot(
    db,
    user,
    *,
    dispatch_via: str = 'any',
    claim: bool = True,
    limit: int = 5,
) -> dict[str, Any]:
    """Return oldest pending commands for WorkBuddy MCP or local agent scheduler."""
    rows = list(
        db.scalars(
            select(Record)
            .where(Record.kind == 'crm_wb_command', Record.owner_id == user.id)
            .order_by(Record.created_at.asc())
        )
    )
    wanted = (dispatch_via or 'any').strip()
    matched: list[Record] = []
    for r in rows:
        if not live_record(r, 'crm_wb_command'):
            continue
        p = r.payload or {}
        if p.get('status') != 'pending':
            continue
        via = str(p.get('dispatch_via') or 'workbuddy_mcp')
        if wanted == 'workbuddy_mcp' and via not in ('workbuddy_mcp', 'hybrid'):
            continue
        if wanted == 'local_agent' and via not in ('local_agent', 'hybrid'):
            continue
        matched.append(r)
        if len(matched) >= max(1, min(20, int(limit or 5))):
            break

    ts = now()
    out_cmds = []
    for r in matched:
        if claim:
            p = dict(r.payload or {})
            p['status'] = 'running'
            p['claimed_at'] = ts
            p['executor_source'] = wanted if wanted != 'any' else 'workbuddy_mcp'
            r.payload = p
            r.updated_at = ts
        out_cmds.append(as_record(r))
    if claim and matched:
        db.flush()

    schedules = [as_record(s) for s in _owner_crm_records(db, user, 'crm_wb_schedule') if (s.payload or {}).get('enabled', True)]
    return {
        'ok': True,
        'count': len(out_cmds),
        'commands': out_cmds,
        'active_schedules': schedules,
    }


def report_wb_command_result(db, user, cmd_id: str, data: dict[str, Any]) -> dict[str, Any]:
    row = db.get(Record, cmd_id)
    if not live_record(row, 'crm_wb_command') or row.owner_id != user.id:
        raise HTTPException(404, '指令不存在或无权回报')
    status = str(data.get('status') or 'succeeded').strip()
    if status not in ('succeeded', 'failed', 'running', 'pending'):
        status = 'succeeded'
    p = dict(row.payload or {})
    p['status'] = status
    if data.get('result_summary') is not None:
        p['result_summary'] = str(data.get('result_summary') or '').strip()[:1500]
    if data.get('error_message') is not None:
        p['error_message'] = str(data.get('error_message') or '').strip()[:800]
    if data.get('executor_source'):
        p['executor_source'] = str(data.get('executor_source')).strip()[:60]
    if data.get('synced_contacts') is not None:
        try:
            p['synced_contacts'] = int(data.get('synced_contacts') or 0)
        except (TypeError, ValueError):
            pass
    if data.get('kb_docs_written') is not None:
        try:
            p['kb_docs_written'] = int(data.get('kb_docs_written') or 0)
        except (TypeError, ValueError):
            pass
    if status in ('succeeded', 'failed'):
        p['finished_at'] = now()
    row.payload = p
    row.updated_at = now()
    db.flush()
    return as_record(row)


def list_wb_schedules(db, user) -> list[dict[str, Any]]:
    return [as_record(r) for r in _owner_crm_records(db, user, 'crm_wb_schedule')]


def upsert_wb_schedule(db, user, data: dict[str, Any], *, sched_id: str | None = None, audit_fn=None) -> dict[str, Any]:
    existing: Record | None = None
    if sched_id:
        existing = db.get(Record, sched_id)
        if not live_record(existing, 'crm_wb_schedule') or existing.owner_id != user.id:
            raise HTTPException(404, '定时同步规则不存在或无权修改')
    prev = dict(existing.payload or {}) if existing else {}

    schedule_type = str(data.get('schedule_type', prev.get('schedule_type') or 'daily')).strip()
    if schedule_type not in ('daily', 'interval_hours'):
        schedule_type = 'daily'
    run_time = str(data.get('run_time', prev.get('run_time') or '21:00')).strip()
    if schedule_type == 'daily' and not _HHMM_RE.match(run_time):
        raise HTTPException(422, '每日执行时间格式需为 HH:MM（例如 21:00）')
    try:
        interval_hours = int(data.get('interval_hours', prev.get('interval_hours') or 6))
    except (TypeError, ValueError):
        interval_hours = 6
    interval_hours = max(1, min(168, interval_hours))

    executor_mode = str(data.get('executor_mode', prev.get('executor_mode') or 'local_agent')).strip()
    if executor_mode not in ('local_agent', 'workbuddy_mcp'):
        executor_mode = 'local_agent'

    target_mode = str(data.get('target_mode', prev.get('target_mode') or 'all')).strip()
    if target_mode not in ('all', 'tags', 'contact'):
        target_mode = 'all'
    tags = _clean_tags_list(data.get('tags')) if 'tags' in data else list(prev.get('tags') or [])
    contact_name = str(data.get('contact_name', prev.get('contact_name') or '')).strip()[:120]
    try:
        lookback_days = int(data.get('lookback_days', prev.get('lookback_days', 3)))
    except (TypeError, ValueError):
        lookback_days = 3
    lookback_days = max(0, min(365, lookback_days))
    since_date = str(data.get('since_date', prev.get('since_date') or '')).strip()
    if since_date and not _DATE_RE.match(since_date):
        raise HTTPException(422, '起始日期格式需为 YYYY-MM-DD')
    include_groups = False  # CRM only syncs WeChat-tagged personal customers; group chats are never scheduled
    save_dir = str(data.get('save_dir', prev.get('save_dir') or '')).strip()[:500]
    custom_prompt = str(data.get('custom_prompt', prev.get('custom_prompt') or '')).strip()[:2000]
    enabled = bool(data.get('enabled', prev.get('enabled', True)))

    if target_mode == 'tags' and not tags:
        raise HTTPException(422, '按标签定时同步时请至少配置一个标签')
    if target_mode == 'contact' and not contact_name:
        raise HTTPException(422, '按指定客户/群定时同步时请填写微信名称')

    default_name = (
        f"每日 {run_time} 微信同步" if schedule_type == 'daily' else f"每 {interval_hours} 小时微信同步"
    )
    name = str(data.get('name', prev.get('name') or '')).strip()[:80] or default_name

    payload = {
        'name': name,
        'enabled': enabled,
        'schedule_type': schedule_type,
        'run_time': run_time,
        'interval_hours': interval_hours,
        'executor_mode': executor_mode,
        'target_mode': target_mode,
        'tags': tags,
        'contact_name': contact_name,
        'lookback_days': lookback_days,
        'since_date': since_date,
        'include_groups': include_groups,
        'save_dir': save_dir,
        'custom_prompt': custom_prompt,
        'last_run_at': prev.get('last_run_at'),
        'last_status': prev.get('last_status'),
        'last_summary': prev.get('last_summary') or '',
        'run_count': int(prev.get('run_count') or 0),
    }
    ts = now()
    if existing:
        existing.payload = payload
        existing.updated_at = ts
        db.flush()
        return as_record(existing)

    row = Record(kind='crm_wb_schedule', ip_id=None, owner_id=user.id, payload=payload, created_at=ts, updated_at=ts)
    db.add(row)
    db.flush()
    if audit_fn:
        audit_fn(db, user, f'创建微信定时同步规则「{name}」（{executor_mode}）', row.id)
    return as_record(row)


def delete_wb_schedule(db, user, sched_id: str) -> dict[str, Any]:
    row = db.get(Record, sched_id)
    if not live_record(row, 'crm_wb_schedule') or row.owner_id != user.id:
        raise HTTPException(404, '定时同步规则不存在或无权删除')
    mark_deleted(row, user.id)
    return {'deleted': sched_id}


def trigger_wb_schedule_now(db, user, sched_id: str, *, audit_fn=None) -> dict[str, Any]:
    row = db.get(Record, sched_id)
    if not live_record(row, 'crm_wb_schedule') or row.owner_id != user.id:
        raise HTTPException(404, '定时同步规则不存在或无权触发')
    p = row.payload or {}
    lookback_days = int(p.get('lookback_days') or 0)
    eff_since = (
        (date.fromisoformat(business_today()) - timedelta(days=lookback_days)).isoformat()
        if lookback_days > 0
        else str(p.get('since_date') or '')
    )
    dispatch_via = 'workbuddy_mcp' if p.get('executor_mode') == 'workbuddy_mcp' else 'local_agent'
    cmd = create_wb_command(
        db,
        user,
        {
            'dispatch_via': dispatch_via,
            'target_mode': p.get('target_mode') or 'all',
            'tags': p.get('tags') or [],
            'contact_name': p.get('contact_name') or '',
            'since_date': eff_since,
            'include_groups': bool(p.get('include_groups', False)),
            'save_dir': p.get('save_dir') or '',
            'custom_prompt': p.get('custom_prompt') or '',
            'schedule_id': row.id,
            'schedule_name': p.get('name') or '',
        },
        audit_fn=audit_fn,
    )
    return {'ok': True, 'schedule': as_record(row), 'command': cmd}


def record_wb_schedule_run(db, user, sched_id: str, data: dict[str, Any]) -> dict[str, Any]:
    row = db.get(Record, sched_id)
    if not live_record(row, 'crm_wb_schedule') or row.owner_id != user.id:
        raise HTTPException(404, '定时同步规则不存在或无权上报')
    status = str(data.get('status') or 'succeeded').strip()
    if status not in ('succeeded', 'failed', 'idle_no_files', 'needs_export_source'):
        status = 'succeeded'
    summary = str(data.get('summary') or '').strip()[:1500]
    ts = now()
    p = dict(row.payload or {})
    p['last_run_at'] = ts
    p['last_status'] = status
    p['last_summary'] = summary
    p['run_count'] = int(p.get('run_count') or 0) + 1
    row.payload = p
    row.updated_at = ts
    db.flush()

    cmd_id = str(data.get('command_id') or '').strip()
    if cmd_id:
        try:
            report_wb_command_result(
                db,
                user,
                cmd_id,
                {
                    'status': 'succeeded' if status in ('succeeded', 'idle_no_files') else 'failed',
                    'result_summary': summary,
                    'error_message': '' if status in ('succeeded', 'idle_no_files') else summary,
                    'executor_source': str(data.get('executor_source') or 'local_agent_scheduler'),
                    'synced_contacts': int(data.get('matched') or data.get('synced_contacts') or 0),
                    'kb_docs_written': int(data.get('kb_docs') or data.get('kb_docs_written') or 0),
                },
            )
        except HTTPException:
            pass
    else:
        create_wb_command(
            db,
            user,
            {
                'dispatch_via': 'local_agent' if p.get('executor_mode') != 'workbuddy_mcp' else 'workbuddy_mcp',
                'status': 'succeeded' if status in ('succeeded', 'idle_no_files') else 'failed',
                'target_mode': p.get('target_mode') or 'all',
                'tags': p.get('tags') or [],
                'contact_name': p.get('contact_name') or '',
                'since_date': str(data.get('since_date') or p.get('since_date') or ''),
                'include_groups': bool(p.get('include_groups', False)),
                'save_dir': str(data.get('save_dir') or p.get('save_dir') or ''),
                'schedule_id': row.id,
                'schedule_name': p.get('name') or '',
                'executor_source': str(data.get('executor_source') or 'local_agent_scheduler'),
                'result_summary': summary,
                'error_message': '' if status in ('succeeded', 'idle_no_files') else summary,
                'synced_contacts': int(data.get('matched') or data.get('synced_contacts') or 0),
                'kb_docs_written': int(data.get('kb_docs') or data.get('kb_docs_written') or 0),
            },
        )
    return {'ok': True, 'schedule': as_record(row)}
