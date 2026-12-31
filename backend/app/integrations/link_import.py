"""Import benchmark authors and viral materials directly from a source link or share text."""
from __future__ import annotations

import hashlib
import html as html_lib
import ipaddress
import re
import socket
import time
from typing import Any
from urllib.parse import parse_qs, urljoin, urlsplit

import httpx
from fastapi import HTTPException

from ..db import Record, as_record, now
from . import platforms, tikhub
from .collection import refresh_baselines, upsert
from .common import (
    IntegrationError,
    append_tikhub_event,
    client as integration_client,
    config as integration_config,
    tikhub_budget_key,
)
from .transcript import DOUYIN_DETAIL, DOUYIN_SHARE, XHS_DETAIL, enqueue_transcript

DOUYIN_USER_PROFILE = '/api/v1/douyin/web/handler_user_profile'
DOUYIN_USER_PROFILE_APP = '/api/v1/douyin/app/v3/handler_user_profile'
DOUYIN_SEC_UID = '/api/v1/douyin/web/get_sec_user_id'
XHS_IMAGE_DETAIL = '/api/v1/xiaohongshu/app_v2/get_image_note_detail'
XHS_WEB_DETAIL = '/api/v1/xiaohongshu/web_v3/fetch_note_detail'
XHS_USER_INFO = '/api/v1/xiaohongshu/app_v2/get_user_info'
WX_MP_ARTICLE = '/api/v1/wechat_mp/v2/fetch_article_detail'

PLATFORM_LABELS = {
    'douyin': '抖音',
    'xiaohongshu': '小红书',
    'wechat_channels': '视频号',
    'gongzhonghao': '公众号',
    'web': '其他',
}

_URL_RE = re.compile(r'https?://[^\s<>"\'`，。！？、；：）】》]+', re.I)
_TRAILING_PUNCT = '.,;:!?)]}，。！？、；：）】》\'\"'
_MAX_HTML_BYTES = 1_500_000


def extract_source_url(raw_text: str) -> str:
    """Extract the first http(s) URL from a raw URL or mobile app share snippet."""
    text = str(raw_text or '').strip()
    if not text:
        return ''
    match = _URL_RE.search(text)
    if not match:
        return ''
    url = match.group(0).rstrip(_TRAILING_PUNCT)
    return url


def extract_share_hint(raw_text: str) -> str:
    """Extract a clean title/nickname hint from share text like `看看【xxx的作品】标题 https://...`."""
    text = str(raw_text or '').strip()
    if not text:
        return ''
    # Prefer bracketed author/title snippets commonly produced by Douyin / Xiaohongshu share cards
    brackets = re.findall(r'【([^【】]{2,40})】', text)
    cleaned_brackets: list[str] = []
    for item in brackets:
        val = re.sub(r'(?:的作品|的主页| - 小红书|—小红书|的抖音)$', '', item.strip()).strip()
        if val and val not in ('小红书', '抖音', '视频号'):
            cleaned_brackets.append(val)
    if cleaned_brackets:
        return cleaned_brackets[0][:40]
    without_url = _URL_RE.sub(' ', text)
    without_noise = re.sub(
        r'(?:复制打开抖音|复制此链接|打开抖音|打开小红书|长按复制|直接打开|看看|点击链接|小红书App|抖音搜索|[\d.]+\s*[a-zA-Z]{2,6}:/|@[^\s]+)',
        ' ',
        without_url,
    )
    compact = re.sub(r'\s+', ' ', without_noise).strip(' -—:：，。!！?？😆🔥✨')
    return compact[:40] if len(compact) >= 2 else ''


def _host_matches(host: str | None, domains: tuple[str, ...]) -> bool:
    if not host:
        return False
    low = host.lower().rstrip('.')
    return any(low == d or low.endswith('.' + d) for d in domains)


def detect_platform(url: str) -> str:
    try:
        parsed = urlsplit(url)
    except ValueError:
        return 'web'
    host = (parsed.hostname or '').lower()
    if _host_matches(host, ('douyin.com', 'iesdouyin.com')):
        return 'douyin'
    if _host_matches(host, ('xiaohongshu.com', 'xhslink.com', 'xhslink.cn')):
        return 'xiaohongshu'
    if _host_matches(host, ('weixin.qq.com',)) and '/sph/' in (parsed.path or ''):
        return 'wechat_channels'
    if _host_matches(host, ('channels.weixin.qq.com',)):
        return 'wechat_channels'
    if _host_matches(host, ('mp.weixin.qq.com',)):
        return 'gongzhonghao'
    return 'web'


def _is_safe_public_url(url: str, *, resolve_dns: bool = True) -> bool:
    """Validate http(s) URL targets only globally routable public IPs (SSRF guard)."""
    if not url or len(url) > 4096 or any(ch.isspace() or ord(ch) < 32 for ch in url):
        return False
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    try:
        port = parsed.port
    except ValueError:
        return False
    if port not in (None, 80, 443):
        return False
    host = parsed.hostname.lower().rstrip('.')
    if host in ('localhost', 'localhost.localdomain') or host.endswith(('.local', '.internal')):
        return False
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_global
    except ValueError:
        pass
    if not resolve_dns:
        return True
    try:
        infos = socket.getaddrinfo(host, port or (443 if parsed.scheme == 'https' else 80), type=socket.SOCK_STREAM)
    except OSError:
        return False
    if not infos:
        return False
    for info in infos:
        addr = info[4][0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            return False
        if not ip.is_global:
            return False
    return True


def _resolve_short_url(url: str, *, mocked: bool = False) -> str:
    """Resolve one or two redirects for known short-link hosts (e.g. v.douyin.com, xhslink.com)."""
    if mocked:
        return url
    parsed = urlsplit(url)
    if not _host_matches(parsed.hostname, ('v.douyin.com', 'xhslink.com', 'xhslink.cn')):
        return url
    current = url
    headers = {
        'User-Agent': 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148',
    }
    try:
        with httpx.Client(timeout=8.0, follow_redirects=False, trust_env=False) as http:
            for _ in range(3):
                if not _is_safe_public_url(current):
                    break
                resp = http.get(current, headers=headers)
                loc = resp.headers.get('location') or resp.headers.get('Location')
                if resp.status_code in (301, 302, 303, 307, 308) and loc:
                    nxt = urljoin(current, loc.strip())
                    if not _is_safe_public_url(nxt):
                        break
                    current = nxt
                    if not _host_matches(urlsplit(current).hostname, ('v.douyin.com', 'xhslink.com', 'xhslink.cn')):
                        break
                    continue
                break
    except Exception:
        return url
    return current


def _extract_douyin_ids(url: str) -> dict[str, str]:
    parsed = urlsplit(url)
    path = parsed.path or ''
    qs = parse_qs(parsed.query or '')
    out: dict[str, str] = {}
    m_vid = re.search(r'/(?:video|note|slides)/([0-9]{8,24})', path)
    if m_vid:
        out['aweme_id'] = m_vid.group(1)
    elif qs.get('modal_id') and re.fullmatch(r'[0-9]{8,24}', qs['modal_id'][0]):
        out['aweme_id'] = qs['modal_id'][0]
    m_user = re.search(r'/(?:user|share/user)/([A-Za-z0-9_-]{12,120})', path)
    if m_user and m_user.group(1).lower() != 'self':
        out['sec_uid'] = m_user.group(1)
    if qs.get('sec_uid'):
        out['sec_uid'] = qs['sec_uid'][0]
    return out


def _extract_xhs_ids(url: str) -> dict[str, str]:
    parsed = urlsplit(url)
    path = parsed.path or ''
    out: dict[str, str] = {}
    m_note = re.search(r'/(?:explore|discovery/item|notes)/([a-fA-F0-9]{24})', path)
    if m_note:
        out['note_id'] = m_note.group(1)
    m_user = re.search(r'/user/profile/([a-fA-F0-9]{24})', path)
    if m_user:
        out['user_id'] = m_user.group(1)
    return out


def _extract_wx_channels_ids(url: str) -> dict[str, str]:
    parsed = urlsplit(url)
    qs = parse_qs(parsed.query or '')
    out: dict[str, str] = {}
    if qs.get('object_id'):
        out['object_id'] = qs['object_id'][0]
    if qs.get('export_id'):
        out['export_id'] = qs['export_id'][0]
    if '/sph/' in (parsed.path or ''):
        out['share_url'] = url
    return out


class _TikHubLinkClient:
    """Thin budgeted TikHub client sharing the per-user daily budget ledger and retry policy."""

    def __init__(self, app, db, user_id: str, feature_prefix: str, target_label: str):
        self.app = app
        self.db = db
        self.user_id = user_id
        self.feature_prefix = feature_prefix
        self.target_label = target_label[:80]
        row = db.get(Record, 'system-settings')
        self.settings = dict((row.payload or {}).get('collection', {})) if row else {}
        self.enabled = bool(self.settings.get('enabled') and self.settings.get('api_key_encrypted'))
        self.key = app.state.secrets.decrypt(self.settings['api_key_encrypted']) if self.enabled else ''
        self.http = integration_client(app)
        self.mocked = getattr(app.state, 'integration_transport', None) is not None

    def close(self) -> None:
        self.http.close()

    def request(self, path: str, body: dict[str, Any] | None = None, **params: Any) -> dict[str, Any]:
        if not self.enabled or not self.key:
            raise IntegrationError('管理员尚未配置或启用采集服务')
        db = self.db
        if db.in_transaction():
            db.commit()
        db.connection().exec_driver_sql('BEGIN IMMEDIATE')
        sys_row = db.get(Record, 'system-settings')
        setting = (sys_row.payload or {}).get('collection', {}) if sys_row else {}
        if not setting.get('enabled') or not setting.get('api_key_encrypted'):
            raise IntegrationError('管理员尚未配置或启用采集服务')
        primary_base = tikhub.resolve_base(setting)
        budget = int(setting.get('daily_budget') or 100)
        bkey = tikhub_budget_key(self.user_id)
        ledger = db.get(Record, bkey)
        used = ledger.payload.get('calls', 0) if ledger else 0
        if used >= budget:
            raise IntegrationError('当前账号今日采集调用预算已耗尽，请明日再试或联系管理员调整限额')
        events = append_tikhub_event(
            ledger.payload if ledger else None,
            user_id=self.user_id,
            feature=self.feature_prefix,
            api_path=path,
            target_id=None,
            target_label=self.target_label,
            delta=1,
        )
        if ledger:
            ledger.payload = {'calls': used + 1, 'user_id': self.user_id, 'events': events}
            ledger.updated_at = now()
        else:
            db.add(Record(
                id=bkey,
                kind='integration_budget',
                owner_id=self.user_id,
                payload={'calls': 1, 'user_id': self.user_id, 'events': events},
            ))
        db.commit()

        def _refund(reason_label: str) -> None:
            db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            cur_ledger = db.get(Record, bkey)
            if cur_ledger and cur_ledger.payload.get('calls', 0) > 0:
                refund_events = append_tikhub_event(
                    cur_ledger.payload,
                    user_id=self.user_id,
                    feature=f'{self.feature_prefix}（{reason_label}退回）',
                    api_path=path,
                    target_id=None,
                    target_label=self.target_label,
                    delta=-1,
                )
                cur_ledger.payload = {**cur_ledger.payload, 'calls': cur_ledger.payload['calls'] - 1, 'events': refund_events}
                cur_ledger.updated_at = now()
                db.commit()
            else:
                db.rollback()

        active_base = primary_base
        req_params = {k: v for k, v in params.items() if v not in (None, '')} or None
        response = None
        for attempt in range(4):
            try:
                response = self.http.request(
                    'POST' if body is not None else 'GET',
                    active_base + path,
                    headers={'Authorization': 'Bearer ' + self.key},
                    json=body,
                    params=req_params,
                )
            except (httpx.ConnectError, httpx.ConnectTimeout):
                alt_base = tikhub.fallback_base(active_base)
                if alt_base and alt_base != primary_base:
                    try:
                        response = self.http.request(
                            'POST' if body is not None else 'GET',
                            alt_base + path,
                            headers={'Authorization': 'Bearer ' + self.key},
                            json=body,
                            params=req_params,
                        )
                        active_base = alt_base
                    except httpx.HTTPError:
                        _refund('连接超时未扣费')
                        raise IntegrationError('采集服务连接超时，未扣减今日配额，请稍后重试') from None
                else:
                    _refund('连接超时未扣费')
                    raise IntegrationError('采集服务连接超时，未扣减今日配额，请稍后重试') from None
            except httpx.TimeoutException:
                _refund('响应超时未扣费')
                raise IntegrationError('采集服务响应超时，未扣减今日配额，请稍后重试') from None
            except httpx.HTTPError:
                _refund('网络异常未扣费')
                raise IntegrationError('采集服务连接异常，未扣减今日配额，请稍后重试') from None
            if not tikhub.is_retryable_upstream_400(response):
                try:
                    from ..credits import record_provider_call
                    record_provider_call(
                        self.app,
                        provider='tikhub',
                        endpoint=path,
                        http_status=response.status_code,
                        user_id=str(self.owner_id or 'system'),
                        action_key='non_billable_link_import',
                    )
                except Exception:
                    pass
                return tikhub.unwrap(response)
            if attempt < 3 and not self.mocked:
                time.sleep(1.2 * (attempt + 1))

        # Refund uncharged upstream 400
        _refund('上游400未扣费')
        raise IntegrationError('平台接口临时异常（已自动重试 3 次，未扣费），请稍后重试')


def _unwrap_dict_candidate(data: Any, keys: tuple[str, ...]) -> dict[str, Any]:
    """Dig iteratively into TikHub response envelopes (e.g. data -> items/note_list -> note_card/note)."""
    cur: Any = data
    for _ in range(6):
        if isinstance(cur, list):
            cur = next((x for x in cur if isinstance(x, dict)), None)
            if not isinstance(cur, dict):
                break
            continue
        if not isinstance(cur, dict):
            break
        advanced = False
        for k in keys:
            val = cur.get(k)
            if isinstance(val, dict) and val:
                cur = val
                advanced = True
                break
            if isinstance(val, list) and val:
                first = next((x for x in val if isinstance(x, dict)), None)
                if first is not None:
                    cur = first
                    advanced = True
                    break
        if advanced:
            continue
        if isinstance(cur.get('data'), dict) and cur['data']:
            cur = cur['data']
            continue
        if isinstance(cur.get('data'), list) and cur['data']:
            first = next((x for x in cur['data'] if isinstance(x, dict)), None)
            if first is not None:
                cur = first
                continue
        break
    return cur if isinstance(cur, dict) else {}


def _parse_douyin_user(data: dict[str, Any], fallback_url: str) -> dict[str, Any] | None:
    raw = _unwrap_dict_candidate(data, ('user', 'user_info', 'author'))
    if not isinstance(raw, dict):
        return None
    if not any(raw.get(k) for k in ('nickname', 'uid', 'sec_uid', 'unique_id', 'short_id')):
        return None
    author = tikhub.author(raw)
    if not author.get('source') and fallback_url:
        author['source'] = fallback_url
    if not author.get('platform_id'):
        author['platform_id'] = str(raw.get('unique_id') or raw.get('short_id') or hashlib.sha256(fallback_url.encode()).hexdigest()[:16])
    return author


def _parse_douyin_video(data: dict[str, Any], fallback_url: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    aweme = _unwrap_dict_candidate(data, ('aweme_detail', 'aweme_info', 'aweme_list', 'item_list'))
    if not isinstance(aweme, dict) or not (aweme.get('aweme_id') or aweme.get('desc')):
        return None, None
    mat = tikhub.material(aweme)
    if not mat.get('source') or mat['source'].endswith('/'):
        mat['source'] = fallback_url
    auth = tikhub.author(aweme.get('author') or {}) if isinstance(aweme.get('author'), dict) else None
    if auth and not auth.get('platform_id'):
        auth = None
    return mat, auth


def _parse_xhs_user(data: dict[str, Any], fallback_url: str) -> dict[str, Any] | None:
    from .author_profile import parse_xhs_profile

    parsed = parse_xhs_profile(data, fallback_url=fallback_url)
    if not parsed:
        return None
    if not parsed.get('platform_id'):
        parsed['platform_id'] = hashlib.sha256((parsed.get('title', '') + fallback_url).encode()).hexdigest()[:16]
    parsed['source_type'] = 'tikhub'
    parsed['collected_at'] = now()
    return parsed


def _parse_xhs_note(data: dict[str, Any], fallback_url: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    note = _unwrap_dict_candidate(data, ('note_card', 'note', 'note_list', 'items'))
    if not isinstance(note, dict):
        return None, None
    key = str(note.get('note_id') or note.get('id') or '').strip()
    if not key and not (note.get('title') or note.get('desc') or note.get('display_title')):
        return None, None
    user = note.get('user') or note.get('user_info') or {}
    if not isinstance(user, dict):
        user = {}
    stats = note.get('interact_info') if isinstance(note.get('interact_info'), dict) else note
    author_id = str(user.get('user_id') or user.get('userid') or user.get('id') or '').strip()
    author_nick = str(user.get('nickname') or user.get('nick_name') or '未知作者').strip()
    author = None
    if author_id or author_nick != '未知作者':
        author = {
            'platform': '小红书',
            'platform_id': author_id or hashlib.sha256((author_nick + fallback_url).encode()).hexdigest()[:16],
            'title': author_nick,
            'body': platforms.text(user.get('desc') or ''),
            'followers': platforms.num(user.get('fans')),
            'avatar': user.get('avatar') or user.get('image') or user.get('images') or '',
            'source': f'https://www.xiaohongshu.com/user/profile/{author_id}' if author_id else '',
            'source_type': 'tikhub',
            'collected_at': now(),
        }
    cover_url = platforms.extract_xhs_cover(note)
    xhs_images = platforms.extract_xhs_images(note)
    xhs_source_url, xhs_xsec_token = platforms.build_xhs_note_url(key, note=note, raw=data, fallback_url=fallback_url)
    title = platforms.text(note.get('display_title') or note.get('title') or note.get('desc'))
    body = platforms.text(note.get('desc') or title)
    video_obj = note.get('video') if isinstance(note.get('video'), dict) else {}
    duration = platforms.extract_xhs_duration(note)
    content_type = str(note.get('type') or ('video' if (video_obj or duration) else 'normal'))
    mat = {
        'platform': '小红书',
        'platform_id': key or hashlib.sha256(fallback_url.encode()).hexdigest()[:16],
        'title': title or '无标题笔记',
        'body': body,
        'author': author_nick,
        'source': xhs_source_url or fallback_url,
        'duration': duration,
        'cover': cover_url or (xhs_images[0] if xhs_images else ''),
        'published_at': platforms.timestamp(note.get('time') or note.get('create_time')),
        'likes': platforms.num(stats.get('liked_count', stats.get('likes'))),
        'comments_count': platforms.num(stats.get('comment_count', stats.get('comments_count'))),
        'collects': platforms.num(stats.get('collected_count')),
        'shares': platforms.num(stats.get('share_count')),
        'plays': None,
        'source_type': 'tikhub',
        'content_type': content_type,
        'unavailable': False,
    }
    if xhs_xsec_token:
        mat['xsec_token'] = xhs_xsec_token
    if xhs_images:
        mat['images'] = xhs_images
    return mat, author


def _parse_wx_channels_detail(detail: dict[str, Any], fallback_url: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    obj = detail.get('object') if isinstance(detail.get('object'), dict) else detail
    if not isinstance(obj, dict) or not (obj.get('id') or obj.get('title') or obj.get('nickname')):
        return None, None
    key = str(obj.get('id') or obj.get('object_id') or hashlib.sha256(fallback_url.encode()).hexdigest()[:16])
    uid = str(obj.get('username') or obj.get('finder_username') or '').strip()
    nick = str(obj.get('nickname') or '未知作者').strip()
    media = obj.get('media') if isinstance(obj.get('media'), dict) else {}
    author = {
        'platform': '视频号',
        'platform_id': uid or hashlib.sha256((nick + fallback_url).encode()).hexdigest()[:16],
        'title': nick,
        'body': platforms.text(obj.get('signature') or ''),
        'followers': platforms.num(obj.get('fans_count')),
        'avatar': obj.get('head_url') or obj.get('avatar') or '',
        'source': fallback_url,
        'source_type': 'tikhub',
        'collected_at': now(),
    }
    title = platforms.text(obj.get('title') or obj.get('desc')) or '无标题视频'
    mat = {
        'platform': '视频号',
        'platform_id': key,
        'title': title,
        'body': platforms.text(obj.get('desc') or obj.get('title') or title),
        'author': nick,
        'source': obj.get('share_url') or fallback_url,
        'duration': platforms.num(obj.get('duration')),
        'cover': media.get('thumb_url') or media.get('cover_url') or '',
        'published_at': platforms.timestamp(obj.get('create_time')),
        'likes': platforms.num(obj.get('like_count')),
        'comments_count': platforms.num(obj.get('comment_count')),
        'collects': platforms.num(obj.get('fav_count')),
        'shares': platforms.num(obj.get('forward_count')),
        'plays': platforms.num(obj.get('read_count')),
        'source_type': 'tikhub',
        'unavailable': False,
    }
    return mat, author


def _fetch_public_html_metadata(url: str, *, mocked: bool = False) -> dict[str, str]:
    """Safely fetch public webpage / mp.weixin.qq.com metadata as fallback."""
    if mocked or not _is_safe_public_url(url):
        return {}
    headers = {
        'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36',
        'Accept-Language': 'zh-CN,zh;q=0.9',
    }
    try:
        with httpx.Client(timeout=10.0, follow_redirects=False, trust_env=False) as http:
            current = url
            resp = None
            for _ in range(3):
                if not _is_safe_public_url(current):
                    return {}
                resp = http.get(current, headers=headers)
                loc = resp.headers.get('location') or resp.headers.get('Location')
                if resp.status_code in (301, 302, 303, 307, 308) and loc:
                    current = urljoin(current, loc.strip())
                    continue
                break
            if resp is None or resp.status_code >= 400:
                return {}
            raw_text = resp.content[:_MAX_HTML_BYTES].decode(resp.encoding or 'utf-8', errors='replace')
    except Exception:
        return {}

    def _meta(attr_name: str, attr_val: str) -> str:
        pat = re.compile(
            rf'<meta[^>]+{attr_name}\s*=\s*["\']{re.escape(attr_val)}["\'][^>]+content\s*=\s*["\']([^"\']*)["\']'
            rf'|<meta[^>]+content\s*=\s*["\']([^"\']*)["\'][^>]+{attr_name}\s*=\s*["\']{re.escape(attr_val)}["\']',
            re.I,
        )
        m = pat.search(raw_text)
        if not m:
            return ''
        return html_lib.unescape((m.group(1) or m.group(2) or '').strip())

    title = _meta('property', 'og:title') or _meta('name', 'twitter:title')
    if not title:
        m_t = re.search(r'<title[^>]*>(.*?)</title>', raw_text, re.I | re.S)
        if m_t:
            title = html_lib.unescape(re.sub(r'\s+', ' ', m_t.group(1)).strip())
    desc = _meta('property', 'og:description') or _meta('name', 'description')
    author = _meta('name', 'author') or _meta('property', 'og:article:author')
    cover = _meta('property', 'og:image')

    # WeChat Official Account article specifics
    if not author:
        m_wx_nick = re.search(r'var\s+nickname\s*=\s*htmlDecode\("([^"]+)"\)|id="js_name"[^>]*>(.*?)</a>', raw_text, re.I | re.S)
        if m_wx_nick:
            author = html_lib.unescape(re.sub(r'<[^>]*>', '', m_wx_nick.group(1) or m_wx_nick.group(2) or '').strip())
    body = desc
    m_wx_body = re.search(r'id="js_content"[^>]*>(.*?)</div>\s*<script', raw_text, re.I | re.S)
    if m_wx_body:
        plain = re.sub(r'<[^>]+>', '\n', m_wx_body.group(1))
        lines = [html_lib.unescape(ln).strip() for ln in plain.splitlines() if ln.strip()]
        if lines:
            body = '\n'.join(lines)[:4000]
    return {
        'title': title[:200],
        'body': body[:4000],
        'author': author[:100],
        'cover': cover[:500],
    }


def _search_fallback_match(
    th: _TikHubLinkClient,
    platform_key: str,
    hint: str,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Fallback to TikHub keyword search using extracted title/nickname hint."""
    if not hint or platform_key not in ('douyin', 'xiaohongshu', 'wechat_channels') or not th.enabled:
        return None, None
    opts = {'sort_type': '0', 'publish_time': '0'}
    try:
        items, _, _ = platforms.search(th.request, platform_key, hint, opts, 1, {})
        for raw in items[:5]:
            mat, auth = platforms.normalize(th.request, platform_key, raw)
            if mat or auth:
                return mat, auth
    except Exception:
        return None, None
    return None, None


def _resolve_author_via_tikhub(
    th: _TikHubLinkClient,
    platform_key: str,
    resolved_url: str,
    raw_input: str,
) -> tuple[dict[str, Any] | None, str]:
    """Attempt direct profile -> video/note author -> search fallback via TikHub."""
    if platform_key == 'douyin':
        ids = _extract_douyin_ids(resolved_url)
        sec_uid = ids.get('sec_uid', '')
        aweme_id = ids.get('aweme_id', '')
        if not sec_uid and not aweme_id and _host_matches(urlsplit(resolved_url).hostname, ('v.douyin.com',)):
            try:
                sec_res = th.request(DOUYIN_SEC_UID, url=resolved_url)
                if isinstance(sec_res, str) and sec_res.strip():
                    sec_uid = sec_res.strip()
                elif isinstance(sec_res, dict):
                    sec_uid = str(sec_res.get('sec_user_id') or sec_res.get('sec_uid') or sec_res.get('data') or '').strip()
            except Exception:
                pass
        if sec_uid:
            for endpoint in (DOUYIN_USER_PROFILE, DOUYIN_USER_PROFILE_APP):
                try:
                    data = th.request(endpoint, sec_user_id=sec_uid)
                    auth = _parse_douyin_user(data, resolved_url)
                    if auth:
                        return auth, 'tikhub_profile'
                except Exception:
                    continue
        # If it's a Douyin video/share link, fetch video detail and extract author
        try:
            if aweme_id:
                vdata = th.request(DOUYIN_DETAIL, aweme_id=aweme_id)
            else:
                vdata = th.request(DOUYIN_SHARE, share_url=resolved_url)
            _, auth = _parse_douyin_video(vdata, resolved_url)
            if auth:
                # Enrich author profile with follower_count / bio if missing or placeholder 0
                if not auth.get('followers'):
                    try:
                        from .author_profile import fetch_author_profile
                        enriched = fetch_author_profile(th.request, auth, allow_fallback=True, mocked=th.mocked)
                        if enriched:
                            auth = {**auth, **{k: v for k, v in enriched.items() if v not in (None, '')}}
                    except Exception:
                        pass
                return auth, 'tikhub_work_author'
        except Exception:
            pass
        return None, ''

    if platform_key == 'xiaohongshu':
        ids = _extract_xhs_ids(resolved_url)
        user_id = ids.get('user_id', '')
        note_id = ids.get('note_id', '')
        if user_id or (not note_id and _host_matches(urlsplit(resolved_url).hostname, ('xhslink.com', 'xhslink.cn'))):
            try:
                params = {'user_id': user_id} if user_id else {'share_text': raw_input}
                data = th.request(XHS_USER_INFO, **params)
                auth = _parse_xhs_user(data, resolved_url)
                if auth:
                    return auth, 'tikhub_profile'
            except Exception:
                pass
        # If it's an XHS note link (or share link pointing to a note), extract note author
        for endpoint in (XHS_IMAGE_DETAIL, XHS_DETAIL):
            try:
                params = {'note_id': note_id} if note_id else {'share_text': raw_input}
                ndata = th.request(endpoint, **params)
                _, auth = _parse_xhs_note(ndata, resolved_url)
                if auth:
                    if auth.get('followers') is None and re.fullmatch(r'[a-fA-F0-9]{24}', str(auth.get('platform_id') or '')):
                        try:
                            udata = th.request(XHS_USER_INFO, user_id=auth['platform_id'])
                            enriched = _parse_xhs_user(udata, auth.get('source') or resolved_url)
                            if enriched:
                                auth = {**auth, **{k: v for k, v in enriched.items() if v not in (None, '')}}
                        except Exception:
                            pass
                    return auth, 'tikhub_work_author'
            except Exception:
                continue
        return None, ''

    if platform_key == 'wechat_channels':
        ids = _extract_wx_channels_ids(resolved_url)
        if ids:
            try:
                detail = th.request(platforms.WX_DETAIL, body={**ids, 'raw': False})
                _, auth = _parse_wx_channels_detail(detail, resolved_url)
                if auth:
                    return auth, 'tikhub_work_author'
            except Exception:
                pass
        return None, ''

    if platform_key == 'gongzhonghao':
        try:
            data = th.request(WX_MP_ARTICLE, url=resolved_url)
            art = _unwrap_dict_candidate(data, ('article', 'data'))
            nick = str(art.get('author') or art.get('nickname') or art.get('account_name') or '').strip()
            if nick:
                return {
                    'platform': '公众号',
                    'platform_id': str(art.get('biz') or hashlib.sha256(nick.encode()).hexdigest()[:16]),
                    'title': nick,
                    'body': platforms.text(art.get('digest') or art.get('desc') or ''),
                    'followers': None,
                    'avatar': art.get('head_img') or '',
                    'source': resolved_url,
                    'source_type': 'tikhub',
                    'collected_at': now(),
                }, 'tikhub_mp'
        except Exception:
            pass
    return None, ''


def _resolve_material_via_tikhub(
    th: _TikHubLinkClient,
    platform_key: str,
    resolved_url: str,
    raw_input: str,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str]:
    if platform_key == 'douyin':
        ids = _extract_douyin_ids(resolved_url)
        aweme_id = ids.get('aweme_id', '')
        try:
            if aweme_id:
                data = th.request(DOUYIN_DETAIL, aweme_id=aweme_id)
            else:
                data = th.request(DOUYIN_SHARE, share_url=resolved_url)
            mat, auth = _parse_douyin_video(data, resolved_url)
            if mat:
                return mat, auth, 'tikhub_detail'
        except Exception:
            pass
        return None, None, ''

    if platform_key == 'xiaohongshu':
        ids = _extract_xhs_ids(resolved_url)
        note_id = ids.get('note_id', '')
        best_mat: dict[str, Any] | None = None
        best_auth: dict[str, Any] | None = None
        for endpoint in (XHS_IMAGE_DETAIL, XHS_WEB_DETAIL, XHS_DETAIL):
            try:
                params = {'note_id': note_id} if note_id else {'share_text': raw_input}
                data = th.request(endpoint, **params)
                mat, auth = _parse_xhs_note(data, resolved_url)
                if mat:
                    cur_cnt = len(mat.get('images') or [])
                    best_cnt = len((best_mat or {}).get('images') or [])
                    if best_mat is None or cur_cnt > best_cnt:
                        best_mat, best_auth = mat, auth
                    if cur_cnt >= 2 or str(mat.get('content_type') or '').lower() == 'video':
                        return best_mat, best_auth, 'tikhub_detail'
            except Exception:
                continue
        if best_mat:
            return best_mat, best_auth, 'tikhub_detail'
        return None, None, ''

    if platform_key == 'wechat_channels':
        ids = _extract_wx_channels_ids(resolved_url)
        if ids:
            try:
                detail = th.request(platforms.WX_DETAIL, body={**ids, 'raw': False})
                mat, auth = _parse_wx_channels_detail(detail, resolved_url)
                if mat:
                    return mat, auth, 'tikhub_detail'
            except Exception:
                pass
        return None, None, ''

    if platform_key == 'gongzhonghao':
        try:
            data = th.request(WX_MP_ARTICLE, url=resolved_url)
            art = _unwrap_dict_candidate(data, ('article', 'data'))
            title = platforms.text(art.get('title') or '')
            body = platforms.text(art.get('content_text') or art.get('content') or art.get('digest') or '')
            nick = str(art.get('author') or art.get('nickname') or art.get('account_name') or '公众号作者').strip()
            if title or body:
                key = str(art.get('id') or art.get('sn') or hashlib.sha256(resolved_url.encode()).hexdigest()[:16])
                auth = {
                    'platform': '公众号',
                    'platform_id': str(art.get('biz') or hashlib.sha256(nick.encode()).hexdigest()[:16]),
                    'title': nick,
                    'body': '',
                    'followers': None,
                    'source': resolved_url,
                    'source_type': 'tikhub',
                    'collected_at': now(),
                }
                mat = {
                    'platform': '公众号',
                    'platform_id': key,
                    'title': title or '公众号文章',
                    'body': body or title,
                    'author': nick,
                    'source': resolved_url,
                    'cover': art.get('cover') or art.get('cdn_url') or '',
                    'published_at': platforms.timestamp(art.get('publish_time') or art.get('create_time')),
                    'likes': platforms.num(art.get('like_num')),
                    'comments_count': platforms.num(art.get('comment_num')),
                    'plays': platforms.num(art.get('read_num')),
                    'source_type': 'tikhub',
                    'content_type': 'article',
                    'unavailable': False,
                }
                return mat, auth, 'tikhub_mp'
        except Exception:
            pass
    return None, None, ''


def import_author_by_link(
    app,
    db,
    user,
    source_input: str,
    *,
    ip_id: str | None = None,
    tier: str = '未分层',
    note: str = '',
    enabled: bool = True,
    is_own: bool = False,
) -> dict[str, Any]:
    raw_url = extract_source_url(source_input)
    if not raw_url:
        raise HTTPException(422, '请粘贴有效的来源链接（支持抖音、小红书、视频号、公众号链接或分享口令）')
    # Release upfront BEGIN IMMEDIATE write lock before DNS checks and external HTTP/TikHub calls.
    db.rollback()
    mocked = getattr(app.state, 'integration_transport', None) is not None
    if not _is_safe_public_url(raw_url, resolve_dns=not mocked):
        raise HTTPException(422, '来源链接必须是公开可访问的 http/https 网址')

    resolved_url = _resolve_short_url(raw_url, mocked=mocked)
    platform_key = detect_platform(resolved_url)
    hint = extract_share_hint(source_input)
    th = _TikHubLinkClient(app, db, user.id, '链接导入博主', hint or resolved_url)
    db.rollback()
    author_payload: dict[str, Any] | None = None
    resolve_mode = ''
    try:
        if th.enabled:
            author_payload, resolve_mode = _resolve_author_via_tikhub(th, platform_key, resolved_url, source_input)
            if not author_payload and hint and platform_key in ('douyin', 'xiaohongshu', 'wechat_channels'):
                _, searched_auth = _search_fallback_match(th, platform_key, hint)
                if searched_auth:
                    author_payload = searched_auth
                    resolve_mode = 'tikhub_search_match'

        if not author_payload:
            meta = _fetch_public_html_metadata(resolved_url, mocked=mocked)
            name = (meta.get('author') or meta.get('title') or hint).strip()
            name = re.sub(r'\s*[-|—–_]\s*(?:抖音|小红书|微信公众号|微信公众平台).*$', '', name).strip()
            if name:
                if th.enabled and platform_key in ('douyin', 'xiaohongshu', 'wechat_channels'):
                    _, searched_auth = _search_fallback_match(th, platform_key, name)
                    if searched_auth:
                        author_payload = searched_auth
                        resolve_mode = 'tikhub_search_match'
                if not author_payload:
                    author_payload = {
                        'platform': PLATFORM_LABELS.get(platform_key, '其他'),
                        'platform_id': hashlib.sha256(resolved_url.encode()).hexdigest()[:16],
                        'title': name,
                        'body': meta.get('body') or '',
                        'followers': None,
                        'avatar': meta.get('cover') or '',
                        'source': resolved_url,
                        'source_type': 'link_import',
                        'collected_at': now(),
                    }
                    resolve_mode = 'web_meta'
    except IntegrationError as exc:
        raise HTTPException(409, str(exc)) from None
    finally:
        th.close()

    if not author_payload or not str(author_payload.get('title') or '').strip():
        msg = (
            '未能从该链接解析出博主信息，请确认链接有效或已启用采集服务后重试'
            if not th.enabled
            else '未能从该链接匹配到博主信息，请检查链接是否为公开主页/作品链接，或使用下方手动登记'
        )
        raise HTTPException(422, msg)

    author_payload['collected_at'] = author_payload.get('collected_at') or now()
    if not author_payload.get('source'):
        author_payload['source'] = resolved_url
    clean_tier = (tier or '未分层').strip() or '未分层'
    clean_note = (note or '').strip()[:2000]

    db.connection().exec_driver_sql('BEGIN IMMEDIATE')
    row = upsert(db, 'authors', ip_id, user.id, author_payload['platform_id'], author_payload)
    row.payload = {
        **row.payload,
        'tier': clean_tier,
        'note': clean_note if clean_note else row.payload.get('note', ''),
        'enabled': bool(enabled),
        'is_own': bool(is_own),
    }
    row.updated_at = now()
    refresh_baselines(app, ip_id, db=db)
    db.flush()
    author_record = as_record(row)
    plat_cn = author_record.get('platform') or PLATFORM_LABELS.get(platform_key, '其他')
    return {
        'author': author_record,
        'platform': plat_cn,
        'resolve_mode': resolve_mode,
        'notice': f"已通过链接匹配并加入{plat_cn}博主「{author_record.get('title')}」",
    }


def import_material_by_link(
    app,
    db,
    user,
    source_input: str,
    *,
    ip_id: str | None = None,
) -> dict[str, Any]:
    raw_url = extract_source_url(source_input)
    if not raw_url:
        raise HTTPException(422, '请粘贴有效的来源链接（支持抖音、小红书、视频号、公众号等作品链接或分享口令）')
    # Release upfront BEGIN IMMEDIATE write lock before DNS checks and external HTTP/TikHub calls.
    db.rollback()
    mocked = getattr(app.state, 'integration_transport', None) is not None
    if not _is_safe_public_url(raw_url, resolve_dns=not mocked):
        raise HTTPException(422, '来源链接必须是公开可访问的 http/https 网址')

    resolved_url = _resolve_short_url(raw_url, mocked=mocked)
    platform_key = detect_platform(resolved_url)
    hint = extract_share_hint(source_input)
    th = _TikHubLinkClient(app, db, user.id, '链接导入素材', hint or resolved_url)
    db.rollback()
    mat_payload: dict[str, Any] | None = None
    author_payload: dict[str, Any] | None = None
    resolve_mode = ''
    try:
        if th.enabled:
            mat_payload, author_payload, resolve_mode = _resolve_material_via_tikhub(th, platform_key, resolved_url, source_input)
            if not mat_payload and hint and platform_key in ('douyin', 'xiaohongshu', 'wechat_channels'):
                mat_payload, author_payload = _search_fallback_match(th, platform_key, hint)
                if mat_payload:
                    resolve_mode = 'tikhub_search_match'

        if not mat_payload:
            meta = _fetch_public_html_metadata(resolved_url, mocked=mocked)
            title = (meta.get('title') or hint).strip()
            body = (meta.get('body') or title).strip()
            if title and th.enabled and platform_key in ('douyin', 'xiaohongshu', 'wechat_channels'):
                s_mat, s_auth = _search_fallback_match(th, platform_key, title[:40])
                if s_mat:
                    mat_payload, author_payload = s_mat, s_auth
                    resolve_mode = 'tikhub_search_match'
            if not mat_payload and title:
                plat_cn = PLATFORM_LABELS.get(platform_key, '其他')
                auth_name = meta.get('author') or ''
                if auth_name:
                    author_payload = {
                        'platform': plat_cn,
                        'platform_id': hashlib.sha256((plat_cn + auth_name).encode()).hexdigest()[:16],
                        'title': auth_name,
                        'body': '',
                        'followers': None,
                        'source': resolved_url,
                        'source_type': 'link_import',
                        'collected_at': now(),
                    }
                mat_payload = {
                    'platform': plat_cn,
                    'platform_id': hashlib.sha256(resolved_url.encode()).hexdigest()[:16],
                    'title': title,
                    'body': body,
                    'author': auth_name or '未知作者',
                    'source': resolved_url,
                    'cover': meta.get('cover') or '',
                    'source_type': 'link_import',
                    'content_type': 'article' if platform_key in ('gongzhonghao', 'web') else 'note',
                    'unavailable': False,
                }
                resolve_mode = 'web_meta'
    except IntegrationError as exc:
        raise HTTPException(409, str(exc)) from None
    finally:
        th.close()

    if not mat_payload or not str(mat_payload.get('title') or '').strip():
        msg = (
            '未能从该链接解析出作品内容，请确认链接有效或已启用采集服务后重试'
            if not th.enabled
            else '未能从该链接匹配到作品内容，请检查是否为公开作品链接，或使用下方手动填写'
        )
        raise HTTPException(422, msg)

    mat_payload['collected_at'] = mat_payload.get('collected_at') or now()
    if not mat_payload.get('source'):
        mat_payload['source'] = resolved_url

    transcript_queued = False
    author_record = None
    author_row = None
    db.connection().exec_driver_sql('BEGIN IMMEDIATE')
    if author_payload and author_payload.get('platform_id'):
        author_payload['collected_at'] = author_payload.get('collected_at') or now()
        author_row = upsert(db, 'authors', ip_id, user.id, author_payload['platform_id'], author_payload)
        author_record = as_record(author_row)
    mat_payload['author_id'] = author_row.id if author_row else None
    if mat_payload.get('source_type') == 'tikhub':
        mat_payload.setdefault('comments_status', 'pending')
    mat_row = upsert(db, 'materials', ip_id, user.id, mat_payload['platform_id'], mat_payload)
    queued = enqueue_transcript(db, mat_row, user.id)
    transcript_queued = bool(queued)
    refresh_baselines(app, ip_id, db=db)
    db.flush()
    mat_record = as_record(mat_row)
    plat_cn = mat_record.get('platform') or PLATFORM_LABELS.get(platform_key, '其他')
    suffix = '，已自动排队提取逐字稿' if transcript_queued else ''
    return {
        'material': mat_record,
        'author': author_record,
        'platform': plat_cn,
        'resolve_mode': resolve_mode,
        'transcript_queued': transcript_queued,
        'notice': f"已通过链接匹配并加入{plat_cn}素材「{mat_record.get('title')[:32]}」{suffix}",
    }
