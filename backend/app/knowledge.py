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
MAX_FILES = 10
MAX_BATCH = MAX_FILE * MAX_FILES
MAX_DOCX_UNCOMPRESSED = 100 * 1024 * 1024
DOC_EXTENSIONS = {'.md', '.txt', '.csv', '.json', '.pdf', '.docx'}
IMAGE_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp'}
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
            if ext == '.json':
                text = json.dumps(json.loads(text), ensure_ascii=False, indent=2)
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

        if path.lower().endswith('.zip'):
            try:
                with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                    infos = archive.infolist()
                    member_count = 0
                    for info in infos:
                        if info.is_dir():
                            continue
                        try:
                            child = safe_path(info.filename)
                        except HTTPException as exc:
                            violations.append(f'{path} -> {info.filename}：{exc.detail}')
                            continue
                        if _is_os_metadata(child):
                            ignored.append({'path': child, 'reason': '压缩包系统元数据，未导入'})
                            continue
                        member_count += 1
                        if stat.S_ISLNK(info.external_attr >> 16):
                            violations.append(f'{child}：禁止包含符号链接')
                            continue
                        if info.flag_bits & 0x1:
                            violations.append(f'{child}：不支持加密 ZIP 压缩包')
                            continue
                        child_ext = PurePosixPath(child).suffix.lower()
                        if child_ext not in EXTENSIONS:
                            violations.append(f'{child}：不支持的文件格式（禁止导入非规范文件）')
                            continue
                        if info.file_size > MAX_FILE:
                            violations.append(f'{child}：解压后超过单文件 50MB 上限')
                            continue
                        if len(expanded) + 1 > MAX_FILES:
                            violations.append(f'压缩包解压后总文件数超过单批 {MAX_FILES} 个上限')
                            break
                        try:
                            member_bytes = _read_zip_bounded(
                                archive, info, MAX_FILE, max(0, MAX_BATCH - total_extracted_bytes),
                            )
                        except (ValueError, RuntimeError, zipfile.BadZipFile, zlib.error) as exc:
                            violations.append(f'{child}：{exc}')
                            continue
                        if not member_bytes:
                            violations.append(f'{child}：文件内容为空')
                            continue
                        total_extracted_bytes += len(member_bytes)
                        expanded.append((child, member_bytes))
                    if member_count == 0 and not violations:
                        violations.append(f'{path}：ZIP 压缩包内没有可导入的文件')
            except zipfile.BadZipFile:
                violations.append(f'{path}：ZIP 压缩包无效或已损坏')
            continue

        ext = PurePosixPath(path).suffix.lower()
        if ext not in EXTENSIONS:
            violations.append(f'{path}：不支持的文件格式（仅支持 MD/TXT/PDF/DOCX/CSV/JSON 及 PNG/JPG/JPEG/WebP/GIF/BMP 图片）')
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


def shared_documents(db, user=None):
    from .security import can_record
    return [row for row in db.scalars(select(Record).where(Record.kind == 'knowledge', Record.ip_id.is_(None)))
            if live_record(row, 'knowledge') and (user is None or can_record(db, user, row))]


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
