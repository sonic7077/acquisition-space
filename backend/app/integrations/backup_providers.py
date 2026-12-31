"""Pluggable backup collection providers for automatic failover when TikHub fails.

Supports:
- `justoneapi` (JustOneAPI / 极致数据): https://api.justoneapi.com
- `302ai` (302.AI Tools API): https://api.302.ai

Outputs raw items normalized to the exact shape consumed by `platforms.py`
so relevance filtering, persona screening, pre-admission thresholds, deduplication,
and comment/transcript pipelines work identically across providers.
"""
from __future__ import annotations

from typing import Any

import httpx

from . import platforms
from .common import IntegrationError

JUSTONEAPI_DEFAULT_BASE = 'https://api.justoneapi.com'
JUSTONEAPI_CN_FALLBACK_BASE = 'http://47.117.133.51:30015'
JUSTONEAPI_TIMEOUT = httpx.Timeout(65.0, connect=15.0)

BACKUP_PROVIDERS: dict[str, dict[str, Any]] = {
    'none': {
        'label': '不启用备源（仅 TikHub）',
        'default_base_url': '',
        'platforms': (),
    },
    'justoneapi': {
        'label': 'JustOneAPI（极致数据）',
        'default_base_url': JUSTONEAPI_DEFAULT_BASE,
        'platforms': ('douyin', 'xiaohongshu'),
    },
    '302ai': {
        'label': '302.ai 工具 API',
        'default_base_url': 'https://api.302.ai',
        'platforms': ('douyin', 'xiaohongshu'),
    },
}


def backup_provider_ready(setting: dict[str, Any], platform: str | None = None) -> tuple[bool, str, str]:
    """Return (ready, provider_id, label) for configured backup collection source."""
    provider = str((setting or {}).get('backup_provider') or 'none').strip().lower()
    if provider not in BACKUP_PROVIDERS or provider == 'none':
        return False, 'none', ''
    if not setting.get('backup_enabled') or not setting.get('backup_api_key_encrypted'):
        return False, provider, BACKUP_PROVIDERS[provider]['label']
    if platform and platform not in BACKUP_PROVIDERS[provider]['platforms']:
        return False, provider, BACKUP_PROVIDERS[provider]['label']
    return True, provider, BACKUP_PROVIDERS[provider]['label']


def resolve_backup_base(setting: dict[str, Any], provider: str) -> str:
    raw = str((setting or {}).get('backup_base_url') or '').strip().rstrip('/')
    if raw:
        return raw
    return str(BACKUP_PROVIDERS.get(provider, {}).get('default_base_url') or '').rstrip('/')


def _extract_douyin_items(payload: Any) -> list[dict[str, Any]]:
    """Extract Douyin aweme dicts from JustOneAPI / 302.ai responses."""
    if not isinstance(payload, dict):
        return []
    candidates: list[dict[str, Any]] = []
    # Dig into common wrapper envelopes (`data.data`, `data.aweme_list`, `data.items`, `data`)
    roots = [payload]
    if isinstance(payload.get('data'), dict):
        roots.append(payload['data'])
        if isinstance(payload['data'].get('data'), dict):
            roots.append(payload['data']['data'])
    raw_list: list[Any] = []
    for root in roots:
        for key in ('data', 'aweme_list', 'items', 'list'):
            val = root.get(key)
            if isinstance(val, list) and val:
                raw_list = val
                break
        if raw_list:
            break

    seen: set[str] = set()

    def _add(obj: Any):
        if not isinstance(obj, dict):
            return
        aid = str(obj.get('aweme_id') or obj.get('id') or '').strip()
        if not aid or aid in seen:
            return
        seen.add(aid)
        normalized = dict(obj)
        normalized.setdefault('aweme_id', aid)
        candidates.append(normalized)

    for entry in raw_list:
        if not isinstance(entry, dict):
            continue
        if isinstance(entry.get('aweme_info'), dict):
            _add(entry['aweme_info'])
        elif entry.get('aweme_id'):
            _add(entry)
        for sub in entry.get('sub_card_list') or []:
            if isinstance(sub, dict) and isinstance(sub.get('aweme_info'), dict):
                _add(sub['aweme_info'])
        for aw in entry.get('aweme_list') or []:
            _add(aw)
    return candidates


def _extract_xhs_items(payload: Any) -> list[dict[str, Any]]:
    """Extract Xiaohongshu note dicts from JustOneAPI / 302.ai responses."""
    if not isinstance(payload, dict):
        return []
    roots = [payload]
    if isinstance(payload.get('data'), dict):
        roots.append(payload['data'])
        if isinstance(payload['data'].get('data'), dict):
            roots.append(payload['data']['data'])
    for root in roots:
        for key in ('items', 'notes', 'list', 'data'):
            val = root.get(key)
            if isinstance(val, list) and val:
                return [item for item in val if isinstance(item, dict)]
    return []


def _justoneapi_get(
    http: httpx.Client,
    base_url: str,
    path: str,
    *,
    headers: dict[str, str],
    params: dict[str, Any],
) -> httpx.Response:
    """GET against JustOneAPI with 65s scrape timeout and automatic Mainland China host failover."""
    clean_base = (base_url or JUSTONEAPI_DEFAULT_BASE).rstrip('/')
    try:
        return http.get(clean_base + path, headers=headers, params=params, timeout=JUSTONEAPI_TIMEOUT)
    except (httpx.ConnectError, httpx.ConnectTimeout):
        if clean_base == JUSTONEAPI_DEFAULT_BASE:
            return http.get(
                JUSTONEAPI_CN_FALLBACK_BASE + path,
                headers=headers,
                params=params,
                timeout=JUSTONEAPI_TIMEOUT,
            )
        raise


def _raise_justoneapi_business_error(platform_cn: str, code: Any, message: Any = '') -> None:
    msg_upper = str(message or '').upper()
    if code == 601 or 'BALANCE' in msg_upper:
        raise IntegrationError(f'JustOneAPI {platform_cn}搜索失败：备用采集源账户余额不足（代码 {code}），请管理员充值或切换备源')
    if code == 600 or 'PERMISSION' in msg_upper:
        raise IntegrationError(f'JustOneAPI {platform_cn}搜索无接口权限（代码 {code}），请管理员核对备源 Token 权限')
    raise IntegrationError(f'JustOneAPI {platform_cn}搜索业务异常（代码 {code}）')


def _justoneapi_search(
    http: httpx.Client,
    base_url: str,
    api_key: str,
    platform: str,
    keyword: str,
    opts: dict[str, Any],
    page: int,
) -> tuple[list[dict[str, Any]], bool]:
    publish_time, _ = platforms.resolve_publish_time(platform, opts.get('publish_time', '180'))
    sort_raw = str(opts.get('sort_type') or '0')
    headers = {'Authorization': 'Bearer ' + api_key}

    if platform == 'douyin':
        dy_sort = {'0': '_0', '1': '_1', '2': '_2'}.get(sort_raw, '_0')
        dy_pub = {'0': '_0', '1': '_1', '7': '_7', '180': '_180'}.get(publish_time, '_180')
        params = {
            'token': api_key,
            'keyword': keyword,
            'page': page,
            'sortType': dy_sort,
            'publishTime': dy_pub,
        }
        resp = _justoneapi_get(http, base_url, '/api/douyin/search-video/v4', headers=headers, params=params)
        if resp.status_code != 200:
            raise IntegrationError(f'JustOneAPI 抖音搜索返回 HTTP {resp.status_code}')
        body = resp.json()
        code = body.get('code')
        if code not in (None, 0, 200):
            _raise_justoneapi_business_error('抖音', code, body.get('message'))
        items = _extract_douyin_items(body)
        has_more = bool((body.get('data') or {}).get('has_more')) if isinstance(body.get('data'), dict) else False
        return items, has_more

    if platform == 'xiaohongshu':
        # Verified live: `/api/xiaohongshu/search-note/v2` supports full time filter (`noteTime=_0|_1|_2|_3`)
        # and returns 20 complete note cards (`code=0`), whereas `/v4` frequently returns `code=301`.
        v2_sort = {
            '0': 'general',
            '1': 'popularity_descending',
            '2': 'time_descending',
            'comment': 'comment_descending',
            'collect': 'collect_descending',
        }.get(sort_raw, 'general')
        note_type_code = {'不限': '_0', '视频笔记': '_1', '普通笔记': '_2'}.get(
            str(opts.get('xhs_note_type') or '不限'), '_0'
        )
        note_time_code = {'0': '_0', '1': '_1', '7': '_2', '180': '_3'}.get(publish_time, '_0')
        v2_params = {
            'token': api_key,
            'keyword': keyword,
            'page': page,
            'sort': v2_sort,
            'noteType': note_type_code,
            'noteTime': note_time_code,
        }
        body: dict[str, Any] = {}
        code: Any = None
        for attempt_ep in ('v2', 'v2_retry', 'v4_fallback'):
            if attempt_ep == 'v4_fallback':
                v4_sort = {'0': '_0', '1': '_1', '2': '_2', 'comment': '_3', 'collect': '_4'}.get(sort_raw, '_0')
                v4_params = {
                    'token': api_key,
                    'keyword': keyword,
                    'page': page,
                    'sort': v4_sort,
                    'noteType': note_type_code,
                }
                resp = _justoneapi_get(
                    http, base_url, '/api/xiaohongshu/search-note/v4', headers=headers, params=v4_params
                )
            else:
                resp = _justoneapi_get(
                    http, base_url, '/api/xiaohongshu/search-note/v2', headers=headers, params=v2_params
                )
            if resp.status_code != 200:
                if attempt_ep != 'v4_fallback' and resp.status_code in (403, 404):
                    continue
                raise IntegrationError(f'JustOneAPI 小红书搜索返回 HTTP {resp.status_code}')
            body = resp.json()
            code = body.get('code')
            if code in (None, 0, 200):
                items = _extract_xhs_items(body)
                if attempt_ep == 'v4_fallback' and publish_time != '0':
                    items = [{**it, '_unfiltered_time': True} for it in items]
                data_obj = body.get('data') if isinstance(body.get('data'), dict) else {}
                has_more = bool(data_obj.get('has_more', len(items) >= 20))
                return items, has_more
            # 301 = transient scrape miss ("COLLECT FAILED, SEND REQUEST AGAIN"); 600 on v2 -> try v4 fallback
            if code == 301 or (code == 600 and attempt_ep != 'v4_fallback'):
                continue
            break
        _raise_justoneapi_business_error('小红书', code, body.get('message'))

    raise IntegrationError(f'JustOneAPI 暂不支持平台 {platform}')


def _302ai_search(
    http: httpx.Client,
    base_url: str,
    api_key: str,
    platform: str,
    keyword: str,
    opts: dict[str, Any],
    page: int,
) -> tuple[list[dict[str, Any]], bool]:
    publish_time, _ = platforms.resolve_publish_time(platform, opts.get('publish_time', '180'))
    sort_raw = str(opts.get('sort_type') or '0')
    headers = {'Authorization': 'Bearer ' + api_key}

    if platform == 'douyin':
        dy_sort = sort_raw if sort_raw in ('0', '1', '2') else '0'
        params = {
            'keyword': keyword,
            'offset': max(0, (page - 1) * 20),
            'count': 20,
            'sort_type': dy_sort,
            'publish_time': publish_time,
        }
        resp = http.get(base_url + '/tools/douyin/app/v3/fetch_video_search_result', headers=headers, params=params)
        if resp.status_code != 200:
            raise IntegrationError(f'302.ai 抖音搜索返回 HTTP {resp.status_code}')
        body = resp.json()
        code = body.get('code')
        if code not in (None, 0, 200):
            raise IntegrationError(f'302.ai 抖音搜索业务异常（代码 {code}）')
        items = _extract_douyin_items(body)
        has_more = bool((body.get('data') or {}).get('has_more')) if isinstance(body.get('data'), dict) else False
        return items, has_more

    if platform == 'xiaohongshu':
        xhs_sort = {
            '0': 'general',
            '1': 'popularity_descending',
            '2': 'time_descending',
            'comment': 'comment_descending',
            'collect': 'collect_descending',
        }.get(sort_raw, 'general')
        note_type_map = {'不限': '_0', '视频笔记': '_1', '普通笔记': '_2'}
        params = {
            'keyword': keyword,
            'page': page,
            'sort': xhs_sort,
            'noteType': note_type_map.get(str(opts.get('xhs_note_type') or '不限'), '_0'),
        }
        resp = http.get(base_url + '/tools/xiaohongshu/web/search_notes', headers=headers, params=params)
        if resp.status_code != 200:
            raise IntegrationError(f'302.ai 小红书搜索返回 HTTP {resp.status_code}')
        body = resp.json()
        code = body.get('code')
        if code not in (None, 0, 200):
            raise IntegrationError(f'302.ai 小红书搜索业务异常（代码 {code}）')
        items = _extract_xhs_items(body)
        if publish_time != '0':
            items = [{**it, '_unfiltered_time': True} for it in items]
        has_more = bool((body.get('data') or {}).get('has_more')) if isinstance(body.get('data'), dict) else False
        return items, has_more

    raise IntegrationError(f'302.ai 暂不支持平台 {platform}')


def fetch_xhs_note_detail(
    http: httpx.Client,
    provider: str,
    base_url: str,
    api_key: str,
    note_id: str,
    *,
    xsec_token: str = '',
) -> dict[str, Any] | None:
    """Fetch a single Xiaohongshu note's full detail (including all carousel images) via configured backup provider."""
    nid = str(note_id or '').strip()
    if not nid or not api_key:
        return None
    if provider == 'justoneapi':
        headers = {'Accept': 'application/json'}
        params: dict[str, Any] = {'token': api_key, 'noteId': nid}
        if xsec_token:
            params['xsecToken'] = xsec_token
        resp = _justoneapi_get(
            http,
            base_url,
            '/api/xiaohongshu/get-note-detail/v1',
            headers=headers,
            params=params,
        )
        if resp.status_code != 200:
            raise IntegrationError(f'JustOneAPI 小红书详情返回 HTTP {resp.status_code}')
        body = resp.json()
        code = body.get('code')
        if code not in (None, 0, 200):
            _raise_justoneapi_business_error('小红书详情', code, body.get('message'))
        data = body.get('data')
        return data if isinstance(data, dict) else ({'data': data} if isinstance(data, list) else body)
    if provider == '302ai':
        headers = {'Authorization': f'Bearer {api_key}', 'Accept': 'application/json'}
        params = {'note_id': nid}
        if xsec_token:
            params['xsec_token'] = xsec_token
        resp = http.get(base_url + '/tools/xiaohongshu/app/get_note_info', headers=headers, params=params)
        if resp.status_code != 200:
            raise IntegrationError(f'302.ai 小红书详情返回 HTTP {resp.status_code}')
        body = resp.json()
        code = body.get('code')
        if code not in (None, 0, 200):
            raise IntegrationError(f'302.ai 小红书详情业务异常（代码 {code}）')
        data = body.get('data')
        return data if isinstance(data, dict) else ({'data': data} if isinstance(data, list) else body)
    return None


def search_backup_provider(
    http: httpx.Client,
    provider: str,
    base_url: str,
    api_key: str,
    platform: str,
    keyword: str,
    opts: dict[str, Any],
    page: int,
) -> tuple[list[dict[str, Any]], bool]:
    """Execute one search page against the configured backup provider."""
    if provider == 'justoneapi':
        return _justoneapi_search(http, base_url, api_key, platform, keyword, opts, page)
    if provider == '302ai':
        return _302ai_search(http, base_url, api_key, platform, keyword, opts, page)
    raise IntegrationError(f'未支持的备用采集源：{provider}')
