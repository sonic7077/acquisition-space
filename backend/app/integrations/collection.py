from datetime import datetime, timedelta, timezone
import hashlib
import statistics
import time
import httpx
from sqlalchemy import select
from ..discovery import snapshot_patch, number
from ..demand_analysis import labels, analyze_comment
from ..db import Record, User, as_record, business_today, live_record, now
from ..security import can_record
from .common import (
    config, client, claim, update, finish, queue, authorized, lease,
    IntegrationError, tikhub_budget_key, classify_tikhub_path, append_tikhub_event,
)
from . import tikhub, platforms, persona_search, backup_providers
from .author_profile import fetch_author_profile, is_valid_xhs_user_id


def stable(kind, ip_id, key, platform='douyin'):
    return kind + '-' + hashlib.sha256(f'{ip_id}:{platform}:{key}'.encode()).hexdigest()[:32]


def upsert(db, kind, ip_id, owner, platform_id, payload):
    platform = next((k for k, v in platforms.PLATFORMS.items() if v == payload.get('platform')), 'douyin')
    scope = f'{ip_id}:owner-{owner}' if ip_id else 'owner-' + owner
    key = stable(kind, scope, platform_id, platform)
    row = db.get(Record, key)
    if row is None and ip_id:
        legacy = db.get(Record, stable(kind, ip_id, platform_id, platform))
        if legacy and legacy.owner_id == owner:
            row = legacy
    if kind == 'materials':
        payload = snapshot_patch(row.payload if row else {}, payload)
    if kind == 'authors' and payload.get('keyword'):
        previous = row.payload if row else {}
        discovered = payload.get('collected_at') or now()
        payload = {**payload, 'keywords': list(dict.fromkeys([*previous.get('keywords', []), payload['keyword']])),
                   'first_discovered_at': previous.get('first_discovered_at') or discovered, 'last_discovered_at': discovered}
    if row:
        # Refresh source data while retaining local decisions and annotations.
        if kind == 'materials' and payload.get('keyword'):
            payload = {**payload, 'keywords': list(dict.fromkeys([*row.payload.get('keywords', []), payload['keyword']]))}
        local = {k: v for k, v in row.payload.items() if k in ('status', 'intent', 'owner', 'next_followup', 'reply', 'reason', 'contactable', 'feishu_record_id', 'feishu_table_id', 'feishu_synced_at', 'manual_labels', 'demand_topics', 'demand_ips', 'enabled', 'is_own', 'tier', 'note', '_xhs_detail_fetched', '_xhs_ocr_detail_tried', 'ocr_status', 'ocr_text', 'ocr_pages', 'ocr_image_count', 'ocr_success_count', 'ocr_model', 'ocr_at', 'ocr_error')}
        if kind == 'materials':
            existing_imgs = [u for u in (row.payload.get('images') or []) if str(u or '').strip()] if isinstance(row.payload.get('images'), list) else []
            incoming_imgs = [u for u in (payload.get('images') or []) if str(u or '').strip()] if isinstance(payload.get('images'), list) else []
            if len(existing_imgs) > len(incoming_imgs):
                local['images'] = existing_imgs
                if not payload.get('cover') and existing_imgs:
                    local['cover'] = existing_imgs[0]
        if kind == 'leads':
            local['manual_labels'] = labels(row.payload)['manual_labels']
            for k in ('content_type', 'intent'):
                if k in labels(row.payload)['manual_labels']:
                    local[k] = row.payload[k]
            if 'intent' not in labels(row.payload)['manual_labels']:
                local.pop('intent', None)
        if kind == 'authors':
            existing_followers = number(row.payload.get('followers'))
            incoming_followers = number(payload.get('followers'))
            if existing_followers and existing_followers > 0 and (incoming_followers is None or incoming_followers == 0):
                payload = {**payload, 'followers': existing_followers}
        row.payload = {**row.payload, **payload, **local}
        if kind == 'leads':
            row.payload = {**row.payload, **labels(row.payload)}
        row.updated_at = now()
    else:
        if kind == 'materials' and payload.get('keyword'):
            payload = {**payload, 'keywords': [payload['keyword']]}
        row = Record(id=key, kind=kind, ip_id=ip_id, owner_id=owner, payload={'status': 'new', **payload})
        db.add(row)
    db.flush()
    return row


class Collector:
    def __init__(self, app, run):
        self.app, self.run = app, run
        self.settings = config(app, 'collection')
        backup_ok, _, _ = backup_providers.backup_provider_ready(self.settings)
        if not self.settings.get('enabled') or (not self.settings.get('api_key_encrypted') and not backup_ok):
            raise IntegrationError('管理员尚未配置或启用采集服务')
        self.key = app.state.secrets.decrypt(self.settings['api_key_encrypted']) if self.settings.get('api_key_encrypted') else ''
        self.http = client(app)
        self.used_backup_providers: list[str] = []
        self.douyin_v3_degraded: bool = False
        self.primary_400_platforms: set[str] = set()
        self._fast_probe_paths: set[str] = set()

    @staticmethod
    def _call_bucket(path: str) -> str:
        low = (path or '').lower()
        if 'comment' in low:
            return 'comments'
        if 'search' in low:
            return 'search'
        if 'profile' in low or 'user' in low or 'author' in low:
            return 'author'
        return 'detail'

    def _refund_reserved_call(self, *, budget_key: str, owner_id, bucket: str, feature: str,
                              path: str, target_label: str, reason_label: str) -> None:
        with self.app.state.Session() as db:
            db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            ledger = db.get(Record, budget_key)
            if ledger and ledger.payload.get('calls', 0) > 0:
                refund_events = append_tikhub_event(
                    ledger.payload,
                    user_id=owner_id,
                    feature=f'{feature}（{reason_label}退回）',
                    api_path=path,
                    target_id=self.run['id'],
                    target_label=target_label,
                    delta=-1,
                )
                ledger.payload = {**ledger.payload, 'calls': ledger.payload['calls'] - 1, 'events': refund_events}
                ledger.updated_at = now()
            job = db.get(Record, self.run['id'])
            if job:
                breakdown = dict(job.payload.get('call_breakdown') or {})
                if int(breakdown.get(bucket) or 0) > 0:
                    breakdown[bucket] = int(breakdown.get(bucket) or 0) - 1
                job.payload = {
                    **job.payload,
                    'calls': max(0, int(job.payload.get('calls') or 0) - 1),
                    'call_breakdown': breakdown,
                }
            db.commit()

    def request(self, path, body=None, **params):
        # Reserve one call atomically before every paid request; refund on uncharged 400 or transport timeout/connect failure.
        bucket = self._call_bucket(path)
        with self.app.state.Session() as db:
            db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            job = db.get(Record, self.run['id'])
            if not authorized(db, job):
                raise IntegrationError('提交者权限已变更，停止采集')
            setting = db.get(Record, 'system-settings').payload.get('collection', {})
            if not setting.get('enabled') or setting.get('api_key_encrypted') != self.settings.get('api_key_encrypted'):
                raise IntegrationError('管理员已停用 TikHub 或变更凭证，停止采集')
            primary_base = tikhub.resolve_base(setting)
            budget = int(setting.get('daily_budget') or 100)
            owner_id = job.owner_id
            key = tikhub_budget_key(owner_id)
            ledger = db.get(Record, key)
            used = ledger.payload.get('calls', 0) if ledger else 0
            if used >= budget:
                raise IntegrationError('当前账号今日采集调用预算已耗尽；已取得的数据保留')
            feature = classify_tikhub_path(path)
            opts = job.payload.get('options') or {}
            target_label = opts.get('keywords') or opts.get('material_id') or (f"批量补采评论（{len(opts.get('batch_material_ids') or [])}条）" if opts.get('batch_material_ids') else '')
            events = append_tikhub_event(
                ledger.payload if ledger else None,
                user_id=owner_id,
                feature=feature,
                api_path=path,
                target_id=job.id,
                target_label=target_label,
                delta=1,
            )
            if ledger:
                ledger.payload = {'calls': used + 1, 'user_id': owner_id, 'events': events}
                ledger.updated_at = now()
            else:
                db.add(Record(id=key, kind='integration_budget', owner_id=owner_id,
                              payload={'calls': 1, 'user_id': owner_id, 'events': events}))
            breakdown = dict(job.payload.get('call_breakdown') or {})
            breakdown[bucket] = int(breakdown.get(bucket) or 0) + 1
            job.payload = {**job.payload, 'calls': job.payload.get('calls', 0) + 1, 'call_breakdown': breakdown, 'lease_until': lease()}
            db.commit()
        mocked = getattr(self.app.state, 'integration_transport', None) is not None
        active_base = primary_base
        response = None
        max_attempts = 1 if path in self._fast_probe_paths else 4
        for attempt in range(max_attempts):
            try:
                response = self.http.request(
                    'POST' if body is not None else 'GET',
                    active_base + path,
                    headers={'Authorization': 'Bearer ' + self.key},
                    json=body,
                    params=params or None,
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
                            params=params or None,
                        )
                        active_base = alt_base
                    except httpx.HTTPError:
                        self._refund_reserved_call(
                            budget_key=key, owner_id=owner_id, bucket=bucket, feature=feature,
                            path=path, target_label=target_label, reason_label='连接超时未扣费',
                        )
                        raise IntegrationError('采集服务连接超时，未扣减今日配额，请稍后重试') from None
                else:
                    self._refund_reserved_call(
                        budget_key=key, owner_id=owner_id, bucket=bucket, feature=feature,
                        path=path, target_label=target_label, reason_label='连接超时未扣费',
                    )
                    raise IntegrationError('采集服务连接超时，未扣减今日配额，请稍后重试') from None
            except httpx.TimeoutException:
                self._refund_reserved_call(
                    budget_key=key, owner_id=owner_id, bucket=bucket, feature=feature,
                    path=path, target_label=target_label, reason_label='响应超时未扣费',
                )
                raise IntegrationError('采集服务响应超时，未扣减今日配额，请稍后重试') from None
            except httpx.HTTPError:
                self._refund_reserved_call(
                    budget_key=key, owner_id=owner_id, bucket=bucket, feature=feature,
                    path=path, target_label=target_label, reason_label='网络异常未扣费',
                )
                raise IntegrationError('采集服务连接异常，未扣减今日配额，请稍后重试') from None
            if not tikhub.is_retryable_upstream_400(response):
                try:
                    from ..credits import record_provider_call
                    record_provider_call(
                        self.app,
                        provider='tikhub',
                        endpoint=path,
                        http_status=response.status_code,
                        user_id=str(owner_id or 'system'),
                        action_key='biz_material_collect',
                        ref_kind='collection_run',
                        ref_id=str(self.run['id']),
                    )
                except Exception:
                    pass
                return tikhub.unwrap(response)
            if attempt + 1 < max_attempts:
                if not mocked:
                    time.sleep(1.5 * (attempt + 1))
        # TikHub explicitly confirmed this upstream 400 is not charged; refund the reserved local call.
        self._refund_reserved_call(
            budget_key=key, owner_id=owner_id, bucket=bucket, feature=feature,
            path=path, target_label=target_label, reason_label='上游400未扣费',
        )
        raise IntegrationError('TikHub 返回 HTTP 400（上游平台接口临时异常，本次未扣费，已自动重试 3 次仍失败，请稍后手动重试或反馈 TikHub 支持）')

    @staticmethod
    def _is_retryable_tikhub_400_error(exc: Exception) -> bool:
        if not isinstance(exc, IntegrationError):
            return False
        msg = str(exc)
        return ('HTTP 400' in msg) and ('上游平台接口临时异常' in msg or '未扣费' in msg)

    def _search_douyin_v3_fallback(self, keyword: str, opts: dict):
        label_type = '1' if opts.get('low_fan_only') else '0'
        v3_opts = {
            **opts,
            'douyin_search_mode': 'low_fan_v3',
            # Broad recall when degrading from general/video unless user explicitly requested low-fan only.
            'douyin_label_type': label_type,
        }
        items, more, nxt = platforms.search(self.request, 'douyin', keyword, v3_opts, 1, {})
        # For narrow/product queries where V3 official low-fan badge yields 0 hits, widen to label_type='0' once.
        if not items and label_type == '1':
            items, more, nxt = platforms.search(
                self.request, 'douyin', keyword, {**v3_opts, 'douyin_label_type': '0'}, 1, {}
            )
        self.douyin_v3_degraded = True
        label = '抖音视频爆款搜(V3)自动降级'
        if label not in self.used_backup_providers:
            self.used_backup_providers.append(label)
        return items, more, nxt

    def _search_page_with_failover(self, platform: str, keyword: str, opts: dict, page: int, state: dict):
        primary_err = None
        dy_mode = str(opts.get('douyin_search_mode') or 'general')
        can_degrade_to_v3 = (
            bool(self.key)
            and platform == 'douyin'
            and page == 1
            and dy_mode in ('general', 'video')
        )
        b_ready_hint, _, _ = backup_providers.backup_provider_ready(self.settings, platform)
        skip_broken_primary = (
            bool(self.key)
            and platform != 'douyin'
            and platform in self.primary_400_platforms
            and b_ready_hint
        )
        if self.key and not skip_broken_primary:
            if can_degrade_to_v3 and self.douyin_v3_degraded:
                try:
                    return self._search_douyin_v3_fallback(keyword, opts)
                except (IntegrationError, httpx.HTTPError) as exc:
                    msg = str(exc) if isinstance(exc, IntegrationError) else '连接失败或超时'
                    if any(stop_hint in msg for stop_hint in ('预算已耗尽', '权限已变更', '已停用', '变更凭证')):
                        raise
                    primary_err = exc
            else:
                try:
                    return platforms.search(self.request, platform, keyword, opts, page, state)
                except (IntegrationError, httpx.HTTPError) as exc:
                    msg = str(exc) if isinstance(exc, IntegrationError) else '连接失败或超时'
                    if any(stop_hint in msg for stop_hint in ('预算已耗尽', '权限已变更', '已停用', '变更凭证')):
                        raise
                    primary_err = exc
                    if self._is_retryable_tikhub_400_error(exc):
                        self.primary_400_platforms.add(platform)
                        if platform == 'xiaohongshu':
                            self._fast_probe_paths.add(platforms.XHS_SEARCH)
                    if can_degrade_to_v3 and self._is_retryable_tikhub_400_error(exc):
                        mode_cn = '视频爆款搜' if dy_mode == 'video' else '综合搜索'
                        self.progress(
                            progress=f'抖音 · {keyword}：{mode_cn}上游临时异常，已自动切换视频爆款搜（V3）容灾重试',
                        )
                        try:
                            return self._search_douyin_v3_fallback(keyword, opts)
                        except (IntegrationError, httpx.HTTPError) as v3_exc:
                            v3_msg = str(v3_exc) if isinstance(v3_exc, IntegrationError) else '连接失败或超时'
                            if any(stop_hint in v3_msg for stop_hint in ('预算已耗尽', '权限已变更', '已停用', '变更凭证')):
                                raise
                            # Keep primary_err so external backup provider (if configured) or original 400 error applies cleanly.

        # Primary unavailable or failed transiently -> try configured backup provider if supported for this platform.
        with self.app.state.Session() as db:
            db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            job = db.get(Record, self.run['id'])
            if not authorized(db, job):
                raise IntegrationError('提交者权限已变更，停止采集')
            setting = (db.get(Record, 'system-settings').payload or {}).get('collection', {})
            b_ready, b_provider, b_label = backup_providers.backup_provider_ready(setting, platform)
            if not b_ready:
                if primary_err is not None:
                    if platform == 'xiaohongshu' and self._is_retryable_tikhub_400_error(primary_err):
                        raise IntegrationError(
                            'TikHub 小红书搜索接口返回 HTTP 400（上游平台接口临时异常，本次未扣费，已自动重试 3 次仍失败）；'
                            '当前未启用备用采集源，管理员可在「系统设置 → TikHub / 多源采集」启用 JustOneAPI 或 302.ai 自动容灾'
                        )
                    raise primary_err
                raise IntegrationError('管理员尚未配置或启用 TikHub')
            budget = int(setting.get('daily_budget') or 100)
            owner_id = job.owner_id
            bkey = tikhub_budget_key(owner_id)
            ledger = db.get(Record, bkey)
            used = ledger.payload.get('calls', 0) if ledger else 0
            if used >= budget:
                raise IntegrationError('当前账号今日采集调用预算已耗尽；已取得的数据保留')
            feature = f'关键词搜索采集（备源：{b_label}）'
            api_path = f'backup:{b_provider}/{platform}/search'
            target_label = opts.get('keywords') or keyword
            events = append_tikhub_event(
                ledger.payload if ledger else None,
                user_id=owner_id,
                feature=feature,
                api_path=api_path,
                target_id=job.id,
                target_label=target_label,
                delta=1,
            )
            if ledger:
                ledger.payload = {'calls': used + 1, 'user_id': owner_id, 'events': events}
                ledger.updated_at = now()
            else:
                db.add(Record(id=bkey, kind='integration_budget', owner_id=owner_id,
                              payload={'calls': 1, 'user_id': owner_id, 'events': events}))
            breakdown = dict(job.payload.get('call_breakdown') or {})
            breakdown['search'] = int(breakdown.get('search') or 0) + 1
            job.payload = {**job.payload, 'calls': job.payload.get('calls', 0) + 1, 'call_breakdown': breakdown, 'lease_until': lease()}
            backup_key = self.app.state.secrets.decrypt(setting['backup_api_key_encrypted'])
            backup_base = backup_providers.resolve_backup_base(setting, b_provider)
            db.commit()

        try:
            items, more = backup_providers.search_backup_provider(
                self.http, b_provider, backup_base, backup_key, platform, keyword, opts, page
            )
            try:
                from ..credits import record_provider_call
                record_provider_call(
                    self.app,
                    provider=b_provider,
                    endpoint=api_path,
                    http_status=200,
                    user_id=str(owner_id or 'system'),
                    action_key='biz_material_collect',
                    ref_kind='collection_run',
                    ref_id=str(self.run['id']),
                )
            except Exception:
                pass
        except httpx.HTTPError:
            self._refund_reserved_call(
                budget_key=bkey, owner_id=owner_id, bucket='search', feature=feature,
                path=api_path, target_label=target_label, reason_label='备源超时未扣费',
            )
            if primary_err is not None:
                raise primary_err
            raise IntegrationError(f'备用采集源 {b_label} 响应超时，未扣减今日配额，请稍后重试') from None
        except IntegrationError as b_exc:
            self._refund_reserved_call(
                budget_key=bkey, owner_id=owner_id, bucket='search', feature=feature,
                path=api_path, target_label=target_label, reason_label='备源异常退回',
            )
            if primary_err is not None:
                raise IntegrationError(f'{primary_err}；切换备源后：{b_exc}') from None
            raise

        if b_label not in self.used_backup_providers:
            self.used_backup_providers.append(b_label)
        return items, more, {'cursor': page + 1, 'search_id': f'backup-{b_provider}'}

    def progress(self, **patch):
        update(self.app, self.run['id'], **patch)

    def comment_material(self, db, key):
        row = db.get(Record, key)
        actor = db.get(User, self.run['owner_id'])
        if not actor or not actor.active or not live_record(row, 'materials') or not can_record(db, actor, row, write=True):
            raise IntegrationError('素材权限已变更，停止补采评论')
        return row

    def comments(self, material, pages, *, max_comments: int | None = None, cap_total_leads: int | None = None):
        if pages <= 0 or (max_comments is not None and max_comments <= 0):
            return
        state, seen = {}, set()
        platform = next((k for k, v in platforms.PLATFORMS.items() if v == material.get('platform')), 'douyin')
        fetched_total = 0
        for page in range(pages):
            existing_cids: set[str] = set()
            existing_live_count = 0
            with self.app.state.Session() as db:
                row_check = self.comment_material(db, material['id'])
                if cap_total_leads is not None:
                    for lr in db.scalars(select(Record).where(
                        Record.kind == 'leads',
                        Record.ip_id == row_check.ip_id,
                        Record.owner_id == row_check.owner_id,
                    )):
                        lp = lr.payload or {}
                        if lp.get('deleted_at') or lp.get('material_id') != material['id']:
                            continue
                        existing_live_count += 1
                        if lp.get('platform_comment_id'):
                            existing_cids.add(str(lp['platform_comment_id']))
            if cap_total_leads is not None and existing_live_count >= cap_total_leads:
                break
            remaining_need = (max_comments - fetched_total) if max_comments is not None else 20
            if cap_total_leads is not None:
                remaining_need = min(remaining_need, max(0, cap_total_leads - existing_live_count))
            if remaining_need <= 0:
                break
            entries, more, nxt = platforms.comments(
                self.request, platform, material, state, count=min(20, max(1, remaining_need))
            )
            truncated = False
            if cap_total_leads is not None:
                # Preserve existing comments and only admit up to `remaining_need` new unique comments
                new_entries = [c for c in entries if c.get('id') and str(c['id']) not in existing_cids]
                dup_entries = [c for c in entries if c.get('id') and str(c['id']) in existing_cids]
                if len(new_entries) > remaining_need:
                    new_entries = new_entries[:remaining_need]
                    truncated = True
                    more = True
                entries = dup_entries + new_entries
            elif max_comments is not None and len(entries) > remaining_need:
                entries = entries[:remaining_need]
                truncated = True
                more = True
            with self.app.state.Session() as db:
                db.connection().exec_driver_sql('BEGIN IMMEDIATE')
                row = self.comment_material(db, material['id'])
                if not row.owner_id:
                    raise IntegrationError('旧素材没有数据归属，无法补采评论')
                for c in entries:
                    cid = c['id']
                    if not cid:
                        continue
                    text = c['text']
                    upsert(db, 'leads', row.ip_id, row.owner_id, cid, {
                        'title': c['name'] or '平台评论用户', 'body': text,
                        'platform': platforms.PLATFORMS[platform], 'platform_comment_id': cid, 'commenter_id': c['user_id'],
                        'material_id': material['id'], 'author_id': material.get('author_id'),
                        'work_title': material.get('title'), 'source': material.get('source'),
                        'source_type': 'platform_comment', 'contactable': False, **analyze_comment(text), 'likes': c['likes'],
                        'published_at': c['time'], 'collected_at': now(), 'comment_scope': 'first_level',
                        **{k: c[k] for k in ('parent_comment_id', 'reply_count') if c.get(k) is not None}})
                count = sum(
                    1
                    for r in db.scalars(select(Record).where(Record.kind == 'leads', Record.ip_id == row.ip_id, Record.owner_id == row.owner_id))
                    if not (r.payload or {}).get('deleted_at') and (r.payload or {}).get('material_id') == material['id']
                )
                fetched_total += len(entries)
                reached_limit = (
                    (max_comments is not None and fetched_total >= max_comments)
                    or (cap_total_leads is not None and count >= cap_total_leads)
                    or (page + 1 == pages)
                )
                row.payload = {**row.payload, 'collected_comments': count, 'comments_fetched_at': now(),
                               'comments_status': 'range_complete' if (more and (reached_limit or truncated)) else 'completed',
                               'comments_error': None, 'comments_has_more': more}
                db.commit()
            self.tick('comments', len(entries))
            if not more or (max_comments is not None and fetched_total >= max_comments) or (cap_total_leads is not None and count >= cap_total_leads):
                break
            token = str(nxt.get('cursor'))
            if nxt.get('cursor') is None or token in seen or nxt.get('cursor') == state.get('cursor', 0):
                raise IntegrationError('评论分页游标重复或缺失，已停止以避免重复付费')
            seen.add(token)
            state = nxt

    def batch_comments(self, material_ids: list[str], pages: int, *, max_comments: int | None = None):
        errors: list[str] = []
        done = 0
        total = len(material_ids)
        for idx, mid in enumerate(material_ids, start=1):
            self.progress(progress=f'批量补采评论：正在处理第 {idx}/{total} 条素材')
            try:
                with self.app.state.Session() as db:
                    material = as_record(self.comment_material(db, mid))
                self.comments(material, pages, max_comments=max_comments)
                done += 1
            except (IntegrationError, httpx.HTTPError) as exc:
                msg = str(exc) if isinstance(exc, IntegrationError) else '评论请求连接失败或超时'
                with self.app.state.Session() as db:
                    row = db.get(Record, mid)
                    if row and row.kind == 'materials':
                        row.payload = {**row.payload, 'comments_status': 'failed', 'comments_error': msg}
                        db.commit()
                errors.append(msg)
                if '预算已耗尽' in msg or '权限已变更' in msg or '已停用' in msg:
                    break
        if errors:
            raise IntegrationError(f'批量补采完成 {done}/{total} 条；' + '；'.join(dict.fromkeys(errors))[:1800])

    def tick(self, section, count=1):
        with self.app.state.Session() as db:
            row = db.get(Record, self.run['id'])
            patch = {section: row.payload.get(section, 0) + count, 'processed': row.payload.get('processed', 0) + count}
        self.progress(**patch)

    def _load_disabled_authors(self):
        disabled_pids: set[tuple[str, str]] = set()
        disabled_sec_uids: set[tuple[str, str]] = set()
        disabled_names: set[tuple[str, str]] = set()
        disabled_no_id_names: set[tuple[str, str]] = set()
        run_ip = self.run.get('ip_id')
        run_owner = self.run.get('owner_id')
        with self.app.state.Session() as db:
            for row in db.scalars(select(Record).where(Record.kind == 'authors')):
                if not live_record(row, 'authors'):
                    continue
                if run_owner and row.owner_id != run_owner:
                    continue
                if run_ip and row.ip_id not in (run_ip, None):
                    continue
                p = row.payload or {}
                if p.get('enabled') is not False:
                    continue
                plat_cn = str(p.get('platform') or '').strip()
                if not plat_cn:
                    continue
                pid = str(p.get('platform_id') or '').strip()
                sec_uid = str(p.get('sec_uid') or '').strip()
                name = str(p.get('title') or '').strip().lower()
                if pid:
                    disabled_pids.add((plat_cn, pid))
                if sec_uid:
                    disabled_sec_uids.add((plat_cn, sec_uid))
                if name:
                    disabled_names.add((plat_cn, name))
                    if not pid and not sec_uid:
                        disabled_no_id_names.add((plat_cn, name))
        return disabled_pids, disabled_sec_uids, disabled_names, disabled_no_id_names

    @staticmethod
    def _raw_author_identity(platform: str, raw: dict):
        if not isinstance(raw, dict):
            return '', '', ''
        if platform == 'douyin':
            if raw.get('_v3_item'):
                return '', '', str(raw.get('nickname') or '').strip()
            a = raw.get('author') if isinstance(raw.get('author'), dict) else {}
            uid = str(a.get('uid') or a.get('id_str') or a.get('id') or '').strip()
            sec_uid = str(a.get('sec_uid') or '').strip()
            name = str(a.get('nickname') or '').strip()
            return uid, sec_uid, name
        if platform == 'xiaohongshu':
            note = raw.get('note_card') or raw.get('note') or raw
            user = (note.get('user') or note.get('user_info') or {}) if isinstance(note, dict) else {}
            if not isinstance(user, dict):
                user = {}
            uid = str(user.get('user_id') or user.get('userid') or user.get('id') or '').strip()
            name = str(user.get('nickname') or user.get('nick_name') or '').strip()
            return uid, '', name
        jump = raw.get('jumpInfo') if isinstance(raw.get('jumpInfo'), dict) else {}
        uid = str(raw.get('username') or '').strip()
        name = str(raw.get('nickname') or jump.get('nickName') or '').strip()
        return uid, '', name

    def search(self, opts):
        errors=[]
        candidates, authors={},{}
        enriched_keys = set()
        enriched_counts: dict[str, int] = {}
        prefilter_author_cache: dict[tuple[str, str], dict] = {}
        mocked = getattr(self.app.state, 'integration_transport', None) is not None
        disabled_pids, disabled_sec_uids, disabled_names, disabled_no_id_names = self._load_disabled_authors()

        def is_disabled_author(platform: str, *, uid: str = '', sec_uid: str = '', name: str = '') -> bool:
            if not (disabled_pids or disabled_sec_uids or disabled_names):
                return False
            plat_cn = platforms.PLATFORMS.get(platform, platform)
            clean_uid = str(uid or '').strip()
            clean_sec = str(sec_uid or '').strip()
            clean_name = str(name or '').strip().lower()
            if clean_uid and (plat_cn, clean_uid) in disabled_pids:
                return True
            if clean_sec and (plat_cn, clean_sec) in disabled_sec_uids:
                return True
            if clean_name and (plat_cn, clean_name) in disabled_no_id_names:
                return True
            if clean_name and (not clean_uid or platform == 'wechat_channels') and (plat_cn, clean_name) in disabled_names:
                return True
            return False

        def recently_refreshed_with_followers(author_dict: dict) -> bool:
            fans = number(author_dict.get('followers'))
            refreshed_at = author_dict.get('profile_refreshed_at')
            if not fans or fans <= 0 or not isinstance(refreshed_at, str) or not refreshed_at:
                return False
            try:
                dt = datetime.fromisoformat(refreshed_at.replace('Z', '+00:00'))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return datetime.now(timezone.utc) - dt < timedelta(hours=24)
            except ValueError:
                return False

        def enrich_author_now(author_dict):
            if not opts.get('enrich_authors') or not author_dict:
                return
            plat_cn = str(author_dict.get('platform') or '')
            if plat_cn not in ('抖音', '小红书'):
                return
            pid = str(author_dict.get('platform_id') or '').strip()
            if not pid:
                return
            if plat_cn == '抖音':
                # Douyin V3 returns synthetic dyv3_ author key + real fans directly; video_search_v1 also returns real follower_count.
                if pid.startswith('dyv3_'):
                    return
                if opts.get('douyin_search_mode') in ('video', 'low_fan_v3'):
                    existing_fans = number(author_dict.get('followers'))
                    if existing_fans is not None and existing_fans > 0:
                        return
            if plat_cn == '小红书' and not is_valid_xhs_user_id(pid, mocked=mocked):
                return
            if recently_refreshed_with_followers(author_dict):
                return
            ekey = (plat_cn, pid)
            if ekey in enriched_keys or enriched_counts.get(plat_cn, 0) >= opts['max_videos']:
                return
            enriched_keys.add(ekey)
            enriched_counts[plat_cn] = enriched_counts.get(plat_cn, 0) + 1
            try:
                parsed = fetch_author_profile(self.request, author_dict, allow_fallback=True, mocked=mocked)
                fields = {'platform': plat_cn, 'collected_at': now(), 'profile_refreshed_at': now()}
                if parsed.get('title'):
                    fields['title'] = parsed['title']
                if parsed.get('followers') is not None and parsed['followers'] > 0:
                    fields['followers'] = parsed['followers']
                    fields['followers_unavailable_reason'] = None
                for field in ('avatar', 'body', 'source', 'sec_uid'):
                    if parsed.get(field):
                        fields[field] = parsed[field]
                with self.app.state.Session() as db:
                    updated_row = upsert(db, 'authors', self.run['ip_id'], self.run['owner_id'], pid, fields)
                    authors[updated_row.id] = as_record(updated_row)
                    db.commit()
            except (IntegrationError, httpx.HTTPError) as exc:
                errors.append(f'{plat_cn}作者详情：' + (str(exc) if isinstance(exc, IntegrationError) else '连接失败或超时'))

        def resolve_followers_before_admit(author_dict: dict) -> dict | None:
            plat_cn = str(author_dict.get('platform') or '')
            if plat_cn not in ('抖音', '小红书'):
                return None
            pid = str(author_dict.get('platform_id') or '').strip()
            if not pid or pid.startswith('dyv3_'):
                return None
            if plat_cn == '小红书' and not is_valid_xhs_user_id(pid, mocked=mocked):
                return None
            ekey = (plat_cn, pid)
            if ekey in prefilter_author_cache:
                return prefilter_author_cache[ekey]
            plat_key = 'douyin' if plat_cn == '抖音' else 'xiaohongshu'
            scope = f"{self.run['ip_id']}:owner-{self.run['owner_id']}" if self.run['ip_id'] else 'owner-' + str(self.run['owner_id'])
            with self.app.state.Session() as db:
                existing_row = db.get(Record, stable('authors', scope, pid, plat_key))
                if existing_row and recently_refreshed_with_followers(existing_row.payload):
                    cached_fields = {
                        'followers': existing_row.payload.get('followers'),
                        'profile_refreshed_at': existing_row.payload.get('profile_refreshed_at'),
                    }
                    prefilter_author_cache[ekey] = cached_fields
                    return cached_fields
            enrich_cap = max(opts['max_videos'] * 2, 10) if opts.get('low_fan_only') else opts['max_videos']
            if ekey in enriched_keys or enriched_counts.get(plat_cn, 0) >= enrich_cap:
                return None
            enriched_keys.add(ekey)
            enriched_counts[plat_cn] = enriched_counts.get(plat_cn, 0) + 1
            try:
                parsed = fetch_author_profile(self.request, author_dict, allow_fallback=True, mocked=mocked)
                fields: dict = {'profile_refreshed_at': now()}
                if parsed.get('title'):
                    fields['title'] = parsed['title']
                if parsed.get('followers') is not None and parsed['followers'] > 0:
                    fields['followers'] = parsed['followers']
                    fields['followers_unavailable_reason'] = None
                for field in ('avatar', 'body', 'source', 'sec_uid'):
                    if parsed.get(field):
                        fields[field] = parsed[field]
                prefilter_author_cache[ekey] = fields
                return fields
            except (IntegrationError, httpx.HTTPError) as exc:
                errors.append(f'{plat_cn}作者详情：' + (str(exc) if isinstance(exc, IntegrationError) else '连接失败或超时'))
                return None

        selected = list(dict.fromkeys(opts.get('platforms') or ['douyin']))
        raw_fetched = 0
        skipped_by_relevance = 0
        skipped_by_persona = 0
        skipped_by_time = 0
        skipped_by_filter = 0
        low_fan_relaxations: list[dict] = []
        keyword_stats_map: dict[str, dict] = {
            kw: {
                'keyword': kw,
                'raw_fetched': 0,
                'admitted': 0,
                'deduped': 0,
                'skipped_by_relevance': 0,
                'skipped_by_persona': 0,
                'skipped_by_time': 0,
                'skipped_by_filter': 0,
            }
            for kw in opts['keywords_list']
        }
        raw_comment_limit = opts.get('comment_limit')
        if raw_comment_limit is not None:
            comment_limit_val: int | None = max(0, min(int(raw_comment_limit), 100))
            eff_comment_pages = 0 if comment_limit_val == 0 else min(5, max(1, (comment_limit_val + 19) // 20))
        else:
            comment_limit_val = None
            eff_comment_pages = max(0, int(opts.get('comment_pages', 1)))
        for platform in selected:
            platform_materials = {}
            # Cross-keyword exclusion sets for this platform:
            # Once an earlier keyword admits/displays a work, it is added here and excluded
            # from all subsequent keywords so each later keyword backfills its own fresh quota.
            admitted_raw_ids: dict[str, dict] = {}
            admitted_platform_ids: dict[str, dict] = {}
            # Permanently invalid hits for this run (expired by publish time or disabled author).
            # Soft-filtered low-fan candidates are NOT placed here so later keywords can still
            # evaluate them if an earlier keyword did not admit them.
            hard_excluded_raw_ids: set[str] = set()
            attempts = 0
            _, cutoff_days = platforms.resolve_publish_time(platform, opts.get('publish_time', 'platform_default'))
            if platform == 'douyin' and opts.get('douyin_search_mode') == 'low_fan_v3' and cutoff_days is None:
                raw_pt = str(opts.get('publish_time') or '').strip()
                if raw_pt.isdigit() and int(raw_pt) > 0:
                    cutoff_days = int(raw_pt)
            cutoff_ts = int(time.time()) - cutoff_days * 86400 if cutoff_days else None
            max_pages = 1 if (platform == 'douyin' and opts.get('douyin_search_mode') == 'low_fan_v3') else opts['pages']
            can_relax_low_fan = bool(opts.get('low_fan_only')) and not (
                platform == 'douyin' and str(opts.get('douyin_search_mode') or '') == 'low_fan_v3'
            )

            def record_excluded_admitted_hit(cached: dict, keyword: str, kw_stat: dict) -> None:
                kw_stat['deduped'] += 1
                with self.app.state.Session() as db:
                    upsert(db, 'materials', self.run['ip_id'], self.run['owner_id'], cached['platform_id'], {'platform': cached['platform'], 'keyword': keyword})
                    if cached.get('author_id'):
                        author = db.get(Record, cached['author_id'])
                        if author:
                            upsert(db, 'authors', self.run['ip_id'], self.run['owner_id'], author.payload['platform_id'], {'platform': cached['platform'], 'keyword': keyword})
                    db.commit()

            def admit_material_item(keyword: str, kw_stat: dict, page: int, raw_id: str, m: dict, a: dict | None, *, round_tag: str = '') -> None:
                init_comment_status = 'skipped' if eff_comment_pages == 0 else (
                    'completed' if (m.get('comments_count') == 0 and comment_limit_val is not None) else 'pending'
                )
                with self.app.state.Session() as db:
                    db.connection().exec_driver_sql('BEGIN IMMEDIATE')
                    author_row = None
                    if a and a['platform_id']:
                        a_save = {**a, 'collected_at': now(), 'keyword': keyword}
                        author_row = upsert(db, 'authors', self.run['ip_id'], self.run['owner_id'], a_save['platform_id'], a_save)
                        authors[author_row.id] = as_record(author_row)
                    m_save = {
                        **m,
                        'author_id': author_row.id if author_row else None,
                        'keyword': keyword,
                        'collected_at': now(),
                        'comments_status': init_comment_status,
                    }
                    if init_comment_status == 'completed':
                        m_save.setdefault('collected_comments', 0)
                        m_save['comments_has_more'] = False
                        m_save['comments_fetched_at'] = now()
                    row = upsert(db, 'materials', self.run['ip_id'], self.run['owner_id'], m_save['platform_id'], m_save)
                    # Check already-collected live leads for this material so re-discovering an existing work
                    # across searches neither burns redundant comment API quota nor exceeds `comment_limit_val`.
                    existing_leads_count = 0
                    if eff_comment_pages > 0 and init_comment_status == 'pending' and comment_limit_val is not None:
                        existing_leads_count = sum(
                            1
                            for lr in db.scalars(select(Record).where(
                                Record.kind == 'leads',
                                Record.ip_id == row.ip_id,
                                Record.owner_id == row.owner_id,
                            ))
                            if not (lr.payload or {}).get('deleted_at') and (lr.payload or {}).get('material_id') == row.id
                        )
                        if existing_leads_count >= comment_limit_val:
                            init_comment_status = 'range_complete' if row.payload.get('comments_has_more') else 'completed'
                            row.payload = {
                                **row.payload,
                                'collected_comments': existing_leads_count,
                                'comments_status': init_comment_status,
                                'comments_error': None,
                            }
                    # Transcripts are no longer auto-queued during topic-library search;
                    # they are extracted on-demand step-by-step when calling a writer in Pending Materials.
                    material = as_record(row)
                    candidates[row.id] = material
                    platform_materials[row.id] = material
                    kw_stat['admitted'] += 1
                    if raw_id:
                        admitted_raw_ids[raw_id] = material
                    if m_save.get('platform_id'):
                        admitted_platform_ids[str(m_save['platform_id'])] = material
                    db.commit()
                self.progress(
                    materials=len(candidates),
                    authors=len(authors),
                    processed=len(candidates),
                    skipped_by_filter=skipped_by_filter,
                    progress=f"{platforms.PLATFORMS[platform]} · {keyword}：第 {page} 页{round_tag}，{'仅入库作品' if eff_comment_pages == 0 else ('已有足够评论，跳过重复采评' if init_comment_status != 'pending' and existing_leads_count > 0 else '自动采集评论')}",
                )
                # Enrich Douyin / Xiaohongshu author profiles right away when real followers aren't already present.
                if platform in ('douyin', 'xiaohongshu') and author_row is not None:
                    enrich_author_now(authors.get(author_row.id))
                if eff_comment_pages > 0 and init_comment_status == 'pending':
                    try:
                        need_more = (comment_limit_val - existing_leads_count) if comment_limit_val is not None else None
                        need_pages = (
                            min(5, max(1, (need_more + 19) // 20))
                            if need_more is not None else eff_comment_pages
                        )
                        self.comments(
                            material,
                            need_pages,
                            max_comments=need_more,
                            cap_total_leads=comment_limit_val,
                        )
                    except (IntegrationError, httpx.HTTPError) as exc:
                        error = str(exc) if isinstance(exc, IntegrationError) else '评论请求连接失败或超时，未自动重试'
                        with self.app.state.Session() as db:
                            row = db.get(Record, material['id'])
                            row.payload = {**row.payload, 'comments_status': 'failed', 'comments_error': error}
                            db.commit()
                        errors.append(f"{platforms.PLATFORMS[platform]}作品评论：{error}")

            for keyword in opts['keywords_list']:
                kw_stat = keyword_stats_map[keyword]
                word_attempts = 0
                kw_plat_admitted = 0
                deferred_low_fan: list[dict] = []
                kw_seen_raw_ids: set[str] = set()
                state, seen = {}, set()
                for page in range(1, max_pages + 1):
                    try:
                        items, more, nxt = self._search_page_with_failover(platform, keyword, opts, page, state)
                        raw_fetched += len(items)
                        kw_stat['raw_fetched'] += len(items)
                        filtered_items = platforms.filter_relevant_items(platform, keyword, items)
                        rel_dropped = max(0, len(items) - len(filtered_items))
                        skipped_by_relevance += rel_dropped
                        kw_stat['skipped_by_relevance'] += rel_dropped
                        persona_items, persona_dropped = persona_search.filter_items_by_persona(
                            self.app, filtered_items, platform, keyword, opts
                        )
                        skipped_by_persona += persona_dropped
                        kw_stat['skipped_by_persona'] += persona_dropped
                        items = persona_items
                        for raw in items:
                            # Exclude works already admitted/displayed by earlier keywords BEFORE paid detail/profile/comment calls
                            # so subsequent keywords skip duplicates and backfill their own fresh per-keyword quota.
                            raw_id = str(raw.get('aweme_id') or raw.get('itemId') or raw.get('id') or raw.get('note_id') or raw.get('exportId') or '')
                            if raw_id:
                                if raw_id in admitted_raw_ids:
                                    record_excluded_admitted_hit(admitted_raw_ids[raw_id], keyword, kw_stat)
                                    continue
                                if raw_id in admitted_platform_ids:
                                    record_excluded_admitted_hit(admitted_platform_ids[raw_id], keyword, kw_stat)
                                    continue
                                if raw_id in hard_excluded_raw_ids or raw_id in kw_seen_raw_ids:
                                    continue
                                kw_seen_raw_ids.add(raw_id)
                            item_cutoff_ts = cutoff_ts
                            if item_cutoff_ts is None and (
                                (platform == 'douyin' and raw.get('_v3_item'))
                                or raw.get('_unfiltered_time')
                            ):
                                raw_pt = str(opts.get('publish_time') or '').strip()
                                if raw_pt.isdigit() and int(raw_pt) > 0:
                                    item_cutoff_ts = int(time.time()) - int(raw_pt) * 86400
                            if item_cutoff_ts is not None:
                                early_pub_ts = platforms.raw_published_at(platform, raw)
                                if early_pub_ts and early_pub_ts < item_cutoff_ts:
                                    skipped_by_time += 1
                                    kw_stat['skipped_by_time'] += 1
                                    if raw_id:
                                        hard_excluded_raw_ids.add(raw_id)
                                    continue
                            raw_uid, raw_sec_uid, raw_author_name = self._raw_author_identity(platform, raw)
                            if is_disabled_author(platform, uid=raw_uid, sec_uid=raw_sec_uid, name=raw_author_name):
                                if raw_id:
                                    hard_excluded_raw_ids.add(raw_id)
                                continue
                            if not platforms.raw_passes_prefilter(platform, raw, opts):
                                skipped_by_filter += 1
                                kw_stat['skipped_by_filter'] += 1
                                if can_relax_low_fan:
                                    deferred_low_fan.append({
                                        'raw': raw,
                                        'raw_id': raw_id,
                                        'page': page,
                                        'cutoff_ts': item_cutoff_ts,
                                        'm': None,
                                        'a': None,
                                        'invalid': False,
                                    })
                                continue
                            per_word_cap = opts.get('per_word_limit', 20)
                            if len(platform_materials) >= opts['max_videos'] or kw_plat_admitted >= per_word_cap:
                                break
                            # Guard WeChat Channels paid WX_DETAIL lookups so errors/rejections never cause unbounded API spend.
                            if platform == 'wechat_channels' and (attempts >= opts['max_videos'] or word_attempts >= per_word_cap):
                                break
                            if platform == 'wechat_channels':
                                attempts += 1
                                word_attempts += 1
                            try:
                                m, a = platforms.normalize(self.request, platform, raw)
                                if not m or not m.get('platform_id'):
                                    continue
                                norm_pid = str(m['platform_id'])
                                if norm_pid in admitted_platform_ids:
                                    if platform == 'wechat_channels':
                                        attempts = max(0, attempts - 1)
                                        word_attempts = max(0, word_attempts - 1)
                                    if raw_id:
                                        admitted_raw_ids[raw_id] = admitted_platform_ids[norm_pid]
                                    record_excluded_admitted_hit(admitted_platform_ids[norm_pid], keyword, kw_stat)
                                    continue
                                if a and is_disabled_author(
                                    platform,
                                    uid=str(a.get('platform_id') or ''),
                                    sec_uid=str(a.get('sec_uid') or ''),
                                    name=str(a.get('title') or ''),
                                ):
                                    if raw_id:
                                        hard_excluded_raw_ids.add(raw_id)
                                    if platform == 'wechat_channels':
                                        attempts = max(0, attempts - 1)
                                        word_attempts = max(0, word_attempts - 1)
                                    continue
                                if item_cutoff_ts is not None and m.get('published_at') and m['published_at'] < item_cutoff_ts:
                                    if raw_id:
                                        hard_excluded_raw_ids.add(raw_id)
                                    skipped_by_time += 1
                                    kw_stat['skipped_by_time'] += 1
                                    continue
                                if not platforms.material_passes_prefilter(platform, m, a, opts):
                                    skipped_by_filter += 1
                                    kw_stat['skipped_by_filter'] += 1
                                    if can_relax_low_fan:
                                        deferred_low_fan.append({
                                            'raw': raw,
                                            'raw_id': raw_id,
                                            'page': page,
                                            'cutoff_ts': item_cutoff_ts,
                                            'm': m,
                                            'a': a,
                                            'invalid': False,
                                        })
                                    continue
                                _, _, eff_max_followers, eff_min_ratio = platforms.effective_prefilter_thresholds(platform, opts)
                                if (
                                    (eff_max_followers > 0 or eff_min_ratio > 0)
                                    and a
                                    and a.get('platform_id')
                                    and not (number(a.get('followers')) and number(a.get('followers')) > 0)
                                    and platform in ('douyin', 'xiaohongshu')
                                    and opts.get('enrich_authors')
                                ):
                                    resolved = resolve_followers_before_admit(a)
                                    if resolved:
                                        a = {**a, **resolved}
                                    if not platforms.material_passes_prefilter(platform, m, a, opts):
                                        skipped_by_filter += 1
                                        kw_stat['skipped_by_filter'] += 1
                                        if can_relax_low_fan:
                                            deferred_low_fan.append({
                                                'raw': raw,
                                                'raw_id': raw_id,
                                                'page': page,
                                                'cutoff_ts': item_cutoff_ts,
                                                'm': m,
                                                'a': a,
                                                'invalid': False,
                                            })
                                        continue
                                admit_material_item(keyword, kw_stat, page, raw_id, m, a)
                                kw_plat_admitted += 1
                                if platform != 'wechat_channels':
                                    attempts += 1
                                    word_attempts += 1
                            except (IntegrationError, httpx.HTTPError) as exc:
                                errors.append(platforms.PLATFORMS[platform] + '作品：' + (str(exc) if isinstance(exc, IntegrationError) else '连接失败或超时'))
                        if (
                            not more
                            or page == max_pages
                            or len(platform_materials) >= opts['max_videos']
                            or kw_plat_admitted >= opts.get('per_word_limit', 20)
                            or (
                                platform == 'wechat_channels'
                                and (attempts >= opts['max_videos'] or word_attempts >= opts.get('per_word_limit', 20))
                            )
                        ):
                            break
                        token = str(nxt.get('cursor'))
                        if nxt.get('cursor') is None or token in seen or nxt.get('cursor') == state.get('cursor', 0):
                            raise IntegrationError('搜索分页游标重复或缺失，已停止以避免重复付费')
                        seen.add(token)
                        state = nxt
                    except (IntegrationError, httpx.HTTPError) as exc:
                        errors.append(platforms.PLATFORMS[platform] + '搜索：' + (str(exc) if isinstance(exc, IntegrationError) else '连接失败或超时'))
                        break

                # Auto step-down relaxation loop (20% per round -> 80% / 60% / 40% / 20% quality floor)
                # when `low_fan_only` yielded 0 admitted materials on Round 1 while relevant candidates exist.
                # Never relaxes to 0 thresholds so weak low-interaction videos cannot pollute the pool.
                if (
                    can_relax_low_fan
                    and kw_plat_admitted == 0
                    and deferred_low_fan
                    and len(platform_materials) < opts['max_videos']
                ):
                    def _deferred_sort_key(entry: dict) -> float:
                        mat_cached = entry.get('m')
                        if isinstance(mat_cached, dict) and mat_cached.get('likes') is not None:
                            return float(mat_cached.get('likes') or 0) + float(mat_cached.get('comments_count') or 0) * 3.0
                        _, score, _, _, _ = platforms._raw_engagement(platform, entry['raw'])
                        return float(score)

                    deferred_low_fan.sort(key=_deferred_sort_key, reverse=True)
                    per_word_cap = opts.get('per_word_limit', 20)
                    last_relaxed_rule: dict[str, int | float] | None = None
                    for step in range(1, platforms.LOW_FAN_MAX_RELAX_ROUNDS + 1):
                        round_num = step + 1
                        is_fallback = False
                        relax_pct = step * platforms.LOW_FAN_RELAX_STEP_PCT
                        round_opts, relaxed_rule = platforms.relaxed_opts_for_round(platform, opts, step)
                        last_relaxed_rule = relaxed_rule
                        floor_suffix = ' · 质量底线' if step == platforms.LOW_FAN_MAX_RELAX_ROUNDS else ''
                        round_desc = f"第 {round_num} 轮（指标降低 {relax_pct}%{floor_suffix}）"
                        self.progress(
                            progress=f"{platforms.PLATFORMS[platform]} · {keyword}：第 {round_num - 1} 轮未找到素材，自动进入{round_desc}筛选…"
                        )
                        round_admitted = 0
                        _, _, r_max_followers, r_min_ratio = platforms.effective_prefilter_thresholds(platform, round_opts)
                        for entry in deferred_low_fan:
                            if entry['invalid']:
                                continue
                            if len(platform_materials) >= opts['max_videos'] or kw_plat_admitted >= per_word_cap:
                                break
                            e_rid = str(entry.get('raw_id') or '')
                            if e_rid and (e_rid in admitted_raw_ids or e_rid in admitted_platform_ids):
                                cached_m = admitted_raw_ids.get(e_rid) or admitted_platform_ids.get(e_rid)
                                if cached_m:
                                    record_excluded_admitted_hit(cached_m, keyword, kw_stat)
                                entry['invalid'] = True
                                continue
                            try:
                                if entry['m'] is None:
                                    if not platforms.raw_passes_prefilter(platform, entry['raw'], round_opts):
                                        continue
                                    if platform == 'wechat_channels' and attempts >= opts['max_videos']:
                                        break
                                    if platform == 'wechat_channels':
                                        attempts += 1
                                    m, a = platforms.normalize(self.request, platform, entry['raw'])
                                    entry['m'], entry['a'] = m, a
                                    if not m or not m.get('platform_id'):
                                        entry['invalid'] = True
                                        continue
                                    e_pid = str(m['platform_id'])
                                    if e_pid in admitted_platform_ids:
                                        if e_rid:
                                            admitted_raw_ids[e_rid] = admitted_platform_ids[e_pid]
                                        record_excluded_admitted_hit(admitted_platform_ids[e_pid], keyword, kw_stat)
                                        entry['invalid'] = True
                                        continue
                                    if a and is_disabled_author(
                                        platform,
                                        uid=str(a.get('platform_id') or ''),
                                        sec_uid=str(a.get('sec_uid') or ''),
                                        name=str(a.get('title') or ''),
                                    ):
                                        entry['invalid'] = True
                                        skipped_by_filter = max(0, skipped_by_filter - 1)
                                        kw_stat['skipped_by_filter'] = max(0, kw_stat['skipped_by_filter'] - 1)
                                        continue
                                    if entry['cutoff_ts'] is not None and m.get('published_at') and m['published_at'] < entry['cutoff_ts']:
                                        entry['invalid'] = True
                                        skipped_by_filter = max(0, skipped_by_filter - 1)
                                        kw_stat['skipped_by_filter'] = max(0, kw_stat['skipped_by_filter'] - 1)
                                        skipped_by_time += 1
                                        kw_stat['skipped_by_time'] += 1
                                        continue
                                m, a = entry['m'], entry['a']
                                if not platforms.material_passes_prefilter(platform, m, a, round_opts):
                                    continue
                                if (
                                    (r_max_followers > 0 or r_min_ratio > 0)
                                    and a
                                    and a.get('platform_id')
                                    and not (number(a.get('followers')) and number(a.get('followers')) > 0)
                                    and platform in ('douyin', 'xiaohongshu')
                                    and opts.get('enrich_authors')
                                ):
                                    resolved = resolve_followers_before_admit(a)
                                    if resolved:
                                        a = {**a, **resolved}
                                        entry['a'] = a
                                    if not platforms.material_passes_prefilter(platform, m, a, round_opts):
                                        continue
                                skipped_by_filter = max(0, skipped_by_filter - 1)
                                kw_stat['skipped_by_filter'] = max(0, kw_stat['skipped_by_filter'] - 1)
                                admit_material_item(
                                    keyword,
                                    kw_stat,
                                    entry['page'],
                                    entry['raw_id'],
                                    m,
                                    a,
                                    round_tag=f" · {round_desc}",
                                )
                                entry['invalid'] = True
                                round_admitted += 1
                                kw_plat_admitted += 1
                            except (IntegrationError, httpx.HTTPError) as exc:
                                entry['invalid'] = True
                                errors.append(platforms.PLATFORMS[platform] + '作品：' + (str(exc) if isinstance(exc, IntegrationError) else '连接失败或超时'))
                        if round_admitted > 0:
                            relax_info = {
                                'platform': platforms.PLATFORMS[platform],
                                'platform_key': platform,
                                'keyword': keyword,
                                'round': round_num,
                                'relax_pct': relax_pct,
                                'is_fallback': is_fallback,
                                'admitted': round_admitted,
                                'effective_rule': relaxed_rule,
                            }
                            low_fan_relaxations.append(relax_info)
                            kw_stat['low_fan_relax_round'] = round_num
                            kw_stat['low_fan_relax_pct'] = relax_pct
                            kw_stat['low_fan_effective_rule'] = relaxed_rule
                            break
                    if kw_plat_admitted == 0 and last_relaxed_rule is not None:
                        kw_stat['low_fan_floor_exhausted'] = True
                        kw_stat['low_fan_effective_rule'] = last_relaxed_rule

                if len(platform_materials) >= opts['max_videos']:
                    break
        if opts.get('enrich_authors'):
            for a in [a for a in authors.values() if a.get('platform') in ('抖音', '小红书')]:
                enrich_author_now(a)
        if raw_fetched or skipped_by_filter or skipped_by_time or skipped_by_relevance or skipped_by_persona or self.used_backup_providers or keyword_stats_map or low_fan_relaxations:
            self.progress(
                raw_fetched=raw_fetched,
                skipped_by_relevance=skipped_by_relevance,
                skipped_by_persona=skipped_by_persona,
                skipped_by_time=skipped_by_time,
                skipped_by_filter=skipped_by_filter,
                keyword_stats=list(keyword_stats_map.values()),
                low_fan_relaxations=low_fan_relaxations or None,
                used_backup_provider=' / '.join(self.used_backup_providers) if self.used_backup_providers else None,
                douyin_fallback_mode='video_v3' if self.douyin_v3_degraded else None,
            )
        if errors:
            raise IntegrationError('；'.join(dict.fromkeys(errors))[:2000])


def refresh_baselines(app, ip_id, db=None):
    def _run(session):
        mats = list(session.scalars(select(Record).where(Record.kind == 'materials', Record.ip_id == ip_id)))
        for a in session.scalars(select(Record).where(Record.kind == 'authors', Record.ip_id == ip_id)):
            sample = [m for m in mats if m.payload.get('author_id') == a.id and m.payload.get('platform') == a.payload.get('platform') and m.owner_id == a.owner_id]
            valid = [m.payload['likes'] for m in sample if number(m.payload.get('likes')) is not None]
            median = statistics.median(valid) if len(valid) >= 3 else None
            a.payload = {**a.payload, 'sample_count': len(valid), 'sample_median_likes': median}
            for m in sample:
                m.payload = {**m.payload, 'author_sample_count': len(valid), 'author_sample_median_likes': median}

    if db is not None:
        _run(db)
        db.flush()
        return
    with app.state.Session() as session:
        session.connection().exec_driver_sql('BEGIN IMMEDIATE')
        _run(session)
        session.commit()


def run_collection_job(app, key, *, claimed=None):
    run = claimed if claimed is not None else claim(app, key, 'collection')
    if not run:
        return
    credits_svc = getattr(app.state, 'credits', None)
    opts = run.get('options') or {}
    op_id = opts.get('credits_op_id')
    op_state = credits_svc.recorder.bind_op_id(op_id) if (credits_svc is not None and op_id) else None
    op_cm = credits_svc.recorder.use_op(op_state) if (credits_svc is not None and op_state is not None) else None
    if op_cm is not None:
        op_cm.__enter__()
    collector = None
    run_err = None
    try:
        collector = Collector(app, run)
        if opts.get('batch_material_ids'):
            raw_cl = opts.get('comment_limit')
            cl_val = max(1, min(int(raw_cl), 100)) if raw_cl is not None else None
            pages_val = min(5, max(1, (cl_val + 19) // 20)) if cl_val is not None else max(1, int(opts.get('pages') or 1))
            collector.batch_comments(list(opts['batch_material_ids']), pages_val, max_comments=cl_val)
        elif opts.get('material_id'):
            with app.state.Session() as db:
                material = as_record(collector.comment_material(db, opts['material_id']))
            raw_cl = opts.get('comment_limit')
            cl_val = max(1, min(int(raw_cl), 100)) if raw_cl is not None else None
            pages_val = min(5, max(1, (cl_val + 19) // 20)) if cl_val is not None else max(1, int(opts.get('pages') or 1))
            collector.comments(material, pages_val, max_comments=cl_val)
        else:
            collector.search(opts)
        refresh_baselines(app, run['ip_id'])
        finish(app, key)
    except IntegrationError as exc:
        run_err = str(exc)
        finish(app, key, run_err)
    except httpx.HTTPError:
        run_err = 'TikHub 连接失败或超时；未自动重试，请核对调用记录'
        finish(app, key, run_err)
    except Exception:
        run_err = '采集发生异常，请管理员核对接口响应；已取得的数据保留'
        finish(app, key, run_err)
    finally:
        if collector:
            collector.http.close()
        if op_cm is not None:
            op_cm.__exit__(None, None, None)
        if credits_svc is not None and op_id:
            credits_svc.settle_by_op_id(op_id, success=(run_err is None), error_message=run_err or '')
    # Feishu errors are independent of collection status, never re-run paid search.
    cfg = config(app, 'feishu')
    with app.state.Session() as db:
        row = db.get(Record, key)
        if cfg.get('enabled') and row.payload.get('processed', 0):
            sync = queue(db, run['owner_id'], run['ip_id'], 'feishu_sync', {'collection_id': key})
            row.payload = {**row.payload, 'sync_run_id': sync['id']}
            db.commit()
