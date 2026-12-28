"""Import documents and images as inert data, never execute scripts or instructions."""
import csv
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import stat
from uuid import uuid4
import zipfile
import zlib
from fastapi import HTTPException
from sqlalchemy import select
from .db import Record, business_today, live_record

MAX_FILE = 50 * 1024 * 1024
MAX_FILES = 50
MAX_BATCH = MAX_FILE * MAX_FILES
MAX_DOCX_UNCOMPRESSED = 100 * 1024 * 1024
DOC_EXTENSIONS = {'.md', '.txt', '.csv', '.pdf', '.docx'}
IMAGE_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp'}
ARCHIVE_EXTENSIONS = {'.zip', '.rar', '.7z', '.tar', '.gz', '.tgz', '.bz2'}
EXTENSIONS = DOC_EXTENSIONS | IMAGE_EXTENSIONS
IMAGE_MIME_TYPES = {
    '.png': 'image/png',
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.webp': 'image/webp',
    '.gif': 'image/gif',
    '.bmp': 'image/bmp',
}
_PIL_FORMAT_TO_EXTS = {
    'PNG': {'.png'},
    'JPEG': {'.jpg', '.jpeg'},
    'WEBP': {'.webp'},
    'GIF': {'.gif'},
    'BMP': {'.bmp'},
}
_OS_JUNK_NAMES = {'.ds_store', 'thumbs.db', 'desktop.ini'}


def _is_os_metadata(path: str) -> bool:
    parts = PurePosixPath(path).parts
    if not parts:
        return True
    if any(part == '__MACOSX' or part.startswith('.') for part in parts):
        return True
    low_name = parts[-1].lower()
    return low_name in _OS_JUNK_NAMES or low_name.startswith('._')


def _format_bytes(size: int) -> str:
    if size >= 1024 * 1024:
        return f'{size / (1024 * 1024):.2f} MB'
    if size >= 1024:
        return f'{size / 1024:.1f} KB'
    return f'{size} B'


def safe_path(name):
    name = name.replace('\\', '/')
    path = PurePosixPath(name)
    if path.is_absolute() or '..' in path.parts or ':' in name or not path.name or '\x00' in name:
        raise HTTPException(422, '文件相对路径无效，禁止路径穿越')
    return str(path)


def _read_zip_bounded(archive: zipfile.ZipFile, info: zipfile.ZipInfo, max_file: int, max_remaining: int) -> bytes:
    limit = min(max_file, max_remaining)
    with archive.open(info) as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError('解压大小超过单文件 50MB 或批次限制')
    return data


def _verify_zip_total_size(archive: zipfile.ZipFile, max_total: int) -> None:
    seen = 0
    for info in archive.infolist():
        if info.is_dir():
            continue
        with archive.open(info) as stream:
            while chunk := stream.read(65536):
                seen += len(chunk)
                if seen > max_total:
                    raise ValueError('文档解压后过大')


def inspect_image(name: str, content: bytes) -> dict:
    """Validate an uploaded knowledge image with Pillow and build searchable metadata."""
    from PIL import Image, UnidentifiedImageError

    ext = PurePosixPath(name).suffix.lower()
    if ext not in IMAGE_EXTENSIONS:
        raise ValueError('不支持的图片格式')
    if not content:
        raise ValueError('图片文件内容为空')
    try:
        with Image.open(io.BytesIO(content)) as im:
            im.verify()
        with Image.open(io.BytesIO(content)) as im:
            width, height = im.size
            fmt = (im.format or '').upper()
    except (UnidentifiedImageError, OSError, ValueError):
        raise ValueError('图片文件损坏或非有效图片格式') from None
    if width <= 0 or height <= 0:
        raise ValueError('图片分辨率无效')
    if fmt not in _PIL_FORMAT_TO_EXTS:
        raise ValueError(f'不支持的图片编码格式（{fmt or "未知"}）')
    mime = IMAGE_MIME_TYPES.get(ext, 'image/png')
    stem = PurePosixPath(name).stem
    desc = (
        f'【图片资料】{stem}\n'
        f'文件：{PurePosixPath(name).name} · 格式：{fmt} · 分辨率：{width}×{height} · 大小：{_format_bytes(len(content))}\n'
        '（可点击编辑补充图片文字说明、条款要点或核验备注，便于写手检索引用）'
    )
    return {
        'media_kind': 'image',
        'file_name': PurePosixPath(name).name,
        'mime_type': mime,
        'image_width': int(width),
        'image_height': int(height),
        'text': desc,
    }


def text_from(name, content):
    ext = PurePosixPath(name).suffix.lower()
    try:
        if not content:
            raise ValueError('文件内容为空')
        if ext == '.pdf':
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(content))
            if len(reader.pages) > 500:
                raise ValueError('PDF页数超过500')
            text = '\n'.join(p.extract_text() or '' for p in reader.pages)
        elif ext == '.docx':
            from docx import Document
            with zipfile.ZipFile(io.BytesIO(content)) as z:
                _verify_zip_total_size(z, MAX_DOCX_UNCOMPRESSED)
            d = Document(io.BytesIO(content))
            text = '\n'.join([p.text for p in d.paragraphs] + [' | '.join(c.text for c in row.cells) for t in d.tables for row in t.rows])
        else:
            try:
                text = content.decode('utf-8-sig')
            except UnicodeDecodeError:
                text = content.decode('gb18030')
        if len(text) > 2_000_000:
            raise ValueError('文本超过200万字符')
        if not text.strip():
            raise ValueError('未提取到有效文本内容（请确认文档非空白或纯图片扫描件）')
        return text
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(422, f'无法提取文件：{name}（{exc}）') from None
    except Exception:
        raise HTTPException(422, f'无法提取文件：{name}，请检查格式、大小或文件内容是否完整') from None


def template_text(path, text):
    return bool(re.search(r'【[^】]*(填写|填入|待补|你的)[^】]*】|\{\{[^}]+\}\}', text)) or PurePosixPath(path).name.lower() in {'readme.md', 'skill.md', '00-先看我.md'} or '模板' in PurePosixPath(path).stem


def expand_uploads(files, ignored=None, *, file_store_dir: Path | None = None):
    """Validate and expand uploaded files/ZIPs atomically: if ANY file violates rules, forbid the entire batch."""
    ignored = ignored if ignored is not None else []
    expanded: list[tuple[str, bytes]] = []
    violations: list[str] = []
    total_raw_bytes = 0
    total_extracted_bytes = 0

    for name, raw in files:
        try:
            path = safe_path(name)
        except HTTPException as exc:
            violations.append(f'{name}：{exc.detail}')
            continue
        if '/' in path and _is_os_metadata(path):
            ignored.append({'path': path, 'reason': '系统隐藏元数据，未导入'})
            continue
        if len(raw) > MAX_FILE:
            violations.append(f'{path}：超过单文件 50MB 上限')
            continue
        total_raw_bytes += len(raw)
        if total_raw_bytes > MAX_BATCH:
            violations.append('批次总大小超过限制')
            break

        ext = PurePosixPath(path).suffix.lower()
        if ext in ARCHIVE_EXTENSIONS:
            violations.append(f'{path}：不支持压缩包上传，请解压后直接上传文件或文件夹')
            continue
        if ext not in EXTENSIONS:
            violations.append(f'{path}：不支持的文件格式（仅支持 MD/TXT/PDF/DOCX/CSV 及 PNG/JPG/JPEG/WebP/GIF/BMP 图片，不支持 JSON 与压缩包）')
            continue
        if not raw:
            violations.append(f'{path}：文件内容为空')
            continue
        total_extracted_bytes += len(raw)
        expanded.append((path, raw))

    if len(expanded) > MAX_FILES:
        violations.append(f'每次批量上传不超过 {MAX_FILES} 个文件（当前共 {len(expanded)} 个文件）')
    if total_extracted_bytes > MAX_BATCH:
        violations.append('批次总大小超过限制')

    if violations:
        preview_err = '；'.join(dict.fromkeys(violations[:6]))
        suffix = f'（另有 {len(violations) - 6} 项未列出）' if len(violations) > 6 else ''
        raise HTTPException(422, f'校验未通过，已禁止整批导入：{preview_err}{suffix}')
    if not expanded:
        raise HTTPException(422, '没有可导入的知识文件')

    # Atomic content validation pass: validate EVERY document/image BEFORE writing any file to disk
    validated: list[tuple[dict, bytes | None]] = []
    content_violations: list[str] = []
    seen: set[tuple[str, str]] = set()
    for path, raw in expanded:
        digest = hashlib.sha256(raw).hexdigest()
        if (path, digest) in seen:
            continue
        seen.add((path, digest))
        ext = PurePosixPath(path).suffix.lower()
        if ext in IMAGE_EXTENSIONS:
            try:
                img_meta = inspect_image(path, raw)
            except ValueError as exc:
                content_violations.append(f'{path}：{exc}')
                continue
            item = {
                'path': path,
                'title': PurePosixPath(path).stem,
                'text': img_meta['text'],
                'hash': digest,
                'bytes': len(raw),
                'status': 'pending',
                'media_kind': 'image',
                'file_name': img_meta['file_name'],
                'mime_type': img_meta['mime_type'],
                'image_width': img_meta['image_width'],
                'image_height': img_meta['image_height'],
            }
            validated.append((item, raw))
        else:
            try:
                text = text_from(path, raw)
            except HTTPException as exc:
                content_violations.append(str(exc.detail))
                continue
            item = {
                'path': path,
                'title': PurePosixPath(path).stem,
                'text': text,
                'hash': digest,
                'bytes': len(raw),
                'status': 'template' if template_text(path, text) else 'pending',
            }
            validated.append((item, None))

    if content_violations:
        preview_err = '；'.join(dict.fromkeys(content_violations[:6]))
        suffix = f'（另有 {len(content_violations) - 6} 项未列出）' if len(content_violations) > 6 else ''
        raise HTTPException(422, f'发现不符合规范的文件内容，已禁止整批导入：{preview_err}{suffix}')

    # All files passed validation — now persist image binaries if file_store_dir is configured
    result: list[dict] = []
    if file_store_dir is not None:
        file_store_dir.mkdir(parents=True, exist_ok=True)
    for item, img_bytes in validated:
        if img_bytes is not None and file_store_dir is not None:
            ext = PurePosixPath(item['path']).suffix.lower()
            kb_file_id = f'{uuid4().hex}{ext}'
            (file_store_dir / kb_file_id).write_bytes(img_bytes)
            item['kb_file_id'] = kb_file_id
        result.append(item)
    return result


def is_customer_archive_document(row) -> bool:
    """Return True when a knowledge record belongs to CRM `客户档案` (unrelated to public content writers)."""
    if row is None:
        return False
    p = getattr(row, 'payload', None) or {}
    if not isinstance(p, dict):
        return False
    from .knowledge_categories import is_customer_category
    return bool(
        is_customer_category(p.get('category_id'), p.get('category_path'))
        or p.get('crm_customer_id')
    )


def shared_documents(db, user=None):
    from .security import can_record
    return [row for row in db.scalars(select(Record).where(Record.kind == 'knowledge', Record.ip_id.is_(None)))
            if live_record(row, 'knowledge') and (user is None or can_record(db, user, row))]


def writer_knowledge_documents(db, user=None):
    """Shared knowledge pool for writers/content generation, strictly excluding private CRM `客户档案` records."""
    return [row for row in shared_documents(db, user) if not is_customer_archive_document(row)]


def verified_document(row):
    if not live_record(row, 'knowledge') or row.payload.get('status') != 'verified':
        return False
    valid_until = row.payload.get('valid_until')
    return not valid_until or valid_until >= business_today()


def knowledge_terms(text):
    terms = set()
    for word in re.findall(r'[a-z0-9]+|[\u4e00-\u9fff]+', text.lower()):
        if len(word) > 1 and '\u4e00' <= word[0] <= '\u9fff':
            terms.update(word[i:i+2] for i in range(len(word)-1))
        else:
            terms.add(word)
    return terms


def search_documents(documents, topic, limit=8, *, detail='', preferred_groups=(), pinned_ids=(), preferred_ids=(), include_customer_archives=False):
    from .knowledge_categories import is_customer_category
    topic_terms = knowledge_terms(topic)
    detail_terms = knowledge_terms(detail[:6000]) - topic_terms
    pinned_order = {key: order for order, key in enumerate(pinned_ids)}
    preferred_ids = set(preferred_ids)
    ranked = []
    for doc in documents:
        if not verified_document(doc):
            continue
        p = doc.payload
        if not include_customer_archives and doc.id not in pinned_order and is_customer_category(p.get('category_id'), p.get('category_path')):
            continue
        text = p['text']
        heading = knowledge_terms(p['title'] + '\n' + (p.get('category_path') or ''))
        body_terms = knowledge_terms(text)
        all_terms = heading | body_terms
        score = (len(topic_terms & all_terms) * 4 + len(topic_terms & heading) * 3
                 + min(len(detail_terms & all_terms), 12) + min(len(detail_terms & heading), 8))
        if not score and doc.id not in pinned_order:
            continue
        group = (p.get('category_id') or '').partition('-')[0]
        score += 2 * (int(group in preferred_groups) + int(doc.id in preferred_ids))
        lower = text.lower()
        excerpt_terms = (topic_terms & body_terms) or (detail_terms & body_terms)
        positions = [lower.find(term) for term in excerpt_terms]
        start = max(0, min(positions, default=0) - 200)
        order = (pinned_order.get(doc.id, len(pinned_order)), -score, doc.id)
        ranked.append((order, doc, text[start:start + 5000]))
    ranked.sort(key=lambda item: item[0])
    sources, seen = [], set()
    for _, doc, excerpt in ranked:
        p = doc.payload
        identity = (p.get('category_id'), p['path'], p['hash'])
        if identity in seen:
            continue
        seen.add(identity)
        sources.append({'id': doc.id, 'title': p['title'], 'path': p['path'], 'category_id': p.get('category_id'),
                        'category_path': p.get('category_path'), 'excerpt': excerpt, 'hash': p['hash']})
        if len(sources) >= limit:
            break
    return sources


def _sanitize_zip_seg(seg: str) -> str:
    clean = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', '_', str(seg or '').strip()).strip('. ')
    return clean or '未命名'


def _unique_arcname(desired: str, used: set[str]) -> str:
    if desired not in used:
        used.add(desired)
        return desired
    p = PurePosixPath(desired)
    stem = p.stem
    suffix = p.suffix
    parent = str(p.parent)
    idx = 2
    while True:
        cand_name = f'{stem}_{idx}{suffix}'
        cand = f'{parent}/{cand_name}' if parent and parent != '.' else cand_name
        if cand not in used:
            used.add(cand)
            return cand
        idx += 1


def build_knowledge_export_zip(
    app,
    db,
    user,
    category_id: str = 'all',
    *,
    crm_customer_id: str = '',
    explicit_root_prefix: str = '',
    explicit_label: str = '',
) -> tuple[str, bytes]:
    """Package the selected Knowledge Base directory tree (or entire KB) together with all files inside it."""
    from .kb_images import KB_IMAGE_KIND, _kb_image_file_path
    from .knowledge_categories import flatten, get_user_tree
    from .security import can_record

    tree = get_user_tree(db, user)
    cats = flatten(tree)
    cat_by_id = {c['id']: c for c in cats}

    req_id = str(category_id or 'all').strip() or 'all'
    if explicit_root_prefix.strip():
        root_prefix = explicit_root_prefix.strip().strip('/')
        zip_label = _sanitize_zip_seg(explicit_label or PurePosixPath(root_prefix).name)
        scoped_cats = [c for c in cats if c['path'] == root_prefix or c['path'].startswith(root_prefix + '/')]
        if not scoped_cats:
            scoped_cats = [{'id': req_id, 'name': zip_label, 'path': root_prefix}]
    elif req_id != 'all':
        target_cat = cat_by_id.get(req_id)
        if not target_cat:
            # Fallback: check visible CRM customers (e.g. Admin/Leader exporting a team member's customer folder)
            matched_cust_cat = None
            for crow in db.scalars(select(Record).where(Record.kind == 'crm_customer')):
                if not live_record(crow, 'crm_customer') or not can_record(db, user, crow):
                    continue
                cp = crow.payload or {}
                if str(cp.get('kb_category_id') or '').strip() == req_id and cp.get('kb_category_path'):
                    c_path = str(cp['kb_category_path']).strip().strip('/')
                    c_name = str(cp.get('name') or cp.get('wechat_name') or PurePosixPath(c_path).name).strip()
                    matched_cust_cat = {'id': req_id, 'name': c_name, 'path': c_path}
                    if not crm_customer_id:
                        crm_customer_id = crow.id
                    break
            if not matched_cust_cat:
                raise HTTPException(404, '所选知识库目录不存在')
            target_cat = matched_cust_cat
        root_prefix = target_cat['path']
        zip_label = _sanitize_zip_seg(explicit_label or target_cat['name'])
        scoped_cats = [c for c in cats if c['path'] == root_prefix or c['path'].startswith(root_prefix + '/')]
        if not scoped_cats:
            scoped_cats = [target_cat]
    else:
        root_prefix = ''
        zip_label = '全部知识库'
        scoped_cats = cats

    # When exporting a single customer folder (`客户档案/<客户名>` or legacy `7-客户档案/<客户名>`), root the zip directly at `<客户名>/`
    from .knowledge_categories import normalize_customer_kb_path as _norm_cust_path

    norm_root_prefix = _norm_cust_path(root_prefix)
    is_single_customer_export = bool(norm_root_prefix.startswith('客户档案/') and '/' in norm_root_prefix)

    storage = getattr(app.state, 'storage', None)
    kb_files_dir = Path(app.state.data_dir) / 'knowledge-files'
    crm_files_dir = Path(app.state.data_dir) / 'crm-files'

    buf = io.BytesIO()
    used_arcnames: set[str] = set()

    def _safe_rel_dir(cat_path: str) -> str:
        raw_p = _norm_cust_path(str(cat_path or '').strip().strip('/'))
        if is_single_customer_export and raw_p.startswith('客户档案/'):
            raw_p = raw_p[len('客户档案/'):]
        segs = [_sanitize_zip_seg(s) for s in raw_p.split('/') if s.strip()]
        return '/'.join(segs) if segs else (zip_label if is_single_customer_export else '未归类')

    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        # 1. Materialize directory structure (including empty folders)
        for c in scoped_cats:
            dir_arc = _safe_rel_dir(c['path']) + '/'
            if dir_arc not in used_arcnames:
                used_arcnames.add(dir_arc)
                zf.writestr(dir_arc, b'')

        # 2. Materialize all visible knowledge documents & original binaries strictly inside the target scope
        for doc in shared_documents(db, user):
            p = doc.payload or {}
            cpath = _norm_cust_path(str(p.get('category_path') or '').strip().strip('/'))
            matches_path = bool(norm_root_prefix and (cpath == norm_root_prefix or cpath.startswith(norm_root_prefix + '/')))
            matches_cust = bool(crm_customer_id and str(p.get('crm_customer_id') or '').strip() == crm_customer_id)
            if norm_root_prefix and not (matches_path or matches_cust):
                continue
            dir_arc = _safe_rel_dir(cpath if matches_path else norm_root_prefix)
            raw_bytes: bytes | None = None
            out_name = ''

            crm_fid = str(p.get('crm_file_id') or '').strip()
            kb_fid = str(p.get('kb_file_id') or '').strip()
            if crm_fid:
                f_row = db.get(Record, crm_fid)
                if live_record(f_row, 'crm_file') and can_record(db, user, f_row):
                    fp = f_row.payload or {}
                    disk_p = crm_files_dir / str(fp.get('disk_name') or '')
                    try:
                        raw_bytes = (
                            storage.read_record_bytes(fp, disk_p, db=db)
                            if storage is not None
                            else (disk_p.read_bytes() if disk_p.is_file() else None)
                        )
                    except Exception:
                        raw_bytes = disk_p.read_bytes() if disk_p.is_file() else None
                    out_name = _sanitize_zip_seg(p.get('file_name') or fp.get('file_name') or p.get('title') or f'{crm_fid}{fp.get("ext") or ""}')
            elif kb_fid and Path(kb_fid).name == kb_fid:
                disk_p = kb_files_dir / kb_fid
                try:
                    raw_bytes = (
                        storage.read_record_bytes(p, disk_p, db=db)
                        if storage is not None
                        else (disk_p.read_bytes() if disk_p.is_file() else None)
                    )
                except Exception:
                    raw_bytes = disk_p.read_bytes() if disk_p.is_file() else None
                out_name = _sanitize_zip_seg(p.get('file_name') or f'{p.get("title") or "image"}{Path(kb_fid).suffix}')

            # Preserve genuine relative sub-paths (e.g. `files/体检与医疗/...`) while stripping
            # any leading directory segments that duplicate `category_path` (e.g. `1-老板说明书/...`
            # stored inside `1-老板说明书/老板说明书`), preventing redundant nested folders in the zip.
            sub_dir = ''
            raw_rel = str(p.get('path') or '').replace('\\', '/').strip('/')
            if raw_rel and '/' in raw_rel:
                rel_parent = str(PurePosixPath(raw_rel).parent)
                if rel_parent and rel_parent != '.':
                    cpath_segs = [_sanitize_zip_seg(s) for s in str(cpath or '').split('/') if s.strip()]
                    cpath_seg_set = set(cpath_segs)
                    raw_rel_segs = [s.strip() for s in rel_parent.split('/') if s.strip()]
                    while raw_rel_segs and _sanitize_zip_seg(raw_rel_segs[0]) in cpath_seg_set:
                        raw_rel_segs.pop(0)
                    sub_segs = [_sanitize_zip_seg(s) for s in raw_rel_segs if s]
                    if sub_segs:
                        sub_dir = '/'.join(sub_segs)

            if raw_bytes is not None:
                base_dir = f'{dir_arc}/{sub_dir}' if sub_dir else dir_arc
                arc = _unique_arcname(f'{base_dir}/{out_name}', used_arcnames)
                zf.writestr(arc, raw_bytes)
            else:
                orig_ext = PurePosixPath(raw_rel).suffix.lower()
                text_ext = orig_ext if orig_ext in ('.md', '.txt', '.csv') else '.md'
                base_title = _sanitize_zip_seg(p.get('title') or PurePosixPath(raw_rel).stem or doc.id)
                if not base_title.lower().endswith(text_ext):
                    base_title = f'{base_title}{text_ext}'
                base_dir = f'{dir_arc}/{sub_dir}' if sub_dir else dir_arc
                arc = _unique_arcname(f'{base_dir}/{base_title}', used_arcnames)
                zf.writestr(arc, str(p.get('text') or '').encode('utf-8'))

        # 3. Also include `6-内容生产/图片` (`kb_images`) when exporting all or image directory
        include_img_lib = (not root_prefix) or root_prefix == '6-内容生产' or root_prefix.startswith('6-内容生产/图片')
        if include_img_lib:
            for img_row in db.scalars(select(Record).where(Record.kind == KB_IMAGE_KIND)):
                if not live_record(img_row, KB_IMAGE_KIND) or not can_record(db, user, img_row):
                    continue
                ip = img_row.payload or {}
                icpath = str(ip.get('category_path') or '6-内容生产/图片').strip()
                if root_prefix and not (icpath == root_prefix or icpath.startswith(root_prefix + '/')):
                    continue
                disk_p = _kb_image_file_path(app, img_row)
                raw_b: bytes | None = None
                try:
                    raw_b = (
                        storage.read_record_bytes(ip, disk_p, db=db)
                        if storage is not None
                        else (disk_p.read_bytes() if disk_p.is_file() else None)
                    )
                except Exception:
                    raw_b = disk_p.read_bytes() if disk_p.is_file() else None
                if raw_b:
                    ext = disk_p.suffix or '.png'
                    fname = _sanitize_zip_seg(ip.get('file_name') or ip.get('title') or img_row.id)
                    if not PurePosixPath(fname).suffix:
                        fname = f'{fname}{ext}'
                    arc = _unique_arcname(f'{_safe_rel_dir(icpath)}/{fname}', used_arcnames)
                    zf.writestr(arc, raw_b)

    filename = f'知识库_{zip_label}_{business_today()}.zip'
    return filename, buf.getvalue()
