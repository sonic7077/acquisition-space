"""Web image search, automatic draft copy matching, and SSRF-safe image download for 图文贴."""
from __future__ import annotations

import hashlib
import html
from io import BytesIO
import ipaddress
import json
import logging
import re
import socket
from urllib.parse import quote_plus, urlsplit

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

# Chinese business / insurance / creator visual topic mapping for better multi-source search recall
_TOPIC_MAP: list[tuple[tuple[str, ...], str, str]] = [
    (('工具人', '话术', '卖货', '推销', '转化', '私域', '变现'), '商务顾问 专业沟通 职场插画', 'business advisor professional communication'),
    (('保险', '保单', '重疾', '理赔', '保障', '免责', '合同'), '家庭保障 保险规划 温暖', 'family insurance financial planning'),
    (('咨询', '客户', '成交', '获客', '信任', '引流', '私信'), '商务咨询 客户沟通 咖啡厅', 'business consultant meeting client'),
    (('医疗', '医院', '生病', '体检', '健康', '看病'), '健康体检 医疗关怀', 'healthcare medical wellness'),
    (('养老', '退休', '年金', '储蓄', '存钱', '复利'), '退休养老 财务规划 安心生活', 'retirement savings couple happy'),
    (('家庭', '孩子', '父母', '教育', '子女', '夫妻'), '温馨家庭 亲子陪伴', 'happy family lifestyle home'),
    (('职场', '工作', '办公', '创业', '团队', '管理'), '现代职场 办公讨论 笔记本', 'modern office workspace teamwork'),
    (('视频', '自媒体', '拍摄', '口播', '直播', '内容'), '短视频拍摄 自媒体创作 桌面', 'content creator studio filming'),
    (('避坑', '风险', '对比', '清单', ' checklist', '步骤'), '笔记清单 分析对比 桌面规划', 'notebook checklist planning desk'),
    (('资产', '财富', '投资', '财务', '理财', '收入'), '财富规划 数据图表 办公桌', 'financial chart desk analysis'),
]


def _clean_phrase(text: str) -> str:
    cleaned = re.sub(r'#\S+', ' ', text or '')
    cleaned = re.sub(r'[【】\[\]「」“”《》()（）*_`~!?！？，。；：:、\-—]+', ' ', cleaned)
    cleaned = re.sub(r'\s+', ' ', cleaned).strip()
    return cleaned


def _english_hint(text: str) -> tuple[str, str]:
    for triggers, zh_hint, en_hint in _TOPIC_MAP:
        if any(word in text for word in triggers):
            return zh_hint, en_hint
    return '', 'modern minimalist lifestyle workspace'


def extract_queries(title: str, body: str, extras: str = '', *, max_slots: int = 4) -> list[dict]:
    """Extract clean section-aligned visual search queries from a 图文贴 draft."""
    max_slots = max(1, min(6, int(max_slots)))
    slots: list[dict] = []
    seen_queries: set[str] = set()

    # 1. Explicit writer suggestions (`搜图词：...`) take highest priority
    article_zh_hint, article_en_hint = _english_hint((title or '') + ' ' + (body or '')[:260])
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
            _, en = _english_hint(term + ' ' + (title or ''))
            slots.append({
                'section': f'配图建议 {len(slots) + 1}',
                'after_paragraph': len(slots),
                'query': term,
                'query_en': term if re.search(r'[A-Za-z]{3,}', term) else (en or article_en_hint),
            })
            if len(slots) >= max_slots:
                return slots

    # 2. Split draft paragraphs into balanced visual beats
    paras = [p.strip() for p in re.split(r'\n\s*\n+|\r?\n', body or '') if len(p.strip()) >= 8]
    if not slots:
        title_clean = _clean_phrase(title or '')[:24]
        zh_hint, en_hint = _english_hint((title or '') + ' ' + (body or '')[:200])
        main_q = zh_hint or title_clean or '商务生活 配图'
        if title_clean and zh_hint and title_clean not in zh_hint:
            main_q = f'{title_clean[:12]} {zh_hint.split()[0]}'
        seen_queries.add(main_q)
        slots.append({
            'section': '首图（封面/主题）',
            'after_paragraph': 0,
            'query': main_q[:60],
            'query_en': en_hint,
        })

    remaining = max_slots - len(slots)
    if remaining > 0 and paras:
        step = max(1, len(paras) // remaining)
        for idx in range(remaining):
            para_idx = min(len(paras) - 1, idx * step)
            para = paras[para_idx]
            zh_hint, en_hint = _english_hint(para)
            snippet = _clean_phrase(para)[:18]
            query = zh_hint if (zh_hint and zh_hint not in seen_queries) else (snippet or zh_hint or '商业插画 办公场景')
            if query in seen_queries:
                query = f'{snippet[:12]} 场景配图'.strip()
            if query in seen_queries:
                continue
            seen_queries.add(query)
            slots.append({
                'section': f'第 {para_idx + 1} 段 · {snippet[:14]}',
                'after_paragraph': para_idx + 1,
                'query': query[:60],
                'query_en': en_hint,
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
    """Parse public Bing Images search metadata (works reliably on both China & global networks)."""
    url = f'https://cn.bing.com/images/search?q={quote_plus(query)}&form=HDRSC2&first=1&tsc=ImageBasicHover'
    try:
        with httpx.Client(
            timeout=httpx.Timeout(8.0, connect=4.0),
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


def _search_openverse(query: str, limit: int = 8, *, transport=None) -> list[dict]:
    """Query Openverse public Creative Commons image catalog (free, commercial-friendly)."""
    try:
        with httpx.Client(
            timeout=httpx.Timeout(7.0, connect=4.0),
            headers={'User-Agent': commons_images.IMAGE_HEADERS['User-Agent']},
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        ) as client:
            resp = client.get(
                'https://api.openverse.org/v1/images/',
                params={'q': query, 'page_size': min(16, limit * 2), 'license_type': 'commercial'},
            )
            if not resp.is_success:
                return []
            payload = resp.json()
    except (httpx.HTTPError, ValueError):
        return []

    results: list[dict] = []
    for item in payload.get('results') or []:
        if not isinstance(item, dict):
            continue
        image_url = str(item.get('url') or '').strip()
        preview_url = str(item.get('thumbnail') or image_url).strip()
        w = int(item.get('width') or 0)
        h = int(item.get('height') or 0)
        if not image_url or not _is_safe_public_url(image_url, resolve_dns=False):
            continue
        if w and h and (w < MIN_WIDTH or h < MIN_HEIGHT):
            continue
        lic = str(item.get('license') or 'CC').upper()
        lic_ver = str(item.get('license_version') or '').strip()
        results.append({
            'id': 'ov-' + str(item.get('id') or hashlib.sha256(image_url.encode()).hexdigest()[:12]),
            'title': str(item.get('title') or query)[:80],
            'image_url': image_url,
            'preview_url': preview_url if _is_safe_public_url(preview_url, resolve_dns=False) else image_url,
            'source_url': str(item.get('foreign_landing_url') or ''),
            'source_name': 'Openverse 可商用图库',
            'width': w or None,
            'height': h or None,
            'license': f'CC {lic} {lic_ver}'.strip(),
            'creator': str(item.get('creator') or '')[:120],
            'query': query,
        })
        if len(results) >= limit:
            break
    return results


def _search_commons(query: str, limit: int = 6) -> list[dict]:
    try:
        rows = commons_images.search(query)
    except HTTPException:
        return []
    return [
        {
            'id': f'wm-{item["page_id"]}',
            'title': item['title'][:80],
            'image_url': item['preview_url'],
            'preview_url': item['preview_url'],
            'source_url': item['source_url'],
            'source_name': 'Wikimedia Commons',
            'width': None,
            'height': None,
            'license': item['license'],
            'creator': item['creator'][:120],
            'query': query,
        }
        for item in rows[:limit]
    ]


def search_web_images(query: str, *, query_en: str = '', limit: int = 8, transport=None) -> list[dict]:
    """Search multi-source web images with copyright-safe CC libraries + Chinese web recall."""
    q = (query or '').strip()
    if not q:
        return []
    limit = max(1, min(16, int(limit)))
    collected: list[dict] = []
    seen_urls: set[str] = set()

    def add_many(items: list[dict]) -> None:
        for it in items:
            url = it.get('image_url') or ''
            if url and url not in seen_urls:
                seen_urls.add(url)
                collected.append(it)

    # 1. Try Openverse (commercial-friendly CC photos) first when an English/global keyword exists
    en_q = (query_en or '').strip() or (q if re.search(r'[A-Za-z]{3,}', q) else '')
    if en_q:
        add_many(_search_openverse(en_q, limit=max(4, limit // 2), transport=transport))

    # 2. Chinese web image search for strong topical relevance on Chinese drafts
    if len(collected) < limit:
        add_many(_search_bing(q, limit=limit, transport=transport))

    # 3. Wikimedia Commons fallback
    if len(collected) < limit and transport is None:
        add_many(_search_commons(en_q or q, limit=limit - len(collected)))

    return collected[:limit]


def auto_match_for_draft(
    title: str,
    body: str,
    extras: str = '',
    *,
    max_slots: int = 4,
    per_slot: int = 3,
    transport=None,
) -> dict:
    """Automatically extract keywords from draft copy and search matched candidate images."""
    queries = extract_queries(title, body, extras, max_slots=max_slots)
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
            })
            added += 1
            if added >= per_slot:
                break
    return {'queries': queries, 'candidates': candidates}


def download_web_image(image_url: str, *, transport=None) -> tuple[bytes, str, tuple[int, int]]:
    """Download and verify a web-searched image with strict SSRF and Pillow validation."""
    url = (image_url or '').strip()
    if not _is_safe_public_url(url, resolve_dns=(transport is None)):
        raise HTTPException(422, '图片链接不是允许访问的公网地址')
    try:
        with httpx.Client(
            timeout=httpx.Timeout(12.0, connect=6.0),
            headers={'User-Agent': _USER_AGENT, 'Accept': 'image/*,*/*;q=0.8'},
            follow_redirects=True,
            max_redirects=3,
            trust_env=False,
            transport=transport,
        ) as client:
            with client.stream('GET', url) as resp:
                if not resp.is_success:
                    raise HTTPException(502, f'图片下载失败（HTTP {resp.status_code}），请换一张图片')
                if transport is None and not _is_safe_public_url(str(resp.url), resolve_dns=True):
                    raise HTTPException(422, '图片跳转目标地址不安全，已拦截')
                raw = bytearray()
                for chunk in resp.iter_bytes(65536):
                    raw.extend(chunk)
                    if len(raw) > MAX_IMAGE_BYTES:
                        raise HTTPException(422, '图片超过 8 MB，请选择其他图片')
    except HTTPException:
        raise
    except httpx.HTTPError as exc:
        raise HTTPException(502, f'图片暂时无法下载（{type(exc).__name__}），请换一张图片') from None

    try:
        with Image.open(BytesIO(raw)) as img:
            fmt = (img.format or '').upper()
            if fmt not in ('JPEG', 'PNG', 'WEBP'):
                raise HTTPException(422, '仅支持 JPEG、PNG 或 WebP 格式的图片')
            width, height = img.size
            if width < 200 or height < 150 or width * height > 25_000_000:
                raise HTTPException(422, '图片分辨率过小或过大，请换一张清晰图片')
            mime = {'JPEG': 'image/jpeg', 'PNG': 'image/png', 'WEBP': 'image/webp'}[fmt]
            return bytes(raw), mime, (width, height)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(422, '下载的文件不是有效图片，请换一张') from None
