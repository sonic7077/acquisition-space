"""Web image search, automatic draft copy matching, and SSRF-safe image download for 图文贴."""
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


def _search_pexels(query: str, limit: int = 8, *, transport=None) -> list[dict]:
    """Search Pexels (Guizang SKILL.md #1 Chinese-capable stock source, Pexels License)."""
    q = (query or '').strip()
    if not q:
        return []
    api_key = (os.environ.get('PEXELS_API_KEY') or '').strip()
    results: list[dict] = []
    seen: set[str] = set()
    try:
        with httpx.Client(
            timeout=httpx.Timeout(6.0, connect=3.5),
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
            # Public Chinese search page fallback (zero API key required)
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
    """Search Unsplash public catalog (Guizang SKILL.md #2 Editorial atmosphere source)."""
    q = (query or '').strip()
    if not q:
        return []
    results: list[dict] = []
    seen: set[str] = set()
    try:
        with httpx.Client(
            timeout=httpx.Timeout(6.0, connect=3.5),
            headers={'User-Agent': _USER_AGENT, 'Accept': 'application/json'},
            follow_redirects=True,
            trust_env=False,
            transport=transport,
        ) as client:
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
    """Search Flickr Creative Commons pool (`license=2,3,4,5,6,9`, Guizang SKILL.md #3 documentary source)."""
    q = (query or '').strip()
    if not q:
        return []
    results: list[dict] = []
    seen: set[str] = set()
    try:
        with httpx.Client(
            timeout=httpx.Timeout(6.0, connect=3.5),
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
            # Upgrade small thumbnail suffix to large `_b.jpg` when present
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
        '> 由 `guizang-social-card-skill` 图源瀑布流自动记录（Pexels → Unsplash → Flickr CC → Openverse → 无水印检索）。',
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
    """Official Guizang image waterfall:
    Pexels (Chinese-first) -> Unsplash -> Flickr CC -> Openverse CC -> Bing watermark-free -> Wikimedia Commons.
    """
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

    en_q = (query_en or '').strip() or (q if re.search(r'[A-Za-z]{3,}', q) else '')
    per_tier = max(3, (limit + 1) // 2)

    # 1. Pexels (Guizang #1 for Chinese / domestic scenes)
    add_many(_search_pexels(q, limit=per_tier, transport=transport))

    # 2. Unsplash (Guizang #2 editorial / atmosphere photos; accepts both English and Chinese queries)
    if len(collected) < limit and (en_q or q):
        add_many(_search_unsplash(en_q or q, limit=per_tier, transport=transport))

    # 3. Flickr CC (Guizang #3 documentary real-life photography, license=2,3,4,5,6,9)
    if len(collected) < limit and (en_q or q):
        add_many(_search_flickr_cc(en_q or q, limit=per_tier, transport=transport))

    # 4. Openverse (commercial-friendly CC catalog)
    if len(collected) < limit and en_q:
        add_many(_search_openverse(en_q, limit=per_tier, transport=transport))

    # 5. Chinese watermark-filtered Bing fallback (guarantees China-network recall)
    if len(collected) < limit:
        add_many(_search_bing(q, limit=limit - len(collected), transport=transport))

    # 6. Wikimedia Commons fallback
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
