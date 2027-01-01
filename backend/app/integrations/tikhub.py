"""Paths/parameters verified against docs.tikhub.io (see docs/references/TikHub)."""
from .common import IntegrationError

BASE_CN = 'https://api.tikhub.dev'
BASE_GLOBAL = 'https://api.tikhub.io'
ALLOWED_BASES = (BASE_CN, BASE_GLOBAL)
BASE = BASE_CN
SEARCH = '/api/v1/douyin/search/fetch_general_search_v1'
VIDEO_SEARCH = '/api/v1/douyin/search/fetch_video_search_v1'
VIDEO_SEARCH_V3 = '/api/v1/douyin/search/fetch_video_search_v3'
SEARCH_SUGGEST = '/api/v1/douyin/search/fetch_search_suggest'
SEARCH_SUGGEST_V2 = '/api/v1/douyin/search/fetch_search_suggest_v2'
COMMENTS = '/api/v1/douyin/web/fetch_video_comments'
PROFILE = '/api/v1/douyin/web/fetch_user_profile_by_uid'


def resolve_base(cfg=None) -> str:
    """Resolve configured TikHub base URL, defaulting to China-accelerated api.tikhub.dev."""
    raw = str((cfg or {}).get('base_url') or '').strip().rstrip('/')
    if raw in ALLOWED_BASES:
        return raw
    return BASE_CN


def fallback_base(current_base: str) -> str | None:
    """Return the alternate official TikHub host for connect-level failover."""
    cur = (current_base or '').strip().rstrip('/')
    if cur == BASE_CN:
        return BASE_GLOBAL
    if cur == BASE_GLOBAL:
        return BASE_CN
    return None


def is_retryable_upstream_400(response):
    if response.status_code != 400 or len(response.content) > 65_536:
        return False
    try:
        body = response.json()
    except ValueError:
        return False
    detail = body.get('detail') if isinstance(body, dict) else None
    if not isinstance(detail, dict):
        detail = body if isinstance(body, dict) else {}
    msg = f"{detail.get('message') or ''} {detail.get('message_zh') or ''}"
    lower = msg.lower()
    retry_hint = ('please retry' in lower) or ('请重试' in msg)
    no_charge = ("won't be charged" in lower) or ('not be charged' in lower) or ('不会被扣费' in msg)
    return retry_hint and no_charge


def unwrap(response):
    if response.status_code != 200:
        if is_retryable_upstream_400(response):
            raise IntegrationError('TikHub 返回 HTTP 400（上游平台接口临时异常，本次未扣费）；请稍后重试')
        status = response.status_code
        if status in (400, 422):
            reason = '上游拒绝请求参数，请核对采集条件或分页参数'
        elif status in (401, 403):
            reason = '请核对 API Key 与接口授权'
        elif status == 402:
            reason = '请核对 TikHub 账户余额'
        elif status == 429:
            reason = '触发 TikHub 限流，请稍后重试'
        elif status >= 500:
            reason = 'TikHub 或上游平台暂时不可用'
        else:
            reason = '请求未成功'
        raise IntegrationError(f'TikHub 返回 HTTP {status}，{reason}。未自动重试')
    try:
        if len(response.content) > 12_000_000:
            raise ValueError()
        payload = response.json()
        if payload.get('code', 200) != 200:
            raise IntegrationError(f'TikHub 业务错误（代码 {int(payload.get("code", -1))}）；未自动重试')
        data = payload['data']
        if isinstance(data, list):
            return {'data': data}
        if not isinstance(data, dict) or data.get('status_code', 0) != 0:
            raise ValueError()
        return data
    except IntegrationError:
        raise
    except Exception:
        raise IntegrationError('TikHub 返回格式无效或平台状态异常；未自动重试') from None


def url(value):
    values = (value or {}).get('url_list', [])
    return next((v for v in values if isinstance(v, str) and v.startswith('https://')), '')


def number(value):
    try:
        return max(0, int(value or 0))
    except (ValueError, TypeError):
        return 0


def author(data, *, from_search=False):
    uid_val = data.get('uid') or data.get('id_str') or data.get('id')
    key = str(uid_val or data.get('sec_uid') or '')
    follow_info = data.get('follow_info') if isinstance(data.get('follow_info'), dict) else {}
    followers = data.get('follower_count')
    if followers is None:
        followers = follow_info.get('follower_count')
    mplatform = data.get('mplatform_followers_count')
    if (followers is None or followers == 0) and mplatform is not None and number(mplatform) > 0:
        followers = number(mplatform)
    # Douyin general_search_v1 masks follower_count as literal 0 on search cards; treat 0 from search as unknown (None)
    # so we never overwrite real follower counts or display false "粉丝 0" before profile enrichment.
    if from_search and followers == 0:
        followers = None
    return {'platform': '抖音', 'platform_id': key, 'sec_uid': data.get('sec_uid', ''),
            'title': data.get('nickname') or '未命名博主', 'body': data.get('signature', ''),
            'followers': followers, 'avatar': url(data.get('avatar_thumb')),
            'source': 'https://www.douyin.com/user/' + str(data.get('sec_uid')) if data.get('sec_uid') else '',
            'source_type': 'tikhub', 'collected_at': None}


def _douyin_search_media_urls(data):
    video = data.get('video')
    if not isinstance(video, dict):
        return []
    from .transcript_network import douyin_urls
    from .transcript import media_url
    try:
        candidates = list(douyin_urls({'aweme_detail': data}))
    except Exception:
        return []
    return list(dict.fromkeys(
        u for raw in candidates
        if (u := media_url(raw, '抖音', allow_http_upgrade=True))
    ))[:3]


def material(data):
    key = str(data.get('aweme_id') or '')
    stats, video = data.get('statistics') or {}, data.get('video') or {}
    cached_urls = _douyin_search_media_urls(data)
    out = {'platform': '抖音', 'platform_id': key, 'title': data.get('desc') or '无标题作品',
           'body': data.get('desc') or '', 'source': f'https://www.douyin.com/video/{key}',
           'author': (data.get('author') or {}).get('nickname', '未知作者'),
           'duration': number(video.get('duration')) / 1000, 'cover': url(video.get('cover')),
           'published_at': data.get('create_time'), 'likes': number(stats['digg_count']) if stats.get('digg_count') is not None else None,
           'comments_count': number(stats.get('comment_count')), 'collects': number(stats.get('collect_count')),
           'shares': number(stats.get('share_count')), 'plays': stats.get('play_count'),
           'source_type': 'tikhub', 'unavailable': bool((data.get('status') or {}).get('is_delete') or (data.get('status') or {}).get('is_private'))}
    if cached_urls:
        out['media_urls'] = cached_urls
    return out
