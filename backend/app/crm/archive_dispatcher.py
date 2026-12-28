"""Unpack customer ZIP archives, classify every inner file, and dispatch into structured CRM modules
(Family Policies, Medical Reports, Proposals, Family Members, and categorized Shared KB docs).
"""
from __future__ import annotations

from datetime import date
import hashlib
import io
from pathlib import PurePosixPath
import re
from typing import Any
import zipfile

from ..db import Record, business_today, mark_deleted, now, uid
from .ai_pipeline import (
    EXCHANGE_FILE_CATEGORY_MAP,
    MEDIA_IMAGE_EXTENSIONS,
    call_crm_llm,
    classify_customer_exchange_file,
    extract_json_object,
    is_same_family_member_report,
    summarize_medical_report,
)
from .file_extractor import (
    EXTRACTABLE_FILE_EXTENSIONS,
    IMAGE_EXTENSIONS,
    _decode_zip_filename,
    _is_os_junk,
    _probe_tesseract,
    extract_attachment_text,
)

MAX_DISPATCH_ZIP_FILES = 40
MAX_DISPATCH_ZIP_TOTAL_BYTES = 60 * 1024 * 1024
MAX_DISPATCH_ZIP_SINGLE_BYTES = 20 * 1024 * 1024
MAX_DISPATCH_ZIP_OCR_IMAGES = 35

_STRONG_BUSINESS_CATEGORIES = frozenset({'medical', 'policy', 'proposal', 'identity_cert', 'contract_finance'})

_MEMBER_FOLDER_MAP: list[tuple[tuple[str, ...], str]] = [
    (('配偶', '老公', '丈夫', '先生', '老婆', '妻子', '太太', '爱人'), '配偶'),
    (('儿子', '女儿', '孩子', '小孩', '宝宝', '大宝', '二宝', '子女'), '子女'),
    (('母亲', '妈妈', '老妈', '婆婆', '岳母'), '母亲'),
    (('父亲', '爸爸', '老爸', '公公', '岳父'), '父亲'),
    (('父母', '老人'), '父母'),
    (('本人', '自己', '我的'), '本人'),
]

_POLICY_CATEGORY_RULES: list[tuple[str, tuple[str, ...]]] = [
    ('重疾险', ('重疾', '重大疾病', '守护', '达尔文', '超级玛丽', '康惠保', '防癌重疾')),
    ('医疗险', ('医疗', '好医保', '蓝医保', '长相安', '尊享e生', '金医保', 'e生保', '百万医疗', '防癌医疗', '悠优保')),
    ('意外险', ('意外', '欣安益', '小蜜蜂', '大护甲', '交通意外', '综合意外')),
    ('定期寿险', ('定期寿', '定寿', '大麦', '大白', '擎天柱', '瑞和')),
    ('终身寿险', ('终身寿', '增额', '传世', '鑫享')),
    ('年金险', ('年金', '养老年金', '养老金', '教育金', '快返', '养多多')),
    ('护理险', ('护理', '长护')),
    ('财产险', ('家财', '车险', '财产', '责任险')),
]


def infer_member_hint_from_path(rel_path: str, file_name: str = '') -> tuple[str, str]:
    """Return `(member_label_hint, relation)` inferred from ZIP folder names or filename (innermost segment wins)."""
    parts = [p.strip() for p in PurePosixPath(rel_path.replace('\\', '/')).parts[:-1] if p.strip()]
    hay_parts = [PurePosixPath(file_name or rel_path).stem, *reversed(parts)]
    for seg in hay_parts:
        for kws, relation in _MEMBER_FOLDER_MAP:
            for kw in kws:
                if kw in seg:
                    label = seg if len(seg) <= 10 and relation != '本人' else relation
                    return label, relation
    return '本人', '本人'


def resolve_member_hint_for_file(
    cust: Record,
    *,
    rel_path: str = '',
    file_name: str = '',
    extracted_text: str = '',
    context_note: str = '',
) -> tuple[str, str, str | None]:
    """Resolve `(member_name, relation, matched_member_id)` for a synced/unpacked customer file using:
    1) Existing `cust.payload['family_members']` names/aliases matched in path/filename;
    2) Real examinee name extracted from OCR/PDF `extracted_text` matched against `family_members`;
    3) Kinship hints in path/filename/context (`母亲`/`父亲`/`父母`/`配偶`/`子女`), bound to unique matching member;
    4) Standalone examinee real name from OCR text when clearly distinct from customer's own name;
    5) Fallback to primary `本人`.
    """
    from .medical_pdf import extract_examinee_name_from_medical_text, is_generic_member_name

    cp = cust.payload or {}
    cust_name = str(cp.get('name') or cp.get('wechat_name') or '本人').strip()
    members = [m for m in (cp.get('family_members') or []) if isinstance(m, dict)]
    self_member = next((m for m in members if str(m.get('relation') or '').strip() == '本人'), None)
    self_mid = str(self_member.get('id') or '') if self_member else None

    def _member_tokens(m: dict[str, Any]) -> list[str]:
        toks: list[str] = []
        nm = str(m.get('name') or '').strip()
        if nm and len(nm) >= 2 and not is_generic_member_name(nm):
            toks.append(nm)
        for al in (m.get('alias_names') or []):
            s = str(al or '').strip()
            if s and len(s) >= 2 and not is_generic_member_name(s) and s not in toks:
                toks.append(s)
        return toks

    non_self_members = [m for m in members if str(m.get('relation') or '').strip() != '本人']
    ordered_members = [*non_self_members, *([self_member] if self_member else [])]

    # 1. Exact existing family member name/alias in rel_path or file_name (prefer non-self first!)
    path_hay = f'{rel_path} {file_name}'.lower()
    for m in ordered_members:
        for tok in _member_tokens(m):
            if tok.lower() in path_hay:
                return (
                    str(m.get('name') or tok).strip(),
                    str(m.get('relation') or '本人').strip() or '本人',
                    str(m.get('id') or '') or None,
                )

    # 2. Extract real examinee name from OCR/PDF text (`姓名：周安乐`) and match existing family_members
    ex_name = extract_examinee_name_from_medical_text(extracted_text) if extracted_text else ''
    if ex_name:
        for m in ordered_members:
            if ex_name in _member_tokens(m) or str(m.get('name') or '').strip() == ex_name:
                return (
                    str(m.get('name') or ex_name).strip(),
                    str(m.get('relation') or '本人').strip() or '本人',
                    str(m.get('id') or '') or None,
                )

    # 3. Also check if any existing non-self member name appears directly in `extracted_text` or `context_note`
    body_hay = f'{context_note}\n{(extracted_text or "")[:3000]}'.lower()
    for m in non_self_members:
        for tok in _member_tokens(m):
            if tok.lower() in body_hay:
                return (
                    str(m.get('name') or tok).strip(),
                    str(m.get('relation') or '家人').strip() or '家人',
                    str(m.get('id') or '') or None,
                )

    # 4. Kinship keywords in path / filename / context note
    kin_label, kin_rel = infer_member_hint_from_path(rel_path or file_name, file_name)
    if kin_rel == '本人' and context_note:
        kin_label, kin_rel = infer_member_hint_from_path('', context_note[:160])

    if kin_rel != '本人':
        # Bind to unique matching family member (including matching 母亲/父亲 -> 父母 when only 1 parent exists!)
        rel_cands = [m for m in non_self_members if str(m.get('relation') or '').strip() == kin_rel]
        if not rel_cands and kin_rel in ('母亲', '父亲'):
            rel_cands = [m for m in non_self_members if str(m.get('relation') or '').strip() == '父母']
        if not rel_cands and kin_rel == '父母':
            rel_cands = [m for m in non_self_members if str(m.get('relation') or '').strip() in ('母亲', '父亲', '父母')]
        if len(rel_cands) == 1:
            m = rel_cands[0]
            m_nm = str(m.get('name') or '').strip()
            eff_nm = ex_name if (ex_name and is_generic_member_name(m_nm)) else (m_nm or ex_name or kin_label)
            eff_rel = kin_rel if str(m.get('relation') or '').strip() in ('父母', '家人', '') else str(m.get('relation') or kin_rel).strip()
            return eff_nm, eff_rel, str(m.get('id') or '') or None
        return (ex_name or kin_label), kin_rel, None

    # 5. Examinee real name clearly differs from customer's own name -> keep real name instead of filing on 本人
    if ex_name:
        clean_cust = re.sub(r'[^\u4e00-\u9fffA-Za-z0-9]+', '', cust_name).lower()
        if clean_cust and ex_name.lower() in clean_cust:
            return ex_name, '本人', self_mid
        if self_member and str(self_member.get('name') or '').strip() == ex_name:
            return ex_name, '本人', self_mid
        # If customer name is a nickname (e.g. `花花💋[CCC]`) and there's no kin hint, keep `ex_name` if a non-self member
        # wasn't matched; only create separate member if customer already has a different real self name.
        if self_member and not is_generic_member_name(str(self_member.get('name') or '')) and (
            re.fullmatch(r'[\u4e00-\u9fff·]{2,4}', str(self_member.get('name') or '').strip())
            and str(self_member.get('name') or '').strip() != ex_name
        ):
            return ex_name, '家人', None
        return ex_name, '本人', self_mid

    return cust_name or '本人', '本人', self_mid


def _infer_policy_category(text: str) -> str:
    low = (text or '').lower()
    for cat, kws in _POLICY_CATEGORY_RULES:
        if any(kw.lower() in low for kw in kws):
            return cat
    return '其他'


def _normalize_date_str(raw: str) -> str:
    s = str(raw or '').strip()
    if not s:
        return ''
    m = re.search(r'(20\d{2})\s*[年\-/.]\s*(\d{1,2})\s*[月\-/.]\s*(\d{1,2})', s)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return f'{y:04d}-{mo:02d}-{d:02d}'
    m2 = re.search(r'(?<!\d)(\d{2})-(\d{1,2})-(\d{1,2})(?!\d)', s)
    if m2:
        y = 2000 + int(m2.group(1))
        mo, d = int(m2.group(2)), int(m2.group(3))
        if 2000 <= y <= 2035 and 1 <= mo <= 12 and 1 <= d <= 31:
            return f'{y:04d}-{mo:02d}-{d:02d}'
    return ''


def _compute_next_renewal_date(effective_date: str, category: str) -> str:
    if not effective_date or not re.fullmatch(r'20\d{2}-\d{2}-\d{2}', effective_date):
        return ''
    try:
        eff = date.fromisoformat(effective_date)
        today = date.fromisoformat(business_today())
    except ValueError:
        return ''
    # Compute next upcoming annual anniversary (useful for 1-year renewable medical/accident & annual-pay policies)
    year = today.year
    try:
        cand = date(year, eff.month, eff.day)
    except ValueError:
        cand = date(year, eff.month, 28)
    if cand < today:
        try:
            cand = date(year + 1, eff.month, eff.day)
        except ValueError:
            cand = date(year + 1, eff.month, 28)
    return cand.isoformat()


def _parse_float_amount(raw: Any) -> float:
    if isinstance(raw, (int, float)):
        return round(float(raw), 2)
    s = str(raw or '').replace(',', '').replace('￥', '').replace('¥', '').replace('元', '').strip()
    m = re.search(r'\d+(?:\.\d+)?', s)
    if not m:
        return 0.0
    try:
        return round(float(m.group(0)), 2)
    except ValueError:
        return 0.0


def _format_coverage_amount_str(num_str: str, unit: str = '') -> str:
    """Format a policy coverage amount cleanly (e.g. `4000000` + `元` -> `400万`, `200` + `万元` -> `200万`)."""
    clean_num = str(num_str or '').replace(',', '').strip()
    u = str(unit or '').strip()
    try:
        val = float(clean_num)
    except ValueError:
        return ''
    if val <= 0:
        return ''
    if '万' in u:
        if val >= 100000:
            return ''
        formatted = f'{int(val)}' if val.is_integer() else f'{val:g}'
        return f'{formatted}万'
    if val >= 10000:
        wan = val / 10000.0
        formatted = f'{int(wan)}' if wan.is_integer() else f'{wan:.2f}'.rstrip('0').rstrip('.')
        return f'{formatted}万'
    if val < 100:
        return ''
    formatted = f'{int(val)}' if val.is_integer() else f'{val:g}'
    return f'{formatted}元'


def _is_placeholder_coverage(val: str) -> bool:
    s = str(val or '').strip()
    if not s:
        return True
    if s in ('-', '—', '--', '无', '暂无', '不详', '未知', '详见条款', '详见保障计划', '详见保单', '详见责任表', '见附表'):
        return True
    if any(k in s for k in ('详见', '见保单', '见条款', '见责任', '见附表')) and not re.search(r'\d+\s*万', s):
        return True
    return False


def _extract_coverage_from_policy_text(full_text: str, category: str = '') -> str:
    """Extract policy coverage amount (including million-medical annual/benefit limits like `400万` on Page 2-5)."""
    scan = (full_text or '')[:35000]
    if not scan:
        return ''

    paren = r'(?:[（(][^）)\n]{1,36}[）)])?'
    sep = r'[\s：:|｜（()）人民币￥¥]{0,20}'
    amt = r'([\d,]{1,12}(?:\.\d{1,2})?)\s*(万元|万|元)?'
    primary_labels = (
        r'年度总赔付限额|年度最高赔付限额|年度最高给付限额|年度总给付限额|年度累计给付限额|'
        r'保单年度内累计给付限额|保单年度累计给付限额|每个保单年度给付限额|保单年度给付限额|'
        r'年累计给付限额|年累计赔付限额|每年最高给付限额|每年总限额|年给付限额|年赔付限额|'
        r'年度给付限额|年度赔付限额|年度总保额|年度保额|保险期间内累计给付限额|保证续保期间内累计给付限额|'
        r'总给付限额|总赔付限额|累计给付限额|最高给付限额|最高保额|总保额|年度限额|保障限额|'
        r'基本保险金额|保险金额|基本保额|保障额度|保障金额|保额上限|保额'
    )
    primary_hits: list[tuple[float, str]] = []
    for m in re.finditer(rf'(?:{primary_labels}){paren}{sep}{amt}', scan):
        num_s, unit_s = m.group(1), m.group(2) or ''
        # Skip deductible / waiting-period amounts
        ctx_before = scan[max(0, m.start(1) - 10):m.start(1)]
        if any(k in ctx_before for k in ('免赔', '起付', '等待期', '赔付比例')):
            continue
        raw_digits = num_s.replace(',', '').split('.')[0]
        if len(raw_digits) >= 9:
            continue
        if not unit_s and re.fullmatch(r'20\d{2}', raw_digits):
            continue
        fmt = _format_coverage_amount_str(num_s, unit_s)
        if fmt:
            val_wan = float(fmt[:-1]) if fmt.endswith('万') else float(fmt[:-1]) / 10000.0
            primary_hits.append((val_wan, fmt))
    if primary_hits:
        primary_hits.sort(key=lambda x: x[0], reverse=True)
        return primary_hits[0][1]

    if category == '医疗险' or any(k in scan[:4000] for k in ('医疗保险', 'e生保', '好医保', '蓝医保', '长相安', '百万医疗', '住院医疗', '长期医疗')):
        med_general = 0.0
        med_critical = 0.0
        med_max = 0.0
        # Allow parenthetical explanation or short intermediate table cell (e.g. deductible) before `200万元`
        med_gap = r'(?:[（(][^）)\n]{1,36}[）)])?[^\n]{0,36}?'
        med_amt = r'([\d,]{1,9}(?:\.\d{1,2})?)\s*(万元|万|0000元)'
        for pat, bucket in (
            (rf'(?:一般医疗(?:保险金|费用保险金)?|住院医疗(?:保险金)?){med_gap}{med_amt}', 'gen'),
            (rf'(?:重大疾病医疗(?:保险金)?|特定疾病医疗(?:保险金)?|恶性肿瘤[^\n|：:]{0,14}医疗(?:保险金)?|重疾医疗(?:保险金)?){med_gap}{med_amt}', 'crit'),
            (rf'(?:质子重离子[^\n|：:]{0,14}(?:保险金|限额)|院外[^\n|：:]{0,12}(?:特药|药品)[^\n|：:]{0,10}(?:保险金|限额)|医疗费用补偿[^\n|：:]{0,12}(?:限额|保额)|给付限额|赔付限额){med_gap}{med_amt}', 'max'),
        ):
            for m in re.finditer(pat, scan):
                ctx_before = scan[max(0, m.start(1) - 10):m.start(1)]
                if any(k in ctx_before for k in ('免赔', '起付', '等待期', '赔付比例')):
                    continue
                num_s, unit_s = m.group(1), m.group(2) or ''
                if unit_s == '0000元':
                    num_s = f'{num_s}0000'
                    unit_s = '元'
                fmt = _format_coverage_amount_str(num_s, unit_s)
                if not fmt:
                    continue
                v_wan = float(fmt[:-1]) if fmt.endswith('万') else float(fmt[:-1]) / 10000.0
                if v_wan < 5.0:
                    continue
                if bucket == 'gen':
                    med_general = max(med_general, v_wan)
                elif bucket == 'crit':
                    med_critical = max(med_critical, v_wan)
                else:
                    med_max = max(med_max, v_wan)
        best_wan = max(med_max, med_general + med_critical if (med_general and med_critical and med_general <= 300 and med_critical <= 400) else max(med_general, med_critical))
        if best_wan >= 5.0:
            return f'{int(best_wan)}万' if best_wan.is_integer() else f'{best_wan:g}万'

    return ''


def supplement_policy_pdf_with_vision(
    app,
    db,
    *,
    file_name: str,
    raw_bytes: bytes | None,
    file_id: str | None = None,
    current_text: str = '',
    parsed_items: list[dict[str, Any]] | None = None,
    default_member_name: str = '本人',
    relation_hint: str = '本人',
    cache_fn=None,
) -> tuple[list[dict[str, Any]], str]:
    """Ensure multi-page & hybrid-image policy PDFs get full 30k text extraction and Vision OCR fallback when coverage/core fields are missing."""
    from .ai_pipeline import get_vision_llm_configs
    from .file_extractor import _rasterize_pdf_pages_pdftoppm, extract_attachment_text, extract_image_text

    items = list(parsed_items or [])
    text = str(current_text or '').strip()
    ext_low = PurePosixPath(str(file_name or '').replace('\\', '/')).suffix.lower()
    if ext_low != '.pdf' or not raw_bytes:
        return items, text

    def _is_weak(lst: list[dict[str, Any]]) -> bool:
        if not lst:
            return True
        p0 = lst[0] if isinstance(lst[0], dict) else {}
        if not str(p0.get('coverage_amount') or '').strip():
            return True
        if not (
            str(p0.get('insurer') or '').strip()
            or str(p0.get('policy_no') or '').strip()
            or _parse_float_amount(p0.get('annual_premium')) > 0
            or str(p0.get('renewal_date') or '').strip()
        ):
            return True
        return False

    if not _is_weak(items):
        return items, text

    # Step 1: Fast pure-text re-read up to 30,000 chars if cached text may have been truncated at 16k
    if len(text) <= 16500:
        try:
            fast_res = extract_attachment_text(
                app,
                db,
                filename=file_name,
                raw_bytes=raw_bytes,
                enable_vision=False,
                max_chars=30000,
            )
            fast_txt = str(fast_res.get('text') or '').strip()
            if len(fast_txt) > len(text) + 200:
                text = fast_txt
                if cache_fn and file_id:
                    cache_fn(db, file_id, text=text, method=str(fast_res.get('method') or 'pdf_text'), inner_files=[])
                retry1 = list(
                    extract_policies_from_document(
                        app,
                        db,
                        file_name=file_name,
                        extracted_text=text,
                        default_member_name=default_member_name,
                        relation_hint=relation_hint,
                    )
                    or []
                )
                if retry1:
                    items = retry1
                if not _is_weak(items):
                    return items, text
        except Exception:
            pass

    # Step 2: Hybrid PDF Vision OCR fallback (first 5 pages) for image-based benefit/coverage tables
    if _is_weak(items) and app is not None and db is not None and get_vision_llm_configs(app, db):
        try:
            raster_pages = _rasterize_pdf_pages_pdftoppm(raw_bytes, 5)
            if raster_pages:
                vis_chunks: list[str] = []
                for p_idx, png_b in raster_pages:
                    vres = extract_image_text(
                        app,
                        db,
                        raw_bytes=png_b,
                        filename=f'{file_name}#第{p_idx}页.png',
                        enable_vision=True,
                        prefer_vision=True,
                        max_chars=5000,
                    )
                    vtxt = str(vres.get('text') or '').strip()
                    if vtxt:
                        vis_chunks.append(f'### 第 {p_idx} 页（保单视觉识别）\n{vtxt}')
                if vis_chunks:
                    enriched = (text + '\n\n' + '\n\n'.join(vis_chunks)).strip()[:36000]
                    if cache_fn and file_id:
                        cache_fn(db, file_id, text=enriched, method='pdf_vision', inner_files=[])
                    retry2 = list(
                        extract_policies_from_document(
                            app,
                            db,
                            file_name=file_name,
                            extracted_text=enriched,
                            default_member_name=default_member_name,
                            relation_hint=relation_hint,
                        )
                        or []
                    )
                    if retry2:
                        items = retry2
                        text = enriched
        except Exception:
            pass

    return items, text


def _build_policy_llm_sample(extracted_text: str, *, max_chars: int = 18000) -> str:
    """Keep the first 12,000 chars PLUS any later benefit/coverage limit tables so Page 2-6 limits are never truncated."""
    text = (extracted_text or '').strip()
    if len(text) <= max_chars:
        return text
    head_len = 12000
    head = text[:head_len]
    tail = text[head_len:]
    extra_chunks: list[str] = []
    used = 0
    budget = max_chars - head_len - 200
    for m in re.finditer(r'(?:保障计划|保险责任|保险金额|给付限额|赔付限额|一般医疗保险金|重大疾病医疗|年度保额|总保额)', tail):
        start = max(0, m.start() - 150)
        end = min(len(tail), m.end() + 900)
        snippet = tail[start:end].strip()
        if snippet and snippet not in extra_chunks:
            if used + len(snippet) > budget:
                break
            extra_chunks.append(snippet)
            used += len(snippet)
    if extra_chunks:
        return head + '\n\n--- 后续页面保障责任与保额摘录 ---\n' + '\n...\n'.join(extra_chunks)
    return text[:max_chars]


def unpack_zip_entries(
    raw_bytes: bytes,
    *,
    parent_zip_name: str = '',
    max_files: int = MAX_DISPATCH_ZIP_FILES,
    max_total_bytes: int = MAX_DISPATCH_ZIP_TOTAL_BYTES,
    _depth: int = 0,
) -> list[dict[str, Any]]:
    """Safely unpack files inside a ZIP archive (handling GBK Chinese filenames & nested ZIPs)."""
    if not raw_bytes or _depth > 1:
        return []
    out: list[dict[str, Any]] = []
    total_bytes = 0
    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as z:
            for info in z.infolist():
                if info.is_dir():
                    continue
                if len(out) >= max_files:
                    break
                rel = _decode_zip_filename(info).replace('\\', '/').lstrip('/')
                if not rel or '..' in PurePosixPath(rel).parts or _is_os_junk(rel):
                    continue
                fname = PurePosixPath(rel).name
                ext = PurePosixPath(fname).suffix.lower()
                if not fname or not ext:
                    continue
                remaining = max_total_bytes - total_bytes
                if remaining <= 0:
                    break
                cap = min(MAX_DISPATCH_ZIP_SINGLE_BYTES, remaining)
                try:
                    with z.open(info) as stream:
                        data = stream.read(cap + 1)
                except Exception:
                    continue
                if not data or len(data) > cap:
                    continue
                total_bytes += len(data)
                if ext == '.zip' and _depth == 0:
                    nested = unpack_zip_entries(
                        data,
                        parent_zip_name=fname,
                        max_files=max(1, max_files - len(out)),
                        max_total_bytes=max(0, max_total_bytes - total_bytes),
                        _depth=_depth + 1,
                    )
                    for n_item in nested:
                        n_item['inner_path'] = f'{PurePosixPath(rel).stem}/{n_item["inner_path"]}'
                        out.append(n_item)
                    continue
                member_hint, relation_hint = infer_member_hint_from_path(rel, fname)
                if relation_hint == '本人' and parent_zip_name:
                    p_hint, p_rel = infer_member_hint_from_path(parent_zip_name, parent_zip_name)
                    if p_rel != '本人':
                        member_hint, relation_hint = p_hint, p_rel
                out.append({
                    'inner_path': rel,
                    'file_name': fname,
                    'ext': ext,
                    'raw_bytes': data,
                    'member_hint': member_hint,
                    'relation_hint': relation_hint,
                })
    except Exception:
        return []
    return out


def _heuristic_extract_policies_from_text(
    *,
    file_name: str,
    extracted_text: str,
    default_member_name: str,
    relation_hint: str,
) -> list[dict[str, Any]]:
    """Deterministic fallback parser for both multi-row policy Excel sheets and single electronic policy PDFs."""
    text = (extracted_text or '').strip()
    if not text:
        return []

    # Case 1: Tabular spreadsheet rows (`| 类别 | 保额 | ... | 产品名称 | 年缴保费 | ...`)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    header_idx = -1
    col_map: dict[str, int] = {}
    for idx, ln in enumerate(lines[:30]):
        if '|' not in ln:
            continue
        cells = [c.strip() for c in ln.split('|')]
        joined = ' '.join(cells)
        if any(k in joined for k in ('产品名称', '险种名称', '险种', '保险名称')) and any(
            k in joined for k in ('保费', '保额', '承保公司', '保险公司', '类别')
        ):
            header_idx = idx
            for c_i, c_txt in enumerate(cells):
                if any(k in c_txt for k in ('产品名称', '险种名称', '险种', '保险名称')):
                    col_map.setdefault('product_name', c_i)
                elif any(k in c_txt for k in ('类别', '类型', '险类')):
                    col_map.setdefault('category', c_i)
                elif any(k in c_txt for k in ('承保公司', '保险公司', '保司')):
                    col_map.setdefault('insurer', c_i)
                elif any(k in c_txt for k in ('保单号', '合同号')):
                    col_map.setdefault('policy_no', c_i)
                elif any(k in c_txt for k in ('保额', '保险金额')):
                    col_map.setdefault('coverage_amount', c_i)
                elif any(k in c_txt for k in ('年缴保费', '年交保费', '保费', '年保费')):
                    col_map.setdefault('annual_premium', c_i)
                elif any(k in c_txt for k in ('缴费期', '交费期', '缴费年限')):
                    col_map.setdefault('payment_years', c_i)
                elif any(k in c_txt for k in ('投保时间', '生效日', '投保日期')):
                    col_map.setdefault('effective_date', c_i)
                elif any(k in c_txt for k in ('被保人', '被保险人', '成员')):
                    col_map.setdefault('member_name', c_i)
                elif any(k in c_txt for k in ('保障重点', '备注', '说明')):
                    col_map.setdefault('notes', c_i)
            break

    if header_idx >= 0 and 'product_name' in col_map:
        rows_parsed: list[dict[str, Any]] = []
        for ln in lines[header_idx + 1:]:
            if ln.startswith('###') or '|' not in ln:
                continue
            cells = [c.strip() for c in ln.split('|')]
            p_idx = col_map['product_name']
            if p_idx >= len(cells) or not cells[p_idx]:
                continue
            prod = cells[p_idx]
            if prod in ('合计', '总计', '产品名称', '险种名称'):
                continue
            cat_raw = cells[col_map['category']] if 'category' in col_map and col_map['category'] < len(cells) else ''
            insurer = cells[col_map['insurer']] if 'insurer' in col_map and col_map['insurer'] < len(cells) else ''
            pol_no = cells[col_map['policy_no']] if 'policy_no' in col_map and col_map['policy_no'] < len(cells) else ''
            cov = cells[col_map['coverage_amount']] if 'coverage_amount' in col_map and col_map['coverage_amount'] < len(cells) else ''
            prem = _parse_float_amount(cells[col_map['annual_premium']]) if 'annual_premium' in col_map and col_map['annual_premium'] < len(cells) else 0.0
            pay_y = cells[col_map['payment_years']] if 'payment_years' in col_map and col_map['payment_years'] < len(cells) else ''
            eff = _normalize_date_str(cells[col_map['effective_date']]) if 'effective_date' in col_map and col_map['effective_date'] < len(cells) else ''
            mem = cells[col_map['member_name']] if 'member_name' in col_map and col_map['member_name'] < len(cells) and cells[col_map['member_name']] else default_member_name
            note = cells[col_map['notes']] if 'notes' in col_map and col_map['notes'] < len(cells) else ''
            cat = _infer_policy_category(f'{cat_raw} {prod}')
            rows_parsed.append({
                'member_name': mem,
                'relation': relation_hint,
                'category': cat,
                'product_name': prod[:120],
                'insurer': insurer[:80],
                'policy_no': pol_no[:80],
                'coverage_amount': cov[:40],
                'annual_premium': prem,
                'payment_years': pay_y[:30],
                'effective_date': eff,
                'renewal_date': _compute_next_renewal_date(eff, cat) if eff else '',
                'status': '生效中',
                'notes': note[:300],
            })
        if rows_parsed:
            return rows_parsed

    # Case 2: Single electronic insurance policy PDF / document
    head = text[:8000]
    m_polno = re.search(r'(?:保险合同(?:编)?号|保单号码|保单号)\s*[：:]\s*([A-Za-z0-9\-]{6,32})', head)
    policy_no = m_polno.group(1).strip() if m_polno else ''
    if not policy_no:
        m_polno2 = re.search(r'(?<![0-9])(\d{15,24}|[A-Z]\d{8,14})(?![0-9])', head[:2500])
        policy_no = m_polno2.group(1).strip() if m_polno2 else ''

    m_ins = re.search(r'([\u4e00-\u9fff]{2,18}(?:人寿|健康|财产|联合|平安|太保|太平洋|泰康|新华|人保|友邦|弘康|信泰|同方全球|众安)[\u4e00-\u9fff]{0,10}保险(?:股份)?有限公司|中国人民健康保险[^\s，。]{0,8})', head)
    insurer = m_ins.group(1).strip() if m_ins else ''
    if not insurer:
        m_ins2 = re.search(
            r'([\u4e00-\u9fff]{2,10}(?:人寿|健康|财产|养老|财险|寿险|联合|平安|太保|太平洋|泰康|新华|人保|友邦|弘康|信泰|同方全球|众安)[\u4e00-\u9fff]{0,6}保险(?:股份)?(?:有限公司)?)',
            f'{head[:3000]}\n{file_name}',
        )
        insurer = m_ins2.group(1).strip() if m_ins2 else ''

    m_mem = re.search(r'被\s*保\s*险\s*人(?:姓名)?\s*[：:]\s*([\u4e00-\u9fff]{2,6})', head)
    member_name = m_mem.group(1).strip() if m_mem else default_member_name

    m_prod = re.search(r'(?:保\s*险\s*品\s*种|险种名称|产品名称|保险名称)\s*[：:]\s*([^\n]{3,60})', head)
    product_name = m_prod.group(1).strip() if m_prod else ''
    if not product_name:
        m_prod2 = re.search(r'1\s+([\u4e00-\u9fffA-Za-z0-9（()）·\-]{4,45}(?:保险|医疗|重疾|寿险|意外|年金))', head)
        if m_prod2:
            product_name = m_prod2.group(1).strip()
    if not product_name:
        product_name = PurePosixPath(file_name).stem

    m_eff = re.search(r'(?:合同生效日(?:期)?|保险期间自|生效日期)\s*[：:]?\s*(20\d{2}[年\-/.]\d{1,2}[月\-/.]\d{1,2})', head)
    eff_date = _normalize_date_str(m_eff.group(1)) if m_eff else _normalize_date_str(head[:1500])

    m_ren = re.search(
        r'(?:保险期间[^\n]{0,40}至|到期日(?:期)?|满期日(?:期)?|终止日(?:期)?|续保日(?:期)?|保险期满日)\s*[：:]?\s*(20\d{2}[年\-/.]\d{1,2}[月\-/.]\d{1,2})',
        head,
    )
    ren_date = _normalize_date_str(m_ren.group(1)) if m_ren else ''

    cat = _infer_policy_category(f'{file_name} {product_name} {head[:1000]}')
    coverage = _extract_coverage_from_policy_text(text, category=cat)
    m_prem = re.search(r'(?:保险费(?:合计|总计|小计)?|首期保险费|应交保费|实交保费|年交保费|总保费|保费)\s*[：:]?\s*(?:人民币|￥|¥)?\s*([\d,]+(?:\.\d{1,2})?)', head)
    premium = _parse_float_amount(m_prem.group(1)) if m_prem else 0.0
    m_pay = re.search(r'(?:交费期间|缴费年期|缴费期间)\s*[：:]?\s*([0-9一二三四五六七八九十]+年|一次缴清|趸交|终身)', head)
    pay_years = m_pay.group(1).strip() if m_pay else ''

    return [{
        'member_name': member_name[:40],
        'relation': relation_hint,
        'category': cat,
        'product_name': product_name[:120],
        'insurer': insurer[:80],
        'policy_no': policy_no[:80],
        'coverage_amount': coverage[:40],
        'annual_premium': premium,
        'payment_years': pay_years[:30],
        'effective_date': eff_date,
        'renewal_date': ren_date or (_compute_next_renewal_date(eff_date, cat) if eff_date else ''),
        'status': '生效中',
        'notes': f'自动解析自文件：{file_name}',
    }]


def extract_policies_from_document(
    app,
    db,
    *,
    file_name: str,
    extracted_text: str,
    default_member_name: str = '本人',
    relation_hint: str = '本人',
) -> list[dict[str, Any]]:
    """Extract 1 or more structured insurance policy dicts from a PDF/Excel/image document (LLM + deterministic fallback)."""
    fallback = _heuristic_extract_policies_from_text(
        file_name=file_name,
        extracted_text=extracted_text,
        default_member_name=default_member_name,
        relation_hint=relation_hint,
    )
    sample = _build_policy_llm_sample(extracted_text, max_chars=18000)
    if not sample or app is None or db is None:
        return fallback

    prompt = (
        f"请从以下保险文件「{file_name}」的正文中提取结构化家庭保单记录。\n"
        f"注意：\n"
        f"1. 如果这是一份《家庭保险明细表》/Excel 汇总表，可能包含多条保单，请逐条列出；"
        f"如果是一份电子保单合同 PDF，通常为 1 条主险保单（若有明确主险名优先取主险，附险可写入 notes）。\n"
        f"2. 默认被保人参考：{default_member_name}（关系：{relation_hint}；若正文中写有真实被保险人姓名如“马小娜”“周莹花”，优先使用正文中的真实姓名）。\n"
        f"3. 关于保额（coverage_amount）：对于百万医疗险/医疗险（如平安e生保、平安互联网长期医疗、好医保、蓝医保、长相安等），若首页基本保额写“详见保障计划/见责任表”或留空，务必从保障责任表/保险责任明细中提取最高年度保额或年度总给付限额（如“400万”、“200万”、“800万累计”），绝不要返回“详见保障计划”或留空！\n\n"
        f"【文件正文】\n{sample}\n\n"
        f"请只返回严格合法 JSON 对象（不要代码围栏）：\n"
        f'{{"policies": [{{"member_name": "被保人姓名", "relation": "本人|配偶|子女|父母|其他", '
        f'"category": "医疗险|重疾险|意外险|定期寿险|终身寿险|年金险|护理险|财产险|其他", '
        f'"product_name": "产品全称", "insurer": "保险公司名称", "policy_no": "保单号，无则空字符串", '
        f'"coverage_amount": "保额（如50万、200万、400万，医疗险请提取年度最高保额/总给付限额），无则空字符串", "annual_premium": 0, '
        f'"payment_years": "缴费期（如20年、30年、1年/年交），无则空字符串", '
        f'"effective_date": "YYYY-MM-DD，无则空字符串", "renewal_date": "YYYY-MM-DD，无则空字符串", '
        f'"status": "生效中|已满期|已退保|宽限期", "notes": "保障重点或附加险简要备注（不超过120字）"}}]}}'
    )
    llm_raw = call_crm_llm(
        app,
        db,
        system_prompt='你是精准的保险电子保单信息结构化提取专家。只输出合法 JSON，严格忠于文件原文，绝不编造保单号或保费数字。',
        user_prompt=prompt,
        max_tokens=1400,
        temperature=0.1,
        action_key='non_billable_crm_policy_extract',
    )
    parsed = extract_json_object(llm_raw)
    raw_list = parsed.get('policies') if isinstance(parsed, dict) else None
    if not isinstance(raw_list, list) or not raw_list:
        return fallback

    valid_cats = {'医疗险', '重疾险', '意外险', '定期寿险', '终身寿险', '年金险', '护理险', '财产险', '其他'}
    cleaned: list[dict[str, Any]] = []
    for item in raw_list[:20]:
        if not isinstance(item, dict):
            continue
        prod = str(item.get('product_name') or '').strip()
        if not prod:
            continue
        cat = str(item.get('category') or '').strip()
        prod_cat = _infer_policy_category(prod)
        if cat not in valid_cats:
            cat = _infer_policy_category(f'{cat} {prod}')
        elif prod_cat != '其他' and prod_cat != cat and any(
            kw in prod for kw in ('医疗保险', '百万医疗', '长期医疗', '好医保', '蓝医保', '意外伤害', '意外险', '定期寿险', '终身寿险', '年金保险', '重大疾病')
        ):
            cat = prod_cat
        eff = _normalize_date_str(str(item.get('effective_date') or ''))
        ren = _normalize_date_str(str(item.get('renewal_date') or ''))
        if not ren and eff:
            ren = _compute_next_renewal_date(eff, cat)
        raw_cov = str(item.get('coverage_amount') or '').strip()
        if _is_placeholder_coverage(raw_cov):
            raw_cov = ''
        cleaned.append({
            'member_name': (str(item.get('member_name') or '').strip() or default_member_name)[:40],
            'relation': (str(item.get('relation') or '').strip() or relation_hint)[:20],
            'category': cat,
            'product_name': prod[:120],
            'insurer': str(item.get('insurer') or '').strip()[:80],
            'policy_no': str(item.get('policy_no') or '').strip()[:80],
            'coverage_amount': raw_cov[:40],
            'annual_premium': _parse_float_amount(item.get('annual_premium')),
            'payment_years': str(item.get('payment_years') or '').strip()[:30],
            'effective_date': eff,
            'renewal_date': ren,
            'status': str(item.get('status') or '生效中').strip()[:20] or '生效中',
            'notes': str(item.get('notes') or f'自动解析自：{file_name}').strip()[:500],
        })
    # Backfill any missing fields on single-policy LLM extraction from deterministic full-text parser (e.g. Page 2-5 coverage!)
    if len(cleaned) == 1 and fallback:
        fb = fallback[0]
        c0 = cleaned[0]
        for fk in ('insurer', 'policy_no', 'coverage_amount', 'payment_years', 'effective_date', 'renewal_date'):
            if not str(c0.get(fk) or '').strip() and str(fb.get(fk) or '').strip():
                c0[fk] = fb[fk]
        if not c0.get('coverage_amount'):
            c0['coverage_amount'] = _extract_coverage_from_policy_text(extracted_text, category=c0.get('category') or '')[:40]
        if _parse_float_amount(c0.get('annual_premium')) <= 0 and _parse_float_amount(fb.get('annual_premium')) > 0:
            c0['annual_premium'] = fb['annual_premium']
    elif cleaned:
        for c_it in cleaned:
            if not c_it.get('coverage_amount') and len(cleaned) == 1:
                c_it['coverage_amount'] = _extract_coverage_from_policy_text(extracted_text, category=c_it.get('category') or '')[:40]
    return cleaned or fallback


def _ensure_family_member_on_customer(db, cust: Record, *, member_name: str, relation: str) -> str | None:
    """Ensure a family member exists in `cust.payload['family_members']` and return their member_id."""
    cp = dict(cust.payload or {})
    members = list(cp.get('family_members') or [])
    rel = (relation or '本人').strip()
    mname = (member_name or cp.get('name') or '本人').strip()
    for m in members:
        if rel == '本人' and str(m.get('relation') or '') == '本人':
            return m.get('id')
        if mname and str(m.get('name') or '').strip() == mname:
            return m.get('id')
        if rel != '本人' and str(m.get('relation') or '') == rel and mname in (rel, ''):
            return m.get('id')
    new_id = uid()
    members.append({
        'id': new_id,
        'name': mname[:40],
        'relation': rel[:20],
        'age': '',
        'occupation': '',
        'health_notes': '',
    })
    cp['family_members'] = members
    cust.payload = cp
    cust.updated_at = now()
    db.flush()
    return new_id


def _normalize_prod_key(name: str) -> str:
    return re.sub(r'[\s\-·•（）()\[\]【】_]+', '', str(name or '')).lower()


def upsert_auto_policy_record(
    db,
    user,
    cust: Record,
    *,
    policy_data: dict[str, Any],
    source_sha256: str,
    file_id: str | None,
    file_name: str,
    source_zip_name: str = '',
    visible_crm_fn,
) -> tuple[Record, bool]:
    """Create or merge an extracted `crm_policy` record idempotently. Returns `(record, created)`."""
    existing_policies = [
        r for r in visible_crm_fn(db, user, 'crm_policy')
        if (r.payload or {}).get('customer_id') == cust.id
    ]
    new_pol_no = str(policy_data.get('policy_no') or '').strip().lower()
    new_prod_key = _normalize_prod_key(policy_data.get('product_name') or '')
    new_cat = str(policy_data.get('category') or '').strip()
    new_prem = _parse_float_amount(policy_data.get('annual_premium'))
    new_ins_key = _normalize_prod_key(policy_data.get('insurer') or '')

    matched: Record | None = None
    for row in existing_policies:
        ep = row.payload or {}
        ep_pol_no = str(ep.get('policy_no') or '').strip().lower()
        ep_prod_key = _normalize_prod_key(ep.get('product_name') or '')
        if new_pol_no and ep_pol_no and new_pol_no == ep_pol_no:
            matched = row
            break
        if ep.get('source_sha256') == source_sha256 and ep_prod_key == new_prod_key:
            matched = row
            break
        if new_prod_key and ep_prod_key and (new_prod_key == ep_prod_key or (len(new_prod_key) >= 4 and (new_prod_key in ep_prod_key or ep_prod_key in new_prod_key))):
            matched = row
            break
        # Same insurer + same category + nearly identical premium or same effective_date -> same policy from PDF vs Excel schedule
        ep_ins_key = _normalize_prod_key(ep.get('insurer') or '')
        if (
            new_cat
            and new_cat == str(ep.get('category') or '')
            and new_ins_key
            and ep_ins_key
            and (new_ins_key[:4] == ep_ins_key[:4])
            and (
                (new_prem > 0 and abs(new_prem - _parse_float_amount(ep.get('annual_premium'))) < 5.0)
                or (policy_data.get('effective_date') and policy_data.get('effective_date') == ep.get('effective_date'))
            )
        ):
            matched = row
            break

    member_id = _ensure_family_member_on_customer(
        db,
        cust,
        member_name=str(policy_data.get('member_name') or (cust.payload or {}).get('name') or '本人'),
        relation=str(policy_data.get('relation') or '本人'),
    )
    if matched is not None:
        mp = dict(matched.payload or {})
        # Enrich any missing fields without clobbering richer existing data
        for field in ('insurer', 'policy_no', 'coverage_amount', 'payment_years', 'effective_date', 'renewal_date'):
            if not mp.get(field) and policy_data.get(field):
                mp[field] = policy_data[field]
        if not _parse_float_amount(mp.get('annual_premium')) and new_prem > 0:
            mp['annual_premium'] = new_prem
        if file_id and (not mp.get('file_id') or str(file_name).lower().endswith('.pdf')):
            mp['file_id'] = file_id
            mp['file_name'] = file_name
        if policy_data.get('notes') and policy_data['notes'] not in str(mp.get('notes') or ''):
            prev_n = str(mp.get('notes') or '').strip()
            mp['notes'] = (f'{prev_n}；{policy_data["notes"]}' if prev_n else policy_data['notes'])[:1000]
        matched.payload = mp
        matched.updated_at = now()
        db.flush()
        return matched, False

    row = Record(
        kind='crm_policy',
        ip_id=None,
        owner_id=user.id,
        payload={
            'customer_id': cust.id,
            'member_id': member_id,
            'member_name': str(policy_data.get('member_name') or (cust.payload or {}).get('name') or '本人')[:40],
            'relation': str(policy_data.get('relation') or '本人')[:20],
            'category': new_cat or '其他',
            'product_name': str(policy_data.get('product_name') or PurePosixPath(file_name).stem)[:120],
            'insurer': str(policy_data.get('insurer') or '')[:80],
            'policy_no': str(policy_data.get('policy_no') or '')[:80],
            'coverage_amount': str(policy_data.get('coverage_amount') or '')[:40],
            'annual_premium': new_prem,
            'payment_years': str(policy_data.get('payment_years') or '')[:30],
            'effective_date': policy_data.get('effective_date') or None,
            'renewal_date': policy_data.get('renewal_date') or None,
            'status': str(policy_data.get('status') or '生效中')[:20],
            'notes': (
                str(policy_data.get('notes') or '').strip()
                + (f'（解压自 {source_zip_name}）' if source_zip_name and source_zip_name not in str(policy_data.get('notes') or '') else '')
            )[:1000],
            'file_id': file_id,
            'file_name': file_name[:120],
            'source_sha256': source_sha256,
            'source_zip_name': source_zip_name[:120],
            'auto_extracted': True,
        },
    )
    db.add(row)
    db.flush()
    return row, True


def sync_family_member_real_name(
    db,
    cust: Record,
    *,
    member_id: str | None,
    current_member_name: str,
    relation: str,
    examinee_name: str,
) -> tuple[str, str, str | None]:
    """Replace generic kin member names (e.g. `母亲` / `妈妈` / `父亲` / `本人`) on `cust.payload['family_members']`
    with the examinee's real person name from the checkup report, preserving old kin aliases for KB doc linking.
    Returns `(effective_member_name, effective_relation, matched_member_id)`.
    """
    from .medical_pdf import is_generic_member_name, validate_examinee_name

    real_nm = validate_examinee_name(examinee_name)
    cur_nm = str(current_member_name or '').strip()
    rel = str(relation or '本人').strip()
    cp = dict(cust.payload or {})
    members = [dict(m) for m in (cp.get('family_members') or []) if isinstance(m, dict)]

    matched_idx = -1
    for idx, m in enumerate(members):
        if member_id and m.get('id') == member_id:
            matched_idx = idx
            break
    if matched_idx < 0:
        for idx, m in enumerate(members):
            m_nm = str(m.get('name') or '').strip()
            m_rel = str(m.get('relation') or '').strip()
            m_aliases = [str(a).strip() for a in (m.get('alias_names') or []) if str(a).strip()]
            if real_nm and (m_nm == real_nm or real_nm in m_aliases):
                matched_idx = idx
                break
            if cur_nm and (m_nm == cur_nm or cur_nm in m_aliases):
                matched_idx = idx
                break
            if rel == '本人' and m_rel == '本人':
                matched_idx = idx
                break
            if rel in ('母亲', '父亲', '配偶', '岳母', '岳父') and m_rel == rel:
                same_rel_cnt = sum(1 for om in members if str(om.get('relation') or '').strip() == rel)
                if same_rel_cnt == 1:
                    matched_idx = idx
                    break

    if matched_idx >= 0:
        m = members[matched_idx]
        old_nm = str(m.get('name') or '').strip()
        old_rel = str(m.get('relation') or rel or '家人').strip()
        eff_rel = old_rel
        if old_rel in ('父母', '家人', '其他', ''):
            if any(k in f'{old_nm} {cur_nm} {rel}' for k in ('母', '妈')):
                eff_rel = '母亲'
            elif any(k in f'{old_nm} {cur_nm} {rel}' for k in ('父', '爸')):
                eff_rel = '父亲'
            elif any(k in f'{old_nm} {cur_nm} {rel}' for k in ('老公', '老婆', '丈夫', '妻子', '配偶')):
                eff_rel = '配偶'

        changed = False
        if eff_rel != old_rel:
            m['relation'] = eff_rel
            changed = True

        eff_nm = old_nm or cur_nm or eff_rel
        if real_nm and (is_generic_member_name(old_nm) or (eff_rel == '本人' and old_nm == str(cp.get('wechat_name') or '').strip())):
            aliases = [str(a).strip() for a in (m.get('alias_names') or []) if str(a).strip()]
            for cand_alias in (old_nm, cur_nm):
                if cand_alias and cand_alias != real_nm and cand_alias not in aliases:
                    aliases.append(cand_alias)
            if aliases != list(m.get('alias_names') or []):
                m['alias_names'] = aliases
                changed = True
            if old_nm != real_nm:
                m['name'] = real_nm[:40]
                changed = True
            eff_nm = real_nm
        elif real_nm and is_generic_member_name(eff_nm):
            eff_nm = real_nm

        if changed:
            members[matched_idx] = m
            cp['family_members'] = members
            cust.payload = cp
            cust.updated_at = now()
            db.flush()
        return eff_nm, eff_rel, str(m.get('id') or '')

    eff_nm = real_nm if (real_nm and is_generic_member_name(cur_nm)) else (cur_nm or real_nm or rel)
    return eff_nm, rel, member_id


def _sync_member_health_notes(
    db,
    cust: Record,
    *,
    member_id: str | None,
    member_name: str,
    relation: str,
    abnormal_items: list[dict[str, Any]] | None,
    report_date: str,
) -> None:
    """Auto-populate family member `health_notes` from parsed medical abnormalities without overwriting manual notes."""
    items = [it for it in (abnormal_items or []) if isinstance(it, dict) and str(it.get('item') or '').strip()]
    if not items:
        return
    high = [str(it['item']).strip() for it in items if str(it.get('severity') or '') == '高关注']
    other = [str(it['item']).strip() for it in items if str(it.get('severity') or '') != '高关注']
    parts: list[str] = []
    if high:
        parts.append('高关注：' + '、'.join(dict.fromkeys(high))[:80])
    if other:
        parts.append('关注项：' + '、'.join(dict.fromkeys(other))[:80])
    if not parts:
        return
    auto_note = f'{"；".join(parts)}（{report_date or business_today()} 体检自动归类）'

    cp = dict(cust.payload or {})
    members = list(cp.get('family_members') or [])
    changed = False
    for m in members:
        matched = (
            (member_id and m.get('id') == member_id)
            or (relation == '本人' and str(m.get('relation') or '') == '本人')
            or (member_name and str(m.get('name') or '').strip() == member_name)
        )
        if not matched:
            continue
        cur = str(m.get('health_notes') or '').strip()
        if not cur or '体检自动归类' in cur or cur.startswith(('高关注：', '关注项：')):
            if cur != auto_note:
                m['health_notes'] = auto_note[:200]
                changed = True
        break
    if changed:
        cp['family_members'] = members
        cust.payload = cp
        cust.updated_at = now()
        db.flush()


def upsert_auto_medical_report_record(
    app,
    db,
    user,
    cust: Record,
    *,
    source_key: str,
    title: str,
    member_name: str,
    relation: str,
    report_date: str,
    combined_text: str,
    file_id: str | None,
    file_name: str,
    kb_doc_id: str | None = None,
    source_files: list[dict[str, Any]] | None = None,
    source_zip_name: str = '',
    visible_crm_fn,
) -> tuple[Record, bool]:
    """Create or reuse an auto-summarized `crm_medical_report` record idempotently."""
    existing = [
        r for r in visible_crm_fn(db, user, 'crm_medical_report')
        if (r.payload or {}).get('customer_id') == cust.id
    ]
    for row in existing:
        ep = dict(row.payload or {})
        if ep.get('source_key') == source_key or (file_id and ep.get('file_id') == file_id and ep.get('title') == title):
            # Backfill attached source_files list & member health_notes on existing records cleanly
            changed = False
            if source_files and not ep.get('source_files'):
                ep['source_files'] = source_files[:50]
                changed = True
            if changed:
                row.payload = ep
                row.updated_at = now()
                db.flush()
            _sync_member_health_notes(
                db,
                cust,
                member_id=ep.get('member_id'),
                member_name=str(ep.get('member_name') or member_name or '本人'),
                relation=str(ep.get('relation') or relation or '本人'),
                abnormal_items=ep.get('abnormal_items') or [],
                report_date=str(ep.get('report_date') or report_date or ''),
            )
            return row, False

    cp = cust.payload or {}
    cust_disp = str(cp.get('name') or cp.get('wechat_name') or '客户')
    resolved_member = (member_name or cp.get('name') or '本人').strip()
    resolved_relation = (relation or '本人').strip()
    member_id = _ensure_family_member_on_customer(db, cust, member_name=resolved_member, relation=resolved_relation)

    # Merge into the same family member's single unified timeline record if one already exists
    same_member_rows = [
        row for row in existing
        if is_same_family_member_report(
            row.payload or {},
            member_id=member_id,
            member_name=resolved_member,
            relation=resolved_relation,
            customer_name=cust_disp,
        )
    ]
    prev_summary = str((same_member_rows[0].payload or {}).get('ai_summary') or '') if same_member_rows else ''
    member_hist = [dict(r.payload or {}) for r in same_member_rows]

    clean_text = (combined_text or '').strip() or f'已自动归档体检/医疗资料：{file_name}'
    eff_date = _normalize_date_str(report_date) or business_today()
    src_file_list = [str(sf.get('file_name') or '').strip() for sf in (source_files or []) if isinstance(sf, dict) and sf.get('file_name')]
    if not src_file_list and file_name:
        src_file_list = [file_name]

    merged_fids: list[str] = []
    merged_fnames: list[str] = []
    merged_src_files: list[dict[str, Any]] = []
    hist_blocks: list[str] = []
    for pr in sorted(same_member_rows, key=lambda x: (str((x.payload or {}).get('report_date') or ''), x.created_at or '')):
        pp = pr.payload or {}
        p_dt = str(pp.get('report_date') or eff_date)
        for fid in (pp.get('file_ids') or ([pp['file_id']] if pp.get('file_id') else [])):
            if fid and str(fid) not in merged_fids:
                merged_fids.append(str(fid))
        p_fns = list(pp.get('file_names') or ([pp['file_name']] if pp.get('file_name') else []))
        for fn in p_fns:
            if fn and str(fn) not in merged_fnames:
                merged_fnames.append(str(fn))
        for sf in (pp.get('source_files') or []):
            if isinstance(sf, dict) and sf not in merged_src_files:
                merged_src_files.append(sf)
        p_raw = str(pp.get('raw_text') or '').strip()
        if p_raw:
            if p_raw.startswith('--- 检查记录（'):
                hist_blocks.append(p_raw)
            else:
                p_src = '、'.join(str(x) for x in p_fns[:2] if x) or f'{p_dt} 历史报告'
                hist_blocks.append(f'--- 检查记录（{p_dt}｜{p_src}）---\n{p_raw}')

    if file_id and file_id not in merged_fids:
        merged_fids.append(file_id)
    for sf in (source_files or []):
        if isinstance(sf, dict):
            sf_fid = str(sf.get('file_id') or '').strip()
            if sf_fid and sf_fid not in merged_fids:
                merged_fids.append(sf_fid)
            if sf not in merged_src_files:
                merged_src_files.append(sf)
    for fn in src_file_list:
        if fn and fn not in merged_fnames:
            merged_fnames.append(fn)

    tagged_new = f"--- 检查记录（{eff_date}｜{'、'.join(src_file_list[:2]) or file_name or eff_date}）---\n{clean_text}"
    full_raw = '\n\n'.join([*hist_blocks, tagged_new]).strip()

    ai_res = summarize_medical_report(
        app,
        db,
        customer_name=cust_disp,
        member_name=resolved_member,
        relation=resolved_relation,
        report_date=eff_date,
        report_text=full_raw,
        previous_summary=prev_summary,
        source_files=merged_fnames or src_file_list,
        source_file_entries=merged_src_files,
        history_entries=member_hist[:8],
    )

    eff_examinee = str(ai_res.get('examinee_name') or '').strip()
    resolved_member, resolved_relation, synced_mid = sync_family_member_real_name(
        db,
        cust,
        member_id=member_id,
        current_member_name=str(ai_res.get('member_name') or resolved_member),
        relation=resolved_relation,
        examinee_name=eff_examinee,
    )
    if synced_mid:
        member_id = synced_mid

    analyzed_fids = [
        str(sf.get('file_id') or '').strip()
        for sf in merged_src_files
        if isinstance(sf, dict) and str(sf.get('file_id') or '').strip()
    ]
    for fid_extra in merged_fids:
        if fid_extra and fid_extra not in analyzed_fids:
            analyzed_fids.append(fid_extra)

    std_headline = str((ai_res.get('timeline_data') or {}).get('headline') or title)[:120]
    if same_member_rows:
        row = same_member_rows[0]
        old_p = dict(row.payload or {})
        prev_ver = sum(max(1, int((r.payload or {}).get('updated_count') or 1)) for r in same_member_rows)
        row.payload = {
            **old_p,
            'customer_id': cust.id,
            'member_id': member_id,
            'member_name': resolved_member[:40],
            'examinee_name': eff_examinee or old_p.get('examinee_name') or '',
            'relation': resolved_relation[:20],
            'report_date': max(str(old_p.get('report_date') or ''), eff_date),
            'title': std_headline,
            'raw_text': full_raw[:180000],
            'file_id': file_id or old_p.get('file_id'),
            'file_name': (file_name or str(old_p.get('file_name') or ''))[:120],
            'file_ids': merged_fids,
            'file_names': merged_fnames,
            'source_files': merged_src_files[:50],
            'analyzed_file_ids': analyzed_fids,
            'analyzed_files_count': len(analyzed_fids),
            'total_source_files_count': max(len(merged_src_files), len(analyzed_fids)),
            'timeline_data': ai_res.get('timeline_data'),
            'ai_summary': ai_res['ai_summary'],
            'abnormal_items': ai_res['abnormal_items'],
            'underwriting_notes': ai_res['underwriting_notes'],
            'follow_up_checks': ai_res['follow_up_checks'],
            'ai_mode': ai_res['ai_mode'],
            'kb_doc_id': kb_doc_id or old_p.get('kb_doc_id'),
            'updated_count': prev_ver + 1,
            'source_key': source_key,
            'source_zip_name': (source_zip_name or str(old_p.get('source_zip_name') or ''))[:120],
            'auto_extracted': True,
        }
        row.updated_at = now()
        for dup_r in same_member_rows[1:]:
            mark_deleted(dup_r, user.id)
        db.flush()
    else:
        row = Record(
            kind='crm_medical_report',
            ip_id=None,
            owner_id=user.id,
            payload={
                'customer_id': cust.id,
                'member_id': member_id,
                'member_name': resolved_member[:40],
                'examinee_name': eff_examinee,
                'relation': resolved_relation[:20],
                'report_date': eff_date,
                'title': std_headline,
                'raw_text': full_raw[:180000],
                'file_id': file_id,
                'file_name': file_name[:120],
                'file_ids': merged_fids,
                'file_names': merged_fnames,
                'source_files': merged_src_files[:50],
                'analyzed_file_ids': analyzed_fids,
                'analyzed_files_count': len(analyzed_fids),
                'total_source_files_count': max(len(merged_src_files), len(analyzed_fids)),
                'timeline_data': ai_res.get('timeline_data'),
                'ai_summary': ai_res['ai_summary'],
                'abnormal_items': ai_res['abnormal_items'],
                'underwriting_notes': ai_res['underwriting_notes'],
                'follow_up_checks': ai_res['follow_up_checks'],
                'ai_mode': ai_res['ai_mode'],
                'kb_doc_id': kb_doc_id,
                'updated_count': 1,
                'source_key': source_key,
                'source_zip_name': source_zip_name[:120],
                'auto_extracted': True,
            },
        )
        db.add(row)
        db.flush()
    _sync_member_health_notes(
        db,
        cust,
        member_id=member_id,
        member_name=resolved_member,
        relation=resolved_relation,
        abnormal_items=ai_res.get('abnormal_items') or [],
        report_date=eff_date,
    )
    return row, True


def upsert_auto_proposal_record(
    db,
    user,
    cust: Record,
    *,
    source_sha256: str,
    title: str,
    content_md: str,
    file_id: str | None,
    file_name: str,
    file_bytes: int,
    kb_doc_id: str | None,
    source_zip_name: str = '',
    visible_crm_fn,
) -> tuple[Record, bool]:
    """Create or reuse an auto-imported `crm_proposal` record idempotently."""
    for row in visible_crm_fn(db, user, 'crm_proposal'):
        ep = row.payload or {}
        if ep.get('customer_id') == cust.id and (
            ep.get('source_sha256') == source_sha256 or (file_id and ep.get('file_id') == file_id)
        ):
            return row, False

    row = Record(
        kind='crm_proposal',
        ip_id=None,
        owner_id=user.id,
        payload={
            'customer_id': cust.id,
            'title': title[:120],
            'proposal_type': 'uploaded_file',
            'demand_notes': f'自动解析归入自：{source_zip_name or file_name}'[:200],
            'recommended_products': [],
            'content_md': (content_md or '')[:12000],
            'product_kb_ids': [],
            'matched_kb_titles': [],
            'file_id': file_id,
            'file_name': file_name[:120],
            'file_bytes': int(file_bytes or 0),
            'kb_doc_id': kb_doc_id,
            'source_sha256': source_sha256,
            'source_zip_name': source_zip_name[:120],
            'auto_extracted': True,
        },
    )
    db.add(row)
    cp = dict(cust.payload or {})
    cp['has_proposal'] = True
    cust.payload = cp
    cust.updated_at = now()
    db.flush()
    return row, True


def _classify_unpacked_entry(
    *,
    inner_path: str,
    file_name: str,
    extracted_text: str,
    parent_category: str,
    parent_zip_name: str,
    context_note: str,
) -> tuple[str, str]:
    """Classify an inner file from a ZIP, respecting its own business signal first and inheriting strong ZIP category."""
    ext = PurePosixPath(file_name).suffix.lower()
    # Evaluate business semantics even for images inside ZIPs (e.g., `20-12-10病理1.jpg` -> `medical`!)
    cat_key, cat_label = classify_customer_exchange_file(
        file_name,
        crm_doc_type='wechat_file',
        media_kind='file',
        rel_path=inner_path,
        extracted_text=extracted_text,
        context_note=f'{inner_path} {context_note}',
    )
    if cat_key in _STRONG_BUSINESS_CATEGORIES:
        return cat_key, cat_label
    if parent_category in _STRONG_BUSINESS_CATEGORIES:
        return parent_category, EXCHANGE_FILE_CATEGORY_MAP[parent_category]
    if ext in MEDIA_IMAGE_EXTENSIONS:
        return 'image', EXCHANGE_FILE_CATEGORY_MAP['image']
    return cat_key, cat_label


def stamp_kb_doc_member_context(db, kb_doc_id: str | None, *, member_name: str, relation: str) -> None:
    """Stamp `受检成员：<member_name>（<relation>）` onto an archived medical KB doc so member filters always match."""
    if not kb_doc_id or not member_name:
        return
    row = db.get(Record, str(kb_doc_id))
    if not row or getattr(row, 'deleted_at', None):
        return
    p = dict(row.payload or {})
    tag = f'受检成员：{member_name}（{relation or "本人"}）'
    old_ctx = str(p.get('context_note') or '').strip()
    if member_name not in old_ctx:
        p['context_note'] = (f'{tag}；{old_ctx}' if old_ctx else tag)[:200]
        row.payload = p
        row.updated_at = now()


def batch_dispatch_medical_files_to_crm(
    app,
    db,
    user,
    cust: Record,
    *,
    medical_items: list[dict[str, Any]],
    visible_crm_fn,
) -> int:
    """Group multiple archived medical files/images by resolved family member and create/update 1 comprehensive
    longitudinal timeline summary per member (instead of N redundant single-file LLM calls).
    """
    if not medical_items:
        return 0
    cp = cust.payload or {}
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for item in medical_items:
        fname = str(item.get('file_name') or '体检报告')
        rel_p = str(item.get('rel_path') or fname)
        ex_txt = str(item.get('extracted_text') or '')
        ctx_n = str(item.get('context_note') or '')
        m_name, m_rel, m_id = resolve_member_hint_for_file(
            cust,
            rel_path=rel_p,
            file_name=fname,
            extracted_text=ex_txt,
            context_note=ctx_n,
        )
        stamp_kb_doc_member_context(db, item.get('kb_doc_id'), member_name=m_name, relation=m_rel)
        gkey = (m_id or '', m_rel, m_name)
        groups.setdefault(gkey, []).append({**item, '_m_name': m_name, '_m_rel': m_rel, '_m_id': m_id})

    created_count = 0
    for (_, rel_hint, mem_name), items in groups.items():
        items.sort(key=lambda x: str(x.get('rel_path') or x.get('file_name') or ''))
        default_member = mem_name or (str(cp.get('name') or '本人') if rel_hint == '本人' else rel_hint)
        sections: list[str] = []
        detected_dates: list[str] = []
        shas: list[str] = []
        attached_files: list[dict[str, Any]] = []
        for idx_it, it in enumerate(items, start=1):
            fmeta = it.get('file_meta') or {}
            fname = str(it.get('file_name') or '体检报告')
            rel_p = str(it.get('rel_path') or fname)
            ex_txt = str(it.get('extracted_text') or '').strip()
            dt = _normalize_date_str(fname) or _normalize_date_str(ex_txt[:300]) or _normalize_date_str(str(it.get('sent_at') or ''))
            if dt:
                detected_dates.append(dt)
            sha = str(fmeta.get('sha256') or hashlib.sha256(fname.encode('utf-8')).hexdigest())
            shas.append(sha)
            if len(items) == 1:
                sections.append(ex_txt or f'已自动归档体检/医疗资料：{fname}')
            else:
                sections.append(
                    f"### 第 {idx_it}/{len(items)} 份原件：{fname}\n{ex_txt[:36000]}"
                    if ex_txt
                    else f"### 第 {idx_it}/{len(items)} 份原件：{fname}\n（图片/附件已归档，文字较少）"
                )
            attached_files.append({
                'file_id': fmeta.get('file_id'),
                'file_name': fname,
                'inner_path': rel_p,
                'kb_doc_id': it.get('kb_doc_id'),
                'media_kind': 'image' if PurePosixPath(fname).suffix.lower() in MEDIA_IMAGE_EXTENSIONS else 'file',
            })
        newest_date = max(detected_dates) if detected_dates else business_today()
        batch_sha = shas[0] if len(shas) == 1 else hashlib.sha256('|'.join(sorted(shas)).encode('utf-8')).hexdigest()[:24]
        src_key = f'file:{batch_sha}' if len(items) == 1 else f'batch:{batch_sha}:{rel_hint}:{default_member}'
        primary_fname = str(items[0].get('file_name') or '体检报告')
        primary_fid = (items[0].get('file_meta') or {}).get('file_id')
        med_title = (
            f'{default_member}体检/医疗报告（{PurePosixPath(primary_fname).stem}）'
            if len(items) == 1
            else f'{default_member}体检与医疗记录（共 {len(items)} 份）'
        )
        _, created = upsert_auto_medical_report_record(
            app,
            db,
            user,
            cust,
            source_key=src_key,
            title=med_title,
            member_name=default_member,
            relation=rel_hint,
            report_date=newest_date,
            combined_text='\n\n'.join(sections)[:180000],
            file_id=primary_fid,
            file_name=primary_fname,
            kb_doc_id=items[0].get('kb_doc_id'),
            source_files=attached_files,
            visible_crm_fn=visible_crm_fn,
        )
        if created:
            created_count += 1
    return created_count


def dispatch_single_file_to_crm_modules(
    app,
    db,
    user,
    cust: Record,
    *,
    file_name: str,
    file_category: str,
    extracted_text: str,
    file_meta: dict[str, Any] | None,
    kb_doc_id: str | None,
    sent_at: str = '',
    member_hint: str = '本人',
    relation_hint: str = '本人',
    rel_path_hint: str = '',
    context_note: str = '',
    source_zip_name: str = '',
    visible_crm_fn,
    upsert_customer_kb_doc_fn,
) -> dict[str, int]:
    """Dispatch a single classified non-ZIP customer file into `crm_policy`, `crm_medical_report`, or `crm_proposal`."""
    counts = {'policies': 0, 'medical_reports': 0, 'proposals': 0}
    if not file_meta:
        return counts
    sha = str(file_meta.get('sha256') or hashlib.sha256(file_name.encode('utf-8')).hexdigest())
    cp = cust.payload or {}
    if relation_hint == '本人' and member_hint in ('本人', '', str(cp.get('name') or '')):
        resolved_nm, resolved_rel, _ = resolve_member_hint_for_file(
            cust,
            rel_path=rel_path_hint or file_name,
            file_name=file_name,
            extracted_text=extracted_text,
            context_note=context_note,
        )
        default_member = resolved_nm or str(cp.get('name') or '本人')
        relation_hint = resolved_rel or '本人'
    else:
        default_member = str(cp.get('name') or '本人') if relation_hint == '本人' else member_hint

    if file_category == 'policy':
        policies = extract_policies_from_document(
            app,
            db,
            file_name=file_name,
            extracted_text=extracted_text,
            default_member_name=default_member,
            relation_hint=relation_hint,
        )
        # Hybrid PDF safety net for WorkBuddy/ZIP/KB synced policy PDFs missing coverage_amount
        if PurePosixPath(file_name.replace('\\', '/')).suffix.lower() == '.pdf' and (
            not policies or not str(policies[0].get('coverage_amount') or '').strip()
        ):
            try:
                fid = file_meta.get('file_id')
                f_row = db.get(Record, fid) if fid else None
                if f_row and f_row.kind == 'crm_file':
                    fp_disk = dict(f_row.payload or {})
                    folder = Path(app.state.data_dir) / 'crm-files'
                    disk_p = folder / str(fp_disk.get('disk_name') or '')
                    storage = getattr(app.state, 'storage', None)
                    pdf_raw = storage.read_bytes(fp_disk, disk_p, db=db) if storage is not None else (disk_p.read_bytes() if disk_p.is_file() else None)
                    if pdf_raw:
                        from .service import cache_crm_file_extraction
                        policies, _ = supplement_policy_pdf_with_vision(
                            app,
                            db,
                            file_name=file_name,
                            raw_bytes=pdf_raw,
                            file_id=fid,
                            current_text=extracted_text,
                            parsed_items=policies,
                            default_member_name=default_member,
                            relation_hint=relation_hint,
                            cache_fn=cache_crm_file_extraction,
                        )
            except Exception:
                pass
        for pol in policies:
            _, created = upsert_auto_policy_record(
                db,
                user,
                cust,
                policy_data=pol,
                source_sha256=sha,
                file_id=file_meta.get('file_id'),
                file_name=file_name,
                source_zip_name=source_zip_name,
                visible_crm_fn=visible_crm_fn,
            )
            if created:
                counts['policies'] += 1

    elif file_category == 'medical':
        stamp_kb_doc_member_context(db, kb_doc_id, member_name=default_member, relation=relation_hint)
        med_date = _normalize_date_str(file_name) or _normalize_date_str(extracted_text[:300]) or _normalize_date_str(sent_at) or business_today()
        _, created = upsert_auto_medical_report_record(
            app,
            db,
            user,
            cust,
            source_key=f'file:{sha}',
            title=f'{default_member}体检/医疗报告（{PurePosixPath(file_name).stem}）',
            member_name=default_member,
            relation=relation_hint,
            report_date=med_date,
            combined_text=extracted_text,
            file_id=file_meta.get('file_id'),
            file_name=file_name,
            kb_doc_id=kb_doc_id,
            source_files=[{
                'file_id': file_meta.get('file_id'),
                'file_name': file_name,
                'inner_path': rel_path_hint or file_name,
                'kb_doc_id': kb_doc_id,
                'media_kind': 'image' if PurePosixPath(file_name).suffix.lower() in MEDIA_IMAGE_EXTENSIONS else 'file',
            }],
            source_zip_name=source_zip_name,
            visible_crm_fn=visible_crm_fn,
        )
        if created:
            counts['medical_reports'] += 1

    elif file_category == 'proposal':
        _, created = upsert_auto_proposal_record(
            db,
            user,
            cust,
            source_sha256=sha,
            title=PurePosixPath(file_name).stem or file_name,
            content_md=extracted_text,
            file_id=file_meta.get('file_id'),
            file_name=file_name,
            file_bytes=int(file_meta.get('bytes') or 0),
            kb_doc_id=kb_doc_id,
            source_zip_name=source_zip_name,
            visible_crm_fn=visible_crm_fn,
        )
        if created:
            counts['proposals'] += 1

    return counts


def unpack_and_dispatch_zip_archive(
    app,
    db,
    user,
    cust: Record,
    *,
    zip_name: str,
    zip_bytes: bytes,
    zip_file_meta: dict[str, Any] | None,
    parent_category: str,
    sender_role: str = 'customer',
    sender_label: str = '客户发送',
    sent_at: str = '',
    context_note: str = '',
    allowed_exts: set[str],
    save_binary_fn,
    cache_extract_fn,
    archive_media_fn,
    visible_crm_fn,
    upsert_customer_kb_doc_fn,
) -> dict[str, Any]:
    """Unpack a customer ZIP archive, individually archive & categorize every inner file into KB,
    and dispatch policies / medical reports / proposals into the corresponding Customer 360 modules!
    """
    summary: dict[str, Any] = {
        'unpacked_files': 0,
        'policies_created': 0,
        'medical_reports_created': 0,
        'proposals_created': 0,
        'categories': {},
        'inner_files': [],
        'combined_excerpt': '',
    }
    entries = unpack_zip_entries(zip_bytes, parent_zip_name=zip_name)
    if not entries:
        return summary

    summary['inner_files'] = [e['inner_path'] for e in entries[:50]]
    zip_sha = str((zip_file_meta or {}).get('sha256') or hashlib.sha256(zip_bytes).hexdigest())
    zip_stem = PurePosixPath(zip_name).stem
    cp = cust.payload or {}

    # Order PDFs/docs BEFORE summary spreadsheets so electronic policies get created first and spreadsheets enrich them!
    def _entry_order(e: dict[str, Any]) -> tuple[int, str]:
        ext = e['ext']
        if ext == '.pdf':
            return (0, e['inner_path'])
        if ext in ('.docx', '.doc', '.rtf', '.pptx'):
            return (1, e['inner_path'])
        if ext in IMAGE_EXTENSIONS:
            return (2, e['inner_path'])
        return (3, e['inner_path'])

    entries.sort(key=_entry_order)

    # Group unpacked medical files by `(relation, member_hint)` so 16 medical images in one ZIP
    # produce 1 comprehensive longitudinal medical report summary instead of 16 fragmented rows!
    medical_groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    ocr_images_budget = MAX_DISPATCH_ZIP_OCR_IMAGES
    has_local_ocr = bool(_probe_tesseract()[0])
    vision_fallback_budget = 8
    zip_excerpt_parts: list[str] = [
        f'压缩包内文件清单（共 {len(entries)} 个，已自动解压并分类入库）：',
        *[f'- {idx}. {e["inner_path"]}' for idx, e in enumerate(entries[:30], start=1)],
    ]

    for entry in entries:
        ext = entry['ext']
        if ext not in allowed_exts:
            continue
        inner_fname = entry['file_name']
        inner_path = entry['inner_path']
        inner_bytes = entry['raw_bytes']

        # Save binary (deduplicated by SHA-256 on `crm_file`)
        inner_meta = save_binary_fn(
            app,
            db,
            user,
            filename=inner_fname,
            raw=inner_bytes,
            customer_id=cust.id,
            category='wechat_zip_inner',
        )

        # Extract text / OCR (reusing SHA-256 cache if already extracted!)
        inner_text = ''
        extract_method = str(inner_meta.get('extract_method') or '').strip()
        if extract_method:
            inner_text = str(inner_meta.get('extracted_text') or '').strip()
        elif ext in EXTRACTABLE_FILE_EXTENSIONS:
            is_img_entry = ext in IMAGE_EXTENSIONS
            if not is_img_entry or ocr_images_budget > 0:
                if is_img_entry:
                    ocr_images_budget -= 1
                med_hint_hay = f'{zip_name} {inner_path} {context_note}'.lower()
                is_med_entry = bool(
                    parent_category == 'medical'
                    or any(
                        kw in med_hint_hay
                        for kw in ('体检', '病历', '医院', '化验', '检验', '报告', '检查', '门诊', '住院', '病理', '超声', 'b超', 'ct', 'mri')
                    )
                )
                use_vision = (not is_img_entry) or is_med_entry or (len(entries) <= 15) or (not has_local_ocr and vision_fallback_budget > 0)
                if is_img_entry and use_vision and not has_local_ocr and not is_med_entry:
                    vision_fallback_budget -= 1
                ex_res = extract_attachment_text(
                    app,
                    db,
                    filename=inner_fname,
                    raw_bytes=inner_bytes,
                    enable_vision=use_vision,
                    prefer_vision=bool(is_img_entry and is_med_entry),
                    max_chars=36000 if is_med_entry else 16000,
                )
                inner_text = str(ex_res.get('text') or '').strip()
                extract_method = str(ex_res.get('method') or '').strip()
                if extract_method:
                    cache_kwargs: dict[str, Any] = {
                        'text': inner_text,
                        'method': extract_method,
                        'inner_files': list(ex_res.get('inner_files') or []),
                    }
                    if is_med_entry and 'vision_llm' in extract_method:
                        cache_kwargs['ocr_engine_version'] = 'vision_full_v2'
                    try:
                        cache_extract_fn(db, inner_meta['file_id'], **cache_kwargs)
                    except TypeError:
                        cache_kwargs.pop('ocr_engine_version', None)
                        cache_extract_fn(db, inner_meta['file_id'], **cache_kwargs)
                    inner_meta['extracted_text'] = inner_text
                    inner_meta['extract_method'] = extract_method

        cat_key, cat_label = _classify_unpacked_entry(
            inner_path=inner_path,
            file_name=inner_fname,
            extracted_text=inner_text,
            parent_category=parent_category,
            parent_zip_name=zip_name,
            context_note=context_note,
        )
        if inner_text and len('\n'.join(zip_excerpt_parts)) < 9000:
            zip_excerpt_parts.append(f'### [{cat_label}] {inner_path}\n{inner_text[:1200]}')

        # Archive every unpacked file individually in Shared KB `客户档案/<客户名>` under its exact category
        safe_slug = re.sub(r'[\\/]+', '_', inner_path).strip('_')[:100]
        doc_path_override = f"files/{cat_label}/[{zip_stem}]_{safe_slug}.md" if cat_key != 'image' else f"images/[{zip_stem}]_{safe_slug}.md"
        inner_ctx = f'解压自压缩包「{zip_name}」（路径：{inner_path}）' + (f'；{context_note}' if context_note else '')
        inner_kb_doc, _ = archive_media_fn(
            app,
            db,
            user,
            cust,
            file_name=inner_fname,
            raw_bytes=inner_bytes,
            existing_file_meta=inner_meta,
            doc_type='wechat_image' if cat_key == 'image' else 'wechat_file',
            sender_role=sender_role,
            sender_label=f'{sender_label}·解包',
            sent_at=sent_at,
            context_note=inner_ctx,
            doc_path_override=doc_path_override,
            category_hint=cat_key,
            rel_path_hint=f'files/{cat_label}/{inner_path}',
        )
        summary['unpacked_files'] += 1
        summary['categories'][cat_label] = summary['categories'].get(cat_label, 0) + 1

        # Dispatch into structured Customer 360 modules
        if cat_key == 'medical':
            res_nm, res_rel, _ = resolve_member_hint_for_file(
                cust,
                rel_path=inner_path,
                file_name=inner_fname,
                extracted_text=inner_text,
                context_note=context_note,
            )
            if entry['relation_hint'] != '本人':
                eff_rel = entry['relation_hint']
                if res_rel == eff_rel and res_nm:
                    eff_nm = res_nm
                else:
                    eff_nm = entry['member_hint']
            else:
                eff_rel = res_rel
                eff_nm = res_nm or entry['member_hint']
            stamp_kb_doc_member_context(db, inner_kb_doc.id, member_name=eff_nm, relation=eff_rel)
            m_key = (eff_rel, eff_nm)
            medical_groups.setdefault(m_key, []).append({
                'inner_path': inner_path,
                'file_name': inner_fname,
                'text': inner_text,
                'file_meta': inner_meta,
                'kb_doc_id': inner_kb_doc.id,
            })
        elif cat_key in ('policy', 'proposal'):
            sub_counts = dispatch_single_file_to_crm_modules(
                app,
                db,
                user,
                cust,
                file_name=inner_fname,
                file_category=cat_key,
                extracted_text=inner_text,
                file_meta=inner_meta,
                kb_doc_id=inner_kb_doc.id,
                sent_at=sent_at,
                member_hint=entry['member_hint'],
                relation_hint=entry['relation_hint'],
                source_zip_name=zip_name,
                visible_crm_fn=visible_crm_fn,
                upsert_customer_kb_doc_fn=upsert_customer_kb_doc_fn,
            )
            summary['policies_created'] += sub_counts['policies']
            summary['proposals_created'] += sub_counts['proposals']

    # Flush grouped medical reports (1 consolidated longitudinal summary per member inside the ZIP)
    for (rel_hint, mem_hint), items in medical_groups.items():
        items.sort(key=lambda x: x['inner_path'])
        default_member = str(cp.get('name') or '本人') if rel_hint == '本人' else mem_hint
        sections: list[str] = [f'来源压缩包：{zip_name}（共解压 {len(items)} 份体检/医疗资料）']
        detected_dates: list[str] = []
        for idx_it, it in enumerate(items, start=1):
            dt = _normalize_date_str(it['file_name']) or _normalize_date_str(it['text'][:300])
            if dt:
                detected_dates.append(dt)
            snippet = (it['text'] or '').strip()
            if snippet:
                sections.append(f"### 第 {idx_it}/{len(items)} 份原件：{it['inner_path']}\n{snippet[:36000]}")
            else:
                sections.append(f"### 第 {idx_it}/{len(items)} 份原件：{it['inner_path']}\n（图片/附件已归档，文字较少）")
        newest_date = max(detected_dates) if detected_dates else (_normalize_date_str(sent_at) or business_today())
        combined_med_text = '\n\n'.join(sections)[:180000]
        med_title = f'{default_member}体检与医疗记录（解压自 {zip_stem} · {len(items)} 份）'
        attached_files = [
            {
                'file_id': it['file_meta'].get('file_id'),
                'file_name': it['file_name'],
                'inner_path': it['inner_path'],
                'kb_doc_id': it.get('kb_doc_id'),
                'media_kind': 'image' if PurePosixPath(it['file_name']).suffix.lower() in MEDIA_IMAGE_EXTENSIONS else 'file',
            }
            for it in items
        ]
        _, created = upsert_auto_medical_report_record(
            app,
            db,
            user,
            cust,
            source_key=f'zip:{zip_sha}:{rel_hint}:{mem_hint}',
            title=med_title,
            member_name=default_member,
            relation=rel_hint,
            report_date=newest_date,
            combined_text=combined_med_text,
            file_id=(zip_file_meta or {}).get('file_id') or items[0]['file_meta'].get('file_id'),
            file_name=zip_name,
            kb_doc_id=items[0].get('kb_doc_id'),
            source_files=attached_files,
            source_zip_name=zip_name,
            visible_crm_fn=visible_crm_fn,
        )
        if created:
            summary['medical_reports_created'] += 1

    summary['combined_excerpt'] = '\n\n'.join(zip_excerpt_parts)[:12000]
    return summary
