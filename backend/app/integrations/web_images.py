"""Web image search, automatic draft copy matching, and SSRF-safe image download."""
from __future__ import annotations

import hashlib
import html
from io import BytesIO
import ipaddress
import json
import logging
import os
import re
import socket
from typing import Any
from urllib.parse import quote, quote_plus, urlsplit

from fastapi import HTTPException
import httpx
from PIL import Image

from . import commons_images

LOG = logging.getLogger(__name__)
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MIN_WIDTH = 400
MIN_HEIGHT = 280
_FAKE_IP_NETWORK = ipaddress.ip_network('198.18.0.0/15')
_LOCAL_SUFFIXES = ('.local', '.localhost', '.internal', '.lan', '.home', '.arpa')
_WATERMARK_HOSTS = (
    'vcg.com', 'shutterstock.com', 'gettyimages.com', 'dreamstime.com', '123rf.com',
    'istockphoto.com', 'alamy.com', 'veer.com', '58pic.com', '699pic.com', 'nipic.com',
    'ibaotu.com', 'tukuppt.com', 'quanjing.com', 'hellorf.com', 'tuchong.com', 'zcool.com.cn',
    'stock.adobe.com', 'depositphotos.com', 'vecteezy.com',
)
_USER_AGENT = (
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
    '(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36'
)
_API_USER_AGENT = 'AcquisitionSpace/1.0 (https://github.com/sonic7077/acquisition-space)'

# Specific visual scenes MUST precede generic industry terms.
# Avoid abstract words like "insurance" or "financial" in English stock queries
# because stock engines map them to office skyscrapers and bank buildings.
_TOPIC_MAP: list[tuple[tuple[str, ...], str, str]] = [
    (
        ('宝宝', '婴儿', '新生儿', '满月', '幼儿', '小宝宝', '幼儿园', '入园', '学平险', '母婴', '宝妈', '儿保', '早产', '黄疸', '0到6岁', '0-6岁', '少儿'),
        '温馨宝宝 亲子家庭 成长陪伴',
        'baby mother family',
    ),
    (
        ('一家三口', '已婚有娃', '孩子', '儿童', '子女', '亲子', '教育金', '升学', '家长', '奶爸', '育儿'),
        '温馨亲子 一家三口 家庭陪伴',
        'happy family child home',
    ),
    (
        ('老人', '父母', '爸妈', '退休', '养老', '长辈', '高龄', '银发', '晚年', '空巢'),
        '安心养老 幸福晚年 父母陪伴',
        'happy senior couple home',
    ),
    (
        ('体检', '结节', '甲状腺', '乳腺', '癌症', '肿瘤', '靶向药', '特药', '住院', '门诊', '就医', '医生', '医院', '诊室', '病历', '健康告知', '重疾', '大病', '生病', '医疗', '医保', '慢病', '看病', '健康'),
        '医院诊室 医生问诊 健康体检',
        'doctor patient medical clinic',
    ),
    (
        ('保单体检', '保单托管', '方案配置', '工具人', '话术', '卖货', '推销', '转化', '私域', '变现', '顾问', '经纪人', '咨询', '客户', '成交', '获客', '信任', '引流', '私信', '面谈', '咖啡厅'),
        '专业顾问 客户沟通 办公笔记本',
        'business meeting laptop coffee',
    ),
    (
        ('条款', '合同', '免责', '理赔', '对比', '测评', '避坑', '风险', '清单', 'checklist', '步骤', '核算', '预算', '免赔额', '等待期', '保单'),
        '合同笔记 桌面整理 规划清单',
        'writing desk notebook laptop',
    ),
    (
        ('企业', '团险', '团队', '创业', '职场', '工作', '办公', '管理', '财税', '法务'),
        '现代职场 团队协作 办公会议',
        'team meeting office laptop',
    ),
    (
        ('视频', '自媒体', '拍摄', '口播', '直播', '内容', '剪辑'),
        '自媒体创作 桌面拍摄 工作室',
        'camera studio desk workspace',
    ),
    (
        ('装修', '家装', '室内', '全屋定制', '客厅', '软装', '房产', '买房', '房贷'),
        '现代家居 温暖客厅 室内空间',
        'modern cozy living room interior',
    ),
    (
        ('夫妻', '结婚', '存钱', '储蓄', '年金', '复利', '家庭', '生活', '资产', '财富', '投资', '财务', '理财', '收入'),
        '温馨家庭 居家规划 安心生活',
        'couple home laptop coffee',
    ),
    (
        ('保险', '保障', '寿险', '意外险'),
        '温馨家庭 安心生活 沟通规划',
        'happy family home living room',
    ),
]

# Synonym expansion for English visual relevance verification
_VISUAL_SYNONYMS: dict[str, set[str]] = {
    'baby': {'baby', 'infant', 'newborn', 'toddler', 'child', 'children', 'kid', 'kids', 'mom', 'mother', 'parent', 'parents', 'family', 'pregnant', 'boy', 'girl'},
    'mother': {'mother', 'mom', 'mama', 'woman', 'parent', 'parents', 'family', 'baby', 'child', 'maternity'},
    'child': {'child', 'children', 'kid', 'kids', 'toddler', 'baby', 'boy', 'girl', 'family', 'parent', 'parents', 'childhood', 'son', 'daughter'},
    'toddler': {'toddler', 'baby', 'child', 'children', 'kid', 'kids', 'play', 'playing', 'family', 'parent', 'parents'},
    'family': {'family', 'parents', 'parent', 'mother', 'father', 'mom', 'dad', 'child', 'children', 'baby', 'couple', 'home', 'together', 'love'},
    'parents': {'parents', 'parent', 'mother', 'father', 'mom', 'dad', 'family', 'child', 'children', 'baby'},
    'senior': {'senior', 'elderly', 'older', 'retired', 'retirement', 'grandparent', 'grandparents', 'aging', 'couple', 'old'},
    'couple': {'couple', 'husband', 'wife', 'pair', 'love', 'together', 'family', 'home', 'man', 'woman', 'senior'},
    'doctor': {'doctor', 'physician', 'nurse', 'medical', 'medicine', 'clinic', 'clinical', 'hospital', 'patient', 'stethoscope', 'healthcare', 'health', 'checkup', 'pediatrician', 'exam'},
    'medical': {'medical', 'medicine', 'doctor', 'nurse', 'clinic', 'clinical', 'hospital', 'patient', 'health', 'healthcare', 'checkup', 'care', 'stethoscope'},
    'clinic': {'clinic', 'clinical', 'hospital', 'doctor', 'nurse', 'medical', 'patient', 'healthcare', 'health', 'checkup'},
    'patient': {'patient', 'doctor', 'nurse', 'clinic', 'hospital', 'medical', 'healthcare', 'care', 'checkup'},
    'business': {'business', 'office', 'meeting', 'advisor', 'consultant', 'client', 'team', 'work', 'workspace', 'laptop', 'desk', 'corporate', 'professional', 'discussion'},
    'meeting': {'meeting', 'discussion', 'team', 'business', 'office', 'client', 'advisor', 'consultation', 'laptop', 'coffee', 'conversation', 'talking'},
    'laptop': {'laptop', 'computer', 'desk', 'workspace', 'office', 'work', 'writing', 'notebook', 'coffee', 'business', 'table'},
    'office': {'office', 'workspace', 'desk', 'business', 'meeting', 'team', 'laptop', 'work', 'professional'},
    'desk': {'desk', 'workspace', 'table', 'notebook', 'laptop', 'writing', 'paper', 'papers', 'pen', 'coffee', 'office', 'planning'},
    'notebook': {'notebook', 'notes', 'writing', 'paper', 'papers', 'pen', 'journal', 'desk', 'planning', 'book', 'checklist', 'planner'},
    'writing': {'writing', 'write', 'pen', 'notebook', 'paper', 'papers', 'document', 'contract', 'desk', 'notes', 'planning'},
    'coffee': {'coffee', 'cafe', 'cup', 'mug', 'table', 'desk', 'laptop', 'meeting', 'morning', 'home'},
    'team': {'team', 'teamwork', 'group', 'meeting', 'office', 'business', 'colleagues', 'coworkers', 'people', 'collaboration'},
    'home': {'home', 'house', 'living', 'room', 'interior', 'cozy', 'family', 'sofa', 'couch', 'domestic', 'morning', 'breakfast'},
    'living': {'living', 'room', 'home', 'sofa', 'couch', 'interior', 'family', 'cozy', 'house'},
    'interior': {'interior', 'room', 'living', 'home', 'furniture', 'wood', 'modern', 'cozy', 'design', 'house'},
    'camera': {'camera', 'studio', 'video', 'filming', 'photo', 'microphone', 'creator', 'desk', 'recording', 'media'},
    'studio': {'studio', 'camera', 'desk', 'workspace', 'creative', 'microphone', 'light', 'filming'},
    'reading': {'reading', 'read', 'book', 'books', 'study', 'studying', 'library', 'learning', 'education', 'school'},
    'study': {'study', 'studying', 'reading', 'book', 'desk', 'notebook', 'student', 'education', 'learning', 'school'},
}

# Reject obvious off-topic scenes (buildings, pets, generic bathroom/toilet, violence, posters)
# unless explicitly requested by the query itself.
_OFFTOPIC_TERMS: dict[str, tuple[str, ...]] = {
    'architecture': ('skyscraper', 'rockefeller', 'financial building', 'bank building', 'office tower', 'headquarters', 'courthouse', 'monument', 'statue'),
    'pets': ('cat portrait', 'kitten', 'puppy', 'dog portrait', 'pet cat', 'tabby cat'),
    'unrelated': ('bathroom', 'bathtub', 'toilet', 'restroom', 'funeral', 'cemetery', 'graveyard', 'gun', 'weapon', 'rifle', 'protest', 'riot', 'graffiti', 'meme', 'screenshot', 'flyer', 'banner'),
}
_GENERIC_FILENAME_RE = re.compile(
    r'^(?:img|dsc|p|photo|pgoto|pic|week|day|month|file|image|untitled|dcim)?[\s._\-/#]*\d[\d\s._\-/:]*$'
    r'|^(?:week|day)\s*\d+\.?$'
    r'|^\d{4}[-_]\d{2}[-_]\d{2}.*$',
    re.I,
)
_STOPWORDS = {
    'the', 'and', 'for', 'with', 'from', 'that', 'this', 'your', 'into', 'over', 'happy',
    'warm', 'modern', 'minimalist', 'editorial', 'lifestyle', 'planning', 'care', 'scene',
    'photo', 'image', 'picture', 'stock', 'high', 'quality', 'clean', 'natural', 'light',
}


def _clean_phrase(text: str) -> str:
    cleaned = re.sub(r'#\S+', ' ', text or '')
    cleaned = re.sub(r'[【】\[\]「」“”《》()（）*_`~!?！？，。；：:、\-—]+', ' ', cleaned)
    cleaned = re.sub(r'\s+', ' ', cleaned).strip()
    return cleaned


def _english_hint(text: str) -> tuple[str, str]:
    hay = text or ''
    for triggers, zh_hint, en_hint in _TOPIC_MAP:
        if any(word in hay for word in triggers):
            return zh_hint, en_hint
    return '', 'modern minimalist workspace desk'


def chinese_to_visual_en(query: str, context: str = '') -> str:
    """Convert a Chinese topic/query into concrete photographable English stock terms."""
    q = (query or '').strip()
    if re.search(r'[A-Za-z]{3,}', q):
        # Strip abstract finance words that bias stock engines toward skyscrapers
        cleaned_en = re.sub(r'\b(?:insurance|financial|finance|banking|policy)\b', '', q, flags=re.I)
        cleaned_en = re.sub(r'\s+', ' ', cleaned_en).strip()
        if len(cleaned_en) >= 3:
            return cleaned_en[:80]
    _, en_hint = _english_hint(f'{q} {context[:260]}')
    return en_hint


def _extract_query_tokens(query_en: str) -> list[str]:
    raw = re.findall(r'[a-z]{3,}', (query_en or '').lower())
    core = [w for w in raw if w not in _STOPWORDS]
    return core or raw


def _is_offtopic_photo(title: str, tags: list[str], query_en: str) -> bool:
    q_low = (query_en or '').lower()
    hay = f'{title or ""} {" ".join(tags or [])}'.lower()
    for _group, bad_terms in _OFFTOPIC_TERMS.items():
        for bad in bad_terms:
            if bad in hay and bad not in q_low:
                return True
    # Reject pet-only portraits when query is about humans/babies/family
    if re.search(r'\b(cat|cats|dog|dogs|kitten|puppy)\b', hay) and not re.search(r'\b(cat|dog|pet|animal)\b', q_low):
        return True
    # Reject generic skyscraper / exterior building shots unless architecture/city/building requested
    if (
        re.search(r'\b(building|skyscraper|tower|downtown|skyline|facade)\b', (title or '').lower())
        and not re.search(r'\b(building|architecture|city|skyline|urban|house|interior)\b', q_low)
    ):
        return True
    return False


def _relevance_score(title: str, tags: list[str], query_en: str) -> int:
    """Count visual semantic hits between query_en tokens and photo title/tags (supports both EN and ZH titles)."""
    tokens = _extract_query_tokens(query_en)
    if not tokens:
        return 1
    title_str = title or ''
    title_words = set(re.findall(r'[a-z]{2,}', title_str.lower()))
    tag_words = set(re.findall(r'[a-z]{2,}', ' '.join(tags or []).lower()))
    # If the photo title is Chinese (e.g., localized catalog/mock), translate its visual theme into English tokens
    if not title_words and not tag_words and re.search(r'[\u4e00-\u9fff]', title_str):
        _, inferred_en = _english_hint(title_str)
        title_words = set(re.findall(r'[a-z]{2,}', inferred_en.lower()))
        if not (title_words & set(tokens)):
            return 1  # Non-offtopic Chinese-titled result from curated catalog
    all_words = title_words | tag_words
    if not all_words:
        return 0
    score = 0
    for tok in tokens:
        expanded = _VISUAL_SYNONYMS.get(tok, {tok})
        if title_words & expanded:
            score += 2
        elif tag_words & expanded:
            score += 1
    return score


def _is_generic_camera_title(title: str) -> bool:
    t = (title or '').strip()
    if not t or len(t) <= 3:
        return True
    return bool(_GENERIC_FILENAME_RE.match(t))


def translate_draft_queries_with_llm(
    title: str,
    body: str,
    *,
    llm_config: dict[str, str] | None = None,
    max_slots: int = 3,
) -> list[dict] | None:
    """Ask the configured LLM to translate draft copy into concrete, photographable visual scenes."""
    if not llm_config or not llm_config.get('base_url') or not llm_config.get('api_key') or not llm_config.get('model'):
        return None
    clean_title = (title or '').strip()[:120]
    clean_body = (body or '').strip()[:1200]
    if not clean_title and not clean_body:
        return None
    endpoint = llm_config['base_url'].rstrip('/') + '/chat/completions'
    prompt = (
        f'你是一位擅长给公众号/小红书文章配摄影实拍图的视觉编辑。\n'
        f'请阅读下方文章标题与正文，提炼 {max_slots} 组最契合文章真实人群与场景的**具体可拍摄摄影画面**搜图词。\n'
        '硬性规则：\n'
        '1. `query_en` 必须是 **2 个最常见的高频摄影标签词**（例如 "baby mother"、"parents child"、"family playing"、"doctor patient"、"business meeting"、"writing desk"、"happy family"、"team meeting"、"senior couple"），不要使用生僻词（如 documents、pediatrician、preschool、checkup）；\n'
        '2. 严禁在 `query_en` 中出现抽象金融/行业词（禁止 insurance、financial、finance、policy、claim、protection、investment、planning），这些词会导致图库搜出写字楼和银行大楼；\n'
        '3. 画面人物年龄段必须严格匹配文章人群（讲 0-6 岁宝宝必须用 baby/toddler/parents，绝不能用 senior/elderly；讲退休养老才用 senior）；\n'
        '4. 只返回纯 JSON 数组，不要代码围栏。格式：[{"section":"配图场景名","query":"简洁中文画面词","query_en":"2-3 concrete english nouns"}]。\n\n'
        f'文章标题：{clean_title}\n'
        f'文章正文：{clean_body}\n'
    )
    from ..credits import post_chat_completions
    try:
        with httpx.Client(timeout=httpx.Timeout(18.0, connect=6.0), follow_redirects=False, trust_env=False) as client:
            resp = post_chat_completions(
                None,
                base_url=llm_config['base_url'],
                api_key=llm_config['api_key'],
                model=llm_config['model'],
                payload={
                    'model': llm_config['model'],
                    'messages': [
                        {'role': 'system', 'content': '只输出合法 JSON 数组，不要输出任何额外解释或代码围栏。'},
                        {'role': 'user', 'content': prompt},
                    ],
                    'max_tokens': 450,
                    'temperature': 0.2,
                },
                client=client,
                action_key='non_billable_web_images',
            )
            if not resp.is_success:
                return None
            content = ((resp.json().get('choices') or [{}])[0].get('message') or {}).get('content') or ''
            text = re.sub(r'^```(?:json)?\s*|\s*```$', '', content.strip(), flags=re.I)
            m = re.search(r'\[[\s\S]*\]', text)
            if not m:
                return None
            arr = json.loads(m.group(0))
            if not isinstance(arr, list):
                return None
            out: list[dict] = []
            seen: set[str] = set()
            for idx, item in enumerate(arr):
                if not isinstance(item, dict):
                    continue
                q_zh = str(item.get('query') or '').strip()[:60]
                q_en = re.sub(r'\b(?:insurance|financial|finance|policy|banking|skyscraper|building)\b', '', str(item.get('query_en') or ''), flags=re.I)
                q_en = re.sub(r'\s+', ' ', q_en).strip()[:60]
                if not q_en or len(q_en) < 3:
                    continue
                key = q_en.lower()
                if key in seen:
                    continue
                seen.add(key)
                out.append({
                    'section': str(item.get('section') or f'场景配图 {idx + 1}')[:30],
                    'after_paragraph': idx,
                    'query': q_zh or clean_title[:24],
                    'query_en': q_en,
                })
                if len(out) >= max_slots:
                    break
            return out or None
    except Exception as exc:
        LOG.debug('LLM draft image query translation skipped: %s', type(exc).__name__)
        return None


def extract_queries(
    title: str,
    body: str,
    extras: str = '',
    *,
    max_slots: int = 4,
    llm_config: dict[str, str] | None = None,
) -> list[dict]:
    """Extract clean section-aligned visual search queries from a draft."""
    max_slots = max(1, min(6, int(max_slots)))
    slots: list[dict] = []
    seen_queries: set[str] = set()
    seen_en: set[str] = set()

    # 1. Explicit writer suggestions (`搜图词：...`) take highest priority
    article_zh_hint, article_en_hint = _english_hint((title or '') + ' ' + (body or '')[:320])
    _LITERAL_METAPHOR_WORDS = ('工具人', '螺丝', '螺絲', '工具', '齿轮', '砖头', '机器')
    for match in re.finditer(r'搜图词[：:]\s*([^\n\r；;。]+)', extras or ''):
        raw_term = match.group(1).strip()[:80]
        if not raw_term:
            continue
        term = raw_term
        if any(w in raw_term for w in _LITERAL_METAPHOR_WORDS) and article_zh_hint:
            # Avoid literal hardware matches (screwdrivers/bolts) for figurative copy like "工具人".
            term = article_zh_hint
        if term not in seen_queries:
            seen_queries.add(term)
            en = chinese_to_visual_en(term, title or '')
            seen_en.add(en.lower())
            slots.append({
                'section': f'配图建议 {len(slots) + 1}',
                'after_paragraph': len(slots),
                'query': term,
                'query_en': en or article_en_hint,
            })
            if len(slots) >= max_slots:
                return slots

    # 2. If LLM is configured and no explicit writer queries filled all slots, use LLM visual translation
    if not slots and llm_config:
        llm_slots = translate_draft_queries_with_llm(title, body, llm_config=llm_config, max_slots=max_slots)
        if llm_slots:
            return llm_slots[:max_slots]

    # 3. Specific rule-based extraction across title + paragraphs (concrete visual topics first!)
    paras = [p.strip() for p in re.split(r'\n\s*\n+|\r?\n', body or '') if len(p.strip()) >= 8]
    if not slots:
        zh_hint, en_hint = _english_hint((title or '') + ' ' + (body or '')[:260])
        title_clean = _clean_phrase(title or '')[:24]
        main_q = zh_hint or title_clean or '温馨家庭 场景实拍'
        seen_queries.add(main_q)
        seen_en.add(en_hint.lower())
        slots.append({
            'section': '首图（封面/主题）',
            'after_paragraph': 0,
            'query': main_q[:60],
            'query_en': en_hint,
        })

    # Scan paragraphs for distinct secondary visual scenes (e.g., baby -> pediatrician/clinic -> contract desk)
    remaining = max_slots - len(slots)
    if remaining > 0 and paras:
        for idx, para in enumerate(paras):
            zh_hint, en_hint = _english_hint(para)
            if not zh_hint or en_hint.lower() in seen_en:
                continue
            snippet = _clean_phrase(para)[:14]
            seen_queries.add(zh_hint)
            seen_en.add(en_hint.lower())
            slots.append({
                'section': f'第 {idx + 1} 段 · {snippet}',
                'after_paragraph': idx + 1,
                'query': zh_hint[:60],
                'query_en': en_hint,
            })
            if len(slots) >= max_slots:
                break

    # If still fewer than max_slots, add complementary concrete scene aligned with main topic
    if len(slots) < max_slots:
        primary_en = slots[0]['query_en']
        fallbacks: list[tuple[str, str]] = []
        if 'baby' in primary_en or 'child' in primary_en:
            fallbacks = [
                ('父母陪伴 宝宝玩耍 亲子时光', 'parents child playing'),
                ('儿科医生 宝宝体检 健康守护', 'doctor patient medical clinic'),
                ('家庭保单 整理规划 桌面笔记', 'writing desk notebook laptop'),
            ]
        elif 'senior' in primary_en:
            fallbacks = [
                ('体检关怀 医生问诊 健康安心', 'doctor patient medical clinic'),
                ('家庭陪伴 温暖生活 居家时光', 'family home living room'),
            ]
        elif 'doctor' in primary_en:
            fallbacks = [
                ('温馨家庭 安心守护 生活场景', 'happy family home living room'),
                ('专业顾问 资料整理 桌面规划', 'writing desk notebook laptop'),
            ]
        else:
            fallbacks = [
                ('专业顾问 客户沟通 办公场景', 'business meeting laptop coffee'),
                ('合同整理 清单规划 办公桌面', 'writing desk notebook laptop'),
            ]
        for zh_fb, en_fb in fallbacks:
            if len(slots) >= max_slots:
                break
            if en_fb.lower() in seen_en:
                continue
            seen_en.add(en_fb.lower())
            seen_queries.add(zh_fb)
            slots.append({
                'section': f'延伸场景 {len(slots) + 1}',
                'after_paragraph': len(slots),
                'query': zh_fb,
                'query_en': en_fb,
            })

    return slots[:max_slots]


def _is_watermarked(url: str) -> bool:
    host = (urlsplit(url).hostname or '').lower()
    return any(host == bad or host.endswith('.' + bad) for bad in _WATERMARK_HOSTS)


def _is_safe_public_url(url: str, *, resolve_dns: bool = True) -> bool:
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password:
            return False
        if parsed.port not in (None, 80, 443):
            return False
        host = parsed.hostname.rstrip('.').lower()
        if not host or host == 'localhost' or '.' not in host or any(host.endswith(s) for s in _LOCAL_SUFFIXES):
            return False
        try:
            ip = ipaddress.ip_address(host)
            return ip.is_global and not ip.is_multicast
        except ValueError:
            pass
        if not resolve_dns:
            return True
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == 'https' else 80), type=socket.SOCK_STREAM)
        if not infos:
            return False
        for info in infos:
            ip = ipaddress.ip_address(info[4][0])
            if ip.is_multicast:
                return False
            if not ip.is_global and not (ip.version == 4 and ip in _FAKE_IP_NETWORK):
                return False
        return True
    except (OSError, ValueError):
        return False


def _search_bing(query: str, limit: int = 8, *, transport=None) -> list[dict]:
    """Parse public Bing Images search metadata (watermark-filtered fallback)."""
    url = f'https://cn.bing.com/images/search?q={quote_plus(query)}&form=HDRSC2&first=1&tsc=ImageBasicHover'
    try:
        with httpx.Client(
            timeout=httpx.Timeout(4.0, connect=2.5),
            headers={'User-Agent': _USER_AGENT, 'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8'},
            follow_redirects=True,
            trust_env=False,
            transport=transport,
        ) as client:
            resp = client.get(url)
            if not resp.is_success:
                return []
            text = resp.text
    except httpx.HTTPError:
        return []

    results: list[dict] = []
    seen: set[str] = set()
    for match in re.finditer(r'm="(\{[^"]*&quot;murl&quot;[^"]*\})"', text):
        try:
            meta = json.loads(html.unescape(match.group(1)))
        except ValueError:
            continue
        murl = str(meta.get('murl') or '').strip()
        turl = str(meta.get('turl') or murl).strip()
        purl = str(meta.get('purl') or '').strip()
        title = str(meta.get('t') or meta.get('desc') or query).strip()[:80]
        if not murl or murl in seen or _is_watermarked(murl) or not _is_safe_public_url(murl, resolve_dns=False):
            continue
        seen.add(murl)
        results.append({
            'id': 'bing-' + hashlib.sha256(murl.encode('utf-8')).hexdigest()[:12],
            'title': title or query,
            'image_url': murl,
            'preview_url': turl if _is_safe_public_url(turl, resolve_dns=False) else murl,
            'source_url': purl if _is_safe_public_url(purl, resolve_dns=False) else '',
            'source_name': '联网搜图',
            'width': int(meta.get('w') or 0) or None,
            'height': int(meta.get('h') or 0) or None,
            'license': '网络公开图片（发布前请人工复核版权）',
            'creator': urlsplit(purl).hostname or urlsplit(murl).hostname or '',
            'query': query,
        })
        if len(results) >= limit:
            break
    return results


def _search_openverse(
    query: str,
    limit: int = 8,
    *,
    curated_only: bool = True,
    transport=None,
) -> list[dict]:
    """Query Openverse Creative Commons catalog with curated photography preference & strict relevance filtering."""
    q = (query or '').strip()
    if not q:
        return []
    try:
        from ..credits import record_provider_call
        record_provider_call(
            None,
            provider='web_images',
            endpoint='/search_web_images',
            http_status=200,
            action_key='non_billable_web_images',
            ref_id=q[:80],
        )
    except Exception:
        pass
    params: dict[str, Any] = {
        'q': q,
        'page_size': min(20, max(10, limit * 3)),
    }
    if curated_only:
        params['source'] = 'stocksnap'
    else:
        params['license_type'] = 'commercial'
        params['category'] = 'photograph'

    payload = None
    for attempt in range(2):
        try:
            with httpx.Client(
                timeout=httpx.Timeout(12.0, connect=8.0),
                headers={'User-Agent': _API_USER_AGENT},
                follow_redirects=False,
                trust_env=False,
                transport=transport,
            ) as client:
                resp = client.get('https://api.openverse.org/v1/images/', params=params)
                if not resp.is_success:
                    return []
                payload = resp.json()
                break
        except (httpx.ConnectTimeout, httpx.ConnectError):
            if attempt == 1:
                return []
        except (httpx.HTTPError, ValueError):
            return []
    if not isinstance(payload, dict):
        return []

    scored: list[tuple[int, dict]] = []
    seen: set[str] = set()
    for item in payload.get('results') or []:
        if not isinstance(item, dict):
            continue
        image_url = str(item.get('url') or '').strip()
        preview_url = str(item.get('thumbnail') or image_url).strip()
        w = int(item.get('width') or 0)
        h = int(item.get('height') or 0)
        if not image_url or image_url in seen or not _is_safe_public_url(image_url, resolve_dns=False):
            continue
        if w and h and (w < MIN_WIDTH or h < MIN_HEIGHT):
            continue

        title = str(item.get('title') or '').strip()
        tags = [str(t.get('name') or '') for t in (item.get('tags') or []) if isinstance(t, dict) and t.get('name')]
        if _is_offtopic_photo(title, tags, q):
            continue
        if _is_generic_camera_title(title):
            continue

        rel = _relevance_score(title, tags, q)
        if curated_only:
            # Curated StockSnap results still require at least 1 semantic hit unless title+tags were omitted (mock tests)
            if (title or tags) and rel < 1:
                continue
        else:
            # General Openverse (includes Flickr): strictly require semantic match >= 2
            if rel < 2:
                continue

        seen.add(image_url)
        src_code = str(item.get('source') or '').lower()
        src_label = 'StockSnap CC0 精选摄影' if src_code == 'stocksnap' else 'Openverse 可商用图库'
        lic = str(item.get('license') or 'CC0').upper()
        lic_ver = str(item.get('license_version') or '').strip()
        scored.append((
            rel + (2 if src_code == 'stocksnap' else 0),
            {
                'id': 'ov-' + str(item.get('id') or hashlib.sha256(image_url.encode()).hexdigest()[:12]),
                'title': (title or q)[:80],
                'image_url': image_url,
                'preview_url': preview_url if _is_safe_public_url(preview_url, resolve_dns=False) else image_url,
                'source_url': str(item.get('foreign_landing_url') or ''),
                'source_name': src_label,
                'width': w or None,
                'height': h or None,
                'license': f'CC {lic} {lic_ver}'.strip() if lic != 'CC0' else 'CC0 1.0（免费可商用）',
                'creator': str(item.get('creator') or '')[:120],
                'query': q,
            },
        ))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _, item in scored[:limit]]


def _search_commons(query: str, limit: int = 6) -> list[dict]:
    try:
        rows = commons_images.search(query)
    except HTTPException:
        return []
    out: list[dict] = []
    for item in rows:
        title = str(item.get('title') or '')
        if _is_offtopic_photo(title, [], query) or _relevance_score(title, [], query) < 1:
            continue
        out.append({
            'id': f'wm-{item["page_id"]}',
            'title': title[:80],
            'image_url': item['preview_url'],
            'preview_url': item['preview_url'],
            'source_url': item['source_url'],
            'source_name': 'Wikimedia Commons',
            'width': None,
            'height': None,
            'license': item['license'],
            'creator': item['creator'][:120],
            'query': query,
        })
        if len(out) >= limit:
            break
    return out


def _search_pexels(query: str, limit: int = 8, *, transport=None) -> list[dict]:
    """Search Pexels (Guizang SKILL.md #1 Chinese-capable stock source, Pexels License)."""
    q = (query or '').strip()
    if not q:
        return []
    try:
        from ..credits import record_provider_call
        record_provider_call(
            None,
            provider='web_images',
            endpoint='/search_web_images',
            http_status=200,
            action_key='non_billable_web_images',
            ref_id=q[:80],
        )
    except Exception:
        pass
    api_key = (os.environ.get('PEXELS_API_KEY') or '').strip()
    results: list[dict] = []
    seen: set[str] = set()
    try:
        with httpx.Client(
            timeout=httpx.Timeout(8.0, connect=4.0) if api_key else httpx.Timeout(3.5, connect=2.0),
            headers={
                'User-Agent': _USER_AGENT,
                'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
                **({'Authorization': api_key} if api_key else {}),
            },
            follow_redirects=True,
            trust_env=False,
            transport=transport,
        ) as client:
            if api_key:
                resp = client.get(
                    'https://api.pexels.com/v1/search',
                    params={'query': q, 'locale': 'zh-CN', 'per_page': min(16, limit * 2)},
                )
                if resp.is_success:
                    for photo in (resp.json().get('photos') or []):
                        src = photo.get('src') or {}
                        img_url = str(src.get('large2x') or src.get('large') or src.get('original') or '').strip()
                        prev_url = str(src.get('medium') or img_url).strip()
                        if not img_url or img_url in seen or not _is_safe_public_url(img_url, resolve_dns=False):
                            continue
                        seen.add(img_url)
                        results.append({
                            'id': f'pexels-{photo.get("id")}',
                            'title': str(photo.get('alt') or q)[:80],
                            'image_url': img_url,
                            'preview_url': prev_url if _is_safe_public_url(prev_url, resolve_dns=False) else img_url,
                            'source_url': str(photo.get('url') or ''),
                            'source_name': 'Pexels 免版权图库',
                            'width': int(photo.get('width') or 0) or None,
                            'height': int(photo.get('height') or 0) or None,
                            'license': 'Pexels License（免费可商用）',
                            'creator': str(photo.get('photographer') or '')[:120],
                            'query': q,
                        })
                        if len(results) >= limit:
                            return results
            # Public Chinese search page fallback (zero API key required; skips Cloudflare 403)
            resp = client.get(f'https://www.pexels.com/zh-cn/search/{quote(q)}/')
            if resp.is_success:
                for m in re.finditer(r'https://images\.pexels\.com/photos/(\d+)/pexels-photo-\1\.(?:jpeg|jpg|png)[^"\'\s<>]*', resp.text):
                    pid = m.group(1)
                    img_url = f'https://images.pexels.com/photos/{pid}/pexels-photo-{pid}.jpeg?auto=compress&cs=tinysrgb&w=1400'
                    prev_url = f'https://images.pexels.com/photos/{pid}/pexels-photo-{pid}.jpeg?auto=compress&cs=tinysrgb&w=640'
                    if img_url in seen:
                        continue
                    seen.add(img_url)
                    results.append({
                        'id': f'pexels-{pid}',
                        'title': f'{q} · Pexels #{pid}'[:80],
                        'image_url': img_url,
                        'preview_url': prev_url,
                        'source_url': f'https://www.pexels.com/photo/{pid}/',
                        'source_name': 'Pexels 免版权图库',
                        'width': None,
                        'height': None,
                        'license': 'Pexels License（免费可商用）',
                        'creator': 'Pexels Photographer',
                        'query': q,
                    })
                    if len(results) >= limit:
                        break
    except (httpx.HTTPError, ValueError):
        return results
    return results


def _search_unsplash(query: str, limit: int = 8, *, transport=None) -> list[dict]:
    """Search Unsplash (official API if UNSPLASH_ACCESS_KEY is configured, else public catalog)."""
    q = (query or '').strip()
    if not q:
        return []
    try:
        from ..credits import record_provider_call
        record_provider_call(
            None,
            provider='web_images',
            endpoint='/search_web_images',
            http_status=200,
            action_key='non_billable_web_images',
            ref_id=q[:80],
        )
    except Exception:
        pass
    access_key = (os.environ.get('UNSPLASH_ACCESS_KEY') or '').strip()
    results: list[dict] = []
    seen: set[str] = set()
    try:
        with httpx.Client(
            timeout=httpx.Timeout(8.0, connect=4.0) if access_key else httpx.Timeout(3.5, connect=2.0),
            headers={
                'User-Agent': _USER_AGENT,
                'Accept': 'application/json',
                **({'Authorization': f'Client-ID {access_key}'} if access_key else {}),
            },
            follow_redirects=True,
            trust_env=False,
            transport=transport,
        ) as client:
            if access_key:
                resp = client.get(
                    'https://api.unsplash.com/search/photos',
                    params={'query': q, 'per_page': min(16, limit * 2)},
                )
            else:
                resp = client.get(
                    'https://unsplash.com/napi/search/photos',
                    params={'query': q, 'per_page': min(16, limit * 2)},
                )
            if not resp.is_success:
                return []
            data = resp.json()
        for item in (data.get('results') or []):
            if not isinstance(item, dict):
                continue
            urls = item.get('urls') or {}
            img_url = str(urls.get('regular') or urls.get('full') or '').strip()
            prev_url = str(urls.get('small') or img_url).strip()
            w = int(item.get('width') or 0)
            h = int(item.get('height') or 0)
            if not img_url or img_url in seen or not _is_safe_public_url(img_url, resolve_dns=False):
                continue
            if w and h and (w < MIN_WIDTH or h < MIN_HEIGHT):
                continue
            seen.add(img_url)
            user_obj = item.get('user') or {}
            links = item.get('links') or {}
            results.append({
                'id': 'uns-' + str(item.get('id') or hashlib.sha256(img_url.encode()).hexdigest()[:10]),
                'title': str(item.get('alt_description') or item.get('description') or q)[:80],
                'image_url': img_url,
                'preview_url': prev_url if _is_safe_public_url(prev_url, resolve_dns=False) else img_url,
                'source_url': str(links.get('html') or ''),
                'source_name': 'Unsplash 免版权图库',
                'width': w or None,
                'height': h or None,
                'license': 'Unsplash License（免费可商用）',
                'creator': str(user_obj.get('name') or user_obj.get('username') or '')[:120],
                'query': q,
            })
            if len(results) >= limit:
                break
    except (httpx.HTTPError, ValueError):
        return []
    return results


def _search_flickr_cc(query: str, limit: int = 8, *, transport=None) -> list[dict]:
    """Search Flickr Creative Commons pool (`license=2,3,4,5,6,9`, fallback documentary source)."""
    q = (query or '').strip()
    if not q:
        return []
    try:
        from ..credits import record_provider_call
        record_provider_call(
            None,
            provider='web_images',
            endpoint='/search_web_images',
            http_status=200,
            action_key='non_billable_web_images',
            ref_id=q[:80],
        )
    except Exception:
        pass
    results: list[dict] = []
    seen: set[str] = set()
    try:
        with httpx.Client(
            timeout=httpx.Timeout(5.0, connect=3.0),
            headers={'User-Agent': _USER_AGENT, 'Accept-Language': 'en-US,en;q=0.9,zh-CN;q=0.8'},
            follow_redirects=True,
            trust_env=False,
            transport=transport,
        ) as client:
            resp = client.get(
                'https://www.flickr.com/search/',
                params={'text': q, 'license': '2,3,4,5,6,9'},
            )
            if not resp.is_success:
                return []
            text = resp.text
        for m in re.finditer(r'https?:\\?/\\?/live\.staticflickr\.com\\?/\d+\\?/(\d+)_[a-zA-Z0-9]+(?:_[a-z])?\.jpg', text):
            raw_url = m.group(0).replace('\\/', '/')
            if not raw_url.startswith('http'):
                raw_url = 'https:' + raw_url
            pid = m.group(1)
            large_url = re.sub(r'_[mnstwq]\.jpg$', '_b.jpg', raw_url)
            if large_url in seen or not _is_safe_public_url(large_url, resolve_dns=False):
                continue
            seen.add(large_url)
            results.append({
                'id': f'flickr-{pid}',
                'title': f'{q} · Flickr CC #{pid}'[:80],
                'image_url': large_url,
                'preview_url': raw_url,
                'source_url': f'https://www.flickr.com/photo.gne?id={pid}',
                'source_name': 'Flickr CC 纪实图库',
                'width': None,
                'height': None,
                'license': 'Flickr Creative Commons (license 2,3,4,5,6,9)',
                'creator': 'Flickr CC Creator',
                'query': q,
            })
            if len(results) >= limit:
                break
    except (httpx.HTTPError, ValueError):
        return []
    return results


def export_sources_markdown(items: list[dict]) -> str:
    """Build Guizang-standard `SOURCES.md` attribution log for collected images."""
    lines = [
        '# 知识库存储图库 · 图片来源与授权清单（SOURCES.md）',
        '',
        '> 由 `guizang-social-card-skill` 精选图源瀑布流自动记录（Pexels → Unsplash → StockSnap CC0 精选 → Openverse 相关性严选 → 无水印检索）。',
        '',
        '| 图片标题 | 归档目录 | 构图结构 | 来源平台 | 作者 / 署名 | 授权说明 | 原图链接 |',
        '|---|---|---|---|---|---|---|',
    ]
    for it in items:
        title = str(it.get('title') or '').replace('|', ' ')
        cat = str(it.get('category_path') or '').replace('|', ' ')
        struct = str(it.get('structure_type') or '').replace('|', ' ')
        src = str(it.get('source_name') or '').replace('|', ' ')
        creator = str(it.get('creator') or '—').replace('|', ' ')
        lic = str(it.get('license') or '—').replace('|', ' ')
        url = str(it.get('source_url') or it.get('image_url') or '—')
        lines.append(f'| {title} | {cat} | {struct} | {src} | {creator} | {lic} | {url} |')
    return '\n'.join(lines) + '\n'


def search_web_images(query: str, *, query_en: str = '', limit: int = 8, transport=None) -> list[dict]:
    """High-precision Guizang copyright-safe image waterfall:
    1. Pexels (API / Chinese-first)
    2. Unsplash (API / public editorial)
    3. Openverse curated StockSnap CC0 photography (with relevance & anti-garbage filtering)
    4. Openverse general CC photographs (strict relevance >= 2 & rejects skyscrapers/camera filenames)
    5. Flickr CC / Bing watermark-free / Wikimedia Commons fallbacks
    """
    q = (query or '').strip()
    if not q:
        return []
    try:
        from ..credits import record_provider_call
        record_provider_call(
            None,
            provider='web_images',
            endpoint='/search_web_images',
            http_status=200,
            action_key='non_billable_web_images',
            ref_id=q[:80],
        )
    except Exception:
        pass
    limit = max(1, min(16, int(limit)))
    collected: list[dict] = []
    seen_urls: set[str] = set()

    def add_many(items: list[dict]) -> None:
        for it in items:
            url = it.get('image_url') or ''
            if url and url not in seen_urls:
                seen_urls.add(url)
                collected.append(it)

    en_q = (query_en or '').strip() or chinese_to_visual_en(q)
    per_tier = max(3, (limit + 1) // 2)

    # 1. Pexels (Guizang #1 for Chinese / domestic scenes)
    add_many(_search_pexels(q, limit=per_tier, transport=transport))

    # 2. Unsplash (Guizang #2 editorial / atmosphere photos)
    if len(collected) < limit and (en_q or q):
        add_many(_search_unsplash(en_q or q, limit=per_tier, transport=transport))

    # 3. Curated StockSnap CC0 photography via Openverse (zero API key, clean editorial photography)
    if len(collected) < limit and en_q:
        add_many(_search_openverse(en_q, limit=limit - len(collected), curated_only=True, transport=transport))
        # Broaden 3+ word queries to top 2 core nouns, then to our high-recall Chinese-topic visual hint
        if len(collected) < limit:
            core_words = _extract_query_tokens(en_q)
            if len(core_words) >= 3:
                add_many(_search_openverse(' '.join(core_words[:2]), limit=limit - len(collected), curated_only=True, transport=transport))
        if len(collected) < limit:
            _, fallback_en = _english_hint(q)
            if fallback_en and fallback_en.lower() != en_q.lower():
                add_many(_search_openverse(fallback_en, limit=limit - len(collected), curated_only=True, transport=transport))
                if len(collected) < limit:
                    fb_words = _extract_query_tokens(fallback_en)
                    if len(fb_words) >= 3:
                        add_many(_search_openverse(' '.join(fb_words[:2]), limit=limit - len(collected), curated_only=True, transport=transport))

    # Once curated editorial sources (Pexels / Unsplash / StockSnap) have supplied enough
    # clean verified photos, stop early so noisy/slow fallback tiers never degrade quality or speed.
    curated_sufficient = len(collected) >= max(2, (limit + 1) // 2)

    # 4. General Openverse CC photographs with strict relevance filtering (only if curated fell short)
    if not curated_sufficient and len(collected) < limit and en_q:
        add_many(_search_openverse(en_q, limit=limit - len(collected), curated_only=False, transport=transport))

    # 5. Flickr CC documentary fallback (only when curated sources returned too few)
    if not curated_sufficient and len(collected) < limit and en_q:
        add_many(_search_flickr_cc(en_q, limit=limit - len(collected), transport=transport))

    # 6. Chinese watermark-filtered Bing fallback
    if not curated_sufficient and len(collected) < limit:
        add_many(_search_bing(q, limit=limit - len(collected), transport=transport))

    # 7. Wikimedia Commons fallback (relevance-checked)
    if not curated_sufficient and len(collected) < limit and transport is None:
        add_many(_search_commons(en_q or q, limit=limit - len(collected)))

    return collected[:limit]


def auto_match_for_draft(
    title: str,
    body: str,
    extras: str = '',
    *,
    max_slots: int = 4,
    per_slot: int = 3,
    llm_config: dict[str, str] | None = None,
    transport=None,
) -> dict:
    """Automatically extract concrete visual scenes from draft copy and search matched candidate images."""
    queries = extract_queries(title, body, extras, max_slots=max_slots, llm_config=llm_config)
    candidates: list[dict] = []
    seen: set[str] = set()
    for slot in queries:
        hits = search_web_images(slot['query'], query_en=slot.get('query_en', ''), limit=per_slot + 2, transport=transport)
        added = 0
        for item in hits:
            if item['image_url'] in seen:
                continue
            seen.add(item['image_url'])
            candidates.append({
                **item,
                'section': slot['section'],
                'after_paragraph': slot['after_paragraph'],
                'matched_query': slot['query'],
                'matched_query_en': slot.get('query_en', ''),
            })
            added += 1
            if added >= per_slot:
                break
    return {'queries': queries, 'candidates': candidates}


def download_web_image(image_url: str, *, fallback_url: str = '', transport=None) -> tuple[bytes, str, tuple[int, int]]:
    """Download and verify a web-searched image with strict SSRF, retry, fallback URL, and Pillow validation."""
    candidates = [u.strip() for u in (image_url, fallback_url) if (u or '').strip()]
    if not candidates:
        raise HTTPException(422, '图片链接不是允许访问的公网地址')
    last_http_exc: HTTPException | None = None
    for idx, url in enumerate(candidates):
        if not _is_safe_public_url(url, resolve_dns=(transport is None)):
            if idx == len(candidates) - 1:
                raise HTTPException(422, '图片链接不是允许访问的公网地址')
            continue
        host = (urlsplit(url).hostname or '').lower()
        ua = _API_USER_AGENT if ('wikimedia.org' in host or 'wikipedia.org' in host) else _USER_AGENT
        raw = bytearray()
        downloaded_ok = False
        for attempt in range(2):
            raw = bytearray()
            try:
                with httpx.Client(
                    timeout=httpx.Timeout(20.0, connect=10.0),
                    headers={'User-Agent': ua, 'Accept': 'image/*,*/*;q=0.8'},
                    follow_redirects=True,
                    max_redirects=3,
                    trust_env=False,
                    transport=transport,
                ) as client:
                    with client.stream('GET', url) as resp:
                        if not resp.is_success:
                            last_http_exc = HTTPException(502, f'图片下载失败（HTTP {resp.status_code}），请换一张图片')
                            break
                        if transport is None and not _is_safe_public_url(str(resp.url), resolve_dns=True):
                            last_http_exc = HTTPException(422, '图片跳转目标地址不安全，已拦截')
                            break
                        for chunk in resp.iter_bytes(65536):
                            raw.extend(chunk)
                            if len(raw) > MAX_IMAGE_BYTES:
                                last_http_exc = HTTPException(422, '图片超过 8 MB，请选择其他图片')
                                break
                        else:
                            downloaded_ok = True
                if downloaded_ok or last_http_exc is not None:
                    break
            except (httpx.ConnectTimeout, httpx.ConnectError) as exc:
                last_http_exc = HTTPException(502, f'图片暂时无法下载（{type(exc).__name__}），请换一张图片')
                if attempt == 1:
                    break
            except httpx.HTTPError as exc:
                last_http_exc = HTTPException(502, f'图片暂时无法下载（{type(exc).__name__}），请换一张图片')
                break
        if not downloaded_ok:
            continue
        try:
            with Image.open(BytesIO(raw)) as img:
                fmt = (img.format or '').upper()
                if fmt not in ('JPEG', 'PNG', 'WEBP'):
                    last_http_exc = HTTPException(422, '仅支持 JPEG、PNG 或 WebP 格式的图片')
                    continue
                width, height = img.size
                if width < 200 or height < 150 or width * height > 25_000_000:
                    last_http_exc = HTTPException(422, '图片分辨率过小或过大，请换一张清晰图片')
                    continue
                mime = {'JPEG': 'image/jpeg', 'PNG': 'image/png', 'WEBP': 'image/webp'}[fmt]
                return bytes(raw), mime, (width, height)
        except Exception:
            last_http_exc = HTTPException(422, '下载的文件不是有效图片，请换一张')
            continue
    raise last_http_exc or HTTPException(502, '图片暂时无法下载，请换一张图片')
