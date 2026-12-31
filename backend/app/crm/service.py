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
    FOLLOWUP_SKILL_VERSION,
    MEDIA_IMAGE_EXTENSIONS,
    analyze_customer_mindset_and_daily_logs,
    classify_customer_exchange_file,
    extract_chat_media_references,
    generate_product_recommendation,
    get_owner_manual_context,
    infer_source_from_tags,
    is_raw_chat_markdown_summary,
    is_substantive_day_chat,
    normalize_conversation_item,
    parse_media_filename_meta,
    process_wechat_conversation,
    sanitize_followup_summary_pii,
    split_chat_text_by_day,
    summarize_medical_report,
    synthesize_clean_followup_summary,
)
from .file_extractor import (
    EXTRACTABLE_FILE_EXTENSIONS,
    EXTRACT_METHOD_LABELS,
    extract_attachment_text,
)
from .archive_dispatcher import (
    batch_dispatch_medical_files_to_crm,
    dispatch_single_file_to_crm_modules,
    infer_member_hint_from_path,
    resolve_member_hint_for_file,
    unpack_and_dispatch_zip_archive,
)

FOLLOW_LEVELS = ('S', 'A', 'B', 'C', 'D', 'S-超高意向', 'A-高意向', 'B-持续跟进', 'C-潜在培育', 'D-已成交老客', 'E-暂缓')
FOLLOW_GRADE_OPTIONS = ('S', 'A', 'B', 'C')
CUSTOMER_TYPES = ('新客户', '老客户')
PROPOSAL_NEEDS = ('没聊到方案', '需要做方案', '方案制作中', '已出方案', '暂不需要')
CUSTOMER_SOURCES = ('抖音', '小红书', '视频号', '公众号', '转介绍', '缘故', '老客复购')
DEAL_STATUSES = ('未成交', '跟进中', '已出方案', '核保中', '已成交', '已流失', '潜在沟通', '需求调研')
POLICY_CATEGORIES = ('医疗险', '重疾险', '意外险', '定期寿险', '终身寿险', '年金险', '护理险', '财产险', '其他')

ALLOWED_CRM_FILE_EXTS = {
    '.pdf', '.docx', '.doc', '.xlsx', '.xls', '.pptx', '.ppt',
    '.csv', '.md', '.txt', '.rtf', '.ofd',
    '.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp',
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
    """Ensure `客户档案/<wechat_name>` exists in shared KB and create/update a document inside it."""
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
    """Remove legacy duplicate pure-chat text docs (`wechat_daily` / `customer_intent_insight`) from `客户档案`.

    Daily chat logs & AI mindset/intent summaries live exclusively in `跟进与沟通纪要` (`crm_followup`),
    while `客户档案/<客户名>` focuses on files & images exchanged between the user and the customer.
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
    """Return True iff the customer is a valid personal customer (matched by WeChat Label/Remark or manually created/imported)."""
    p = payload or {}
    wxid = str(p.get('wechat_id') or '').strip().lower()
    if wxid.endswith('@chatroom'):
        return False
    tags = [str(t).strip() for t in (p.get('wechat_tags') or []) if str(t).strip()]
    if tags:
        return True
    if str(p.get('wechat_remark') or '').strip():
        return True
    if str(p.get('source_channel') or '').strip() in ('manual', 'template_import'):
        return True
    return False


def _remove_customer_kb_tree_nodes(
    db,
    user,
    *,
    remove_ids: set[str],
    remove_names_low: set[str],
) -> list[str]:
    """Remove specified child folder nodes under `客户档案` in `knowledge_tree` (keeping `customers-unassigned`)."""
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
    KB documents, `客户档案/<客户名>` KB folder, `crm_file` binaries on disk, and local export folder/files.
    """
    cp = dict(cust.payload or {})
    cust_id = cust.id
    wname = str(cp.get('wechat_name') or cp.get('name') or '').strip()
    cname = str(cp.get('name') or wname).strip()
    clean_wname = sanitize_customer_dir_name(wname) if wname else ''
    kb_cat_id = str(cp.get('kb_category_id') or '').strip()
    kb_cat_path = str(cp.get('kb_category_path') or (f'客户档案/{clean_wname}' if clean_wname else '')).strip()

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

    # Remove `客户档案/<客户名>` directory node from `knowledge_tree`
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
    along with all their follow-up texts, KB docs, `客户档案/<名称>` folders, binary attachments, and local export folders.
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

    # Also prune any orphan `客户档案/<目录>` nodes & orphan KB docs that don't belong to any remaining tagged customer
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
                            if re.search(r'^>\s*(?:微信)?(?:标签|备注)[：:]\s*\S+', head_txt, flags=re.M):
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


def find_duplicate_name_customers(
    db,
    user,
    name: str,
    wechat_name: str = '',
    *,
    exclude_id: str = '',
) -> list[Record]:
    """Find writable live CRM customers whose `name` or `wechat_name` matches exactly (case-insensitive)."""
    targets = {str(x or '').strip().lower() for x in (name, wechat_name) if str(x or '').strip()}
    if not targets:
        return []
    dups: list[Record] = []
    for row in visible_crm(db, user, 'crm_customer'):
        if row.id == exclude_id or not can_record(db, user, row, write=True):
            continue
        p = row.payload or {}
        existing_names = {
            str(p.get('name') or '').strip().lower(),
            str(p.get('wechat_name') or '').strip().lower(),
        } - {''}
        if targets & existing_names:
            dups.append(row)
    return dups


def find_customer_by_wechat(
    db,
    user,
    wechat_name: str,
    wechat_id: str = '',
    *,
    allow_same_name_without_wxid: bool = True,
) -> Record | None:
    target_name = (wechat_name or '').strip().lower()
    target_id = (wechat_id or '').strip().lower()
    writable_rows = [r for r in visible_crm(db, user, 'crm_customer') if can_record(db, user, r, write=True)]
    if target_id:
        for row in writable_rows:
            p = row.payload or {}
            if str(p.get('wechat_id') or '').strip().lower() == target_id:
                return row
    if target_name:
        for row in writable_rows:
            p = row.payload or {}
            row_wxid = str(p.get('wechat_id') or '').strip().lower()
            # Never merge two distinct non-empty WeChat IDs just because they share the same display name!
            if target_id and row_wxid and row_wxid != target_id:
                continue
            if not allow_same_name_without_wxid and target_id and not row_wxid:
                continue
            if (
                str(p.get('wechat_name') or '').strip().lower() == target_name
                or str(p.get('name') or '').strip().lower() == target_name
            ):
                return row
    return None


def normalize_follow_grade(level: str | None) -> str:
    """Return leading grade letter (`S`/`A`/`B`/`C`/`D`/`E`) for compatible filtering across `S`/`A` and `A-高意向`."""
    s = str(level or '').strip().upper()
    if s and s[0] in ('S', 'A', 'B', 'C', 'D', 'E'):
        return s[0]
    return ''


def create_customer(db, user, data: dict[str, Any]) -> Record:
    name = str(data.get('name') or data.get('wechat_name') or '').strip()
    wechat_name = str(data.get('wechat_name') or name).strip()
    if not name:
        raise HTTPException(422, '请填写客户名')
    kb_dest = ensure_customer_category(db, user, wechat_name)
    raw_tags = data.get('wechat_tags') or []
    if isinstance(raw_tags, str):
        wechat_tags = [t.strip() for t in re.split(r'[,，、;；]+', raw_tags) if t.strip()]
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
    is_auto = bool(data.get('auto_synced', False))
    customer_type = str(data.get('customer_type') or '新客户').strip()[:30]
    proposal_need = str(data.get('proposal_need') or '没聊到方案').strip()[:30]
    deal_status = str(data.get('deal_status') or ('潜在沟通' if is_auto else '未成交')).strip()[:30]
    follow_level = str(data.get('follow_level') or ('B-持续跟进' if is_auto else 'C')).strip()[:30]
    has_proposal = bool(data.get('has_proposal', False)) or proposal_need == '已出方案' or deal_status == '已出方案'
    comm_notes = str(data.get('communication_notes') or '').strip()[:2000]
    raw_last_contact = data.get('last_contact_at')
    if raw_last_contact is None:
        last_contact_at = business_today()
    else:
        last_contact_at = str(raw_last_contact).strip()[:20] or business_today()
    payload = {
        'name': name[:60],
        'wechat_name': wechat_name[:60],
        'wechat_remark': str(data.get('wechat_remark') or data.get('customer_remark') or '').strip()[:80],
        'wechat_id': str(data.get('wechat_id') or '').strip()[:64],
        'phone': str(data.get('phone') or '').strip()[:30],
        'source': str(data.get('source') or '').strip()[:30],
        'customer_type': customer_type,
        'wechat_tags': wechat_tags[:20],
        'follow_level': follow_level,
        'proposal_need': proposal_need,
        'deal_status': deal_status,
        'has_proposal': has_proposal,
        'next_follow_up_at': str(data.get('next_follow_up_at') or '').strip()[:20] or None,
        'last_contact_at': last_contact_at,
        'budget': str(data.get('budget') or '').strip()[:60],
        'summary': str(data.get('summary') or '').strip()[:2000],
        'communication_notes': comm_notes,
        'local_files_dir': str(data.get('local_files_dir') or '').strip()[:400],
        'family_members': family_members,
        'kb_category_id': kb_dest['category_id'],
        'kb_category_path': kb_dest['category_path'],
        'auto_synced': is_auto,
        'source_channel': str(data.get('source_channel') or 'manual'),
    }
    row = Record(kind='crm_customer', ip_id=None, owner_id=user.id, payload=payload)
    db.add(row)
    db.flush()
    initial_note = str(data.get('initial_followup') or comm_notes or '').strip()
    if initial_note:
        create_followup(
            db,
            user,
            row,
            {
                'record_type': 'manual',
                'contact_date': last_contact_at or business_today(),
                'summary': initial_note,
                'next_follow_up_at': payload['next_follow_up_at'],
            },
        )
    return row


def update_customer(db, user, customer_row: Record, data: dict[str, Any]) -> Record:
    p = dict(customer_row.payload or {})
    allowed = (
        'name', 'wechat_name', 'wechat_remark', 'wechat_id', 'phone', 'source',
        'customer_type', 'follow_level', 'proposal_need', 'deal_status', 'has_proposal',
        'next_follow_up_at', 'last_contact_at', 'budget', 'summary', 'communication_notes',
        'local_files_dir', 'family_members', 'ai_insight',
    )
    for k in allowed:
        if k in data:
            p[k] = data[k]
    if 'customer_remark' in data and 'wechat_remark' not in data:
        p['wechat_remark'] = str(data.get('customer_remark') or '').strip()[:80]
    if p.get('proposal_need') == '已出方案' or p.get('deal_status') == '已出方案':
        if 'has_proposal' not in data:
            p['has_proposal'] = True
    if 'wechat_tags' in data:
        raw_tags = data['wechat_tags']
        if isinstance(raw_tags, str):
            p['wechat_tags'] = [t.strip() for t in re.split(r'[,，、;；]+', raw_tags) if t.strip()][:20]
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

    clean_summary = summary or raw_content[:260]
    clean_next_action = str(data.get('next_action') or '').strip()[:300]
    if record_type in ('wechat_daily', 'wechat_ai'):
        clean_summary = sanitize_followup_summary_pii(clean_summary) or clean_summary
        clean_next_action = sanitize_followup_summary_pii(clean_next_action)

    payload = {
        'customer_id': customer_row.id,
        'record_type': record_type,
        'contact_date': contact_date,
        'summary': clean_summary,
        'thought_analysis': str(data.get('thought_analysis') or '').strip()[:400],
        'intent_analysis': str(data.get('intent_analysis') or '').strip()[:400],
        'message_count': int(data.get('message_count') or 0),
        'day_hash': str(data.get('day_hash') or '').strip()[:80],
        'raw_content': raw_content,
        'next_action': clean_next_action,
        'conflict_note': str(data.get('conflict_note') or '').strip()[:240],
        'is_substantive': bool(data.get('is_substantive', True)),
        'chitchat_filtered': bool(data.get('chitchat_filtered', False)),
        'next_follow_up_at': next_follow_up,
        'source_ref': str(data.get('source_ref') or '').strip()[:120],
        'attachments': data.get('attachments') if isinstance(data.get('attachments'), list) else [],
        'kb_doc_id': kb_doc_id,
    }
    if data.get('followup_skill_version'):
        payload['followup_skill_version'] = str(data['followup_skill_version']).strip()[:48]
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
    ocr_engine_version: str = '',
) -> None:
    """Persist OCR / file text extraction onto the `crm_file` record to avoid redundant re-extraction."""
    if not file_id:
        return
    row = db.get(Record, file_id)
    if not live_record(row, 'crm_file'):
        return
    p = dict(row.payload or {})
    p['extracted_text'] = (text or '')[:48000]
    p['extract_method'] = str(method or '')
    if ocr_engine_version:
        p['ocr_engine_version'] = ocr_engine_version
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
    """Archive an exchanged file or image between user and customer into Shared KB `客户档案/<客户名>` with automatic categorization."""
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
    cached_text = str((file_meta or {}).get('extracted_text') or '').strip()
    cached_inners = list((file_meta or {}).get('inner_files') or [])
    if cached_method and (cached_text or cached_inners):
        extracted_excerpt = cached_text[:36000]
        extract_method = cached_method
        inner_files = cached_inners
    elif raw_bytes and ext in EXTRACTABLE_FILE_EXTENSIONS:
        is_med_hint = category_hint == 'medical' or 'medical' in doc_type or any(
            k in safe_fname.lower() for k in ('体检', '病历', '化验', '检验', '超声', '病理', '住院', '出院', '门诊')
        )
        is_pol_hint = category_hint == 'policy' or 'policy' in doc_type or any(
            k in safe_fname.lower() for k in ('保单', '保险合同', '电子保单', '医疗保险', 'e生保')
        )
        ex_res = extract_attachment_text(
            app,
            db,
            filename=safe_fname,
            raw_bytes=raw_bytes,
            enable_vision=True,
            prefer_vision=is_med_hint,
            max_chars=36000 if is_med_hint else (30000 if is_pol_hint else 16000),
        )
        extracted_excerpt = str(ex_res.get('text') or '').strip()[:36000]
        extract_method = str(ex_res.get('method') or '').strip()
        inner_files = list(ex_res.get('inner_files') or [])
        if file_meta and file_meta.get('file_id') and extract_method and (extracted_excerpt or inner_files):
            cache_crm_file_extraction(
                db,
                file_meta['file_id'],
                text=extracted_excerpt,
                method=extract_method,
                inner_files=inner_files,
                ocr_engine_version='vision_full_v2' if (is_med_hint and 'vision' in extract_method) else '',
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


def collect_customer_archived_media_shas(db, user, cust: Record) -> set[str]:
    """Return SHA-256 digests of binary files ALREADY archived in this customer's Shared KB
    (excluding legacy misclassified medical/policy screenshots stuck as `image` so they can be re-dispatched once).
    """
    cp = cust.payload or {}
    cat_id = str(cp.get('kb_category_id') or '')
    file_ids_to_sha: dict[str, str] = {}
    for frow in visible_crm(db, user, 'crm_file'):
        fp = frow.payload or {}
        if fp.get('customer_id') == cust.id and fp.get('sha256'):
            file_ids_to_sha[frow.id] = str(fp['sha256']).strip().lower()
    if not file_ids_to_sha:
        return set()

    linked_report_fids: set[str] = set()
    for rrow in visible_crm(db, user, 'crm_medical_report'):
        rp = rrow.payload or {}
        if rp.get('customer_id') != cust.id:
            continue
        if rp.get('file_id'):
            linked_report_fids.add(str(rp['file_id']))
        for fid in (rp.get('file_ids') or []):
            if fid:
                linked_report_fids.add(str(fid))
        for sf in (rp.get('source_files') or []):
            if isinstance(sf, dict) and sf.get('file_id'):
                linked_report_fids.add(str(sf['file_id']))
    for prow in visible_crm(db, user, 'crm_policy'):
        pp = prow.payload or {}
        if pp.get('customer_id') == cust.id and pp.get('file_id'):
            linked_report_fids.add(str(pp['file_id']))
    for rrow in visible_crm(db, user, 'crm_proposal'):
        rp = rrow.payload or {}
        if rp.get('customer_id') == cust.id and rp.get('file_id'):
            linked_report_fids.add(str(rp['file_id']))

    done_shas: set[str] = set()
    for d in shared_documents(db, user):
        dp = d.payload or {}
        if dp.get('crm_customer_id') != cust.id and (not cat_id or dp.get('category_id') != cat_id):
            continue
        fid = str(dp.get('crm_file_id') or '').strip()
        sha = file_ids_to_sha.get(fid)
        if not sha:
            continue
        # If an image was archived earlier as plain `image` BEFORE OCR-based medical/policy classification existed,
        # re-check whether its cached OCR text now classifies as medical/policy/proposal so it can be auto-dispatched!
        stored_cat = str(dp.get('file_category') or '')
        if stored_cat == 'image' and fid not in linked_report_fids:
            excerpt = str(dp.get('extracted_excerpt') or dp.get('text') or '')[:2400]
            re_cat, _ = classify_customer_exchange_file(
                str(dp.get('file_name') or dp.get('title') or ''),
                crm_doc_type='wechat_image',
                media_kind='image',
                rel_path=str(dp.get('path') or ''),
                extracted_text=excerpt,
                context_note=str(dp.get('context_note') or ''),
            )
            if re_cat in ('medical', 'policy', 'proposal'):
                continue
        done_shas.add(sha)
    return done_shas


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
    defer_medical_dispatch: bool = False,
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
    if raw_bytes and cat_key in ('policy', 'medical', 'proposal') and doc_type in ('wechat_file', 'wechat_image'):
        if cat_key == 'medical' and defer_medical_dispatch:
            dispatch_stats['deferred_medical'] = {
                'file_name': safe_fname,
                'rel_path': rel_path_hint or safe_fname,
                'extracted_text': str(arch_dest.get('extracted_excerpt') or ''),
                'file_meta': arch_dest.get('file_meta'),
                'kb_doc_id': kb_doc.id,
                'sent_at': sent_at,
                'context_note': context_note,
            }
        else:
            mem_hint, rel_hint, _ = resolve_member_hint_for_file(
                cust,
                rel_path=rel_path_hint or safe_fname,
                file_name=safe_fname,
                extracted_text=str(arch_dest.get('extracted_excerpt') or ''),
                context_note=context_note,
            )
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
                rel_path_hint=rel_path_hint or safe_fname,
                context_note=context_note,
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
    """Gather extracted file & OCR'd image texts from a customer's `客户档案/<客户名>` KB folder for intent analysis."""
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
        if dp.get('extracted_excerpt') or (dp.get('extract_method') and dp.get('extract_method') not in ('ocr_low_confidence', 'empty')):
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
        cached_text = str(fp.get('extracted_text') or '').strip()
        cached_inners = list(fp.get('inner_files') or [])
        if cached_method and (cached_text or cached_inners):
            extracted_excerpt = cached_text[:12000]
            extract_method = cached_method
            inner_files = cached_inners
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
            if extract_method and (extracted_excerpt or inner_files):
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


DEFAULT_WECHAT_QUICK_TAGS: tuple[str, ...] = (
    '抖音',
    '小红书',
    '视频号',
    '保险咨询',
    '保险顾问',
    '高意向',
    '老客',
    'VIP',
)
_LEGACY_DEFAULT_WHITELIST_TAGS: frozenset[str] = frozenset({'保险', '咨询', '客户', *DEFAULT_WECHAT_QUICK_TAGS})


def normalize_custom_wechat_tags(raw: Any) -> list[str]:
    if isinstance(raw, str):
        items = [t.strip() for t in raw.replace('，', ',').split(',')]
    elif isinstance(raw, list):
        items = [str(t or '').strip() for t in raw]
    else:
        return []
    preset = set(DEFAULT_WECHAT_QUICK_TAGS)
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if not item or item in preset or item in seen:
            continue
        seen.add(item)
        out.append(item[:40])
        if len(out) >= 40:
            break
    return out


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
                'custom_tags': [],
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
    if 'custom_tags' in p and isinstance(p.get('custom_tags'), list):
        custom_tags = normalize_custom_wechat_tags(p.get('custom_tags'))
    else:
        raw_wl = p.get('whitelist_tags') if isinstance(p.get('whitelist_tags'), list) else []
        custom_tags = normalize_custom_wechat_tags(
            [t for t in raw_wl if str(t or '').strip() not in _LEGACY_DEFAULT_WHITELIST_TAGS]
        )
    p['custom_tags'] = custom_tags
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
    source = str(overrides.get('source') or p.get('source_guess') or '').strip()
    if source == '微信私域':
        source = ''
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
    """Run the 3-step WeChat/WorkBuddy ingestion pipeline -> Shared KB `客户档案/<微信名称>` + CRM review queue."""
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
        # Step 2: File into Shared Knowledge Base `客户档案 / <微信名称>`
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
                'source_guess': '' if result.get('source_guess') == '微信私域' else (result.get('source_guess') or ''),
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
    """Split exported customer chats by calendar day (`YYYY-MM-DD`), analyze mindset/intent, and import directly into Customer Follow-ups + Shared KB `客户档案`."""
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
        conv_remark = str(conv.get('wechat_remark') or '').strip()
        existing_for_tag = find_customer_by_wechat(db, user, wname, conv.get('wechat_id', ''))
        existing_tags = (
            [str(t).strip() for t in ((existing_for_tag.payload or {}).get('wechat_tags') or []) if str(t).strip()]
            if (existing_for_tag and is_tag_sourced_customer(existing_for_tag.payload))
            else []
        )
        existing_remark = (
            str((existing_for_tag.payload or {}).get('wechat_remark') or '').strip()
            if existing_for_tag
            else ''
        )
        effective_tags = list(dict.fromkeys([*conv_tags, *existing_tags]))
        effective_remark = conv_remark or existing_remark
        if wanted_tag_set:
            # Fuzzy match personal contacts across WeChat Contact Labels + Contact Remark (case-insensitive substring)
            tag_hit = any(any(w in t.lower() for w in wanted_tag_set) for t in effective_tags)
            remark_hit = bool(effective_remark) and any(w in effective_remark.lower() for w in wanted_tag_set)
            if not (tag_hit or remark_hit):
                continue
        elif strict_tag_only and not (effective_tags or effective_remark):
            continue
        if effective_tags and not conv_tags:
            conv['wechat_tags'] = effective_tags
        if effective_remark and not conv_remark:
            conv['wechat_remark'] = effective_remark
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
        'days_skipped_chitchat': 0,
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
        'duplicate_name_warnings': [],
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

        conv_wxid = str(conv.get('wechat_id') or '').strip()
        conv_remark_val = str(conv.get('wechat_remark') or '').strip()
        same_name_rows = find_duplicate_name_customers(db, user, wname, wname)
        existing_cust = find_customer_by_wechat(db, user, wname, conv_wxid)
        is_new_customer = existing_cust is None
        latest_day = daily_buckets[-1]['date']
        ts_now = now()
        conv_tag_list = [str(t).strip() for t in (conv.get('wechat_tags') or []) if str(t).strip()]
        initial_source = infer_source_from_tags(conv_tag_list, cfg.get('source_tag_rules'), conv_remark_val)

        if existing_cust is None:
            kb_wname = wname
            if same_name_rows:
                suffix = conv_wxid[-6:] if len(conv_wxid) >= 6 else (conv_wxid or uid()[:4])
                kb_wname = f'{wname}-{suffix}'
                warn_msg = f'检测到重名客户「{wname}」（微信号 {conv_wxid or "未知"} 与系统中已有同名客户不同），已区分建档为「{kb_wname}」，请核对！'
                stats['duplicate_name_warnings'].append(warn_msg)
            cust = create_customer(
                db,
                user,
                {
                    'name': wname,
                    'wechat_name': kb_wname,
                    'wechat_remark': conv_remark_val,
                    'wechat_id': conv_wxid,
                    'wechat_tags': conv_tag_list,
                    'source': initial_source,
                    'follow_level': 'B-持续跟进',
                    'last_contact_at': latest_day,
                    'auto_synced': True,
                    'source_channel': channel,
                },
            )
            wname = kb_wname
            stats['customers_created'] += 1
        else:
            cust = existing_cust
            ex_p = existing_cust.payload or {}
            if len(same_name_rows) > 1:
                stats['duplicate_name_warnings'].append(
                    f'系统中已存在 {len(same_name_rows)} 位完全同名的「{wname}」，本次同步已关联客户 ID {existing_cust.id[:8]}，建议检查并区分备注。'
                )
            elif conv_wxid and not str(ex_p.get('wechat_id') or '').strip() and not ex_p.get('auto_synced'):
                stats['duplicate_name_warnings'].append(
                    f'WorkBuddy 拉取到的「{wname}」与系统中手动创建的同名客户名称完全一致，已自动关联并合并跟进，如非同一人请修改名称区分。'
                )

        # Incremental plan: index this customer's stored per-day follow-ups & manual remarks, then decide which days really changed.
        existing_by_day: dict[str, Record] = {}
        manual_followups: list[dict[str, Any]] = []
        if not is_new_customer:
            for frow in visible_crm(db, user, 'crm_followup'):
                fp = frow.payload or {}
                if fp.get('customer_id') != cust.id:
                    continue
                rtype = fp.get('record_type')
                if rtype in ('wechat_daily', 'wechat_ai'):
                    cdate = str(fp.get('contact_date') or '').strip()
                    if cdate and cdate not in existing_by_day:
                        existing_by_day[cdate] = frow
                elif rtype in ('manual', 'meeting_minutes', 'proposal_comm'):
                    m_sum = str(fp.get('summary') or '').strip()
                    m_raw = str(fp.get('raw_content') or '').strip()
                    if m_sum or m_raw:
                        manual_followups.append({
                            'contact_date': str(fp.get('contact_date') or '').strip(),
                            'summary': m_sum,
                            'raw_content': m_raw[:260],
                            'next_follow_up_at': str(fp.get('next_follow_up_at') or '').strip(),
                            'record_type': rtype,
                        })
            manual_followups.sort(key=lambda x: x.get('contact_date') or '', reverse=True)
        prev_cp = dict(cust.payload or {})
        skipped_chitchat_hashes: dict[str, str] = (
            dict(prev_cp.get('skipped_chitchat_hashes') or {})
            if isinstance(prev_cp.get('skipped_chitchat_hashes'), dict)
            else {}
        )
        watermark = '' if (force or is_new_customer) else str(prev_cp.get('last_chat_msg_at') or '').strip()
        wm_date = watermark[:10] if re.fullmatch(r'20\d{2}-\d{2}-\d{2}.*', watermark) else ''
        day_plan: list[tuple[dict[str, Any], Record | None]] = []
        cust_days_unchanged = 0
        for bucket in daily_buckets:
            day_str = bucket['date']
            prev_fu = existing_by_day.get(day_str)
            if wm_date and day_str < wm_date and (prev_fu is not None or day_str in skipped_chitchat_hashes):
                # Days fully before the last synced message were already imported/judged -> never re-process / overwrite them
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
                if not force and skipped_chitchat_hashes.get(day_str) == bucket['day_hash']:
                    cust_days_unchanged += 1
                    continue
                day_plan.append((bucket, None))

        sync_clock = local_now_seconds()

        # Pre-scan unarchived customer media files (deduplicating by actual SHA-256 in CRM instead of dropping
        # unarchived files solely because chat text didn't change or `item_date < wm_date`!).
        earliest_day = daily_buckets[0]['date']
        eff_min_date = max(earliest_day, since_date) if (since_date and re.fullmatch(r'20\d{2}-\d{2}-\d{2}', since_date)) else earliest_day
        media_refs = extract_chat_media_references(conv['raw_text'])
        ref_by_rel = media_refs['by_rel']
        existing_archived_shas = set() if (force or is_new_customer) else collect_customer_archived_media_shas(db, user, cust)

        raw_media_list = list(conv.get('media_files') or [])
        selected_media: list[tuple[dict[str, Any], dict[str, str], bytes]] = []
        seen_batch_shas: set[str] = set()
        for m_entry in raw_media_list:
            rel_p = str(m_entry.get('rel_path') or '').replace('\\', '/')
            fname = str(m_entry.get('file_name') or PurePosixPath(rel_p).name)
            ref_hit = ref_by_rel.get(rel_p) or ref_by_rel.get(fname)
            fn_meta = parse_media_filename_meta(fname)
            disp_name = (ref_hit.get('file_name') if ref_hit and (rel_p.startswith('files/') or '/files/' in rel_p) else '') or fn_meta['display_name']
            ext_low = PurePosixPath(disp_name).suffix.lower()
            if ext_low not in ALLOWED_CRM_FILE_EXTS:
                continue
            item_date = (ref_hit.get('day') if ref_hit else '') or fn_meta['date']
            is_in_images_dir = rel_p.startswith('images/') or '/images/' in rel_p
            is_doc_or_files_dir = not is_in_images_dir

            # For `images/` (where `prepare_images.py` exports ALL historical images), skip ancient unreferenced chat images
            # outside `eff_min_date`; NEVER drop unarchived docs/ZIPs/PDFs in `files/` or customer root/subfolders,
            # and NEVER drop unarchived files solely because `item_date < wm_date`!
            if is_in_images_dir and ref_hit is None:
                if item_date and item_date < eff_min_date:
                    continue

            raw_b = m_entry.get('raw_bytes')
            if raw_b is None and m_entry.get('abs_path'):
                try:
                    raw_b = Path(str(m_entry['abs_path'])).read_bytes()
                except OSError:
                    continue
            if not raw_b or len(raw_b) > MAX_CRM_FILE_BYTES:
                continue
            sha = hashlib.sha256(raw_b).hexdigest()
            if sha in existing_archived_shas or sha in seen_batch_shas:
                continue
            seen_batch_shas.add(sha)

            merged_meta = {
                'display_name': disp_name,
                'category_label': (ref_hit.get('category_label') if ref_hit else '') or '',
                'sent_at': (ref_hit.get('sent_at') if ref_hit else '') or fn_meta['sent_at'],
                'sender_role': (ref_hit.get('sender_role') if ref_hit else '') or fn_meta['sender_role'],
                'sender_label': (ref_hit.get('sender_label') if ref_hit else '') or fn_meta['sender_label'],
                'context_note': (ref_hit.get('context_note') if ref_hit else '') or '',
                'is_doc_priority': '0' if is_doc_or_files_dir else '1',
            }
            selected_media.append((m_entry, merged_meta, raw_b))

        # Prioritize `files/` & standalone customer-folder documents/ZIPs before `images/`
        selected_media.sort(key=lambda pair: (pair[1]['is_doc_priority'], str(pair[0].get('rel_path') or '')))

        if not day_plan and not selected_media:
            # Nothing new in chats AND no unarchived files/images -> skip cleanly
            cust.payload = {**prev_cp, 'last_chat_sync_at': sync_clock}
            cust.updated_at = now()
            stats['customers_unchanged'] += 1
            stats['days_unchanged'] += cust_days_unchanged
            stats['unchanged_customers'].append(wname)
            _emit({
                'percent': slice_end,
                'target_percent': min(98, slice_end + 2),
                'stage': 'customer_done',
                'message': f'「{wname}」自上次同步以来没有新聊天与新文件，已跳过（{idx}/{total_customers}）',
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

        # Ensure customer directory exists under `客户档案/<微信名称>` and purge any legacy duplicate pure-chat text docs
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
            'message': f'正在归档并识别第 {idx}/{total_customers} 位「{wname}」的 {len(selected_media)} 份往来文件与图片…',
            'current_customer': wname,
            'current_index': idx,
            'total_customers': total_customers,
            'completed_customers': idx - 1,
            'days_processed': stats['days_created'] + stats['days_updated'] + stats['days_unchanged'],
        })

        # Step 1: Archive exchanged images & files (with multi-format extraction + OCR/Vision) BEFORE intent analysis!
        archived_filenames: set[str] = set()
        cust_media_archived = 0
        cust_file_categories: dict[str, int] = {}
        cust_zip_unpacked = 0
        cust_policies_imported = 0
        cust_medical_imported = 0
        cust_proposals_imported = 0
        deferred_medical_items: list[dict[str, Any]] = []

        for m_entry, m_meta, raw_b in selected_media[:120]:
            disp_name = m_meta['display_name']
            ext_low = PurePosixPath(disp_name).suffix.lower()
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
                defer_medical_dispatch=True,
            )
            if isinstance(disp_stats.get('deferred_medical'), dict):
                deferred_medical_items.append(disp_stats['deferred_medical'])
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

        # Batch-dispatch all archived medical files/images grouped by family member (1 consolidated timeline per member!)
        if deferred_medical_items:
            _emit({
                'percent': max(10, slice_start + 2),
                'target_percent': max(slice_start + 3, media_pct),
                'stage': 'extracting_media',
                'message': f'正在为「{wname}」汇总 {len(deferred_medical_items)} 份体检/病历原件并生成家庭成员异常时间线…',
                'current_customer': wname,
                'current_index': idx,
                'total_customers': total_customers,
                'completed_customers': idx - 1,
                'days_processed': stats['days_created'] + stats['days_updated'] + stats['days_unchanged'],
            })
            batched_med_n = batch_dispatch_medical_files_to_crm(
                app,
                db,
                user,
                cust,
                medical_items=deferred_medical_items,
                visible_crm_fn=visible_crm,
            )
            cust_medical_imported += batched_med_n
            stats['medical_reports_imported'] += batched_med_n

        # Also record `[文件] xxx.pdf` mentions from chat text if WeChat hadn't cached the raw file on disk yet
        if day_plan:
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

        # Media-only incremental sync (chat messages didn't change, only new files/images were archived!)
        if not day_plan:
            should_refresh_ai = bool(
                (cust_medical_imported or cust_policies_imported or cust_proposals_imported)
                or not (cust.payload or {}).get('ai_insight')
            )
            insight_obj = dict((cust.payload or {}).get('ai_insight') or {})
            fresh_cust_sum = ''
            if should_refresh_ai and analysis_buckets:
                media_excerpts = collect_customer_kb_media_excerpts(
                    db,
                    user,
                    customer_id=cust.id,
                    category_id=dest['category_id'],
                )
                customer_context = _collect_customer_archive_context(db, user, cust)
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
                    manual_followups=manual_followups,
                    customer_context=customer_context,
                )
                fresh_cust_sum = sanitize_followup_summary_pii(
                    str(analysis.get('customer_summary') or analysis.get('thought_process') or '').strip()
                )[:220]
                insight_obj = {
                    'ai_mode': analysis.get('ai_mode') or 'heuristic',
                    'followup_skill_version': analysis.get('followup_skill_version') or FOLLOWUP_SKILL_VERSION,
                    'customer_summary': fresh_cust_sum,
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
            cp_now = dict(cust.payload or {})
            if insight_obj:
                cp_now['ai_insight'] = insight_obj
            if fresh_cust_sum:
                cp_now['summary'] = fresh_cust_sum
            cp_now['last_chat_sync_at'] = sync_clock
            cust.payload = cp_now
            cust.updated_at = now()
            db.flush()
            stats['days_unchanged'] += cust_days_unchanged
            stats['customers_synced'] += 1
            stats['customers'].append({
                'customer_id': cust.id,
                'wechat_name': wname,
                'is_new': is_new_customer,
                'kb_category_path': cp_now.get('kb_category_path') or dest['category_path'],
                'days': [],
                'days_created': 0,
                'days_updated': 0,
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
                'message': f'已完成 {idx}/{total_customers}：「{wname}」（补同步归档 {cust_media_archived} 份文件/图片）',
                'current_customer': wname,
                'current_index': idx,
                'total_customers': total_customers,
                'completed_customers': idx,
                'days_processed': stats['days_created'] + stats['days_updated'] + stats['days_unchanged'],
            })
            continue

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

        # Step 2: Analyze customer mindset, intent & per-day summaries using BOTH chat logs, archive context AND extracted file/OCR contents
        customer_context = _collect_customer_archive_context(db, user, cust)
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
            manual_followups=manual_followups,
            customer_context=customer_context,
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
        fresh_cust_sum = sanitize_followup_summary_pii(
            str(analysis.get('customer_summary') or analysis.get('thought_process') or '').strip()
        )[:220]
        insight_obj = {
            'ai_mode': analysis.get('ai_mode') or 'heuristic',
            'followup_skill_version': analysis.get('followup_skill_version') or FOLLOWUP_SKILL_VERSION,
            'customer_summary': fresh_cust_sum,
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
            infer_source_from_tags(conv_tag_list, cfg.get('source_tag_rules'), conv_remark_val)
            if (conv_tag_list or conv_remark_val)
            else ('' if analysis.get('source_guess') == '微信私域' else (analysis.get('source_guess') or ''))
        )

        cp = dict(cust.payload or {})
        if is_new_customer:
            cp['source'] = tag_derived_source
            cp['follow_level'] = analysis.get('suggested_follow_level') or 'B-持续跟进'
            cp['next_follow_up_at'] = analysis.get('suggested_next_follow_up') or None
            cp['summary'] = fresh_cust_sum
            cp['last_contact_at'] = latest_day
        else:
            merged_tags = list(dict.fromkeys([*(cp.get('wechat_tags') or []), *conv_tag_list]))
            cp['wechat_tags'] = merged_tags[:20]
            if conv_remark_val and not cp.get('wechat_remark'):
                cp['wechat_remark'] = conv_remark_val[:80]
            if (merged_tags or conv_remark_val) and cp.get('source') in ('', None, '微信私域'):
                cp['source'] = infer_source_from_tags(merged_tags, cfg.get('source_tag_rules'), str(cp.get('wechat_remark') or ''))
            if conv.get('wechat_id') and not cp.get('wechat_id'):
                cp['wechat_id'] = conv['wechat_id']
            if latest_day >= str(cp.get('last_contact_at') or ''):
                cp['last_contact_at'] = latest_day
            if fresh_cust_sum:
                cp['summary'] = fresh_cust_sum
        cp['ai_insight'] = insight_obj
        cust.payload = cp
        cust.updated_at = ts_now
        db.flush()

        cust_days_created = 0
        cust_days_updated = 0
        cust_days_skipped_chitchat = 0
        daily_notes = analysis.get('daily_notes') or {}
        stats['days_unchanged'] += cust_days_unchanged

        for bucket, prev_fu in day_plan:
            day_str = bucket['date']
            d_note = daily_notes.get(day_str) or {}
            is_sub = (
                bool(d_note.get('is_substantive'))
                if isinstance(d_note.get('is_substantive'), bool)
                else is_substantive_day_chat(bucket['raw_text'])
            )
            if not is_sub:
                cust_days_skipped_chitchat += 1
                stats['days_skipped_chitchat'] += 1
                skipped_chitchat_hashes[day_str] = bucket['day_hash']
                if prev_fu is not None:
                    prev_p = dict(prev_fu.payload or {})
                    prev_p.update({
                        'record_type': 'wechat_daily',
                        'contact_date': day_str,
                        'is_substantive': False,
                        'chitchat_filtered': True,
                        'followup_skill_version': FOLLOWUP_SKILL_VERSION,
                        'message_count': bucket['message_count'],
                        'day_hash': bucket['day_hash'],
                        'raw_content': bucket['raw_text'],
                        'next_action': '',
                        'thought_analysis': '',
                        'intent_analysis': '',
                        'conflict_note': '',
                    })
                    prev_fu.payload = prev_p
                    prev_fu.updated_at = ts_now
                continue

            skipped_chitchat_hashes.pop(day_str, None)
            d_summary = sanitize_followup_summary_pii(
                str(d_note.get('summary') or f'{day_str} 微信沟通（{bucket["message_count"]} 条消息）').strip()
            ) or f'{day_str} 微信沟通（{bucket["message_count"]} 条消息）'
            d_thought = sanitize_followup_summary_pii(str(d_note.get('thought_analysis') or '').strip())
            d_intent = sanitize_followup_summary_pii(str(d_note.get('intent_analysis') or '').strip())
            d_next = sanitize_followup_summary_pii(str(d_note.get('next_action') or '').strip())
            d_conflict = sanitize_followup_summary_pii(str(d_note.get('conflict_note') or '').strip())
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
                    'conflict_note': d_conflict,
                    'is_substantive': True,
                    'chitchat_filtered': False,
                    'followup_skill_version': FOLLOWUP_SKILL_VERSION,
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
                        'conflict_note': d_conflict,
                        'is_substantive': True,
                        'chitchat_filtered': False,
                        'followup_skill_version': FOLLOWUP_SKILL_VERSION,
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
        cust.payload = {
            **(cust.payload or {}),
            'last_chat_sync_at': sync_clock,
            'last_chat_msg_at': new_wm,
            'skipped_chitchat_hashes': skipped_chitchat_hashes,
        }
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
            'days_skipped_chitchat': cust_days_skipped_chitchat,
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
    if stats['days_skipped_chitchat']:
        extra_dispatch_bits.append(f'自动跳过纯寒暄 {stats["days_skipped_chitchat"]} 天')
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


def _begin_immediate_sqlite(db) -> None:
    """Acquire a fresh SQLite write transaction (`BEGIN IMMEDIATE`) with brief retry to avoid WAL snapshot conflicts."""
    import time as _t
    from sqlalchemy.exc import OperationalError as SAOperationalError

    bind = db.get_bind()
    if bind is None or bind.dialect.name != 'sqlite':
        return
    for attempt in range(5):
        try:
            if db.in_transaction():
                db.rollback()
            db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            return
        except SAOperationalError as exc:
            msg = str(exc).lower()
            if attempt < 4 and ('locked' in msg or 'busy' in msg):
                try:
                    db.rollback()
                except Exception:
                    pass
                _t.sleep(0.15 * (attempt + 1))
                continue
            raise


def _collect_customer_archive_context(db, user, customer_row: Record) -> dict[str, Any]:
    """Collect a non-PII snapshot of a customer's family members, policies, medical reports & proposals."""
    cid = customer_row.id
    cp = customer_row.payload or {}
    policies_out: list[dict[str, Any]] = []
    for pr in visible_crm(db, user, 'crm_policy'):
        pp = pr.payload or {}
        if pp.get('customer_id') != cid:
            continue
        policies_out.append({
            'insured_name': str(pp.get('member_name') or pp.get('insured_name') or pp.get('relation') or '').strip(),
            'category': str(pp.get('category') or '').strip(),
            'product_name': str(pp.get('product_name') or '').strip(),
            'insurer': str(pp.get('insurer') or '').strip(),
            'status': str(pp.get('status') or '').strip(),
            'renewal_date': str(pp.get('renewal_date') or '').strip(),
        })
    meds_out: list[dict[str, Any]] = []
    for mr in visible_crm(db, user, 'crm_medical_report'):
        mp = mr.payload or {}
        if mp.get('customer_id') != cid:
            continue
        td = mp.get('timeline_data') if isinstance(mp.get('timeline_data'), dict) else {}
        oj = td.get('overall_judgments') if isinstance(td.get('overall_judgments'), list) else []
        ab_items = mp.get('abnormal_items') if isinstance(mp.get('abnormal_items'), list) else []
        brief = ''
        if oj:
            brief = '；'.join(str(x).strip() for x in oj[:2] if str(x).strip())
        elif ab_items:
            brief = '、'.join(
                str(it.get('item') or it.get('name') or '').strip()
                for it in ab_items[:4]
                if isinstance(it, dict) and (it.get('item') or it.get('name'))
            )
        else:
            brief = str(mp.get('summary') or '').strip()[:120]
        meds_out.append({
            'member_name': str(mp.get('member_name') or '').strip(),
            'checkup_date': str(mp.get('checkup_date') or '').strip(),
            'overall_risk': str(mp.get('overall_risk') or '').strip(),
            'summary': brief[:160],
        })
    props_out: list[dict[str, Any]] = []
    for ppr in visible_crm(db, user, 'crm_proposal'):
        ppp = ppr.payload or {}
        if ppp.get('customer_id') != cid:
            continue
        props_out.append({
            'title': str(ppp.get('title') or '').strip()[:80],
            'status': str(ppp.get('status') or '').strip(),
        })
    return {
        'follow_level': str(cp.get('follow_level') or '').strip(),
        'proposal_need': str(cp.get('proposal_need') or '').strip(),
        'deal_status': str(cp.get('deal_status') or '').strip(),
        'budget': str(cp.get('budget') or '').strip(),
        'next_follow_up_at': str(cp.get('next_follow_up_at') or '').strip(),
        'family_members': cp.get('family_members') if isinstance(cp.get('family_members'), list) else [],
        'policies': policies_out,
        'medical_reports': meds_out,
        'proposals': props_out,
    }


def reanalyze_customer_intent(
    app,
    db,
    user,
    customer_row: Record,
    *,
    audit_fn=None,
    force_refresh_summaries: bool = True,
    release_snapshot_for_llm: bool = False,
) -> dict[str, Any]:
    """Re-analyze a customer's summary, mindset, intent & upgrade wechat_daily follow-ups to `insurance-crm-followup-v3`."""
    cid = customer_row.id
    followups = [
        r for r in visible_crm(db, user, 'crm_followup')
        if (r.payload or {}).get('customer_id') == cid
    ]
    if not followups:
        raise HTTPException(422, '该客户暂无聊天或跟进记录，请先同步微信聊天记录或添加一条沟通记录')
    followups.sort(key=lambda r: ((r.payload or {}).get('contact_date') or '', r.created_at or ''))

    wechat_followups = [
        r for r in followups if (r.payload or {}).get('record_type') in ('wechat_daily', 'wechat_ai')
    ]
    wechat_fu_ids = [r.id for r in wechat_followups]
    manual_followups = [
        {
            'contact_date': str((r.payload or {}).get('contact_date') or '').strip(),
            'summary': str((r.payload or {}).get('summary') or '').strip(),
            'raw_content': str((r.payload or {}).get('raw_content') or '').strip()[:260],
            'next_follow_up_at': str((r.payload or {}).get('next_follow_up_at') or '').strip(),
            'record_type': str((r.payload or {}).get('record_type') or 'manual'),
        }
        for r in followups
        if (r.payload or {}).get('record_type') in ('manual', 'meeting_minutes', 'proposal_comm')
        and (str((r.payload or {}).get('summary') or '').strip() or str((r.payload or {}).get('raw_content') or '').strip())
    ]
    manual_followups.sort(key=lambda x: x.get('contact_date') or '', reverse=True)

    source_rows = wechat_followups if wechat_followups else followups
    by_day: dict[str, list[str]] = {}
    msg_by_day: dict[str, int] = {}
    for r in source_rows:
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
    prev_insight_ver = str((cp.get('ai_insight') or {}).get('followup_skill_version') or '')
    wname = str(cp.get('wechat_name') or cp.get('name') or '微信客户')
    cfg = dict(get_sync_config_row(db, user).payload or {})
    owner_manual = get_owner_manual_context(db, user)

    # Backfill OCR / multi-format extraction on any legacy archived files/images before collecting excerpts
    if not release_snapshot_for_llm:
        backfill_customer_media_extractions(app, db, user, customer_row)
    media_excerpts = collect_customer_kb_media_excerpts(
        db,
        user,
        customer_id=cid,
        category_id=cp.get('kb_category_id'),
    )
    customer_context = _collect_customer_archive_context(db, user, customer_row)
    if release_snapshot_for_llm:
        # Release any SQLite read snapshot BEFORE the multi-second LLM HTTP call to avoid WAL BUSY_SNAPSHOT
        if db.new or db.dirty or db.deleted:
            db.commit()
        elif db.in_transaction():
            db.rollback()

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
        manual_followups=manual_followups,
        customer_context=customer_context,
    )
    if release_snapshot_for_llm:
        # Discard the stale read snapshot opened by get_llm_config() and open a fresh BEGIN IMMEDIATE write transaction
        _begin_immediate_sqlite(db)
        refreshed_cust = db.get(Record, cid)
        if not live_record(refreshed_cust, 'crm_customer'):
            db.rollback()
            raise HTTPException(404, '客户档案不存在或已被删除')
        customer_row = refreshed_cust
        cp = dict(customer_row.payload or {})
        wechat_followups = [
            r for fid in wechat_fu_ids
            if (r := db.get(Record, fid)) is not None and live_record(r, 'crm_followup')
        ]
    ts_now = now()
    fresh_cust_sum = sanitize_followup_summary_pii(
        str(analysis.get('customer_summary') or analysis.get('thought_process') or '').strip()
    )[:220]
    insight_obj = {
        'ai_mode': analysis.get('ai_mode') or 'heuristic',
        'followup_skill_version': analysis.get('followup_skill_version') or FOLLOWUP_SKILL_VERSION,
        'customer_summary': fresh_cust_sum,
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
    cur_cust_summary = str(cp.get('summary') or '').strip()
    should_refresh_cust_summary = (
        force_refresh_summaries
        or prev_insight_ver != FOLLOWUP_SKILL_VERSION
        or not cur_cust_summary
        or is_raw_chat_markdown_summary(cur_cust_summary)
    )
    if should_refresh_cust_summary and fresh_cust_sum:
        cp['summary'] = fresh_cust_sum
    elif cur_cust_summary:
        cp['summary'] = sanitize_followup_summary_pii(cur_cust_summary)[:220] or cur_cust_summary[:220]

    # Upgrade `wechat_daily` / `wechat_ai` follow-up rows to the frontline-agent note style (never touching manual records!)
    daily_notes = analysis.get('daily_notes') or {}
    upgraded_followups = 0
    filtered_chitchat_days = 0
    for fu_row in wechat_followups:
        fp = dict(fu_row.payload or {})
        day_k = str(fp.get('contact_date') or '')[:10]
        d_note = daily_notes.get(day_k)
        cur_sum = str(fp.get('summary') or '').strip()
        raw_txt = str(fp.get('raw_content') or '')
        needs_upgrade = (
            force_refresh_summaries
            or fp.get('followup_skill_version') != FOLLOWUP_SKILL_VERSION
            or is_raw_chat_markdown_summary(cur_sum)
        )
        if not needs_upgrade:
            continue
        if isinstance(d_note, dict):
            is_sub = (
                bool(d_note.get('is_substantive'))
                if isinstance(d_note.get('is_substantive'), bool)
                else is_substantive_day_chat(raw_txt or cur_sum)
            )
            if not is_sub:
                fp['is_substantive'] = False
                fp['chitchat_filtered'] = True
                fp['followup_skill_version'] = FOLLOWUP_SKILL_VERSION
                fp['next_action'] = ''
                fp['thought_analysis'] = ''
                fp['intent_analysis'] = ''
                fp['conflict_note'] = ''
                fu_row.payload = fp
                fu_row.updated_at = ts_now
                filtered_chitchat_days += 1
                continue
            cand_sum = sanitize_followup_summary_pii(str(d_note.get('summary') or '').strip())
            if not cand_sum or is_raw_chat_markdown_summary(cand_sum):
                cand_sum = sanitize_followup_summary_pii(
                    synthesize_clean_followup_summary(
                        raw_txt or cur_sum,
                        wechat_name=wname,
                        message_count=int(fp.get('message_count') or 0),
                    )
                )
            fp['summary'] = (cand_sum or sanitize_followup_summary_pii(cur_sum) or cur_sum)[:360]
            fp['thought_analysis'] = sanitize_followup_summary_pii(str(d_note.get('thought_analysis') or '').strip())[:300]
            fp['intent_analysis'] = sanitize_followup_summary_pii(str(d_note.get('intent_analysis') or '').strip())[:300]
            # Explicitly apply `next_action` (including empty string to wipe legacy AI-fabricated next steps!)
            fp['next_action'] = sanitize_followup_summary_pii(str(d_note.get('next_action') or '').strip())[:240]
            fp['conflict_note'] = sanitize_followup_summary_pii(str(d_note.get('conflict_note') or '').strip())[:200]
            fp['is_substantive'] = True
            fp['chitchat_filtered'] = False
            fp['followup_skill_version'] = FOLLOWUP_SKILL_VERSION
            fu_row.payload = fp
            fu_row.updated_at = ts_now
            upgraded_followups += 1
        elif is_raw_chat_markdown_summary(cur_sum):
            fp['summary'] = sanitize_followup_summary_pii(
                synthesize_clean_followup_summary(
                    raw_txt or cur_sum,
                    wechat_name=wname,
                    message_count=int(fp.get('message_count') or 0),
                )
            )[:360]
            fp['is_substantive'] = is_substantive_day_chat(raw_txt or cur_sum)
            fp['chitchat_filtered'] = not fp['is_substantive']
            fp['followup_skill_version'] = FOLLOWUP_SKILL_VERSION
            fu_row.payload = fp
            fu_row.updated_at = ts_now
            if fp['chitchat_filtered']:
                filtered_chitchat_days += 1
            else:
                upgraded_followups += 1

    customer_row.payload = cp
    customer_row.updated_at = ts_now
    purge_duplicate_chat_kb_docs(db, user, customer_id=customer_row.id, category_id=cp.get('kb_category_id'))
    db.flush()
    if audit_fn:
        audit_fn(
            db,
            user,
            f'刷新客户「{wname}」跟进提炼与意图分析（升级 {upgraded_followups} 条，过滤纯寒暄 {filtered_chitchat_days} 天）',
            customer_row.id,
        )
    return {
        'ok': True,
        'ai_insight': insight_obj,
        'customer': as_record(customer_row),
        'upgraded_followups': upgraded_followups,
        'filtered_chitchat_days': filtered_chitchat_days,
    }


def upgrade_existing_customers_followups(
    app,
    db,
    user=None,
    *,
    force: bool = False,
    limit: int = 200,
    commit_each: bool = False,
    audit_fn=None,
) -> dict[str, Any]:
    """Idempotently upgrade existing customers' `wechat_daily`/`wechat_ai` follow-ups to `FOLLOWUP_SKILL_VERSION`.

    When `user` is provided, only upgrades live customers visible & writable to `user`.
    When `user` is None (startup migration), scans all live customers across owners.
    """
    if user is not None:
        customers = [c for c in visible_crm(db, user, 'crm_customer') if can_record(db, user, c, write=True)]
        all_fus = visible_crm(db, user, 'crm_followup')
    else:
        customers = [
            r for r in db.scalars(select(Record).where(Record.kind == 'crm_customer').order_by(Record.updated_at.desc()))
            if live_record(r, 'crm_customer')
        ]
        all_fus = [
            r for r in db.scalars(select(Record).where(Record.kind == 'crm_followup'))
            if live_record(r, 'crm_followup')
        ]

    all_fus_by_cid: dict[str, list[Record]] = {}
    wechat_fus_by_cid: dict[str, list[Record]] = {}
    for fu in all_fus:
        fp = fu.payload or {}
        cid = str(fp.get('customer_id') or '').strip()
        if not cid:
            continue
        all_fus_by_cid.setdefault(cid, []).append(fu)
        if fp.get('record_type') in ('wechat_daily', 'wechat_ai'):
            wechat_fus_by_cid.setdefault(cid, []).append(fu)

    result: dict[str, Any] = {
        'ok': True,
        'skill_version': FOLLOWUP_SKILL_VERSION,
        'total_scanned': 0,
        'upgraded_customers': 0,
        'upgraded_followups': 0,
        'filtered_chitchat_days': 0,
        'skipped_already_upgraded': 0,
        'skipped_no_wechat': 0,
        'failed_customers': 0,
        'details': [],
    }

    candidate_specs: list[tuple[str, str]] = []
    for cust in customers[:limit]:
        result['total_scanned'] += 1
        cfus = all_fus_by_cid.get(cust.id) or []
        if not cfus:
            result['skipped_no_wechat'] += 1
            continue
        wfus = wechat_fus_by_cid.get(cust.id) or []
        cp = cust.payload or {}
        insight_ver = str((cp.get('ai_insight') or {}).get('followup_skill_version') or '')
        needs_upgrade = force or insight_ver != FOLLOWUP_SKILL_VERSION or any(
            (fu.payload or {}).get('followup_skill_version') != FOLLOWUP_SKILL_VERSION
            or is_raw_chat_markdown_summary(str((fu.payload or {}).get('summary') or ''))
            for fu in wfus
        )
        if not needs_upgrade:
            result['skipped_already_upgraded'] += 1
            continue
        cname = str(cp.get('name') or cp.get('wechat_name') or cust.id[:8])
        candidate_specs.append((cust.id, cname))

    if commit_each and db.in_transaction():
        db.rollback()

    for cid, cname in candidate_specs:
        cust_row = db.get(Record, cid)
        if not live_record(cust_row, 'crm_customer'):
            continue
        owner_user = user if user is not None else (db.get(User, cust_row.owner_id) if cust_row.owner_id else None)
        if not owner_user:
            continue
        try:
            if commit_each:
                res = reanalyze_customer_intent(
                    app,
                    db,
                    owner_user,
                    cust_row,
                    audit_fn=None,
                    force_refresh_summaries=True,
                    release_snapshot_for_llm=True,
                )
                db.commit()
            else:
                with db.begin_nested():
                    res = reanalyze_customer_intent(
                        app,
                        db,
                        owner_user,
                        cust_row,
                        audit_fn=None,
                        force_refresh_summaries=True,
                    )
            up_n = int(res.get('upgraded_followups') or 0)
            ch_n = int(res.get('filtered_chitchat_days') or 0)
            result['upgraded_customers'] += 1
            result['upgraded_followups'] += up_n
            result['filtered_chitchat_days'] += ch_n
            result['details'].append({
                'customer_id': cid,
                'name': cname,
                'ai_mode': (res.get('ai_insight') or {}).get('ai_mode') or 'heuristic',
                'upgraded_followups': up_n,
                'filtered_chitchat_days': ch_n,
            })
        except Exception as exc:
            if commit_each:
                db.rollback()
            result['failed_customers'] += 1
            result['details'].append({
                'customer_id': cid,
                'name': cname,
                'error': str(exc)[:200],
            })

    if audit_fn and user is not None and result['upgraded_customers'] > 0:
        if commit_each:
            _begin_immediate_sqlite(db)
        audit_fn(
            db,
            user,
            f'批量升级 {result["upgraded_customers"]} 位既有客户跟进摘要至 {FOLLOWUP_SKILL_VERSION}（升级 {result["upgraded_followups"]} 条，过滤纯寒暄 {result["filtered_chitchat_days"]} 天）',
            'crm-followup-upgrade',
        )
        if commit_each:
            db.commit()
    return result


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
        raw_src = str(p.get('source') or '').strip()
        src = '未标注来源' if (not raw_src or raw_src == '微信私域') else raw_src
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
    high_intent_count = sum(int(cnt) for lvl, cnt in level_counts.items() if normalize_follow_grade(lvl) in ('S', 'A'))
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
        f"• 客户总数：{summary['total_customers']} 位｜S/A级高意向客户：{summary['high_intent_count']} 位",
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
        base = f'请导出微信聊天记录到 "{out_dir}" 并通过 crm-wechat-sync 同步到 CRM 共享知识库「客户档案」。'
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


# ---------------------------------------------------------------------------
# Report Date Inference, Smart Local Files -> Customer KB Sync, & Customer Template Import
# ---------------------------------------------------------------------------

def infer_report_date_from_text_or_filename(
    text: str,
    filenames: list[str] | None = None,
) -> str:
    """Infer YYYY-MM-DD report date from extracted report text or filenames (clamped to <= today)."""
    today = business_today()

    def _valid_ymd(y: str, m: str, d: str) -> str | None:
        try:
            dt = date(int(y), int(m), int(d))
        except ValueError:
            return None
        iso = dt.isoformat()
        if '2000-01-01' <= iso <= today:
            return iso
        return None

    hay = (text or '')[:6000]
    if hay:
        for pat in (
            r'(?:体检日期|检查日期|报告日期|采样日期|就诊日期|出院日期|日期)[：:\s]*?(20\d{2})\s*[-年/.]\s*(\d{1,2})\s*[-月/.]\s*(\d{1,2})',
            r'\b(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})\b',
            r'(20\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日',
        ):
            for m in re.finditer(pat, hay):
                cand = _valid_ymd(m.group(1), m.group(2), m.group(3))
                if cand:
                    return cand

    for fn in filenames or []:
        s = str(fn or '')
        for m in re.finditer(r'(?<!\d)(20\d{2})[-_.]?(\d{2})[-_.]?(\d{2})(?!\d)', s):
            cand = _valid_ymd(m.group(1), m.group(2), m.group(3))
            if cand:
                return cand
        m_short = re.search(r'(?<!\d)(2\d)[-_.](\d{1,2})[-_.](\d{1,2})(?!\d)', s)
        if m_short:
            cand = _valid_ymd('20' + m_short.group(1), m_short.group(2), m_short.group(3))
            if cand:
                return cand
    return today


_GENERIC_CUSTOMER_TOKENS = frozenset({
    '客户', '新客户', '老客户', '抖音', '小红书', '视频号', '公众号', '微信', '私域',
    '保险', '咨询', '顾问', '成交', '转介绍', '缘故', '本人', '配偶', '母亲', '父亲',
    '体检', '体检报告', '保单', '电子保单', '方案', '计划书', '资料', '图片', '附件',
})


def _customer_match_aliases(cust: Record) -> list[tuple[str, int]]:
    """Build `(lowercase_token, weight)` aliases for smart-matching local files to a CRM customer."""
    p = cust.payload or {}
    raw_fields = [
        (str(p.get('name') or '').strip(), 100),
        (str(p.get('wechat_name') or '').strip(), 95),
        (str(p.get('wechat_remark') or '').strip(), 90),
    ]
    aliases: dict[str, int] = {}
    for val, base_w in raw_fields:
        if not val:
            continue
        low = val.lower()
        if len(low) >= 2 and low not in _GENERIC_CUSTOMER_TOKENS:
            aliases[low] = max(aliases.get(low, 0), base_w + min(20, len(low) * 2))
        clean_dir = sanitize_customer_dir_name(val).lower()
        if len(clean_dir) >= 2 and clean_dir not in _GENERIC_CUSTOMER_TOKENS:
            aliases[clean_dir] = max(aliases.get(clean_dir, 0), base_w + min(18, len(clean_dir) * 2))
        # Strip leading/trailing bracket tags like `【成交】刘朝阳` or `张敏(抖音宝妈)` -> `刘朝阳` / `张敏`
        stripped = re.sub(r'[\[【(（][^\]】)）]*[\]】)）]', ' ', val).strip()
        for tok in re.split(r'[\s\-_/|·,，]+', stripped):
            t_low = tok.strip().lower()
            if len(t_low) >= 2 and t_low not in _GENERIC_CUSTOMER_TOKENS and not t_low.isdigit():
                aliases[t_low] = max(aliases.get(t_low, 0), base_w - 10 + min(16, len(t_low) * 2))
        # Also strip emoji / symbols (e.g. `花花💋[CCC]` -> `花花`) so plain-name folders match cleanly
        plain_stripped = re.sub(r'[^\u4e00-\u9fffA-Za-z0-9]+', ' ', stripped).strip()
        for tok in plain_stripped.split():
            t_low = tok.strip().lower()
            if len(t_low) >= 2 and t_low not in _GENERIC_CUSTOMER_TOKENS and not t_low.isdigit():
                aliases[t_low] = max(aliases.get(t_low, 0), base_w - 18 + min(14, len(t_low) * 2))
    phone = re.sub(r'\D+', '', str(p.get('phone') or ''))
    if len(phone) >= 7:
        aliases[phone] = 110
    return sorted(aliases.items(), key=lambda kv: (-kv[1], -len(kv[0])))


def _match_best_customer_for_text(
    haystack: str,
    customer_index: list[tuple[Record, list[tuple[str, int]]]],
) -> Record | None:
    hay_low = (haystack or '').lower()
    if not hay_low.strip():
        return None
    best_row: Record | None = None
    best_score = 0
    tied = False
    for row, aliases in customer_index:
        row_best = 0
        for tok, weight in aliases:
            if tok and tok in hay_low:
                row_best = max(row_best, weight)
                break
        if row_best > best_score:
            best_score = row_best
            best_row = row
            tied = False
        elif row_best > 0 and row_best == best_score and best_row is not None and best_row.id != row.id:
            tied = True
    if tied and best_score < 95:
        return None
    return best_row


def smart_sync_local_files_to_customer_kb(
    app,
    db,
    user,
    *,
    dir_path: str = '',
    virtual_files: list[tuple[str, bytes]] | None = None,
    customer_id: str = '',
    dir_label: str = '',
    audit_fn=None,
) -> dict[str, Any]:
    """Scan a user-selected local folder (or browser-selected directory files) and smart-match files into
    each matched customer's `客户档案/<客户名>` Shared Knowledge Base folder (unpacking ZIPs & classifying attachments).
    """
    import base64

    target_cust: Record | None = None
    if customer_id:
        target_cust = require_crm_row(db, user, customer_id, 'crm_customer', write=True)

    writable_customers = [r for r in visible_crm(db, user, 'crm_customer') if can_record(db, user, r, write=True)]
    if not writable_customers:
        raise HTTPException(422, '当前暂无客户档案，请先新建或导入客户后再同步本地文件')

    customer_index = [(r, _customer_match_aliases(r)) for r in writable_customers]
    allowed_sync_exts = ALLOWED_CRM_FILE_EXTS - {'.json'}
    collected: list[tuple[str, bytes]] = []
    skipped: list[dict[str, str]] = []

    if virtual_files is not None:
        for rel_raw, raw_b in virtual_files:
            rel_norm = str(rel_raw or '').replace('\\', '/').lstrip('/')
            if not rel_norm or not raw_b:
                continue
            p = PurePosixPath(rel_norm)
            if any(seg.startswith('.') or seg == '__MACOSX' for seg in p.parts) or p.name.startswith('~$'):
                continue
            ext = p.suffix.lower()
            if ext == '.json' or ext not in allowed_sync_exts:
                skipped.append({'file': rel_norm, 'reason': f'不支持的格式 {ext or "无后缀"}'})
                continue
            if len(raw_b) > MAX_CRM_FILE_BYTES:
                skipped.append({'file': rel_norm, 'reason': '超过 20MB 限制'})
                continue
            collected.append((rel_norm, raw_b))
    else:
        clean_dir = str(dir_path or '').strip()
        if not clean_dir:
            raise HTTPException(422, '请先选择本地文件所在文件夹位置')
        root = Path(clean_dir).expanduser()
        if not root.exists() or not root.is_dir():
            raise HTTPException(422, f'本地目录不存在或无法访问：{root}')
        dir_label = dir_label or str(root)
        for fp in sorted(root.rglob('*')):
            if not fp.is_file():
                continue
            rel_norm = fp.relative_to(root).as_posix()
            p = PurePosixPath(rel_norm)
            if any(seg.startswith('.') or seg in ('__MACOSX', 'decrypted', 'voice_wav', 'voice_days') for seg in p.parts):
                continue
            if p.name.startswith('~$') or p.name in ('文件分类归档清单.md', '转写统计.txt'):
                continue
            if p.suffix.lower() == '.md' and p.name.startswith('与') and '聊天记录' in p.name:
                continue
            ext = p.suffix.lower()
            if ext == '.json' or ext not in allowed_sync_exts:
                continue
            try:
                sz = fp.stat().st_size
                if sz <= 0 or sz > MAX_CRM_FILE_BYTES:
                    skipped.append({'file': rel_norm, 'reason': '空文件或超过 20MB'})
                    continue
                collected.append((rel_norm, fp.read_bytes()))
            except OSError:
                skipped.append({'file': rel_norm, 'reason': '读取失败'})
            if len(collected) >= 120:
                break

        # Persist selected folder path for quick one-click re-sync next time
        cfg_row = get_sync_config_row(db, user)
        cfg_row.payload = {**(cfg_row.payload or {}), 'local_kb_sync_dir': str(root)}
        cfg_row.updated_at = now()
        if target_cust is not None:
            target_cust.payload = {**(target_cust.payload or {}), 'local_files_dir': str(root)}
            target_cust.updated_at = now()
        db.flush()

    if not collected:
        return {
            'ok': True,
            'dir_path': dir_label or dir_path,
            'scanned_files': 0,
            'matched_files': 0,
            'unmatched_count': 0,
            'unmatched_files': [],
            'skipped': skipped[:30],
            'customers': [],
            'message': '所选目录中未找到可同步的客户资料文件（支持 PDF/Word/Excel/PPT/CSV/MD/TXT/图片/ZIP，不支持 JSON）',
        }

    # Check if the selected folder itself matches a customer name (e.g. `.../刘朝阳资料/`)
    folder_hint_cust = _match_best_customer_for_text(PurePosixPath((dir_label or dir_path).replace('\\', '/')).name, customer_index)

    per_cust: dict[str, dict[str, Any]] = {}
    deferred_med_by_cust: dict[str, tuple[Record, list[dict[str, Any]]]] = {}
    unmatched_files: list[str] = []
    matched_files = 0
    total_unpacked = 0
    total_policies = 0
    total_medical = 0
    total_proposals = 0

    for rel_norm, raw_b in collected:
        p = PurePosixPath(rel_norm)
        fname = p.name
        ext = p.suffix.lower()
        path_match = _match_best_customer_for_text(rel_norm, customer_index)

        chosen_cust: Record | None = None
        pre_extracted_text = ''
        if target_cust is not None:
            # Inside a single customer's archive: if path explicitly names a DIFFERENT customer, skip so we never misfile!
            target_hit = _match_best_customer_for_text(rel_norm, [(target_cust, _customer_match_aliases(target_cust))])
            if target_hit is not None:
                chosen_cust = target_cust
            elif path_match is not None and path_match.id != target_cust.id:
                continue
            else:
                chosen_cust = target_cust
        else:
            chosen_cust = path_match or folder_hint_cust
            if chosen_cust is None and ext in EXTRACTABLE_FILE_EXTENSIONS:
                ex_res = extract_attachment_text(
                    app,
                    db,
                    filename=fname,
                    raw_bytes=raw_b,
                    enable_vision=True,
                    max_chars=4000,
                )
                pre_extracted_text = str(ex_res.get('text') or '').strip()
                if pre_extracted_text:
                    chosen_cust = _match_best_customer_for_text(pre_extracted_text[:2500], customer_index)

        if chosen_cust is None:
            unmatched_files.append(rel_norm)
            continue

        is_img = ext in MEDIA_IMAGE_EXTENSIONS and 'files/' not in rel_norm
        dtype = 'wechat_image' if is_img else 'wechat_file'
        kb_doc, arch_dest, disp_stats = archive_and_dispatch_exchange_media(
            app,
            db,
            user,
            chosen_cust,
            file_name=fname,
            raw_bytes=raw_b,
            doc_type=dtype,
            sender_role='customer',
            sender_label='本地同步',
            sent_at=business_today(),
            context_note=f'本地目录智能匹配同步（{rel_norm}）',
            rel_path_hint=rel_norm,
            defer_medical_dispatch=True,
        )
        if isinstance(disp_stats.get('deferred_medical'), dict):
            deferred_med_by_cust.setdefault(chosen_cust.id, (chosen_cust, []))[1].append(disp_stats['deferred_medical'])
        matched_files += 1
        unpacked_n = int(disp_stats.get('unpacked_files') or 0)
        pol_n = int(disp_stats.get('policies_created') or 0)
        med_n = int(disp_stats.get('medical_reports_created') or 0)
        prop_n = int(disp_stats.get('proposals_created') or 0)
        total_unpacked += unpacked_n
        total_policies += pol_n
        total_medical += med_n
        total_proposals += prop_n

        cp = chosen_cust.payload or {}
        bucket = per_cust.setdefault(chosen_cust.id, {
            'customer_id': chosen_cust.id,
            'customer_name': str(cp.get('name') or cp.get('wechat_name') or ''),
            'kb_category_path': str(cp.get('kb_category_path') or arch_dest.get('category_path') or ''),
            'files_synced': 0,
            'unpacked_files': 0,
            'categories': {},
        })
        bucket['files_synced'] += 1
        bucket['unpacked_files'] += unpacked_n
        cat_lbl = str(arch_dest.get('file_category_label') or '往来资料')
        bucket['categories'][cat_lbl] = bucket['categories'].get(cat_lbl, 0) + 1

    for _, (mcust, m_items) in deferred_med_by_cust.items():
        total_medical += batch_dispatch_medical_files_to_crm(
            app,
            db,
            user,
            mcust,
            medical_items=m_items,
            visible_crm_fn=visible_crm,
        )

    db.flush()
    if audit_fn and matched_files:
        audit_fn(db, user, f'本地文件智能匹配同步至客户知识库（匹配 {matched_files} 份，归入 {len(per_cust)} 位客户）', customer_id or user.id)

    cust_list = sorted(per_cust.values(), key=lambda x: -x['files_synced'])
    msg = (
        f'智能同步完成：扫描 {len(collected)} 份本地文件，成功匹配归档 {matched_files} 份至 {len(cust_list)} 位客户知识库'
        + (f'（解压 {total_unpacked} 份子文件）' if total_unpacked else '')
        + (f'；另有 {len(unmatched_files)} 份未识别到对应客户名。' if unmatched_files else '。')
    )
    return {
        'ok': True,
        'dir_path': dir_label or dir_path,
        'scanned_files': len(collected),
        'matched_files': matched_files,
        'unpacked_files': total_unpacked,
        'policies_created': total_policies,
        'medical_reports_created': total_medical,
        'proposals_created': total_proposals,
        'unmatched_count': len(unmatched_files),
        'unmatched_files': unmatched_files[:30],
        'skipped': skipped[:20],
        'customers': cust_list,
        'message': msg,
    }


CUSTOMER_TEMPLATE_COLUMNS: list[tuple[str, str, int]] = [
    ('客户名*', 'name', 18),
    ('客户来源', 'source', 14),
    ('客户属性', 'customer_type', 14),
    ('跟进等级', 'follow_level', 12),
    ('最近沟通', 'last_contact_at', 15),
    ('下次跟进', 'next_follow_up_at', 15),
    ('是否需要做方案', 'proposal_need', 16),
    ('成交状态', 'deal_status', 14),
    ('客户情况描述', 'summary', 38),
    ('沟通备注', 'communication_notes', 36),
    ('客户备注', 'wechat_remark', 20),
    ('微信名称（选填）', 'wechat_name', 18),
    ('微信标签（选填）', 'wechat_tags', 20),
    ('手机号（选填）', 'phone', 16),
    ('年预算（选填）', 'budget', 14),
]

_HEADER_ALIAS_TO_FIELD: dict[str, str] = {
    '客户名': 'name',
    '客户名*': 'name',
    '客户姓名': 'name',
    '姓名': 'name',
    '客户来源': 'source',
    '来源': 'source',
    '客户属性': 'customer_type',
    '属性': 'customer_type',
    '跟进等级': 'follow_level',
    '意向等级': 'follow_level',
    '等级': 'follow_level',
    '最近沟通': 'last_contact_at',
    '最近沟通日期': 'last_contact_at',
    '上次沟通': 'last_contact_at',
    '下次跟进': 'next_follow_up_at',
    '下次跟进日期': 'next_follow_up_at',
    '是否需要做方案': 'proposal_need',
    '方案需求': 'proposal_need',
    '成交状态': 'deal_status',
    '状态': 'deal_status',
    '客户情况描述': 'summary',
    '情况描述': 'summary',
    '客户画像': 'summary',
    '沟通备注': 'communication_notes',
    '跟进备注': 'communication_notes',
    '备注记录': 'communication_notes',
    '微信名称': 'wechat_name',
    '微信名称（选填）': 'wechat_name',
    '微信名': 'wechat_name',
    '微信昵称': 'wechat_name',
    '微信备注': 'wechat_remark',
    '微信备注（选填）': 'wechat_remark',
    '客户备注': 'wechat_remark',
    '客户备注（选填）': 'wechat_remark',
    '微信标签': 'wechat_tags',
    '微信标签（选填）': 'wechat_tags',
    '标签': 'wechat_tags',
    '手机号': 'phone',
    '手机号（选填）': 'phone',
    '电话': 'phone',
    '年预算': 'budget',
    '年预算（选填）': 'budget',
    '预算': 'budget',
}


def build_customer_import_template_xlsx() -> bytes:
    """Generate a styled `.xlsx` CRM Customer Import Template aligned with the revamped customer schema."""
    import io
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation

    wb = Workbook()
    ws = wb.active
    ws.title = '客户资料导入'

    total_cols = len(CUSTOMER_TEMPLATE_COLUMNS)
    last_col_letter = get_column_letter(total_cols)
    ws.merge_cells(f'A1:{last_col_letter}1')
    banner = ws['A1']
    banner.value = '客户关系管理 CRM — 客户资料批量导入模板（请从第 4 行起填写客户资料；第 3 行【示例】在导入时会自动跳过；日期格式 YYYY-MM-DD）'
    banner.font = Font(name='Microsoft YaHei', size=11, bold=True, color='1E3A8A')
    banner.fill = PatternFill('solid', fgColor='DBEAFE')
    banner.alignment = Alignment(horizontal='left', vertical='center', indent=1)
    ws.row_dimensions[1].height = 28

    header_fill = PatternFill('solid', fgColor='1D4ED8')
    req_header_fill = PatternFill('solid', fgColor='1E40AF')
    header_font = Font(name='Microsoft YaHei', size=10, bold=True, color='FFFFFF')
    thin_side = Side(style='thin', color='CBD5E1')
    cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

    for col_idx, (label, _, width) in enumerate(CUSTOMER_TEMPLATE_COLUMNS, start=1):
        cell = ws.cell(row=2, column=col_idx, value=label)
        cell.font = header_font
        cell.fill = req_header_fill if '*' in label else header_fill
        cell.alignment = Alignment(horizontal='center', vertical='center')
        cell.border = cell_border
        ws.column_dimensions[get_column_letter(col_idx)].width = width
    ws.row_dimensions[2].height = 24

    today = business_today()
    next_3d = (date.fromisoformat(today) + timedelta(days=3)).isoformat()
    sample_values = [
        '【示例】张女士',
        '抖音',
        '新客户',
        'B',
        today,
        next_3d,
        '需要做方案',
        '未成交',
        '34岁宝妈，一家三口，丈夫体检查出轻度脂肪肝，重点关注家庭百万医疗与重疾保障，预算约1.2万/年',
        '已初步沟通健康告知情况，约定周五晚8点发送家庭保障初版方案',
        '抖音张姐(一家三口)',
        '张女士-抖音',
        '抖音,保险咨询',
        '13800000000',
        '1.2万/年',
    ]
    sample_fill = PatternFill('solid', fgColor='F8FAFC')
    sample_font = Font(name='Microsoft YaHei', size=9, italic=True, color='64748B')
    for col_idx, val in enumerate(sample_values, start=1):
        c = ws.cell(row=3, column=col_idx, value=val)
        c.fill = sample_fill
        c.font = sample_font
        c.border = cell_border
        c.alignment = Alignment(vertical='center', wrap_text=True)
    ws.row_dimensions[3].height = 30
    ws.freeze_panes = 'A4'

    dropdown_specs = [
        (2, CUSTOMER_SOURCES),
        (3, CUSTOMER_TYPES),
        (4, FOLLOW_GRADE_OPTIONS),
        (7, PROPOSAL_NEEDS),
        (8, ('未成交', '跟进中', '已出方案', '核保中', '已成交', '已流失')),
    ]
    for col_idx, options in dropdown_specs:
        col_let = get_column_letter(col_idx)
        dv = DataValidation(type='list', formula1=f'"{",".join(options)}"', allow_blank=True)
        ws.add_data_validation(dv)
        dv.add(f'{col_let}4:{col_let}500')

    guide = wb.create_sheet('填写说明')
    guide.column_dimensions['A'].width = 22
    guide.column_dimensions['B'].width = 72
    guide_rows = [
        ('字段名称', '填写规则与可选值说明'),
        ('客户名*', '必填。如：张女士、李先生。系统导入时会自动检测完全重名客户并给予明确提示。'),
        ('客户来源', f'选填。可选：{" / ".join(CUSTOMER_SOURCES)}'),
        ('客户属性', f'选填（默认 新客户）。可选：{" / ".join(CUSTOMER_TYPES)}'),
        ('跟进等级', '选填（默认 C）。可选：S / A / B / C'),
        ('最近沟通 / 下次跟进', '选填，日期格式推荐 YYYY-MM-DD（如 2026-12-26），也兼容 Excel 日期单元格或 2026/12/26。'),
        ('是否需要做方案', f'选填（默认 没聊到方案）。可选：{" / ".join(PROPOSAL_NEEDS)}'),
        ('成交状态', '选填（默认 未成交）。可选：未成交 / 跟进中 / 已出方案 / 核保中 / 已成交 / 已流失'),
        ('客户情况描述', '选填。记录家庭成员、健康情况、已有保障、预算与重点需求。'),
        ('沟通备注', '选填。填写后会自动同步生成该客户的首条跟进沟通记录。'),
        ('共享知识库联动', '每位导入成功的客户将自动在「客户档案/<客户名>」下创建独立知识库目录。'),
    ]
    for r_idx, (k_txt, v_txt) in enumerate(guide_rows, start=1):
        ca = guide.cell(row=r_idx, column=1, value=k_txt)
        cb = guide.cell(row=r_idx, column=2, value=v_txt)
        ca.font = Font(name='Microsoft YaHei', size=10, bold=True)
        cb.font = Font(name='Microsoft YaHei', size=10)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _normalize_excel_date_cell(val: Any) -> str:
    from datetime import datetime as _dt

    if val is None:
        return ''
    if isinstance(val, _dt):
        return val.date().isoformat()
    if isinstance(val, date):
        return val.isoformat()
    s = str(val).strip()
    if not s:
        return ''
    m = re.match(r'^(20\d{2})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})', s)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
        except ValueError:
            return ''
    return s[:10] if re.fullmatch(r'20\d{2}-\d{2}-\d{2}.*', s) else ''


def import_customers_from_template_bytes(
    db,
    user,
    *,
    filename: str,
    raw_bytes: bytes,
    duplicate_strategy: str = 'skip_warn',
    audit_fn=None,
) -> dict[str, Any]:
    """Parse a filled `.xlsx` or `.csv` customer template, detect exact duplicate customer names, and create/update customers."""
    import csv
    import io

    if not raw_bytes:
        raise HTTPException(422, '导入文件不能为空')
    ext = PurePosixPath((filename or '').replace('\\', '/')).suffix.lower()
    raw_rows: list[list[Any]] = []
    if ext == '.xlsx':
        from openpyxl import load_workbook

        try:
            wb = load_workbook(io.BytesIO(raw_bytes), data_only=True)
        except Exception as exc:
            raise HTTPException(422, f'Excel 模板解析失败，请使用系统下载的 .xlsx 模板（{exc}）')
        ws = wb['客户资料导入'] if '客户资料导入' in wb.sheetnames else wb.active
        for row in ws.iter_rows(values_only=True):
            raw_rows.append(list(row))
    elif ext == '.csv':
        decoded = ''
        for enc in ('utf-8-sig', 'utf-8', 'gb18030'):
            try:
                decoded = raw_bytes.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if not decoded:
            raise HTTPException(422, 'CSV 编码无法识别，请使用 UTF-8 或 Excel 导出的 CSV')
        raw_rows = [list(r) for r in csv.reader(io.StringIO(decoded))]
    else:
        raise HTTPException(422, '仅支持导入 .xlsx 或 .csv 格式的客户资料模板')

    if not raw_rows:
        raise HTTPException(422, '模板内容为空')

    header_row_idx = -1
    col_to_field: dict[int, str] = {}
    for idx, r in enumerate(raw_rows[:10]):
        mapping: dict[int, str] = {}
        for c_idx, cell_val in enumerate(r):
            h = re.sub(r'\s+', '', str(cell_val or '')).replace('(', '（').replace(')', '）')
            h_base = h.rstrip('*')
            field = _HEADER_ALIAS_TO_FIELD.get(h) or _HEADER_ALIAS_TO_FIELD.get(h_base)
            if field:
                mapping[c_idx] = field
        if 'name' in mapping.values():
            header_row_idx = idx
            col_to_field = mapping
            break

    if header_row_idx < 0:
        raise HTTPException(422, '未识别到「客户名*」表头列，请下载并使用系统最新客户导入模板')

    strategy = duplicate_strategy if duplicate_strategy in ('skip_warn', 'create_anyway', 'update_existing') else 'skip_warn'
    created_items: list[dict[str, Any]] = []
    updated_items: list[dict[str, Any]] = []
    duplicates: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    seen_names_in_file: dict[str, int] = {}

    for r_offset, r in enumerate(raw_rows[header_row_idx + 1:], start=header_row_idx + 2):
        rec_data: dict[str, Any] = {}
        for c_idx, field in col_to_field.items():
            val = r[c_idx] if c_idx < len(r) else None
            if field in ('last_contact_at', 'next_follow_up_at'):
                rec_data[field] = _normalize_excel_date_cell(val)
            else:
                rec_data[field] = '' if val is None else str(val).strip()

        if not any(str(v).strip() for v in rec_data.values()):
            continue
        cname = str(rec_data.get('name') or rec_data.get('wechat_name') or '').strip()
        if not cname:
            errors.append({'row': r_offset, 'reason': '缺少必填的「客户名」'})
            continue
        if cname.startswith('【示例') or cname.startswith('示例：') or cname.startswith('示例:'):
            continue

        wname = str(rec_data.get('wechat_name') or cname).strip()
        existing_dups = find_duplicate_name_customers(db, user, cname, wname)
        in_file_prev_row = seen_names_in_file.get(cname.lower())

        if (existing_dups or in_file_prev_row) and strategy == 'skip_warn':
            dup_reason = (
                f'与模板第 {in_file_prev_row} 行客户名「{cname}」完全重复'
                if in_file_prev_row and not existing_dups
                else f'系统中已存在完全同名客户「{cname}」'
            )
            duplicates.append({
                'row': r_offset,
                'name': cname,
                'existing_customer_id': existing_dups[0].id if existing_dups else '',
                'reason': dup_reason,
            })
            continue

        seen_names_in_file[cname.lower()] = r_offset
        payload_in = {
            'name': cname,
            'wechat_name': wname,
            'source': rec_data.get('source') or '',
            'customer_type': rec_data.get('customer_type') or '新客户',
            'follow_level': rec_data.get('follow_level') or 'C',
            'last_contact_at': rec_data.get('last_contact_at') or business_today(),
            'next_follow_up_at': rec_data.get('next_follow_up_at') or None,
            'proposal_need': rec_data.get('proposal_need') or '没聊到方案',
            'deal_status': rec_data.get('deal_status') or '未成交',
            'summary': rec_data.get('summary') or '',
            'communication_notes': rec_data.get('communication_notes') or '',
            'wechat_remark': rec_data.get('wechat_remark') or '',
            'wechat_tags': rec_data.get('wechat_tags') or '',
            'phone': rec_data.get('phone') or '',
            'budget': rec_data.get('budget') or '',
            'source_channel': 'template_import',
        }

        if existing_dups and strategy == 'update_existing':
            target = existing_dups[0]
            update_customer(db, user, target, {k: v for k, v in payload_in.items() if v not in ('', None) and k != 'source_channel'})
            if payload_in['communication_notes']:
                create_followup(
                    db,
                    user,
                    target,
                    {
                        'record_type': 'manual',
                        'contact_date': payload_in['last_contact_at'] or business_today(),
                        'summary': payload_in['communication_notes'],
                        'next_follow_up_at': payload_in['next_follow_up_at'],
                    },
                )
            updated_items.append({'id': target.id, 'name': cname, 'row': r_offset})
        else:
            row_created = create_customer(db, user, payload_in)
            created_items.append({'id': row_created.id, 'name': cname, 'row': r_offset})

    db.flush()
    if audit_fn and (created_items or updated_items):
        audit_fn(
            db,
            user,
            f'模板批量导入CRM客户资料（新增 {len(created_items)} 位，更新 {len(updated_items)} 位，重名跳过 {len(duplicates)} 位）',
            user.id,
        )

    dup_msg = ''
    if duplicates:
        sample_names = '、'.join(dict.fromkeys(d['name'] for d in duplicates[:6]))
        dup_msg = f'检测到 {len(duplicates)} 条重名客户（{sample_names}），已跳过并提示核对；如需覆盖更新或强制新增可在导入弹窗中选择对应处理方式。'

    return {
        'ok': True,
        'created_count': len(created_items),
        'updated_count': len(updated_items),
        'duplicate_count': len(duplicates),
        'error_count': len(errors),
        'created': created_items[:50],
        'updated': updated_items[:50],
        'duplicates': duplicates[:50],
        'errors': errors[:30],
        'duplicate_warning': dup_msg,
        'message': (
            f'导入完成：成功新增 {len(created_items)} 位客户'
            + (f'，更新 {len(updated_items)} 位同名客户' if updated_items else '')
            + (f'；{dup_msg}' if dup_msg else '')
        ),
    }
