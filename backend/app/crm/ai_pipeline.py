"""AI pipeline & parsers for CRM: WeChat/WorkBuddy chat ingestion, medical reports, and product matching."""
from __future__ import annotations

import base64
import csv
from datetime import date, datetime, timedelta
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import stat
import zipfile
from typing import Any

from fastapi import HTTPException
import httpx

from ..db import Record, business_today
from ..knowledge import MAX_BATCH, MAX_FILE, MAX_FILES, safe_path, search_documents, shared_documents, text_from, verified_document

DEFAULT_SOURCE_TAG_RULES: list[dict[str, str]] = [
    {'keyword': '抖音', 'source': '抖音'},
    {'keyword': 'dy', 'source': '抖音'},
    {'keyword': '小红书', 'source': '小红书'},
    {'keyword': 'xhs', 'source': '小红书'},
    {'keyword': '视频号', 'source': '视频号'},
    {'keyword': '公众号', 'source': '公众号'},
    {'keyword': '转介绍', 'source': '转介绍'},
    {'keyword': '介绍', 'source': '转介绍'},
    {'keyword': '老客', 'source': '老客复购'},
    {'keyword': '缘故', 'source': '缘故'},
]

DEFAULT_BUSINESS_KEYWORDS: tuple[str, ...] = (
    '保险', '重疾', '医疗险', '百万医疗', '意外险', '寿险', '增额', '年金', '储蓄险', '养老',
    '保单', '保费', '保额', '理赔', '核保', '健告', '健康告知', '体检', '结节', '方案',
    '投保', '续保', '受益人', '保障', '教育金', '护城河', '免赔额', '报销', '医保', '社保',
    '小孩保险', '孩子保险', '父母保险', '家庭保障', '防癌', '护理险', '定期寿', '终身寿',
    '税优', '顾问', '咨询', '预算', '计划书', '条款', '等待期', '豁免',
)

DEFAULT_SUMMARY_SKILL_PROMPT = (
    '你是一位资深保险顾问助理。请剔除寒暄废话，用简洁、结论性的业务跟进语言归纳聊天重点：'
    '1）明确客户家庭结构、核心诉求和预算；2）提炼已讨论的险种/方案进度（如1.0方案已出/待核保）；'
    '3）单独标出任何体检异常、既往症或健康告知线索；4）给出明确的下一步跟进动作与建议跟进日期。'
)

CHAT_EXTENSIONS = {'.md', '.txt', '.csv', '.json'}
MEDIA_IMAGE_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp'}
MEDIA_FILE_EXTENSIONS = {
    '.pdf', '.docx', '.doc', '.xlsx', '.xls', '.pptx', '.ppt',
    '.csv', '.txt', '.md', '.rtf', '.ofd',
    '.mp4', '.mov', '.mp3', '.m4a', '.wav',
    '.zip', '.rar', '.7z',
}
MEDIA_ALL_EXTENSIONS = MEDIA_IMAGE_EXTENSIONS | MEDIA_FILE_EXTENSIONS
IGNORED_EXPORT_FILENAMES = {
    '.chat_history.json',
    'index.html',
    'search.html',
    'split_index.json',
    'readme.md',
    '汇总_按人统计.csv',
    '转写统计.txt',
    '待转录清单.txt',
    '文件分类归档清单.md',
    'all_keys.json',
    'manifest.json',
}
IGNORED_EXPORT_DIRS = {'decrypted', 'wcdb-key-tool', 'voice_wav', 'voice_days', 'images', 'files', '__pycache__', '.git'}

EXCHANGE_FILE_CATEGORIES: list[tuple[str, str]] = [
    ('image', '往来图片'),
    ('medical', '体检与医疗'),
    ('policy', '保单与核保理赔'),
    ('proposal', '方案与计划书'),
    ('identity_cert', '身份与资质证件'),
    ('contract_finance', '合同与财务票据'),
    ('spreadsheet', '表格与数据'),
    ('presentation', '演示与讲义'),
    ('document', '文档与资料'),
    ('media_av', '音视频与媒体'),
    ('archive_other', '压缩包与附件'),
]
EXCHANGE_FILE_CATEGORY_MAP: dict[str, str] = dict(EXCHANGE_FILE_CATEGORIES)
EXCHANGE_LABEL_TO_KEY: dict[str, str] = {lbl: key for key, lbl in EXCHANGE_FILE_CATEGORIES}

_EXCHANGE_BUSINESS_KEYWORDS: list[tuple[str, tuple[str, ...]]] = [
    (
        'medical',
        (
            '体检', '病历', '门诊', '住院', '入院', '出院', '小结', '超声', 'b超', '彩超',
            '核磁', 'mri', '病理', '活检', '穿刺', '乳癌', '胃镜', '肠镜', '血常规', '尿常规', '生化',
            '肝功', '肾功', '甲功', '甲状腺', '乳腺', '肺结节', '结节', '囊肿',
            '息肉', '肌瘤', '心电图', '化验', '检查单', '检查报告', '影像报告',
            '健康报告', '医学报告', '复查', '诊断', '处方', '就诊', '美年',
            '爱康', '慈铭', '瑞慈', '胸部ct', '头颅ct', '低剂量ct',
        ),
    ),
    (
        'policy',
        (
            '保单', '电子保单', '保险单', '保险合同', '保险明细', '批单', '保全', '理赔', '核保',
            '投保单', '投保确认', '健告', '健康告知', '免责', '保险条款',
            '产品条款', '条款', '费率表', '现金价值', '退保', '续保', '回执',
            '受益人', '赔付', '拒赔', '除外', '加费', '平安e生保', '蓝医保',
            '好医保', '长相安', '尊享e生', '金医保', '人寿', '太平洋保险',
            '友邦', '信泰', '弘康', '同方全球', '中意人寿', '复星联合', '众安', '泰康',
            '新华保险', '人保', '意外险', '重疾险', '医疗险', '定期寿险', '终身寿险', '年金险',
        ),
    ),
    (
        'proposal',
        (
            '方案', '计划书', '建议书', '保障配置', '家庭配置', '配置表',
            '测算', '保费测算', '对比表', '产品对比', '保障清单', '保障规划',
            '家庭保障', '报价方案', '预算规划', '1.0方案', '2.0方案', '配置建议',
        ),
    ),
    (
        'identity_cert',
        (
            '身份证', '户口', '护照', '通行证', '出生证明', '出生医学证明',
            '结婚证', '营业执照', '在职证明', '工作证明', '收入证明',
            '银行流水', '工资流水', '银行卡', '资质', '执业证', '资格证',
            '证书', '认证材料', '授权书', '委托书', '监管截图',
        ),
    ),
    (
        'contract_finance',
        (
            '合同', '协议', '合作协议', '服务协议', '发票', '电子发票',
            '收据', '账单', '对账单', '报价单', '结算单', '付款回单',
            '转账凭证', '报销单', '完税证明', '税单',
        ),
    ),
]


def classify_customer_exchange_file(
    file_name: str,
    *,
    crm_doc_type: str = '',
    media_kind: str = '',
    rel_path: str = '',
    category_hint: str = '',
    extracted_text: str = '',
    context_note: str = '',
) -> tuple[str, str]:
    """Classify an exchanged customer file or image into `(file_category, file_category_label)`."""
    hint = str(category_hint or '').strip()
    if hint and hint != 'auto':
        if hint in EXCHANGE_FILE_CATEGORY_MAP:
            return hint, EXCHANGE_FILE_CATEGORY_MAP[hint]
        if hint in EXCHANGE_LABEL_TO_KEY:
            k = EXCHANGE_LABEL_TO_KEY[hint]
            return k, EXCHANGE_FILE_CATEGORY_MAP[k]

    dtype = str(crm_doc_type or '').strip()
    if dtype == 'medical_report':
        return 'medical', EXCHANGE_FILE_CATEGORY_MAP['medical']
    if dtype in ('policy_file', 'policy_attachment'):
        return 'policy', EXCHANGE_FILE_CATEGORY_MAP['policy']
    if dtype in ('proposal', 'proposal_file', 'proposal_attachment', 'product_proposal'):
        return 'proposal', EXCHANGE_FILE_CATEGORY_MAP['proposal']

    # Check categorized subfolder from `wechat-4x-decrypt` v1.2.0 (`files/<分类目录>/...`)
    if rel_path:
        for seg in PurePosixPath(rel_path.replace('\\', '/')).parts:
            seg_clean = seg.strip()
            if seg_clean in EXCHANGE_LABEL_TO_KEY:
                k = EXCHANGE_LABEL_TO_KEY[seg_clean]
                return k, EXCHANGE_FILE_CATEGORY_MAP[k]

    ext = PurePosixPath(str(file_name or '').replace('\\', '/')).suffix.lower()
    is_img = media_kind == 'image' or dtype == 'wechat_image' or (ext in MEDIA_IMAGE_EXTENSIONS and 'files/' not in rel_path.replace('\\', '/'))
    if is_img:
        return 'image', EXCHANGE_FILE_CATEGORY_MAP['image']

    fname_low = str(file_name or '').lower()
    text_low = (extracted_text or '')[:2200].lower()
    ctx_hay = (context_note or '').lower()

    # Pass 1: Explicit filename keywords take top precedence so health-disclosure clauses inside policy PDFs
    # (which routinely mention 住院/门诊/结节) never override an explicit policy/proposal/certificate filename!
    fname_order = ('proposal', 'policy', 'medical', 'identity_cert', 'contract_finance')
    kw_by_cat = dict(_EXCHANGE_BUSINESS_KEYWORDS)
    if re.search(r'(?<![a-z0-9])ct(?![a-z0-9])', fname_low) and any(
        w in fname_low for w in ('报告', '检查', '影像', '肺', '胸', '头', '腹', '医院')
    ):
        return 'medical', EXCHANGE_FILE_CATEGORY_MAP['medical']
    for cat_key in fname_order:
        if any(kw in fname_low for kw in kw_by_cat[cat_key]):
            return cat_key, EXCHANGE_FILE_CATEGORY_MAP[cat_key]

    # Pass 2: Extracted content analysis — detect insurance policy contracts BEFORE generic medical words
    # because electronic insurance policies routinely list medical conditions in health-disclosure / exclusion sections!
    if text_low:
        strong_policy_markers = (
            '电子保单', '保险单', '保险合同', '保单号码', '保险合同编号', '保单资料',
            '基本保险金额', '承保公司', '年缴保费', '被保险人姓名', '投保人姓名', '险种名称', '保险品种',
        )
        if any(m in text_low for m in strong_policy_markers) or (
            '投保人' in text_low and ('被保险人' in text_low or '受益人' in text_low or '保险费' in text_low)
        ):
            return 'policy', EXCHANGE_FILE_CATEGORY_MAP['policy']

        if re.search(r'(?<![a-z0-9])ct(?![a-z0-9])', text_low) and any(
            w in text_low for w in ('报告', '检查', '影像', '肺', '胸', '头', '腹', '医院')
        ):
            return 'medical', EXCHANGE_FILE_CATEGORY_MAP['medical']
        for cat_key, kw_tuple in _EXCHANGE_BUSINESS_KEYWORDS:
            if any(kw in text_low for kw in kw_tuple):
                return cat_key, EXCHANGE_FILE_CATEGORY_MAP[cat_key]

    # Pass 3: Chat context note fallback
    if ctx_hay:
        for cat_key, kw_tuple in _EXCHANGE_BUSINESS_KEYWORDS:
            if any(kw in ctx_hay for kw in kw_tuple):
                if ext in {'.mp4', '.mov', '.mp3', '.m4a', '.wav'} and cat_key not in ('medical', 'policy', 'identity_cert'):
                    break
                return cat_key, EXCHANGE_FILE_CATEGORY_MAP[cat_key]

    if ext in {'.mp4', '.mov', '.avi', '.mkv', '.mp3', '.m4a', '.wav', '.aac'}:
        return 'media_av', EXCHANGE_FILE_CATEGORY_MAP['media_av']
    if ext in {'.xlsx', '.xls', '.csv', '.tsv', '.numbers', '.et'}:
        return 'spreadsheet', EXCHANGE_FILE_CATEGORY_MAP['spreadsheet']
    if ext in {'.pptx', '.ppt', '.key', '.dps'}:
        return 'presentation', EXCHANGE_FILE_CATEGORY_MAP['presentation']
    if ext in {'.zip', '.rar', '.7z', '.tar', '.gz'}:
        return 'archive_other', EXCHANGE_FILE_CATEGORY_MAP['archive_other']
    if ext in {'.pdf', '.docx', '.doc', '.txt', '.md', '.rtf', '.ofd', '.pages', '.wps'} or ext in MEDIA_IMAGE_EXTENSIONS:
        return 'document', EXCHANGE_FILE_CATEGORY_MAP['document']
    return 'archive_other', EXCHANGE_FILE_CATEGORY_MAP['archive_other']


def _decrypt_section_llm_config(app, section_cfg: dict[str, Any]) -> dict[str, str] | None:
    if not isinstance(section_cfg, dict):
        return None
    base_url = str(section_cfg.get('base_url') or '').strip()
    model = str(section_cfg.get('model') or '').strip()
    encrypted = section_cfg.get('api_key_encrypted') or ''
    api_key = ''
    if encrypted and hasattr(app.state, 'secrets'):
        try:
            api_key = app.state.secrets.decrypt(encrypted)
        except Exception:
            api_key = ''
    if not api_key:
        api_key = str(section_cfg.get('api_key') or '').strip()
    if not (base_url and api_key and model):
        return None
    return {'base_url': base_url, 'api_key': api_key, 'model': model}


def get_llm_config(app, db) -> dict[str, str] | None:
    """Resolve decrypted LLM model config from system-settings."""
    row = db.get(Record, 'system-settings')
    payload = row.payload if (row and isinstance(row.payload, dict)) else {}
    return _decrypt_section_llm_config(app, payload.get('model') or {})


def get_vision_llm_configs(app, db) -> list[dict[str, str]]:
    """Return ordered multimodal LLM candidates (`vision` -> `model` -> `transcription` fallback)."""
    row = db.get(Record, 'system-settings')
    payload = row.payload if (row and isinstance(row.payload, dict)) else {}
    candidates: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for sec_name in ('vision', 'model', 'transcription'):
        cfg = _decrypt_section_llm_config(app, payload.get(sec_name) or {})
        if not cfg:
            continue
        sig = (cfg['base_url'].rstrip('/'), cfg['model'])
        if sig not in seen:
            seen.add(sig)
            candidates.append(cfg)
    return candidates


_CRM_RETRYABLE_STATUSES = {408, 429, 500, 502, 503, 504}


def call_crm_llm(
    app,
    db,
    *,
    system_prompt: str,
    user_prompt: str,
    max_tokens: int = 1800,
    temperature: float = 0.2,
    action_key: str = 'non_billable_crm_ai',
) -> str | None:
    """Invoke configured OpenAI-compatible chat completion API with automatic retry on transient 5xx/disconnects."""
    import os
    import time as _time

    cfg = get_llm_config(app, db)
    if not cfg:
        return None
    from ..credits import post_chat_completions

    transport = getattr(app.state, 'integration_transport', None)
    in_pytest = bool(os.environ.get('PYTEST_CURRENT_TEST'))
    max_attempts = 2 if in_pytest else 3
    for attempt in range(max_attempts):
        try:
            with httpx.Client(
                transport=transport,
                timeout=httpx.Timeout(75.0, connect=12.0),
                follow_redirects=False,
                trust_env=False,
            ) as client:
                resp = post_chat_completions(
                    app,
                    base_url=cfg['base_url'],
                    api_key=cfg['api_key'],
                    model=cfg['model'],
                    payload={
                        'model': cfg['model'],
                        'messages': [
                            {'role': 'system', 'content': system_prompt},
                            {'role': 'user', 'content': user_prompt},
                        ],
                        'max_tokens': max_tokens,
                        'temperature': temperature,
                    },
                    client=client,
                    action_key=action_key,
                )
                if resp.status_code in _CRM_RETRYABLE_STATUSES and attempt + 1 < max_attempts:
                    if not in_pytest:
                        _time.sleep(0.8 * (attempt + 1))
                    continue
                if not resp.is_success:
                    return None
                data = resp.json()
                content = ((data.get('choices') or [{}])[0].get('message') or {}).get('content')
                if isinstance(content, list):
                    content = '\n'.join(str(part.get('text') or '') for part in content if isinstance(part, dict))
                return str(content).strip() if content else None
        except Exception:
            if attempt + 1 < max_attempts and not in_pytest:
                _time.sleep(0.8 * (attempt + 1))
                continue
            return None
    return None


def call_crm_vision_llm(
    app,
    db,
    *,
    image_bytes: bytes,
    mime_type: str = 'image/jpeg',
    filename: str = 'image.jpg',
    prompt: str = '',
    max_tokens: int = 2500,
    action_key: str = 'non_billable_crm_vision',
) -> str | None:
    """Invoke configured multimodal LLM(s) with transient retry + secondary model failover to transcribe & understand an image."""
    import os
    import time as _time

    candidates = get_vision_llm_configs(app, db)
    if not candidates or not image_bytes:
        return None
    from ..credits import post_chat_completions

    b64 = base64.b64encode(image_bytes).decode('ascii')
    user_prompt = prompt.strip() or (
        f'请完整识别图片「{filename}」中的所有清晰可读文字，并在首行用一句话概括图片主题'
        '（例如：体检报告单/化验单/超声影像报告、保单合同/续保缴费截图、保障计划书报价、证件材料、微信沟通截图等）。\n'
        '要求：\n'
        '1. 原样保留所有检查项目名称、检测数值、参考范围、高低箭头（↑/↓）、影像诊断结论（如结节大小/TI-RADS/BI-RADS分级）、保单号、日期、金额、产品名与姓名；\n'
        '2. 若图片为多列表格或化验清单，按行逐项整理清楚，切勿遗漏异常项；\n'
        '3. 若图片为纸质拍照件（带印章、轻微倾斜或阴影），请尽力辨认全部可见正文与印章旁的诊断文字；\n'
        '4. 若图片仅为纯表情包或完全不含文字，仅用不超过 30 字说明画面内容，绝不编造不存在的文字。'
    )
    transport = getattr(app.state, 'integration_transport', None)
    in_pytest = bool(os.environ.get('PYTEST_CURRENT_TEST'))
    max_attempts = 1 if in_pytest else 2

    for cfg in candidates:
        for attempt in range(max_attempts):
            try:
                with httpx.Client(
                    transport=transport,
                    timeout=httpx.Timeout(80.0, connect=12.0),
                    follow_redirects=False,
                    trust_env=False,
                ) as client:
                    resp = post_chat_completions(
                        app,
                        base_url=cfg['base_url'],
                        api_key=cfg['api_key'],
                        model=cfg['model'],
                        payload={
                            'model': cfg['model'],
                            'messages': [
                                {
                                    'role': 'system',
                                    'content': '你是严谨的中文医学体检报告、保单合同与商业资料图片文字识别（OCR）专家。忠实完整地提取图片中的每一项可见文字与数值，绝不编造。',
                                },
                                {
                                    'role': 'user',
                                    'content': [
                                        {'type': 'text', 'text': user_prompt},
                                        {'type': 'image_url', 'image_url': {'url': f'data:{mime_type};base64,{b64}'}},
                                    ],
                                },
                            ],
                            'max_tokens': max_tokens,
                            'temperature': 0.1,
                        },
                        client=client,
                        action_key=action_key,
                    )
                    if resp.status_code in _CRM_RETRYABLE_STATUSES and attempt + 1 < max_attempts:
                        if not in_pytest:
                            _time.sleep(0.9 * (attempt + 1))
                        continue
                    if not resp.is_success:
                        break  # Try next multimodal model candidate (e.g. qwen3.8-flash fallback)
                    data = resp.json()
                    msg_obj = ((data.get('choices') or [{}])[0].get('message') or {})
                    content = msg_obj.get('content')
                    if isinstance(content, list):
                        content = '\n'.join(
                            str(part.get('text') or '') for part in content if isinstance(part, dict)
                        )
                    text_out = str(content or '').strip()
                    if text_out:
                        return text_out
            except Exception:
                if attempt + 1 < max_attempts and not in_pytest:
                    _time.sleep(0.9 * (attempt + 1))
                    continue
                break
    return None


def extract_json_object(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    cleaned = re.sub(r'^```(?:json)?\s*|\s*```$', '', raw.strip(), flags=re.I)
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        pass
    match = re.search(r'\{[\s\S]*\}', cleaned)
    if not match:
        return None
    try:
        parsed = json.loads(match.group(0))
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _decode_text_bytes(raw: bytes) -> str:
    for enc in ('utf-8-sig', 'utf-8', 'gb18030'):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode('utf-8', errors='replace')


def _extract_date_range(text: str) -> str:
    dates = sorted(set(re.findall(r'\b20\d{2}[-/.]\d{1,2}[-/.]\d{1,2}\b', text)))
    if not dates:
        return business_today()
    norm = [d.replace('/', '-').replace('.', '-') for d in dates]
    if len(norm) == 1:
        return norm[0]
    return f'{norm[0]} ~ {norm[-1]}'


def _estimate_message_count(text: str) -> int:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    ts_lines = [ln for ln in lines if re.search(r'20\d{2}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}:\d{2}', ln)]
    if ts_lines:
        return len(ts_lines)
    return max(1, len([ln for ln in lines if not ln.startswith('#') and not ln.startswith('---')]))


def infer_source_from_tags(
    wechat_tags: list[str] | None = None,
    rules: list[dict[str, str]] | None = None,
    wechat_remark: str = '',
) -> str:
    """Derive customer source from WeChat Contact Tags + Remark (never from chat body text)."""
    clean_tags = [str(t).strip() for t in (wechat_tags or []) if str(t).strip()]
    remark_clean = str(wechat_remark or '').strip()
    if not clean_tags and not remark_clean:
        return '微信私域'
    effective_rules = rules if rules else DEFAULT_SOURCE_TAG_RULES
    tag_haystack = ' '.join(clean_tags).lower()
    for rule in effective_rules:
        kw = str(rule.get('keyword') or '').strip().lower()
        src = str(rule.get('source') or '').strip()
        if kw and src and kw in tag_haystack:
            return src
    if remark_clean:
        rem_low = remark_clean.lower()
        for rule in effective_rules:
            kw = str(rule.get('keyword') or '').strip().lower()
            src = str(rule.get('source') or '').strip()
            if kw and src and kw in rem_low:
                return src
    return '微信私域'


def infer_source_from_text(
    *,
    wechat_name: str = '',
    wechat_remark: str = '',
    wechat_tags: list[str] | None = None,
    raw_text: str = '',
    rules: list[dict[str, str]] | None = None,
) -> str:
    effective_rules = rules if rules else DEFAULT_SOURCE_TAG_RULES
    tag_haystack = ' '.join(wechat_tags or []).lower()
    if tag_haystack:
        for rule in effective_rules:
            kw = str(rule.get('keyword') or '').strip().lower()
            src = str(rule.get('source') or '').strip()
            if kw and src and kw in tag_haystack:
                return src
    meta_haystack = ' '.join([wechat_name, wechat_remark]).lower()
    for rule in effective_rules:
        kw = str(rule.get('keyword') or '').strip().lower()
        src = str(rule.get('source') or '').strip()
        if kw and src and kw in meta_haystack:
            return src
    sample = (raw_text or '')[:1200].lower()
    for rule in effective_rules:
        kw = str(rule.get('keyword') or '').strip().lower()
        src = str(rule.get('source') or '').strip()
        if kw and src and kw in sample:
            return src
    return '微信私域'


def _extract_decrypt_header_tags(text: str) -> list[str]:
    """Extract `> 微信标签：抖音, 保险顾问` from `wechat-4x-decrypt` Markdown header if present."""
    if not text:
        return []
    head = text[:1500]
    m = re.search(r'^>\s*(?:微信)?标签[：:]\s*(.+?)\s*$', head, flags=re.M)
    if not m:
        return []
    return [t.strip() for t in re.split(r'[,，、;；]+', m.group(1)) if t.strip()][:20]


def _extract_decrypt_header_remark(text: str) -> str:
    """Extract `> 微信备注：xxx` from `wechat-4x-decrypt` Markdown header if present."""
    if not text:
        return ''
    head = text[:1500]
    m = re.search(r'^>\s*(?:微信)?备注[：:]\s*(.+?)\s*$', head, flags=re.M)
    return m.group(1).strip()[:80] if m else ''


def _extract_decrypt_header_meta(text: str) -> tuple[str, str]:
    """Extract (display_name, wxid) from `wechat-4x-decrypt` Markdown header if present."""
    if not text:
        return '', ''
    head = text[:1200]
    m_sess = re.search(r'^>\s*会话[：:]\s*(.+?)(?:[（(]([^）)\n]+)[）)])?\s*$', head, flags=re.M)
    if m_sess:
        return m_sess.group(1).strip(), (m_sess.group(2) or '').strip()
    m_title = re.search(r'^#\s*与\s+(.+?)\s+的聊天记录\s*$', head, flags=re.M)
    if m_title:
        return m_title.group(1).strip(), ''
    return '', ''


def _strip_chat_title_affixes(raw_name: str) -> str:
    name = (raw_name or '').strip()
    # Handle `与张三聊天记录` / `与 张三 的聊天记录` from wechat-4x-decrypt
    m = re.match(r'^与\s*(.+?)\s*(?:的)?(?:聊天记录|微信记录|对话记录)$', name)
    if m and m.group(1).strip():
        return m.group(1).strip()
    name = re.sub(r'[_\-\s]*(聊天记录|微信记录|对话记录|20\d{2}[-_]?\d{2}[-_]?\d{2})$', '', name).strip()
    return name


def extract_wechat_name_from_path(rel_path: str, fallback_text: str = '') -> str:
    """Infer WeChat display/remark name from `wechat-4x-decrypt` or `wx4-chat-reader` paths."""
    hdr_name, _ = _extract_decrypt_header_meta(fallback_text)
    if hdr_name:
        return hdr_name[:40]
    p = PurePosixPath(rel_path.replace('\\', '/'))
    parts = [part for part in p.parts if part and part not in ('.', '..')]
    stem = p.stem.strip()
    cleaned_stem = _strip_chat_title_affixes(stem)
    # Skip generic monthly split filenames like 2026-12.md -> use parent folder name
    if re.fullmatch(r'20\d{2}-\d{2}', stem) and len(parts) >= 2:
        candidate = parts[-2].strip()
    elif cleaned_stem != stem and cleaned_stem:
        # e.g. `张三/与张三聊天记录.md` or `与张三聊天记录.md` -> `张三`
        candidate = cleaned_stem
    elif len(parts) >= 2 and parts[-2] not in ('个人', '群聊', '公众号', 'wx_archive', '微信聊天记录_按人分类', 'chats', 'exports', 'out'):
        candidate = parts[-2].strip()
    else:
        candidate = cleaned_stem
    candidate = _strip_chat_title_affixes(candidate)
    if not candidate and fallback_text:
        m = re.search(r'^#\s*(.+)$', fallback_text, flags=re.M)
        if m:
            candidate = _strip_chat_title_affixes(m.group(1).strip())
    return (candidate or '微信客户')[:40]


def _csv_to_markdown(raw_text: str) -> tuple[str, int]:
    reader = csv.reader(io.StringIO(raw_text))
    rows = [r for r in reader if any(cell.strip() for cell in r)]
    if not rows:
        return '', 0
    header = [c.strip().lower() for c in rows[0]]
    body = rows[1:] if any(h in ('time', '时间', 'sender', '发送者', 'content', '内容', 'msg') for h in header) else rows
    lines = []
    for r in body[:1200]:
        joined = ' | '.join(cell.strip() for cell in r if cell.strip())
        if joined:
            lines.append(f'- {joined}')
    return '\n'.join(lines), len(body)


def normalize_conversation_item(item: dict[str, Any]) -> dict[str, Any]:
    wechat_name = str(item.get('wechat_name') or item.get('contact_name') or item.get('display') or item.get('name') or '').strip()
    raw_text = str(item.get('raw_text') or item.get('text') or item.get('content') or '').strip()
    file_name = str(item.get('file_name') or item.get('path') or f'{wechat_name or "wechat"}.md').strip()
    hdr_name, hdr_wxid = _extract_decrypt_header_meta(raw_text)
    if not wechat_name:
        wechat_name = hdr_name or extract_wechat_name_from_path(file_name, raw_text)
    wechat_name = _strip_chat_title_affixes(wechat_name) or wechat_name
    hdr_remark = _extract_decrypt_header_remark(raw_text)
    wechat_remark = str(item.get('wechat_remark') or item.get('remark') or hdr_remark or '').strip()
    hdr_tags = _extract_decrypt_header_tags(raw_text)
    raw_tags = item.get('wechat_tags') or item.get('tags') or []
    if isinstance(raw_tags, str):
        wechat_tags = [t.strip() for t in re.split(r'[,，、;\s]+', raw_tags) if t.strip()]
    elif isinstance(raw_tags, list):
        wechat_tags = [str(t).strip() for t in raw_tags if str(t).strip()]
    else:
        wechat_tags = []
    wechat_tags = list(dict.fromkeys([*hdr_tags, *wechat_tags]))
    chat_date_range = str(item.get('chat_date_range') or '').strip() or _extract_date_range(raw_text)
    msg_count = int(item.get('message_count') or 0) or _estimate_message_count(raw_text)
    digest = hashlib.sha256(f'{wechat_name}\n{raw_text}'.encode('utf-8')).hexdigest()
    return {
        'wechat_name': wechat_name[:40],
        'wechat_remark': wechat_remark[:60],
        'wechat_id': str(item.get('wechat_id') or item.get('wxid') or item.get('session') or hdr_wxid or '').strip()[:64],
        'wechat_tags': wechat_tags[:20],
        'source_hint': str(item.get('source') or '').strip()[:30],
        'chat_date_range': chat_date_range[:40],
        'message_count': max(1, msg_count),
        'raw_text': raw_text[:200_000],
        'file_name': file_name,
        'content_hash': str(item.get('content_hash') or digest),
        'media_files': list(item.get('media_files') or []),
    }


def _parse_digest_txt_sessions(raw_text: str, rel_path: str) -> list[dict[str, Any]]:
    """Parse `wechat-4x-decrypt/scripts/query_messages.py` multi-session `digest.txt` format."""
    pattern = re.compile(r'={20,}\s*\n会话:\s*(.+?)\s+\(([^)]+)\)\s+命中\s+\d+\s+条\s*\n={20,}\s*\n')
    matches = list(pattern.finditer(raw_text))
    if not matches:
        return []
    out: list[dict[str, Any]] = []
    for idx, m in enumerate(matches):
        display_name = m.group(1).strip()
        session_id = m.group(2).strip()
        start = m.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(raw_text)
        body = raw_text[start:end].strip()
        if body:
            out.append(
                normalize_conversation_item({
                    'wechat_name': display_name,
                    'wechat_id': session_id,
                    'raw_text': body,
                    'file_name': rel_path,
                })
            )
    return out


def _parse_single_chat_entry(rel_path: str, raw_bytes: bytes, *, include_groups: bool = False) -> list[dict[str, Any]]:
    norm_path = safe_path(rel_path)
    p = PurePosixPath(norm_path)
    if any(part.startswith('.') or part == '__MACOSX' or part in IGNORED_EXPORT_DIRS for part in p.parts):
        return []
    low_name = p.name.lower()
    if low_name in IGNORED_EXPORT_FILENAMES or low_name.startswith('trans_'):
        return []
    if not include_groups and any(part in ('群聊', '公众号', '系统', '系统消息') for part in p.parts):
        return []
    ext = p.suffix.lower()
    if ext not in CHAT_EXTENSIONS:
        return []
    raw_text = _decode_text_bytes(raw_bytes).strip()
    if not raw_text:
        return []
    _, hdr_wxid = _extract_decrypt_header_meta(raw_text)
    if not include_groups and hdr_wxid.lower().endswith('@chatroom'):
        return []
    if low_name == 'digest.txt':
        digest_sessions = _parse_digest_txt_sessions(raw_text, norm_path)
        if digest_sessions:
            if not include_groups:
                digest_sessions = [s for s in digest_sessions if not str(s.get('wechat_id') or '').endswith('@chatroom')]
            return digest_sessions
    if ext == '.json':
        try:
            parsed = json.loads(raw_text)
        except Exception:
            parsed = None
        if isinstance(parsed, list) and parsed and all(isinstance(x, dict) for x in parsed):
            if any(k in parsed[0] for k in ('wechat_name', 'contact_name', 'display', 'raw_text', 'messages')):
                out = []
                for entry in parsed:
                    if not include_groups and str(entry.get('session') or entry.get('wechat_id') or '').endswith('@chatroom'):
                        continue
                    if isinstance(entry.get('messages'), list):
                        lines = [
                            f"[{m.get('time', '')}] {m.get('sender', '')}: {m.get('content', '')}".strip()
                            for m in entry['messages']
                            if isinstance(m, dict)
                        ]
                        entry = {**entry, 'raw_text': '\n'.join(lines), 'message_count': len(lines)}
                    if str(entry.get('raw_text') or entry.get('text') or entry.get('content') or '').strip():
                        out.append(normalize_conversation_item({**entry, 'file_name': norm_path}))
                return out
        elif isinstance(parsed, dict) and isinstance(parsed.get('conversations'), list):
            return [
                normalize_conversation_item({**x, 'file_name': norm_path})
                for x in parsed['conversations']
                if isinstance(x, dict) and str(x.get('raw_text') or x.get('text') or x.get('content') or '').strip()
            ]
        if low_name not in ('matches.json',) and 'chat' not in low_name and 'msg' not in low_name:
            return []
        raw_text = json.dumps(parsed, ensure_ascii=False, indent=2) if parsed is not None else raw_text
    elif ext == '.csv':
        md_text, count = _csv_to_markdown(raw_text)
        if not md_text:
            return []
        return [
            normalize_conversation_item({
                'wechat_name': extract_wechat_name_from_path(norm_path, md_text),
                'raw_text': md_text,
                'message_count': count,
                'file_name': norm_path,
            })
        ]
    return [
        normalize_conversation_item({
            'wechat_name': extract_wechat_name_from_path(norm_path, raw_text),
            'raw_text': raw_text,
            'file_name': norm_path,
        })
    ]


def _is_exchange_media_subpath(rel_norm: str) -> bool:
    p = PurePosixPath(rel_norm.replace('\\', '/'))
    parts_low = [seg.lower() for seg in p.parts]
    if any(seg.startswith('.') or seg == '__macosx' or seg in {'decrypted', 'wcdb-key-tool', 'voice_wav', 'voice_days', '__pycache__', '.git'} for seg in parts_low):
        return False
    if p.name.lower() in IGNORED_EXPORT_FILENAMES or p.name.lower().startswith('trans_'):
        return False
    ext = p.suffix.lower()
    if 'images' in parts_low and ext in MEDIA_IMAGE_EXTENSIONS:
        return True
    if 'files' in parts_low and ext in MEDIA_ALL_EXTENSIONS:
        return True
    # Also accept standalone binary attachments (PDF/Office/Images) placed inside a customer subfolder
    if ext in (MEDIA_IMAGE_EXTENSIONS | {'.pdf', '.docx', '.doc', '.xlsx', '.xls', '.pptx', '.ppt'}):
        return True
    return False


def _contact_folder_key_for_rel(rel_norm: str) -> str:
    p = PurePosixPath(rel_norm.replace('\\', '/'))
    parts = [seg for seg in p.parts if seg and seg not in ('.', '..')]
    for idx, seg in enumerate(parts):
        if seg.lower() in ('images', 'files') and idx >= 1:
            return parts[idx - 1].strip().lower()
    if len(parts) >= 2:
        return parts[0].strip().lower()
    return ''


def parse_media_filename_meta(file_name: str) -> dict[str, str]:
    """Parse `20261221_111426_对方.png` or `20261220_151000_我_家庭方案.xlsx` from `wechat-4x-decrypt`."""
    base = PurePosixPath(file_name.replace('\\', '/')).name
    ext = PurePosixPath(base).suffix.lower()
    stem = PurePosixPath(base).stem
    m = re.match(r'^(20\d{2})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})_(我|对方)(?:_(.+))?$', stem)
    if m:
        y, mo, d, hh, mm, ss, who, rest = m.groups()
        date_str = f'{y}-{mo}-{d}'
        sent_at = f'{date_str} {hh}:{mm}:{ss}'
        sender_role = 'self' if who == '我' else 'customer'
        sender_label = '我发送' if who == '我' else '客户发送'
        clean_display = f'{rest}{ext}' if (rest and not re.fullmatch(r'\d+', rest)) else base
        return {
            'date': date_str,
            'sent_at': sent_at,
            'sender_role': sender_role,
            'sender_label': sender_label,
            'display_name': clean_display,
        }
    return {
        'date': '',
        'sent_at': '',
        'sender_role': 'customer',
        'sender_label': '往来文件/图片',
        'display_name': base,
    }


def extract_chat_media_references(raw_text: str) -> dict[str, Any]:
    """Scan `wechat-4x-decrypt` Markdown chat text for `![图片](images/...)`, `[文件: ...](files/...)`, and `[文件] ...` lines,
    capturing sender, timestamp, and neighboring text message context!
    """
    by_rel: dict[str, dict[str, str]] = {}
    file_mentions: list[dict[str, str]] = []
    if not raw_text:
        return {'by_rel': by_rel, 'file_mentions': file_mentions}

    lines = raw_text.splitlines()
    cur_day = ''
    msg_entries: list[dict[str, str]] = []
    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        hm = _DAY_HEADING_RE.match(s)
        if hm:
            cur_day = _norm_ymd(hm.group(1), hm.group(2), hm.group(3))
            continue
        mm = re.match(r'^\*\*(.+?)\*\*\s+`(\d{1,2}:\d{2}(?::\d{2})?)`\s*(.*)$', s)
        if mm:
            msg_entries.append({
                'day': cur_day,
                'sender': mm.group(1).strip(),
                'time': mm.group(2).strip(),
                'body': mm.group(3).strip(),
            })

    def _neighbor_context(idx: int) -> str:
        day = msg_entries[idx]['day']
        snippets: list[str] = []
        for offset in (-2, -1, 1, 2):
            j = idx + offset
            if 0 <= j < len(msg_entries) and msg_entries[j]['day'] == day:
                b = msg_entries[j]['body']
                if not b or b.startswith('![图片]') or b in ('[图片]', '[表情]') or b.startswith('[文件'):
                    continue
                b_clean = re.sub(r'^\[语音\s*\d*″?\]\s*转写[：:]\s*', '', b).strip()
                if b_clean:
                    snippets.append(f"{msg_entries[j]['sender']}：{b_clean[:70]}")
                if len(snippets) >= 2:
                    break
        return ' ｜ '.join(snippets)[:160]

    for idx, ent in enumerate(msg_entries):
        body = ent['body']
        sender = ent['sender']
        is_me = sender in ('我', '本人', 'me', 'Me')
        s_role = 'self' if is_me else 'customer'
        s_label = '我发送' if is_me else '客户发送'
        sent_at = f"{ent['day']} {ent['time']}".strip()

        for img_m in re.finditer(r'!\[[^\]]*\]\(((?:images|files)/[^)]+)\)', body):
            rel = img_m.group(1).strip().replace('\\', '/')
            ctx_note = _neighbor_context(idx)
            by_rel[rel] = {
                'rel_path': rel,
                'file_name': PurePosixPath(rel).name,
                'day': ent['day'],
                'sent_at': sent_at,
                'sender_role': s_role,
                'sender_label': s_label,
                'context_note': ctx_note,
            }
            by_rel[PurePosixPath(rel).name] = by_rel[rel]

        file_link_m = re.search(r'\[(?:文件|视频)(?:·([^:\]：]+))?[：:]\s*([^\]]+)\]\(((?:files|images)/[^)]+)\)', body)
        if file_link_m:
            cat_hint = (file_link_m.group(1) or '').strip()
            orig_title = file_link_m.group(2).strip()
            rel = file_link_m.group(3).strip().replace('\\', '/')
            ctx_note = _neighbor_context(idx)
            info = {
                'rel_path': rel,
                'file_name': orig_title or PurePosixPath(rel).name,
                'category_label': cat_hint,
                'day': ent['day'],
                'sent_at': sent_at,
                'sender_role': s_role,
                'sender_label': s_label,
                'context_note': ctx_note,
            }
            by_rel[rel] = info
            by_rel[PurePosixPath(rel).name] = info
            continue

        plain_file_m = re.match(r'^\[(?:文件|视频)(?:·([^\]：:]+))?\]\s*(.+)$', body)
        if plain_file_m:
            cat_hint = (plain_file_m.group(1) or '').strip()
            fname = plain_file_m.group(2).strip()
            # Strip trailing size/desc parentheses if empty or keep clean filename
            clean_fname = re.sub(r'\s+\([^)]*\)\s*$', '', fname).strip() or fname
            if clean_fname:
                file_mentions.append({
                    'file_name': clean_fname[:120],
                    'category_label': cat_hint,
                    'day': ent['day'],
                    'sent_at': sent_at,
                    'sender_role': s_role,
                    'sender_label': s_label,
                    'context_note': _neighbor_context(idx),
                })

    return {'by_rel': by_rel, 'file_mentions': file_mentions}


def parse_wechat_upload_files(
    files: list[tuple[str, bytes]],
    *,
    include_groups: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Parse uploaded wx4-chat-reader / wechat-4x-decrypt ZIP/folder/single chat exports (including `images/` & `files/`)."""
    conversations: list[dict[str, Any]] = []
    media_by_folder: dict[str, list[dict[str, Any]]] = {}
    loose_media: list[dict[str, Any]] = []
    ignored: list[dict[str, str]] = []
    total = 0

    def _collect_entry(child_norm: str, data_bytes: bytes) -> None:
        if _is_exchange_media_subpath(child_norm):
            item = {
                'rel_path': child_norm,
                'file_name': PurePosixPath(child_norm).name,
                'raw_bytes': data_bytes,
            }
            fkey = _contact_folder_key_for_rel(child_norm)
            if fkey:
                media_by_folder.setdefault(fkey, []).append(item)
            else:
                loose_media.append(item)
            return
        parsed = _parse_single_chat_entry(child_norm, data_bytes, include_groups=include_groups)
        if parsed:
            conversations.extend(parsed)
        else:
            ignored.append({'path': child_norm, 'reason': '非单聊文本记录或索引页，已跳过'})

    for name, raw in files:
        norm = safe_path(name)
        if len(raw) > MAX_FILE:
            raise HTTPException(422, f'单文件 {name} 超过 20MB 上限')
        total += len(raw)
        if total > MAX_BATCH * 2:
            raise HTTPException(422, '单次导入总大小不能超过 160MB')
        if norm.lower().endswith('.zip'):
            try:
                with zipfile.ZipFile(io.BytesIO(raw)) as zf:
                    infos = zf.infolist()
                    if len(infos) > MAX_FILES * 8:
                        raise HTTPException(422, '压缩包内文件过多，请按个人会话分批导入')
                    extracted = 0
                    for info in infos:
                        if info.is_dir():
                            continue
                        if stat.S_ISLNK(info.external_attr >> 16):
                            raise HTTPException(422, '不接受包含符号链接的压缩包')
                        child = safe_path(info.filename)
                        data = zf.read(info)
                        if len(data) > MAX_FILE:
                            continue
                        extracted += len(data)
                        if extracted > MAX_BATCH * 2:
                            break
                        _collect_entry(child, data)
            except zipfile.BadZipFile:
                raise HTTPException(422, f'ZIP 文件无效：{name}')
        else:
            _collect_entry(norm, raw)

    merged = _merge_same_contact_conversations(conversations)
    for conv in merged:
        c_folder = _contact_folder_key_for_rel(conv.get('file_name') or '') or conv['wechat_name'].strip().lower()
        matched_media = list(media_by_folder.get(c_folder) or media_by_folder.get(conv['wechat_name'].strip().lower()) or [])
        if len(merged) == 1 and loose_media:
            matched_media.extend(loose_media)
        conv['media_files'] = matched_media[:80]
    return merged, ignored


def _merge_same_contact_conversations(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """If wx4-chat-reader exported both .md and .csv for the same person, keep the richer .md once."""
    by_contact: dict[str, dict[str, Any]] = {}
    for item in items:
        key = item['wechat_name'].strip().lower()
        existing = by_contact.get(key)
        if not existing:
            by_contact[key] = item
            continue
        cur_is_md = item['file_name'].lower().endswith('.md')
        prev_is_md = existing['file_name'].lower().endswith('.md')
        if cur_is_md and not prev_is_md:
            by_contact[key] = item
        elif cur_is_md == prev_is_md and len(item['raw_text']) > len(existing['raw_text']):
            by_contact[key] = item
    return list(by_contact.values())


def scan_local_wechat_export_dir(
    dir_path: str,
    *,
    include_groups: bool = False,
    max_contacts: int = 200,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Scan a local wx4-chat-reader or WorkBuddy scheduled export directory."""
    raw_path = str(dir_path or '').strip()
    if not raw_path:
        raise HTTPException(422, '请先填写本地微信聊天记录导出目录路径')
    root = Path(raw_path).expanduser()
    if not root.exists() or not root.is_dir():
        raise HTTPException(422, f'本地导出目录不存在或不可访问：{root}')
    # Prefer `<root>/个人` when scanning a full wx4-chat-reader archive
    scan_root = (root / '个人') if (not include_groups and (root / '个人').is_dir()) else root
    conversations: list[dict[str, Any]] = []
    ignored: list[dict[str, str]] = []
    for file_path in sorted(scan_root.rglob('*')):
        if not file_path.is_file():
            continue
        if file_path.suffix.lower() not in CHAT_EXTENSIONS:
            continue
        rel = file_path.relative_to(root).as_posix()
        try:
            size = file_path.stat().st_size
            if size == 0 or size > MAX_FILE:
                ignored.append({'path': rel, 'reason': '文件为空或超过 20MB，已跳过'})
                continue
            parsed = _parse_single_chat_entry(rel, file_path.read_bytes(), include_groups=include_groups)
            if parsed:
                conversations.extend(parsed)
            else:
                ignored.append({'path': rel, 'reason': '非单聊记录或已跳过'})
        except OSError:
            ignored.append({'path': rel, 'reason': '文件读取失败'})
        if len(conversations) >= max_contacts * 2:
            break
    merged = _merge_same_contact_conversations(conversations)[:max_contacts]
    # Attach local `images/` & `files/` media paths located inside each customer's export folder
    for conv in merged:
        rel_chat = str(conv.get('file_name') or '').replace('\\', '/')
        chat_parent = (root / PurePosixPath(rel_chat).parent).resolve()
        if not chat_parent.is_dir():
            continue
        # Only collect media from a customer-specific folder (or root if single-customer folder)
        is_root_flat = chat_parent == root.resolve() and len(merged) > 1
        if is_root_flat:
            continue
        media_items: list[dict[str, Any]] = []
        for sub_name in ('files', 'images'):
            sub_dir = chat_parent / sub_name
            if not sub_dir.is_dir():
                continue
            allowed_exts = MEDIA_ALL_EXTENSIONS if sub_name == 'files' else MEDIA_IMAGE_EXTENSIONS
            for mp in sorted(sub_dir.rglob('*')):
                if not mp.is_file() or mp.name.startswith('.') or mp.name.lower() in IGNORED_EXPORT_FILENAMES:
                    continue
                if mp.suffix.lower() not in allowed_exts:
                    continue
                try:
                    sz = mp.stat().st_size
                except OSError:
                    continue
                if 0 < sz <= MAX_FILE:
                    media_items.append({
                        'rel_path': mp.relative_to(chat_parent).as_posix(),
                        'file_name': mp.name,
                        'abs_path': str(mp),
                        'bytes': sz,
                    })
        conv['media_files'] = media_items
    return merged, ignored


def parse_virtual_export_files(
    file_entries: list[dict[str, Any]],
    *,
    include_groups: bool = False,
    max_contacts: int = 200,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Parse `{rel_path, content / content_b64}` entries read by the local companion agent from the user's export folder."""
    import base64 as _b64

    conversations: list[dict[str, Any]] = []
    media_by_folder: dict[str, list[dict[str, Any]]] = {}
    loose_media: list[dict[str, Any]] = []
    ignored: list[dict[str, str]] = []
    for entry in file_entries[: max_contacts * 10]:
        if not isinstance(entry, dict):
            continue
        rel = str(entry.get('rel_path') or entry.get('path') or '').strip()
        if not rel:
            continue
        b64_data = str(entry.get('content_b64') or '').strip()
        if b64_data and _is_exchange_media_subpath(rel):
            try:
                raw_b = _b64.b64decode(b64_data)
            except Exception:
                continue
            if not raw_b or len(raw_b) > MAX_FILE:
                continue
            m_item = {
                'rel_path': rel.replace('\\', '/'),
                'file_name': PurePosixPath(rel.replace('\\', '/')).name,
                'raw_bytes': raw_b,
            }
            fkey = _contact_folder_key_for_rel(rel)
            if fkey:
                media_by_folder.setdefault(fkey, []).append(m_item)
            else:
                loose_media.append(m_item)
            continue
        content = str(entry.get('content') or '')
        if not content.strip():
            continue
        parsed = _parse_single_chat_entry(rel, content.encode('utf-8'), include_groups=include_groups)
        if parsed:
            conversations.extend(parsed)
        else:
            ignored.append({'path': rel, 'reason': '非有效会话文件，已跳过'})
    merged = _merge_same_contact_conversations(conversations)[:max_contacts]
    for conv in merged:
        c_folder = _contact_folder_key_for_rel(conv.get('file_name') or '') or conv['wechat_name'].strip().lower()
        matched_media = list(media_by_folder.get(c_folder) or media_by_folder.get(conv['wechat_name'].strip().lower()) or [])
        if len(merged) == 1 and loose_media:
            matched_media.extend(loose_media)
        conv['media_files'] = matched_media[:80]
    return merged, ignored


_DAY_HEADING_RE = re.compile(r'^#{2,4}\s*(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})\s*$')
_INLINE_DATE_RE = re.compile(r'\b(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})\b')
_DECRYPT_MSG_LINE_RE = re.compile(r'^\*\*(.+?)\*\*\s+`\d{1,2}:\d{2}(?::\d{2})?`')
_META_BLOCKQUOTE_RE = re.compile(r'^>\s*(会话|微信标签|标签|时间范围|消息条数|语音转写|图片导出|文件分类归档)[：:]')


def _norm_ymd(y: str, m: str, d: str) -> str:
    return f'{int(y):04d}-{int(m):02d}-{int(d):02d}'


def _count_day_messages(lines: list[str]) -> int:
    non_empty = [ln.strip() for ln in lines if ln.strip()]
    if not non_empty:
        return 0
    decrypt_msgs = [ln for ln in non_empty if _DECRYPT_MSG_LINE_RE.match(ln)]
    if decrypt_msgs:
        return len(decrypt_msgs)
    timed = [ln for ln in non_empty if re.search(r'\d{1,2}:\d{2}', ln)]
    if timed:
        return len(timed)
    return len(non_empty)


def split_chat_text_by_day(
    raw_text: str,
    *,
    since_date: str = '',
    fallback_date: str = '',
) -> list[dict[str, Any]]:
    """Split a customer's chat transcript into clean per-day (`YYYY-MM-DD`) buckets.

    Supports `wechat-4x-decrypt` Markdown (`## YYYY-MM-DD` + `**sender** \\`HH:MM:SS\\` ...`),
    CSV rows, `digest.txt` / `wx4-chat-reader` (`[YYYY-MM-DD HH:MM] sender: ...`), and plain text.
    """
    buckets: dict[str, list[str]] = {}
    undated: list[str] = []
    current_day = ''

    for raw_ln in (raw_text or '').splitlines():
        stripped = raw_ln.strip()
        if not stripped:
            continue
        if stripped.startswith('# ') and ('聊天记录' in stripped or current_day == ''):
            continue
        if _META_BLOCKQUOTE_RE.match(stripped):
            continue
        m_head = _DAY_HEADING_RE.match(stripped)
        if m_head:
            current_day = _norm_ymd(m_head.group(1), m_head.group(2), m_head.group(3))
            buckets.setdefault(current_day, [])
            continue
        m_inline = _INLINE_DATE_RE.search(stripped)
        # Only switch current_day on inline date when line looks like a timestamped message prefix (not body mention of a past year)
        if m_inline and m_inline.start() <= 14:
            current_day = _norm_ymd(m_inline.group(1), m_inline.group(2), m_inline.group(3))
            buckets.setdefault(current_day, []).append(stripped)
            continue
        if current_day:
            buckets.setdefault(current_day, []).append(stripped)
        else:
            undated.append(stripped)

    if not buckets and undated:
        eff_fallback = fallback_date or business_today()
        buckets[eff_fallback] = undated
    elif buckets and undated:
        first_day = sorted(buckets.keys())[0]
        buckets[first_day] = undated + buckets[first_day]

    clean_since = (since_date or '').strip()
    out: list[dict[str, Any]] = []
    for day in sorted(buckets.keys()):
        if clean_since and re.fullmatch(r'20\d{2}-\d{2}-\d{2}', clean_since) and day < clean_since:
            continue
        lines = [ln for ln in buckets[day] if ln.strip()]
        if not lines:
            continue
        day_text = '\n'.join(lines)
        msg_cnt = max(1, _count_day_messages(lines))
        day_hash = hashlib.sha256(f'{day}\n{day_text}'.encode('utf-8')).hexdigest()
        out.append({
            'date': day,
            'message_count': msg_cnt,
            'raw_text': day_text[:60_000],
            'day_hash': day_hash,
        })
    return out


def _format_media_excerpts_block(media_excerpts: list[dict[str, str]] | None, *, max_chars: int = 4200) -> tuple[str, int]:
    """Build a compact structured block of archived exchanged files & OCR'd image texts for AI intent analysis."""
    if not media_excerpts:
        return '', 0
    sections: list[str] = []
    used = 0
    count = 0
    for item in media_excerpts:
        excerpt = str(item.get('excerpt') or '').strip()
        if not excerpt:
            continue
        cat_lbl = str(item.get('file_category_label') or '往来资料').strip()
        fname = str(item.get('file_name') or item.get('title') or '附件').strip()
        sender = str(item.get('sender_label') or '').strip()
        sent_at = str(item.get('sent_at') or '').strip()
        header = f'--- [{cat_lbl}] {fname}'
        meta_bits = [x for x in (sender, sent_at) if x]
        if meta_bits:
            header += f'（{" · ".join(meta_bits)}）'
        header += ' ---'
        budget = min(900, max_chars - used - len(header) - 4)
        if budget < 80:
            break
        snippet = excerpt[:budget].strip()
        block = f'{header}\n{snippet}'
        sections.append(block)
        used += len(block) + 2
        count += 1
        if used >= max_chars or count >= 12:
            break
    return '\n\n'.join(sections), count


def _heuristic_analyze_mindset_and_daily(
    wechat_name: str,
    daily_buckets: list[dict[str, Any]],
    source_guess: str,
    media_excerpts: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Deterministic deep customer mindset, thought process & intent analyzer when LLM is not configured."""
    full_text = '\n'.join(b['raw_text'] for b in daily_buckets)
    media_block, analyzed_media_count = _format_media_excerpts_block(media_excerpts, max_chars=4200)
    combined_text = f'{full_text}\n\n{media_block}' if media_block else full_text
    total_msgs = sum(b['message_count'] for b in daily_buckets)
    base_heur = _heuristic_summarize_chat(
        {'wechat_name': wechat_name, 'raw_text': combined_text, 'message_count': total_msgs},
        source_guess,
    )

    # Extract customer's own utterances (excluding "**我**" / "我:") and append archived media/OCR text
    cust_lines: list[str] = []
    for ln in full_text.splitlines():
        s = ln.strip()
        if s.startswith('**我**') or re.match(r'^(\[[^\]]+\]\s*)?我[：:]', s):
            continue
        cust_lines.append(s)
    cust_corpus = '\n'.join(cust_lines) or full_text
    if media_block:
        cust_corpus = f'{cust_corpus}\n{media_block}'

    concerns: list[str] = []
    if any(w in cust_corpus for w in ('结节', '体检', '异常', '血压', '血糖', '住院', '手术', '健告', '核保', '除外', '拒保')):
        concerns.append('关注既往体况与核保结论（担心除外或拒保）')
    if any(w in cust_corpus for w in ('预算', '多少钱', '保费', '贵', '划算', '性价比', '万以内', '一年几千')):
        concerns.append('对家庭总保费预算与性价比敏感')
    if any(w in cust_corpus for w in ('孩子', '宝宝', '老公', '老婆', '爱人', '父母', '一家', '丈母娘', '婆婆')):
        concerns.append('需要统筹家庭多成员保障优先级')
    if any(w in cust_corpus for w in ('理赔', '条款', '大公司', '小公司', '等待期', '续保', '保证续保', '重投', '到期', '宽限期')):
        concerns.append('注重条款确定性、续保/缴费稳定性与理赔确定性')
    if not concerns:
        concerns.append('处于信息了解阶段，核心预算与保障缺口待进一步锚定')

    # Intent level & signals
    if any(w in cust_corpus for w in ('怎么买', '投保链接', '发我链接', '签约', '付款', '核保吧', '提交核保', '确定定这个')):
        intent_level = '高意向·临近成交'
        intent_signals = '客户已主动询问投保/核保落地细节，决策意愿明确，处于临门一脚阶段。'
        strategy = '立即协助完成智能核保/预核保或确认投保信息，避免拖延导致决策冷却。'
    elif any(w in cust_corpus for w in ('重投', '宽限期', '续保', '保费已到期', '未授权缴费')):
        intent_level = '老客服务/加保跟进'
        intent_signals = '往来记录/截图中出现既有保单续保、重投或缴费提醒线索，属于重要老客服务与加保触点。'
        strategy = '优先协助客户确认保单续保/重投截止日期与缴费授权，顺势检视家庭保障缺口。'
    elif any(w in cust_corpus for w in ('体检报告', '方案', '计划书', '报价', '预算', '对比', '看看哪款', '甲状腺结节', '乳腺结节', '肺结节')):
        intent_level = '中高意向·方案比选期'
        intent_signals = '客户主动提供家庭情况、预算或体况/体检资料并参与方案讨论，真实购买意图较强。'
        strategy = '围绕客户最关心的体况核保和预算上限给出 1–2 套清晰对比结论，减少选择负担。'
    elif any(w in cust_corpus for w in ('重疾', '医疗险', '意外险', '养老', '年金', '储蓄', '保险', '咨询')):
        intent_level = '明确需求·初步沟通'
        intent_signals = '客户已暴露出明确的险种或家庭风险关注点，但尚未进入具体方案敲定。'
        strategy = '先用通俗框架帮客户理清家庭保障先后顺序（先大人后小孩、先保障后储蓄），引导补充家庭年龄与预算。'
    else:
        intent_level = '关系培育·意向观察'
        intent_signals = '当前以日常互动或社群/话题交流为主，尚未直接进入具体产品配置讨论。'
        strategy = '保持自然互动，结合客户生活阶段或近期话题适度切入风险保障痛点。'

    voice_cnt = full_text.count('转写：')
    extra_notes = []
    if voice_cnt:
        extra_notes.append(f'{voice_cnt} 段语音转写')
    if analyzed_media_count:
        extra_notes.append(f'{analyzed_media_count} 份往来文件/图片识别内容')
    extra_clause = f'（含 {"、".join(extra_notes)}）' if extra_notes else ''
    thought_process = (
        f"从 {len(daily_buckets)} 天共 {total_msgs} 条聊天{extra_clause}来看："
        f"{base_heur['customer_needs']}。"
        + (f"{base_heur['family_mentions']}；" if base_heur['family_mentions'] else '')
        + (f"{base_heur['health_mentions']}；" if base_heur['health_mentions'] else '')
        + f"客户当前主要决策思路围绕「{concerns[0]}」展开。"
    )

    daily_notes: dict[str, dict[str, str]] = {}
    for b in daily_buckets:
        d_txt = b['raw_text']
        d_heur = _heuristic_summarize_chat(
            {'wechat_name': wechat_name, 'raw_text': d_txt, 'message_count': b['message_count']},
            source_guess,
        )
        has_q = ('?' in d_txt or '？' in d_txt or '怎么' in d_txt or '能不能' in d_txt)
        d_thought = (
            f"客户当日重点关注：{d_heur['customer_needs'].replace('关注保障方向：', '')}"
            + (f"（{d_heur['health_mentions']}）" if d_heur['health_mentions'] else '')
        )
        d_intent = (
            '客户主动提问互动，表现出进一步了解与推进意愿'
            if has_q
            else f'保持沟通互动（当日 {b["message_count"]} 条消息），持续建立信任'
        )
        daily_notes[b['date']] = {
            'summary': d_heur['summary'],
            'thought_analysis': d_thought[:240],
            'intent_analysis': d_intent[:240],
            'next_action': d_heur['next_action'],
        }

    return {
        'ai_mode': 'heuristic',
        'thought_process': thought_process[:500],
        'intent_level': intent_level,
        'intent_signals': intent_signals[:400],
        'key_concerns': concerns[:4],
        'recommended_strategy': strategy[:400],
        'customer_needs': base_heur['customer_needs'],
        'health_mentions': base_heur['health_mentions'],
        'family_mentions': base_heur['family_mentions'],
        'suggested_follow_level': base_heur['suggested_follow_level'],
        'suggested_next_follow_up': base_heur['suggested_next_follow_up'],
        'source_guess': source_guess,
        'daily_notes': daily_notes,
        'analyzed_media_count': analyzed_media_count,
    }


def analyze_customer_mindset_and_daily_logs(
    app,
    db,
    user,
    *,
    wechat_name: str,
    daily_buckets: list[dict[str, Any]],
    config: dict[str, Any] | None = None,
    owner_manual_text: str = '',
    existing_customer: dict[str, Any] | None = None,
    wechat_tags: list[str] | None = None,
    media_excerpts: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Analyze a customer's overall thought process, true intent, concerns, AND per-day follow-up summaries (combining chat + archived files/images)."""
    cfg = config or {}
    full_text = '\n'.join(f"=== {b['date']} ({b['message_count']}条) ===\n{b['raw_text'][:2500]}" for b in daily_buckets[-14:])
    media_block, analyzed_media_count = _format_media_excerpts_block(media_excerpts, max_chars=4200)
    source_guess = infer_source_from_text(
        wechat_name=wechat_name,
        wechat_remark=str((existing_customer or {}).get('wechat_remark') or ''),
        wechat_tags=wechat_tags or (existing_customer or {}).get('wechat_tags') or [],
        raw_text=full_text,
        rules=cfg.get('source_tag_rules') or DEFAULT_SOURCE_TAG_RULES,
    )
    fallback = _heuristic_analyze_mindset_and_daily(wechat_name, daily_buckets, source_guess, media_excerpts=media_excerpts)

    days_list_str = ', '.join(b['date'] for b in daily_buckets[-14:])
    media_prompt_section = (
        f"\n\n【往来文件与图片识别内容（共 {analyzed_media_count} 份，含体检报告/保单/方案/表格/压缩包/截图 OCR）】\n"
        f"{media_block}\n"
        if media_block
        else ''
    )
    llm_prompt = (
        f"你是一位顶尖的私域客户心理与沟通意图分析师。请根据以下与客户「{wechat_name}」按天整理的微信聊天记录（包含语音转写文本）"
        f"{'，并结合双方往来文件与图片文字识别内容（如保单续保截图、体检报告异常项、保障方案、证件/表格资料等）' if media_block else ''}，"
        f"深入剖析客户的【真实想法与决策思路】、【客户沟通意图与购买阶段】、【核心顾虑卡点】，并为每一天生成简洁结论性的 CRM 跟进摘要。\n\n"
        f"【业务背景】\n{owner_manual_text or '家庭保障规划、保险咨询与长期客户经营'}\n\n"
        f"【按天聊天记录（涵盖日期：{days_list_str}）】\n{full_text[:9500]}"
        f"{media_prompt_section}\n"
        f"请只返回严格合法的 JSON 对象（不要 Markdown 代码围栏），结构如下：\n"
        f'{{\n'
        f'  "thought_process": "深入剖析客户当前的真实想法、决策逻辑、家庭优先级与心理状态（80-180字；若往来文件/图片中有关键保单/体检/证明信息请融入分析）",\n'
        f'  "intent_level": "高意向·临近成交 | 中高意向·方案比选期 | 明确需求·初步沟通 | 关系培育·意向观察 | 老客服务/加保跟进",\n'
        f'  "intent_signals": "从客户提问、语音表态、往来文件/截图细节中提炼出的真实意图信号（50-120字）",\n'
        f'  "key_concerns": ["客户核心顾虑或卡点1", "顾虑2"],\n'
        f'  "recommended_strategy": "给顾问的下一步沟通破局策略与具体话术切入点（50-120字）",\n'
        f'  "customer_needs": "核心诉求与预算概括",\n'
        f'  "health_mentions": "提及或体检文件/截图中出现的体况与异常，无则空字符串",\n'
        f'  "family_mentions": "提及的家庭成员结构，无则空字符串",\n'
        f'  "suggested_follow_level": "A-高意向|B-持续跟进|C-潜在培育|D-已成交老客|E-暂缓",\n'
        f'  "suggested_next_follow_up": "YYYY-MM-DD（基于今日 {business_today()}）",\n'
        f'  "daily_notes": {{\n'
        f'    "YYYY-MM-DD": {{\n'
        f'      "summary": "当日沟通要点结论（1-2句）",\n'
        f'      "thought_analysis": "当日客户的想法与关注点",\n'
        f'      "intent_analysis": "当日客户的意图信号与态度变化",\n'
        f'      "next_action": "当日对应的后续动作建议"\n'
        f'    }}\n'
        f'  }}\n'
        f'}}'
    )
    llm_raw = call_crm_llm(
        app,
        db,
        system_prompt='你是严谨、洞察力极强的 CRM 客户心理与意图分析专家。只输出合法 JSON，严格忠于聊天记录与往来文件/图片识别事实，不编造信息。',
        user_prompt=llm_prompt,
        max_tokens=1800,
        temperature=0.2,
    )
    parsed = extract_json_object(llm_raw)
    if not parsed:
        return fallback

    merged_daily = dict(fallback['daily_notes'])
    raw_daily = parsed.get('daily_notes')
    if isinstance(raw_daily, dict):
        for day_key, note in raw_daily.items():
            if isinstance(note, dict) and day_key in merged_daily:
                merged_daily[day_key] = {
                    'summary': str(note.get('summary') or merged_daily[day_key]['summary']).strip()[:360],
                    'thought_analysis': str(note.get('thought_analysis') or merged_daily[day_key]['thought_analysis']).strip()[:300],
                    'intent_analysis': str(note.get('intent_analysis') or merged_daily[day_key]['intent_analysis']).strip()[:300],
                    'next_action': str(note.get('next_action') or merged_daily[day_key]['next_action']).strip()[:240],
                }

    raw_concerns = parsed.get('key_concerns')
    concerns = (
        [str(x).strip()[:80] for x in raw_concerns if str(x).strip()][:5]
        if isinstance(raw_concerns, list) and raw_concerns
        else fallback['key_concerns']
    )
    lvl = str(parsed.get('suggested_follow_level') or fallback['suggested_follow_level']).strip()
    if not any(lvl.startswith(prefix) for prefix in ('A-', 'B-', 'C-', 'D-', 'E-')):
        lvl = fallback['suggested_follow_level']

    return {
        'ai_mode': 'llm',
        'thought_process': str(parsed.get('thought_process') or fallback['thought_process']).strip()[:600],
        'intent_level': str(parsed.get('intent_level') or fallback['intent_level']).strip()[:40],
        'intent_signals': str(parsed.get('intent_signals') or fallback['intent_signals']).strip()[:500],
        'key_concerns': concerns,
        'recommended_strategy': str(parsed.get('recommended_strategy') or fallback['recommended_strategy']).strip()[:500],
        'customer_needs': str(parsed.get('customer_needs') or fallback['customer_needs']).strip()[:300],
        'health_mentions': str(parsed.get('health_mentions') or fallback['health_mentions']).strip()[:300],
        'family_mentions': str(parsed.get('family_mentions') or fallback['family_mentions']).strip()[:240],
        'suggested_follow_level': lvl,
        'suggested_next_follow_up': str(parsed.get('suggested_next_follow_up') or fallback['suggested_next_follow_up']).strip()[:20],
        'source_guess': source_guess,
        'daily_notes': merged_daily,
        'analyzed_media_count': analyzed_media_count,
    }


def get_owner_manual_context(db, user) -> str:
    docs = shared_documents(db, user)
    manuals = [
        d for d in docs
        if (d.payload or {}).get('category_id') == 'owner-manual'
        or str((d.payload or {}).get('category_path') or '').startswith('1-老板说明书')
    ]
    if not manuals:
        return ''
    parts = [f"【{d.payload.get('title', '老板说明书')}】\n{str(d.payload.get('text') or '')[:1800]}" for d in manuals[:2]]
    return '\n\n'.join(parts)


def _heuristic_business_filter(conv: dict[str, Any], config: dict[str, Any]) -> tuple[bool, str]:
    mode = str(config.get('filter_mode') or 'ai_business')
    tags = [t.lower() for t in conv.get('wechat_tags') or []]
    meta = f"{conv.get('wechat_name', '')} {conv.get('wechat_remark', '')} {' '.join(tags)}".lower()
    whitelist = [str(w).strip().lower() for w in (config.get('whitelist_tags') or []) if str(w).strip()]
    if mode == 'all':
        return True, '全量导入模式'
    if mode == 'label_whitelist':
        if not whitelist:
            return True, '未配置白名单标签，默认放行'
        matched = [w for w in whitelist if w in meta]
        if matched:
            return True, f'命中微信标签/备注规则：{", ".join(matched)}'
        return False, f'未命中微信白名单标签（期望包含：{", ".join(whitelist)}）'
    # ai_business fallback heuristic
    if whitelist and any(w in meta for w in whitelist):
        return True, '命中微信客户标签'
    text = conv.get('raw_text', '')
    hits = [kw for kw in DEFAULT_BUSINESS_KEYWORDS if kw in text]
    if hits:
        return True, f'命中业务关键词：{", ".join(hits[:5])}'
    return False, '未检测到保险/咨询业务相关内容'


def _heuristic_summarize_chat(conv: dict[str, Any], source_guess: str) -> dict[str, Any]:
    text = conv.get('raw_text', '')
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.startswith('#')]
    # Pick informative business lines
    key_lines = [ln for ln in lines if any(kw in ln for kw in DEFAULT_BUSINESS_KEYWORDS)]
    selected = key_lines[:6] if key_lines else lines[-5:]
    summary_bits = []
    for ln in selected[:3]:
        clean = re.sub(r'^\[[^\]]+\]\s*', '', ln).strip('-• ')
        if len(clean) > 90:
            clean = clean[:87] + '...'
        if clean:
            summary_bits.append(clean)
    summary = '；'.join(summary_bits) if summary_bits else f'与 {conv["wechat_name"]} 进行了微信沟通（共 {conv["message_count"]} 条消息）。'

    # Detect health mentions (match compound terms first)
    health_kws = ('甲状腺结节', '乳腺结节', '肺结节', '结节', '体检', '高血压', '糖尿病', '息肉', '囊肿', '甲亢', '甲减', '脂肪肝', '住院', '手术', '异常', '乙肝', '既往症', '乳腺', '甲状腺')
    health_hits = [kw for kw in health_kws if kw in text]
    health_mentions = '提及体况/异常线索：' + '、'.join(dict.fromkeys(health_hits)) if health_hits else ''

    # Detect family mentions
    family_kws = ('老公', '老婆', '配偶', '爱人', '孩子', '宝宝', '儿子', '女儿', '爸爸', '妈妈', '父母', '岳母', '公婆', '老人', '一家')
    family_hits = [kw for kw in family_kws if kw in text]
    family_mentions = '涉及家庭成员：' + '、'.join(dict.fromkeys(family_hits)) if family_hits else ''

    # Detect product / demand mentions
    demand_kws = ('重疾', '百万医疗', '医疗险', '意外险', '定期寿险', '增额终身寿', '年金', '养老年金', '储蓄险', '教育金', '防癌', '护理险', '预算', '方案', '对比')
    demand_hits = [kw for kw in demand_kws if kw in text]
    needs = '关注保障方向：' + '、'.join(dict.fromkeys(demand_hits)) if demand_hits else '初步咨询需求，待进一步挖掘家庭保障缺口'

    # Follow level heuristic
    if any(w in text for w in ('投保', '已买', '签单', '保单号', '生效', '付款', '转你')):
        level = 'D-已成交老客'
    elif any(w in text for w in ('方案', '报价', '计划书', '核保', '体检报告', '健康告知', '预算')):
        level = 'A-高意向'
    elif any(w in text for w in ('了解一下', '先看看', '重疾', '医疗险', '养老', '储蓄')):
        level = 'B-持续跟进'
    else:
        level = 'C-潜在培育'

    next_date = (date.fromisoformat(business_today()) + timedelta(days=2 if level.startswith('A') else 5)).isoformat()
    return {
        'summary': summary[:300],
        'customer_needs': needs[:300],
        'health_mentions': health_mentions[:300],
        'family_mentions': family_mentions[:200],
        'suggested_follow_level': level,
        'suggested_next_follow_up': next_date,
        'next_action': '核对体况与保单需求，推进针对性方案沟通' if health_hits or level.startswith('A') else '发送科普资料并跟进核心需求',
        'source_guess': source_guess,
        'key_quotes': [ln[:140] for ln in selected[:4]],
    }


def process_wechat_conversation(
    app,
    db,
    user,
    conv: dict[str, Any],
    config: dict[str, Any],
    *,
    owner_manual_text: str = '',
    existing_customer: dict[str, Any] | None = None,
    existing_followups: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run the 3-step pipeline: (1) business filter, (2) AI summarize, (3) build KB archive markdown."""
    source_rules = config.get('source_tag_rules') or DEFAULT_SOURCE_TAG_RULES
    source_guess = conv.get('source_hint') or infer_source_from_text(
        wechat_name=conv['wechat_name'],
        wechat_remark=conv.get('wechat_remark', ''),
        wechat_tags=conv.get('wechat_tags') or [],
        raw_text=conv.get('raw_text', ''),
        rules=source_rules,
    )

    filter_mode = str(config.get('filter_mode') or 'ai_business')
    custom_skill = str(config.get('summary_skill_prompt') or '').strip() or DEFAULT_SUMMARY_SKILL_PROMPT
    raw_sample = conv['raw_text'][:10000]

    # Step 1 & 2 combined into a single LLM call when filter_mode == 'ai_business' (or summary call after whitelist filter)
    if filter_mode == 'label_whitelist':
        passed, reason = _heuristic_business_filter(conv, config)
        if not passed:
            return {
                'business_relevant': False,
                'relevance_reason': reason,
                'source_guess': source_guess,
                'ai_mode': 'rule_filtered',
            }

    history_hint = ''
    if existing_followups:
        recent = [f"- {f.get('contact_date', '')}: {f.get('summary', '')}" for f in existing_followups[:5]]
        history_hint = '\n已有历史跟进记录（供保持连贯性，勿重复啰嗦）：\n' + '\n'.join(recent)

    llm_prompt = (
        f"请依据以下「老板业务说明书」与「总结规则 Skill」，对这段本地微信聊天记录执行两步加工：\n"
        f"第一步：判断该会话是否与老板的主营业务（如保险咨询、家庭保障、保单服务、理赔、客户需求等）相关（过滤掉纯亲友闲聊/快递外卖/广告群发）。\n"
        f"第二步：若相关，请提炼结论性 CRM 跟进摘要、客户需求、家庭成员线索、体况/体检线索、客户来源判断、跟进等级与下次跟进建议。\n\n"
        f"【老板业务说明书】\n{owner_manual_text or '主营业务：保险经纪/家庭保障规划咨询与保单服务'}\n\n"
        f"【总结规则 Skill】\n{custom_skill}\n\n"
        f"【微信联系人信息】\n"
        f"- 微信名称：{conv['wechat_name']}\n"
        f"- 微信备注：{conv.get('wechat_remark') or '无'}\n"
        f"- 微信标签：{', '.join(conv.get('wechat_tags') or []) or '无'}\n"
        f"- 日期范围：{conv['chat_date_range']}（共 {conv['message_count']} 条消息）\n"
        f"{history_hint}\n\n"
        f"【微信聊天记录】\n{raw_sample}\n\n"
        f"请只返回严格 JSON 对象（不要代码围栏），字段如下：\n"
        f'{{"business_relevant": true/false, "relevance_reason": "简短判定理由", '
        f'"summary": "1-3句结论性沟通摘要（可直接放进CRM跟进记录）", '
        f'"customer_needs": "核心保障需求与预算", '
        f'"health_mentions": "提及的体况/体检异常/健康告知线索，无则空字符串", '
        f'"family_mentions": "提及的家庭成员信息，无则空字符串", '
        f'"suggested_follow_level": "A-高意向|B-持续跟进|C-潜在培育|D-已成交老客|E-暂缓", '
        f'"suggested_next_follow_up": "YYYY-MM-DD（基于今日 {business_today()} 建议的下次跟进日期）", '
        f'"next_action": "下一步建议动作", '
        f'"source_guess": "抖音|小红书|视频号|公众号|转介绍|缘故|老客复购|微信私域", '
        f'"key_quotes": ["最多4条关键客户原话"]}}'
    )

    llm_raw = call_crm_llm(
        app,
        db,
        system_prompt='你是严谨的保险 CRM 沟通分析助手。只输出合法 JSON，不编造聊天记录中没有出现的事实。',
        user_prompt=llm_prompt,
        max_tokens=1200,
        temperature=0.15,
    )
    parsed = extract_json_object(llm_raw)

    if parsed is not None:
        ai_mode = 'llm'
        if filter_mode == 'all':
            business_relevant = True
            relevance_reason = str(parsed.get('relevance_reason') or '全量导入模式')
        elif filter_mode == 'label_whitelist':
            business_relevant = True
            relevance_reason = '命中微信标签白名单'
        else:
            business_relevant = bool(parsed.get('business_relevant', True))
            relevance_reason = str(parsed.get('relevance_reason') or ('业务相关会话' if business_relevant else '非业务日常聊天'))
        if not business_relevant:
            return {
                'business_relevant': False,
                'relevance_reason': relevance_reason,
                'source_guess': source_guess,
                'ai_mode': ai_mode,
            }
        extracted = {
            'summary': str(parsed.get('summary') or '').strip(),
            'customer_needs': str(parsed.get('customer_needs') or '').strip(),
            'health_mentions': str(parsed.get('health_mentions') or '').strip(),
            'family_mentions': str(parsed.get('family_mentions') or '').strip(),
            'suggested_follow_level': str(parsed.get('suggested_follow_level') or 'B-持续跟进').strip(),
            'suggested_next_follow_up': str(parsed.get('suggested_next_follow_up') or '').strip(),
            'next_action': str(parsed.get('next_action') or '').strip(),
            'source_guess': str(parsed.get('source_guess') or source_guess).strip() or source_guess,
            'key_quotes': [str(q).strip() for q in (parsed.get('key_quotes') or []) if str(q).strip()][:4],
        }
        if not extracted['summary']:
            extracted.update(_heuristic_summarize_chat(conv, source_guess))
    else:
        ai_mode = 'heuristic'
        passed, relevance_reason = _heuristic_business_filter(conv, config)
        if not passed:
            return {
                'business_relevant': False,
                'relevance_reason': relevance_reason,
                'source_guess': source_guess,
                'ai_mode': ai_mode,
            }
        business_relevant = True
        extracted = _heuristic_summarize_chat(conv, source_guess)

    # Validate suggested_next_follow_up format
    if not re.fullmatch(r'20\d{2}-\d{2}-\d{2}', extracted.get('suggested_next_follow_up') or ''):
        extracted['suggested_next_follow_up'] = (date.fromisoformat(business_today()) + timedelta(days=3)).isoformat()

    # Step 3: Build structured KB summary Markdown
    quotes_md = '\n'.join(f'- {q}' for q in extracted['key_quotes']) if extracted['key_quotes'] else '- （本次同步暂无提炼原话）'
    summary_md = (
        f"# 客户微信沟通归纳：{conv['wechat_name']}\n\n"
        f"- **微信名称**：{conv['wechat_name']}\n"
        f"- **微信备注**：{conv.get('wechat_remark') or '—'}\n"
        f"- **微信标签**：{', '.join(conv.get('wechat_tags') or []) or '—'}\n"
        f"- **识别来源**：{extracted['source_guess']}\n"
        f"- **沟通时间范围**：{conv['chat_date_range']}（共 {conv['message_count']} 条消息）\n"
        f"- **建议跟进等级**：{extracted['suggested_follow_level']}\n"
        f"- **建议下次跟进**：{extracted['suggested_next_follow_up']}\n"
        f"- **归纳方式**：{'AI 大模型自动归纳' if ai_mode == 'llm' else '本地规则引擎归纳（未配置模型时自动降级）'}\n\n"
        f"## 一、本次沟通结论\n{extracted['summary']}\n\n"
        f"## 二、核心需求与关注点\n{extracted['customer_needs'] or '待补充'}\n\n"
        f"## 三、家庭成员线索\n{extracted['family_mentions'] or '暂无明确提及'}\n\n"
        f"## 四、体况与健康告知线索\n{extracted['health_mentions'] or '暂无明确提及'}\n\n"
        f"## 五、下一步跟进建议\n{extracted['next_action'] or '按期回访并完善保障方案'}\n\n"
        f"## 六、客户关键原话摘录\n{quotes_md}\n"
    )
    return {
        'business_relevant': True,
        'relevance_reason': relevance_reason,
        'ai_mode': ai_mode,
        **extracted,
        'summary_markdown': summary_md,
    }


def summarize_medical_report(
    app,
    db,
    *,
    customer_name: str,
    member_name: str,
    relation: str,
    report_date: str,
    report_text: str,
    previous_summary: str = '',
) -> dict[str, Any]:
    """Generate structured medical abnormality summary suitable for underwriting review."""
    prev_block = f'\n【该成员历史体检总结（请做增量合并对比变化）】\n{previous_summary[:3000]}\n' if previous_summary else ''
    prompt = (
        f"请对以下客户家庭成员的体检报告内容进行结构化异常总结，方便保险顾问核对健康告知与核保条件。\n"
        f"客户：{customer_name} ｜ 成员：{member_name}（{relation}）｜ 报告日期：{report_date or '未注明'}\n"
        f"{prev_block}\n"
        f"【本次体检报告原文】\n{report_text[:12000]}\n\n"
        f"请只返回 JSON 对象（不要代码围栏）：\n"
        f'{{"abnormal_items": [{{"item": "异常项目", "value": "检查值/描述", "severity": "高关注|中度观察|轻度常规", "underwriting_hint": "医疗险/重疾险核保关注点"}}], '
        f'"underwriting_notes": "综合核保与健康告知要点（分医疗险、重疾险、寿险说明）", '
        f'"follow_up_checks": ["建议向客户核实或补充的复查/病历资料"], '
        f'"summary_markdown": "完整排版好的结构化体检异常总结 Markdown"}}'
    )
    llm_raw = call_crm_llm(
        app,
        db,
        system_prompt='你是专业的保险核保医学资料整理助手。只基于原文提取异常项，绝不编造检查数值，输出合法 JSON。',
        user_prompt=prompt,
        max_tokens=1600,
        temperature=0.1,
    )
    parsed = extract_json_object(llm_raw)
    if parsed and str(parsed.get('summary_markdown') or '').strip():
        return {
            'abnormal_items': parsed.get('abnormal_items') if isinstance(parsed.get('abnormal_items'), list) else [],
            'underwriting_notes': str(parsed.get('underwriting_notes') or '').strip(),
            'follow_up_checks': parsed.get('follow_up_checks') if isinstance(parsed.get('follow_up_checks'), list) else [],
            'ai_summary': str(parsed['summary_markdown']).strip(),
            'ai_mode': 'llm',
        }

    # Deterministic structured fallback (supports realistic ultrasound phrasing like "甲状腺右叶见...结节")
    abnormal_patterns = [
        ('甲状腺结节', r'甲状腺[^，。；\n]{0,20}结节|TI-RADS', '高关注', '核对 TI-RADS 分级、大小及是否穿刺，影响重疾/医疗险核保'),
        ('乳腺结节', r'乳腺[^，。；\n]{0,20}结节|BI-RADS', '高关注', '核对 BI-RADS 分级及近半年复查超声，影响医疗/重疾险'),
        ('肺结节', r'肺[^，。；\n]{0,20}结节', '高关注', '核对结节直径、实性/磨玻璃性质及随访是否增大，医疗/重疾重点核保项'),
        ('高血压', r'高血压|血压偏高', '高关注', '核对血压分级、服药情况及有无并发症'),
        ('糖尿病', r'糖尿病|血糖偏高|糖化血红蛋白', '高关注', '核对空腹血糖、糖化血红蛋白及并发症，通常需考虑防癌/免健告医疗险'),
        ('乙肝', r'乙肝|乙型肝炎|HBsAg', '高关注', '核对大小三阳、肝功能及 HBV-DNA 病毒载量'),
        ('息肉', r'息肉', '中度观察', '核对部位（胆囊/胃肠/宫颈）、大小及是否切除病理'),
        ('囊肿', r'囊肿', '轻度常规', '核对部位（肝/肾/卵巢）与直径，多数单发小囊肿可标体或除外'),
        ('脂肪肝', r'脂肪肝', '轻度常规', '核对轻/中/重度及肝功能转氨酶是否正常'),
        ('血脂异常', r'血脂|甘油三酯|低密度脂蛋白|胆固醇', '中度观察', '核对甘油三酯、低密度脂蛋白数值及是否合并高血压/肥胖'),
        ('尿酸偏高', r'尿酸|痛风', '中度观察', '核对尿酸值及有无痛风发作史'),
        ('心电图异常', r'心电图|窦性|ST-T|早搏', '中度观察', '核对具体异常类型（窦性心律不齐一般影响小，ST-T改变需复查）'),
        ('转氨酶升高', r'转氨酶|ALT|AST', '中度观察', '核对 ALT/AST 超标倍数及原因，建议复查肝功能'),
    ]
    found_items = []
    for label, pattern, sev, hint in abnormal_patterns:
        if re.search(pattern, report_text, flags=re.I):
            snippet = ''
            for ln in report_text.splitlines():
                if re.search(pattern, ln, flags=re.I):
                    snippet = ln.strip()[:100]
                    break
            found_items.append({'item': label, 'value': snippet or f'报告中提及{label}', 'severity': sev, 'underwriting_hint': hint})

    if not found_items:
        lines = [ln.strip() for ln in report_text.splitlines() if any(k in ln for k in ('异常', '偏高', '偏低', '阳性', '增高', '建议', '复查', '↑', '↓'))]
        for ln in lines[:6]:
            found_items.append({'item': '异常提示', 'value': ln[:100], 'severity': '中度观察', 'underwriting_hint': '建议结合原报告核对健康告知'})

    items_md = '\n'.join(
        f"| {it['item']} | {it['severity']} | {it['value']} | {it['underwriting_hint']} |"
        for it in found_items
    ) if found_items else '| 未检出明显关键词异常 | 轻度常规 | 请人工复核原报告全文 | 常规核对健康告知即可 |'

    notes = (
        f"共识别 {len(found_items)} 项需关注的体检异常项。"
        + ('存在高关注核保项，建议优先准备复查报告并走智能核保/预核保。' if any(i['severity'] == '高关注' for i in found_items) else '整体风险可控，投保前按产品健康告知逐条核对。')
    )
    follow_checks = ['确认近 2 年内是否有住院/手术/长期服药记录', '如有结节/息肉请补充最新一次 B 超/CT 完整影像描述']
    prev_section = f"\n## 五、历史体检结论对照\n已保留该成员过往体检档案以便纵向追踪变化。\n" if previous_summary else ''
    summary_md = (
        f"# 体检报告异常总结：{member_name}（{relation}）\n\n"
        f"- **所属客户**：{customer_name}\n"
        f"- **报告日期**：{report_date or business_today()}\n"
        f"- **分析引擎**：本地核保结构化规则（配置大模型后自动升级深度医学解读）\n\n"
        f"## 一、异常指标分级清单\n"
        f"| 异常项目 | 关注级别 | 报告原文摘录 | 核保关注点 |\n"
        f"| --- | --- | --- | --- |\n"
        f"{items_md}\n\n"
        f"## 二、健康告知与核保综合要点\n{notes}\n\n"
        f"## 三、建议向客户核实/补充资料\n"
        + '\n'.join(f'- {c}' for c in follow_checks)
        + prev_section
    )
    return {
        'abnormal_items': found_items,
        'underwriting_notes': notes,
        'follow_up_checks': follow_checks,
        'ai_summary': summary_md,
        'ai_mode': 'heuristic',
    }


def generate_product_recommendation(
    app,
    db,
    user,
    *,
    customer: dict[str, Any],
    family_members: list[dict[str, Any]],
    medical_reports: list[dict[str, Any]],
    policies: list[dict[str, Any]],
    followups: list[dict[str, Any]],
    demand_notes: str = '',
) -> dict[str, Any]:
    """Match shared Knowledge Base `2-产品库` products to customer profile & generate a proposal."""
    all_docs = shared_documents(db, user)
    product_docs = [
        d for d in all_docs
        if str((d.payload or {}).get('category_path') or '').startswith('2-产品库')
        or str((d.payload or {}).get('category_id') or '').startswith('product-')
    ]
    # Prefer verified product docs, fall back to pending product docs if none verified yet
    verified_products = [d for d in product_docs if verified_document(d)]
    candidate_products = verified_products if verified_products else [
        d for d in product_docs if (d.payload or {}).get('status') not in ('template', 'archived')
    ]

    query_parts = [
        demand_notes,
        customer.get('summary') or '',
        ' '.join(f.get('summary') or '' for f in followups[:5]),
        ' '.join(m.get('health_notes') or '' for m in family_members),
        ' '.join(r.get('underwriting_notes') or '' for r in medical_reports[:5]),
    ]
    query_text = '\n'.join(p for p in query_parts if p).strip() or '家庭保障 医疗险 重疾险 意外险 寿险'

    # Rank product docs using shared search_documents if verified, else keyword overlap
    matched_sources: list[dict[str, Any]] = []
    if verified_products:
        matched_sources = search_documents(
            verified_products,
            query_text[:500],
            limit=8,
            detail=query_text,
            preferred_groups=('product',),
        )
    if not matched_sources and candidate_products:
        for d in candidate_products[:8]:
            p = d.payload or {}
            matched_sources.append({
                'id': d.id,
                'title': p.get('title') or '未命名产品资料',
                'category_path': p.get('category_path') or '2-产品库',
                'excerpt': str(p.get('text') or '')[:1200],
            })

    owner_manual = get_owner_manual_context(db, user)
    members_desc = '\n'.join(
        f"- {m.get('name', '成员')}（{m.get('relation', '本人')}，年龄：{m.get('age') or '未知'}，职业：{m.get('occupation') or '未知'}，体况：{m.get('health_notes') or '无备注'}）"
        for m in family_members
    ) or '- 暂未登记家庭成员，默认围绕客户本人配置'
    med_desc = '\n'.join(
        f"- {r.get('member_name', '')}（{r.get('report_date', '')}）：{r.get('underwriting_notes') or str(r.get('ai_summary') or '')[:260]}"
        for r in medical_reports[:6]
    ) or '- 暂无体检异常记录'
    policy_desc = '\n'.join(
        f"- {p.get('member_name', '')} | {p.get('category', '')} | {p.get('product_name', '')} | 保额 {p.get('coverage_amount') or '—'} | 年交 {p.get('annual_premium') or '—'} | 到期 {p.get('renewal_date') or '—'}"
        for p in policies[:12]
    ) or '- 暂无已有保单记录'
    products_desc = '\n\n'.join(
        f"【产品资料 {idx+1}：{s['title']}（{s.get('category_path', '')}）】\n{s.get('excerpt', '')[:1200]}"
        for idx, s in enumerate(matched_sources[:6])
    ) or '（当前知识库「2-产品库」暂无对应条款资料，请基于通用保障配置框架给出险种建议，并提示补充产品库）'

    prompt = (
        f"你是一位专业保险规划师。请结合共享知识库中的「产品库资料」与「老板说明书」，为下方客户输出一份结构清晰、可直接给客户阅读的家庭保障配置推荐方案。\n\n"
        f"【老板定位】\n{owner_manual[:1000] or '客观专业、以客户家庭实际风险缺口和核保可行性为核心'}\n\n"
        f"【客户档案】\n"
        f"- 客户：{customer.get('name') or customer.get('wechat_name')}（微信：{customer.get('wechat_name') or '—'}，来源：{customer.get('source') or '—'}）\n"
        f"- 客户背景/需求：{demand_notes or customer.get('summary') or '家庭基础保障配置'}\n\n"
        f"【家庭成员】\n{members_desc}\n\n"
        f"【体检与健康告知线索】\n{med_desc}\n\n"
        f"【现有保单情况】\n{policy_desc}\n\n"
        f"【共享知识库 2-产品库匹配资料（优先从中选品，严禁编造费率）】\n{products_desc}\n\n"
        f"请只返回 JSON 对象（不要代码围栏）：\n"
        f'{{"recommended_products": [{{"member": "被保人", "category": "险种", "product_name": "产品名称", "reason": "推荐理由与体况匹配点", "underwriting_tip": "健康告知/核保注意"}}], '
        f'"proposal_markdown": "排版精美的家庭保障配置方案 Markdown（包含：1. 家庭风险与缺口诊断；2. 推荐配置清单表格；3. 核保与健康告知特别提醒；4. 已有保单衔接建议；5. 下一步沟通话术）"}}'
    )
    llm_raw = call_crm_llm(
        app,
        db,
        system_prompt='你是专业、克制、严谨的家庭保障规划师。必须优先依据产品库资料推荐，不编造具体保费和未核实条款，只输出合法 JSON。',
        user_prompt=prompt,
        max_tokens=2200,
        temperature=0.2,
    )
    parsed = extract_json_object(llm_raw)
    kb_ids = [s['id'] for s in matched_sources]
    if parsed and str(parsed.get('proposal_markdown') or '').strip():
        return {
            'recommended_products': parsed.get('recommended_products') if isinstance(parsed.get('recommended_products'), list) else [],
            'content_md': str(parsed['proposal_markdown']).strip(),
            'product_kb_ids': kb_ids,
            'matched_kb_titles': [s['title'] for s in matched_sources],
            'ai_mode': 'llm',
        }

    # Deterministic structured fallback using real matched 2-产品库 entries
    recs = []
    has_health_risk = any(
        r.get('abnormal_items') or any(k in (r.get('underwriting_notes') or '') for k in ('结节', '高关注', '高血压', '糖尿病'))
        for r in medical_reports
    )
    if matched_sources:
        for src in matched_sources[:4]:
            cat_name = (src.get('category_path') or '2-产品库').split('/')[-1]
            recs.append({
                'member': family_members[0].get('name', '本人') if family_members else (customer.get('name') or '本人'),
                'category': cat_name,
                'product_name': src['title'],
                'reason': f"来自共享知识库「{src.get('category_path', '2-产品库')}」，与客户当前咨询需求匹配",
                'underwriting_tip': '投保前请对照该成员体检异常总结逐条核对健康告知' if has_health_risk else '按常规健康告知核对即可',
            })
    else:
        default_slots = [
            ('医疗险', '简易健告/常规百万医疗险' if has_health_risk else '常规百万医疗险', '兜底大额住院与外购药风险'),
            ('重疾险', '长期/终身重疾险', '弥补大病康复期收入损失'),
            ('意外险', '综合大意外险', '高杠杆覆盖日常意外医疗与伤残风险'),
        ]
        for cat, pname, reason in default_slots:
            recs.append({
                'member': family_members[0].get('name', '本人') if family_members else (customer.get('name') or '本人'),
                'category': cat,
                'product_name': pname,
                'reason': reason,
                'underwriting_tip': '建议先上传实际产品条款至「知识库 / 2-产品库」以生成精确核保匹配',
            })

    table_rows = '\n'.join(
        f"| {r['member']} | {r['category']} | {r['product_name']} | {r['reason']} | {r['underwriting_tip']} |"
        for r in recs
    )
    kb_note = (
        '本次方案已自动引用共享知识库 `2-产品库` 资料：' + '、'.join(f"《{s['title']}》" for s in matched_sources)
        if matched_sources
        else '提示：当前共享知识库 `2-产品库` 暂无已入库产品条款，建议先在共享知识库导入产品资料后重新生成精确匹配方案。'
    )
    content_md = (
        f"# 家庭保障配置建议方案 — {customer.get('name') or customer.get('wechat_name')}\n\n"
        f"- **生成日期**：{business_today()}\n"
        f"- **客户需求**：{demand_notes or customer.get('summary') or '家庭基础风险保障梳理'}\n"
        f"- **知识库联动**：{kb_note}\n\n"
        f"## 一、家庭现状与保障诊断\n"
        f"### 家庭成员\n{members_desc}\n\n"
        f"### 体检与健康告知提示\n{med_desc}\n\n"
        f"### 已有保单梳理\n{policy_desc}\n\n"
        f"## 二、智能推荐配置清单\n"
        f"| 被保人 | 险种分类 | 推荐产品/方向 | 匹配理由 | 健康告知/核保提示 |\n"
        f"| --- | --- | --- | --- | --- |\n"
        f"{table_rows}\n\n"
        f"## 三、下一步沟通建议\n"
        f"1. 与客户确认核心预算区间与优先保障顺序（先医疗意外兜底，再补重疾与储蓄/养老）；\n"
        f"2. 如有体检异常项，优先核对具体分级报告再确认最终可投保产品；\n"
        f"3. 本方案支持点击「打印 / 导出 PDF」直接发送给客户沟通。\n"
    )
    return {
        'recommended_products': recs,
        'content_md': content_md,
        'product_kb_ids': kb_ids,
        'matched_kb_titles': [s['title'] for s in matched_sources],
        'ai_mode': 'heuristic',
    }
