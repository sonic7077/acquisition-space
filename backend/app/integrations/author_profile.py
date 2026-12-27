"""Unified multi-platform author profile fetching, parsing, and follower backfill."""
from __future__ import annotations

import re
from typing import Any, Callable
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException
from sqlalchemy import select

from ..db import Record, as_record, live_record, now
from ..discovery import number
from ..security import can_record, require_record
from . import platforms, tikhub
from .common import IntegrationError, tikhub_budget_calls

DOUYIN_USER_PROFILE_BY_UID = tikhub.PROFILE
DOUYIN_USER_PROFILE_WEB = '/api/v1/douyin/web/handler_user_profile'
DOUYIN_USER_PROFILE_APP = '/api/v1/douyin/app/v3/handler_user_profile'
XHS_USER_INFO = '/api/v1/xiaohongshu/app_v2/get_user_info'
XHS_USER_INFO_WEB = '/api/v1/xiaohongshu/web_v3/fetch_user_info'
WX_USER_PROFILE = '/api/v1/wechat_channels/v2/fetch_user_profile'

_XHS_ID_RE = re.compile(r'^[a-fA-F0-9]{24}$')
_DOUYIN_SEC_UID_URL_RE = re.compile(r'/user/([A-Za-z0-9_\-]+)')
_XHS_USER_URL_RE = re.compile(r'/user/profile/([a-fA-F0-9]{24})')


def unwrap_nested(data: Any, keys: tuple[str, ...]) -> dict[str, Any]:
    """Dig up to 4 levels into TikHub response envelopes to locate a nested dict object."""
    cur = data
    for _ in range(4):
        if not isinstance(cur, dict):
            break
        for k in keys:
            val = cur.get(k)
            if isinstance(val, dict) and val:
                return val
            if isinstance(val, list) and val and isinstance(val[0], dict):
                return val[0]
        if isinstance(cur.get('data'), dict):
            cur = cur['data']
        else:
            break
    return cur if isinstance(cur, dict) else {}


def _is_douyin_sec_uid(value: str) -> bool:
    return value.startswith('MS4wLj') or len(value) >= 40 and not value.isdigit()


def extract_author_sec_uid(author: dict[str, Any]) -> str:
    sec_uid = str(author.get('sec_uid') or '').strip()
    if sec_uid:
        return sec_uid
    pid = str(author.get('platform_id') or '').strip()
    if pid and _is_douyin_sec_uid(pid):
        return pid
    source = str(author.get('source') or '').strip()
    if source:
        m = _DOUYIN_SEC_UID_URL_RE.search(urlsplit(source).path or '')
        if m:
            return m.group(1).strip()
    return ''


def extract_xhs_user_id(author: dict[str, Any]) -> str:
    pid = str(author.get('platform_id') or '').strip()
    if pid:
        return pid
    source = str(author.get('source') or '').strip()
    if source:
        m = _XHS_USER_URL_RE.search(urlsplit(source).path or '')
        if m:
            return m.group(1).strip()
    return ''


def is_valid_xhs_user_id(user_id: str, *, mocked: bool = False) -> bool:
    clean = str(user_id or '').strip()
    if not clean:
        return False
    return True if mocked else bool(_XHS_ID_RE.fullmatch(clean))


def is_valid_wx_username(username: str, *, mocked: bool = False) -> bool:
    clean = str(username or '').strip()
    if not clean:
        return False
    return True if mocked else clean.endswith('@finder')


def _positive_int(value: Any) -> int | None:
    parsed = platforms.num(value)
    return parsed if parsed is not None and parsed > 0 else None


def parse_douyin_profile(
    data: dict[str, Any],
    *,
    expected_uid: str = '',
    expected_sec_uid: str = '',
) -> dict[str, Any]:
    """Parse any Douyin profile response (web/uid, web/sec_uid, app/v3) robustly."""
    raw = unwrap_nested(data, ('user', 'user_info', 'author'))
    if not isinstance(raw, dict):
        raise IntegrationError('TikHub 作者详情格式无效，已保留搜索时的作者资料')
    follow_info = raw.get('follow_info') if isinstance(raw.get('follow_info'), dict) else {}
    has_profile = any(
        k in raw
        for k in ('nickname', 'follower_count', 'mplatform_followers_count', 'fans_count', 'uid', 'sec_uid')
    ) or ('follower_count' in follow_info)
    if not has_profile:
        raise IntegrationError('TikHub 作者详情缺少昵称和粉丝数，已保留搜索时的作者资料')

    returned_uid = str(raw.get('uid') or raw.get('id_str') or raw.get('id') or '').strip()
    returned_sec = str(raw.get('sec_uid') or '').strip()
    if expected_uid and not _is_douyin_sec_uid(expected_uid) and returned_uid and returned_uid != expected_uid:
        raise IntegrationError('TikHub 作者详情与搜索结果的 UID 不一致，已保留搜索时的作者资料')
    if expected_sec_uid and returned_sec and returned_sec != expected_sec_uid:
        raise IntegrationError('TikHub 作者详情与搜索结果的 sec_uid 不一致，已保留搜索时的作者资料')

    details = tikhub.author(raw)
    followers = details.get('followers')
    if followers is None or followers == 0:
        for candidate in (
            raw.get('mplatform_followers_count'),
            raw.get('follower_count'),
            follow_info.get('follower_count'),
            raw.get('fans_count'),
            raw.get('total_favorited_fans'),
        ):
            pos = _positive_int(candidate)
            if pos is not None:
                followers = pos
                break
        else:
            # Never return placeholder 0 as a verified follower count; keep None so fallback can try sec_uid.
            if followers == 0:
                followers = None

    fields: dict[str, Any] = {'followers': followers}
    if raw.get('nickname'):
        fields['title'] = details['title']
    for field in ('avatar', 'body', 'source', 'sec_uid'):
        if details.get(field):
            fields[field] = details[field]
    return fields


def _is_masked_xhs_bucket(raw_val: Any) -> bool:
    """Return True when XHS guest web response returns coarse privacy buckets like '10+', '100+', '1000+'.

    Xiaohongshu `web_v3/fetch_user_info` masks follower counts < 10,000 into coarse strings such as `'10+'`,
    which MUST NOT be stored as an exact follower count of `10` (doing so misleads users with `粉丝 10`
    and inflates like/follower ratios by 100x). Strings with `万`/`w`/`亿` (e.g. `'1万+'`) remain valid >=10k floors.
    """
    if not isinstance(raw_val, str):
        return False
    s = raw_val.strip().lower()
    if not s.endswith('+'):
        return False
    return not any(unit in s for unit in ('万', 'w', '亿'))


def parse_xhs_profile(data: dict[str, Any], *, fallback_url: str = '', fallback_user_id: str = '') -> dict[str, Any] | None:
    """Parse Xiaohongshu app_v2/get_user_info or web_v3/fetch_user_info responses."""
    if not isinstance(data, dict):
        return None
    # Collect candidate dicts along the data envelope so sibling interact_info / interactions are never dropped.
    envelopes: list[dict[str, Any]] = []
    cur: Any = data
    for _ in range(4):
        if not isinstance(cur, dict):
            break
        envelopes.append(cur)
        for sub_key in ('user_info', 'user', 'basic_info'):
            sub = cur.get(sub_key)
            if isinstance(sub, dict) and sub:
                envelopes.append(sub)
        cur = cur.get('data')

    raw = unwrap_nested(data, ('user_info', 'user', 'basic_info'))
    if not isinstance(raw, dict):
        return None
    user_id = ''
    nick = ''
    desc = ''
    avatar = ''
    for env in (raw, *envelopes):
        if not user_id:
            user_id = str(env.get('user_id') or env.get('userid') or env.get('id') or '').strip()
        if not nick:
            nick = str(env.get('nickname') or env.get('nick_name') or env.get('name') or '').strip()
        if not desc:
            desc = platforms.text(env.get('desc') or env.get('signature') or env.get('introduction') or '')
        if not avatar:
            av = env.get('images') or env.get('imageb') or env.get('avatar') or env.get('image') or ''
            if isinstance(av, str) and av:
                avatar = av

    if not user_id and fallback_user_id:
        user_id = str(fallback_user_id).strip()
    if not user_id and not nick:
        return None

    fans: int | None = None
    masked_hint = ''
    for env in (raw, *envelopes):
        for key in ('fans', 'follower_count', 'fans_count', 'followers'):
            cand = env.get(key)
            if cand is not None and not isinstance(cand, (dict, list)):
                if _is_masked_xhs_bucket(cand):
                    masked_hint = masked_hint or str(cand).strip()
                    continue
                val = platforms.num(cand)
                if val is not None and (fans is None or (fans == 0 and val > 0)):
                    fans = val
        interact = env.get('interact_info')
        if isinstance(interact, dict):
            for key in ('fans', 'follower_count', 'fans_count'):
                cand = interact.get(key)
                if cand is not None:
                    if _is_masked_xhs_bucket(cand):
                        masked_hint = masked_hint or str(cand).strip()
                        continue
                    val = platforms.num(cand)
                    if val is not None and (fans is None or (fans == 0 and val > 0)):
                        fans = val
        interactions = env.get('interactions')
        if isinstance(interactions, list):
            for item in interactions:
                if isinstance(item, dict) and str(item.get('type') or '').lower() in ('fans', 'followers', 'fan'):
                    cand = item.get('count') if item.get('count') is not None else item.get('value')
                    if _is_masked_xhs_bucket(cand):
                        masked_hint = masked_hint or str(cand).strip()
                        continue
                    val = platforms.num(cand)
                    if val is not None and (fans is None or (fans == 0 and val > 0)):
                        fans = val

    out: dict[str, Any] = {
        'platform': '小红书',
        'platform_id': user_id,
        'title': nick or '未命名小红书博主',
        'body': desc,
        'followers': fans,
        'avatar': avatar,
        'source': f'https://www.xiaohongshu.com/user/profile/{user_id}' if user_id else fallback_url,
    }
    if fans is None and masked_hint:
        out['followers_unavailable_reason'] = f'小红书网页端仅公开粉丝区间（{masked_hint}），未公开精确粉丝数'
    return out


def parse_wx_profile(data: dict[str, Any]) -> dict[str, Any]:
    """Parse WeChat Channels /api/v1/wechat_channels/v2/fetch_user_profile (raw=false or raw=true)."""
    if not isinstance(data, dict):
        raise IntegrationError('视频号主页资料格式无效')
    root = data.get('data') if isinstance(data.get('data'), dict) else data
    contact = root.get('contact') if isinstance(root.get('contact'), dict) else {}
    nick = str(root.get('nickname') or contact.get('nickname') or '').strip()
    signature = platforms.text(root.get('signature') or contact.get('signature') or '')
    avatar = str(root.get('head_url') or contact.get('headUrl') or root.get('avatar') or '').strip()
    raw_fans = root.get('fans_count')
    if raw_fans is None:
        raw_fans = contact.get('fansCount')
    fans_val = platforms.num(raw_fans)
    # TikHub docs explicitly note WeChat Channels returns 0 for accounts that hide follower counts.
    not_public = fans_val is None or fans_val == 0
    fields: dict[str, Any] = {
        'followers': None if not_public else fans_val,
        'followers_unavailable_reason': '该视频号未公开粉丝数' if not_public else None,
    }
    if nick:
        fields['title'] = nick
    if signature:
        fields['body'] = signature
    if avatar:
        fields['avatar'] = avatar
    return fields


def _is_budget_error(exc: Exception) -> bool:
    msg = str(exc)
    return '预算' in msg or '限额' in msg or '配额' in msg or '权限已变更' in msg or '已停用' in msg


def fetch_author_profile(
    request_fn: Callable[..., dict[str, Any]],
    author: dict[str, Any],
    *,
    allow_fallback: bool = True,
    mocked: bool = False,
) -> dict[str, Any]:
    """Fetch fresh profile & follower fields for Douyin, Xiaohongshu, or WeChat Channels."""
    plat = str(author.get('platform') or '').strip()

    if plat == '抖音':
        uid = str(author.get('platform_id') or '').strip()
        sec_uid = extract_author_sec_uid(author)
        last_exc: Exception | None = None
        best_fields: dict[str, Any] | None = None

        # Step 1: primary UID endpoint when we have a real UID (not a sec_uid stored in platform_id)
        if uid and not _is_douyin_sec_uid(uid):
            try:
                data = request_fn(DOUYIN_USER_PROFILE_BY_UID, uid=uid)
                parsed = parse_douyin_profile(data, expected_uid=uid)
                if parsed.get('followers') is not None and parsed['followers'] > 0:
                    return parsed
                best_fields = parsed
            except (IntegrationError, httpx.HTTPError) as exc:
                if _is_budget_error(exc):
                    raise
                last_exc = exc

        # Step 2: sec_uid fallback via Web handler_user_profile -> App v3 handler_user_profile
        if allow_fallback and sec_uid:
            for endpoint in (DOUYIN_USER_PROFILE_WEB, DOUYIN_USER_PROFILE_APP):
                try:
                    data = request_fn(endpoint, sec_user_id=sec_uid)
                    parsed = parse_douyin_profile(data, expected_sec_uid=sec_uid)
                    if parsed.get('followers') is not None and parsed['followers'] > 0:
                        return parsed
                    if best_fields is None:
                        best_fields = parsed
                except (IntegrationError, httpx.HTTPError) as exc:
                    if _is_budget_error(exc):
                        raise
                    last_exc = exc

        if best_fields is not None:
            return best_fields
        if last_exc is not None:
            raise last_exc
        raise IntegrationError('该抖音博主缺少有效的 UID 或主页标识（sec_uid），无法拉取粉丝数')

    if plat == '小红书':
        user_id = extract_xhs_user_id(author)
        if not is_valid_xhs_user_id(user_id, mocked=mocked):
            raise IntegrationError('该小红书博主缺少有效的 24 位平台用户 ID，请通过主页链接重新导入')
        last_exc = None
        best_fields = None
        # Prefer web_v3/fetch_user_info first (verified HTTP 200 on TikHub; app_v2/get_user_info frequently returns 400).
        endpoints = (XHS_USER_INFO_WEB, XHS_USER_INFO) if allow_fallback else (XHS_USER_INFO_WEB,)
        for endpoint in endpoints:
            try:
                data = request_fn(endpoint, user_id=user_id)
                parsed = parse_xhs_profile(data, fallback_url=str(author.get('source') or ''), fallback_user_id=user_id)
                if not parsed:
                    raise IntegrationError('小红书用户信息返回格式无效')
                fields: dict[str, Any] = {'followers': parsed.get('followers')}
                if parsed.get('followers_unavailable_reason'):
                    fields['followers_unavailable_reason'] = parsed['followers_unavailable_reason']
                if parsed.get('title') and parsed['title'] != '未命名小红书博主':
                    fields['title'] = parsed['title']
                for field in ('avatar', 'body', 'source'):
                    if parsed.get(field):
                        fields[field] = parsed[field]
                if fields.get('followers') is not None and fields['followers'] > 0:
                    return fields
                if best_fields is None:
                    best_fields = fields
            except (IntegrationError, httpx.HTTPError) as exc:
                if _is_budget_error(exc):
                    raise
                last_exc = exc
        if best_fields is not None:
            return best_fields
        if last_exc is not None:
            raise last_exc
        raise IntegrationError('未能获取到小红书博主粉丝数')

    if plat == '视频号':
        username = str(author.get('platform_id') or '').strip()
        if not is_valid_wx_username(username, mocked=mocked):
            raise IntegrationError('该视频号博主缺少 finder username，无法拉取主页统计')
        data = request_fn(WX_USER_PROFILE, body={'username': username, 'raw': False})
        return parse_wx_profile(data)

    raise IntegrationError(f'暂不支持自动刷新「{plat or "未知平台"}」博主的粉丝数')


def sanitize_masked_xhs_authors(db) -> set[str | None]:
    """Clean historical XHS authors where web_v3 masked '10+' was erroneously saved as exact `followers=10`."""
    touched_ips: set[str | None] = set()
    rows = db.scalars(select(Record).where(Record.kind == 'authors')).all()
    for r in rows:
        if not live_record(r, 'authors'):
            continue
        p = r.payload or {}
        if p.get('platform') != '小红书' or p.get('source_type') != 'tikhub':
            continue
        if p.get('followers') == 10 and not p.get('manual_followers'):
            r.payload = {
                **p,
                'followers': None,
                'followers_unavailable_reason': p.get('followers_unavailable_reason') or '小红书网页端未公开精确粉丝数',
            }
            r.updated_at = now()
            touched_ips.add(r.ip_id)
    if touched_ips:
        db.flush()
    return touched_ips


def author_needs_followers(payload: dict[str, Any]) -> bool:
    fans = number(payload.get('followers'))
    if fans is None:
        return True
    plat = str(payload.get('platform') or '')
    return plat in ('抖音', '小红书', '视频号') and fans == 0


def author_can_refresh(payload: dict[str, Any], *, mocked: bool = False) -> bool:
    plat = str(payload.get('platform') or '')
    if plat == '抖音':
        return bool(str(payload.get('platform_id') or '').strip() or extract_author_sec_uid(payload))
    if plat == '小红书':
        return is_valid_xhs_user_id(extract_xhs_user_id(payload), mocked=mocked)
    if plat == '视频号':
        return is_valid_wx_username(str(payload.get('platform_id') or '').strip(), mocked=mocked)
    return False


def _apply_profile_patch(row: Record, fields: dict[str, Any]) -> tuple[bool, int | None]:
    prev_fans = number(row.payload.get('followers'))
    new_fans = number(fields.get('followers'))
    patch: dict[str, Any] = {'collected_at': now(), 'profile_refreshed_at': now()}
    if new_fans is not None and new_fans > 0:
        patch['followers'] = int(new_fans)
        patch['followers_unavailable_reason'] = None
    elif fields.get('followers_unavailable_reason'):
        patch['followers_unavailable_reason'] = fields['followers_unavailable_reason']
        if prev_fans == 0:
            patch['followers'] = None
    elif prev_fans == 0 and row.payload.get('platform') in ('抖音', '小红书', '视频号'):
        patch['followers'] = None
    for key in ('title', 'avatar', 'body', 'source', 'sec_uid'):
        val = fields.get(key)
        if val:
            patch[key] = val
    row.payload = {**row.payload, **patch}
    row.updated_at = now()
    updated_followers = new_fans is not None and new_fans > 0
    return updated_followers, (int(new_fans) if updated_followers else None)


def refresh_single_author(app, db, user, author_id: str) -> dict[str, Any]:
    """Refresh one benchmark author's profile & follower count without holding DB write lock across HTTP."""
    from .collection import refresh_baselines
    from .link_import import _TikHubLinkClient

    row = db.get(Record, author_id)
    if not row or row.kind != 'authors':
        raise HTTPException(404, '对标博主不存在')
    require_record(db, user, row, write=True)

    sys_row = db.get(Record, 'system-settings')
    cfg = (sys_row.payload or {}).get('collection', {}) if sys_row else {}
    if not cfg.get('enabled') or not cfg.get('api_key_encrypted'):
        raise HTTPException(409, '请管理员在系统设置中配置并启用采集服务')
    daily_budget = int(cfg.get('daily_budget') or 100)
    used = tikhub_budget_calls(db, user.id)
    if used >= daily_budget:
        raise HTTPException(
            429,
            f'当前账号今日采集服务调用次数已用满（{used}/{daily_budget} 次），明日 00:00（北京时间）自动重置，或联系管理员调高每日配额',
        )

    snapshot = dict(row.payload or {})
    target_ip_id = row.ip_id
    mocked = getattr(app.state, 'integration_transport', None) is not None
    # Release any upfront BEGIN IMMEDIATE write lock before making external TikHub HTTP calls.
    db.rollback()

    th = _TikHubLinkClient(app, db, user.id, '刷新博主粉丝资料', snapshot.get('title') or author_id)
    db.rollback()
    try:
        fields = fetch_author_profile(th.request, snapshot, allow_fallback=True, mocked=mocked)
    except IntegrationError as exc:
        status_code = 429 if _is_budget_error(exc) and ('预算' in str(exc) or '限额' in str(exc)) else 409
        raise HTTPException(status_code, str(exc)) from None
    except httpx.HTTPError:
        raise HTTPException(502, '采集服务连接失败或超时，请稍后重试') from None
    finally:
        th.close()

    db.connection().exec_driver_sql('BEGIN IMMEDIATE')
    fresh_row = db.get(Record, author_id)
    if not fresh_row or fresh_row.kind != 'authors':
        raise HTTPException(404, '对标博主不存在')
    got_fans, fans_val = _apply_profile_patch(fresh_row, fields)
    refresh_baselines(app, target_ip_id, db=db)
    db.flush()
    author_record = as_record(fresh_row)
    plat_cn = author_record.get('platform') or ''
    if got_fans and fans_val is not None:
        notice = f"已刷新{plat_cn}博主「{author_record.get('title')}」资料，当前粉丝数 {fans_val:,}"
    elif author_record.get('followers_unavailable_reason'):
        notice = f"已刷新{plat_cn}博主「{author_record.get('title')}」基础资料；{author_record['followers_unavailable_reason']}"
    else:
        notice = f"已刷新{plat_cn}博主「{author_record.get('title')}」基础资料，平台暂未返回公开粉丝数"
    return {'author': author_record, 'updated_followers': got_fans, 'notice': notice}


def backfill_missing_followers(
    app,
    db,
    user,
    *,
    limit: int = 15,
    platform: str | None = None,
    include_channels: bool = False,
) -> dict[str, Any]:
    """Batch backfill historical authors whose followers are missing or placeholder 0."""
    from .collection import refresh_baselines
    from .link_import import _TikHubLinkClient

    sys_row = db.get(Record, 'system-settings')
    cfg = (sys_row.payload or {}).get('collection', {}) if sys_row else {}
    if not cfg.get('enabled') or not cfg.get('api_key_encrypted'):
        raise HTTPException(409, '请管理员在系统设置中配置并启用采集服务')
    daily_budget = int(cfg.get('daily_budget') or 100)
    used = tikhub_budget_calls(db, user.id)
    remaining = max(0, daily_budget - used)
    if remaining <= 0:
        raise HTTPException(
            429,
            f'当前账号今日采集服务调用次数已用满（{used}/{daily_budget} 次），明日 00:00（北京时间）自动重置，或联系管理员调高每日配额',
        )

    mocked = getattr(app.state, 'integration_transport', None) is not None
    allowed_platforms = {'抖音', '小红书'}
    if include_channels or platform == '视频号':
        allowed_platforms.add('视频号')
    if platform and platform != 'all':
        allowed_platforms = {platform}

    author_rows = [
        r for r in db.scalars(select(Record).where(Record.kind == 'authors'))
        if live_record(r, 'authors') and can_record(db, user, r, write=True)
    ]
    candidates: list[tuple[str, str | None, dict[str, Any]]] = []
    for r in author_rows:
        p = dict(r.payload or {})
        if p.get('platform') not in allowed_platforms:
            continue
        if not author_needs_followers(p):
            continue
        if not author_can_refresh(p, mocked=mocked):
            continue
        candidates.append((r.id, r.ip_id, p))

    # Most recently discovered / updated first
    candidates.sort(
        key=lambda item: str(item[2].get('last_discovered_at') or item[2].get('collected_at') or ''),
        reverse=True,
    )
    total_missing = len(candidates)
    if total_missing == 0:
        return {
            'attempted': 0,
            'updated': 0,
            'unavailable': 0,
            'failed': 0,
            'remaining_missing': 0,
            'errors': [],
            'notice': '当前范围没有可自动补全的缺失粉丝博主（已全部补齐或缺少平台账号ID）',
        }

    batch_size = max(1, min(int(limit or 15), 30, remaining))
    selected = candidates[:batch_size]
    db.rollback()

    attempted = 0
    updated = 0
    unavailable = 0
    failed = 0
    errors: list[str] = []
    touched_ips: set[str | None] = set()

    th = _TikHubLinkClient(app, db, user.id, '批量补全博主粉丝数', f'批量补全（计划 {len(selected)} 位）')
    db.rollback()
    try:
        for aid, ip_id, snapshot in selected:
            # Stop gracefully before exceeding today's budget
            if tikhub_budget_calls(db, user.id) >= daily_budget:
                errors.append('今日采集配额已用完，已保留前面已补全的博主数据')
                break
            db.rollback()
            attempted += 1
            try:
                fields = fetch_author_profile(th.request, snapshot, allow_fallback=True, mocked=mocked)
            except IntegrationError as exc:
                failed += 1
                errors.append(f"{snapshot.get('title') or aid}：{exc}")
                if _is_budget_error(exc):
                    break
                continue
            except httpx.HTTPError:
                failed += 1
                errors.append(f"{snapshot.get('title') or aid}：连接失败或超时")
                continue

            db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            fresh = db.get(Record, aid)
            if fresh and fresh.kind == 'authors':
                got_fans, _ = _apply_profile_patch(fresh, fields)
                if got_fans:
                    updated += 1
                else:
                    unavailable += 1
                touched_ips.add(ip_id)
            db.commit()
    finally:
        th.close()

    db.connection().exec_driver_sql('BEGIN IMMEDIATE')
    for ip_id in touched_ips:
        refresh_baselines(app, ip_id, db=db)
    db.flush()

    remaining_missing = max(0, total_missing - updated - unavailable)
    parts = [f'本次处理 {attempted} 位博主：成功补全 {updated} 位粉丝数']
    if unavailable:
        parts.append(f'{unavailable} 位平台未公开粉丝数')
    if failed:
        parts.append(f'{failed} 位拉取失败')
    if remaining_missing > 0:
        parts.append(f'仍有 {remaining_missing} 位待补全')
    return {
        'attempted': attempted,
        'updated': updated,
        'unavailable': unavailable,
        'failed': failed,
        'remaining_missing': remaining_missing,
        'errors': errors[:10],
        'notice': '，'.join(parts),
    }
