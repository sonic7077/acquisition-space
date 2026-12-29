from datetime import datetime, timedelta, timezone
import re
from typing import Literal
from zoneinfo import ZoneInfo
from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from ..db import Record, User, as_record, business_today, now
from ..discovery import rules_for
from ..permissions import has_feature
from ..security import require_ip, admin_only, can_record, require_record, can_ip
from .common import queue, IntegrationError, tikhub_budget_calls
from .feishu import Feishu
from .platforms import PLATFORMS, low_fan_rules_for
from . import backup_providers, persona_search


class SearchInput(BaseModel):
    ip_id: str | None = None
    platforms: list[Literal['douyin', 'xiaohongshu', 'wechat_channels']] = Field(default=['douyin', 'xiaohongshu'], min_length=1, max_length=3)
    keywords: str = Field(min_length=1, max_length=300)
    pages: int = Field(default=1, ge=1, le=5)
    max_videos: int = Field(default=5, ge=1, le=20)
    per_word_limit: int = Field(default=10, ge=1, le=20)
    comment_pages: int = Field(default=1, ge=0, le=5)
    comment_limit: int | None = Field(default=None, ge=0, le=100)
    enrich_authors: bool = False
    sort_type: Literal['0', '1', '2', 'comment', 'collect'] = '0'
    publish_time: str = 'platform_default'
    douyin_search_mode: Literal['general', 'video', 'low_fan_v3'] = 'general'
    douyin_label_type: Literal['0', '1', '2', '3', '4'] = '1'
    duration_filter: Literal['all', 'short', 'medium', 'long'] = 'medium'
    xhs_note_type: Literal['不限', '视频笔记', '普通笔记'] = '不限'
    filter_min_likes: int = Field(default=0, ge=0, le=10_000_000)
    filter_min_comments: int = Field(default=0, ge=0, le=1_000_000)
    filter_max_followers: int = Field(default=0, ge=0, le=100_000_000)
    low_fan_only: bool = False
    persona_filter_enabled: bool = True
    persona_ai_filter: bool = False
    persona_exclude_terms: list[str] = Field(default_factory=list, max_length=30)

    @field_validator('publish_time', mode='before')
    @classmethod
    def valid_publish_time(cls, value):
        if isinstance(value, bool) or value is None:
            raise ValueError('发布时间需为默认、不限或 1–365 的整数天数')
        text = str(value).strip()
        if text in ('platform_default', '0'):
            return text
        if re.fullmatch(r'\d+', text):
            days = int(text)
            if 1 <= days <= 365:
                return str(days)
        raise ValueError('发布时间需为默认、不限或 1–365 的整数天数')

    @field_validator('ip_id')
    @classmethod
    def empty_ip(cls, value):
        return value or None


class SavedSearchInput(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    options: SearchInput


def search_options(data):
    keywords = list(dict.fromkeys(k.strip() for k in re.split(r'[,，、\n]+', data.keywords) if k.strip()))
    if not keywords or len(keywords) > 5 or any(len(k) > 100 for k in keywords):
        raise HTTPException(422, '请填写1至5个关键词，每个最多100字，以逗号、顿号或换行分隔')
    opts = data.model_dump()
    opts['platforms'] = list(dict.fromkeys(data.platforms))
    opts['keywords_list'] = keywords
    maximum = min(data.max_videos, data.per_word_limit * len(keywords))
    if data.comment_limit is not None:
        eff_comment_pages = 0 if data.comment_limit == 0 else min(5, max(1, (data.comment_limit + 19) // 20))
    else:
        eff_comment_pages = data.comment_pages
    opts['effective_comment_pages'] = eff_comment_pages
    fixed_search = sum(
        len(keywords) * (1 if (p == 'douyin' and data.douyin_search_mode == 'low_fan_v3') else data.pages)
        for p in opts['platforms']
    )
    douyin_needs_profile = (
        data.enrich_authors
        and 'douyin' in opts['platforms']
        and data.douyin_search_mode == 'general'
    )
    dynamic_max = maximum * (
        eff_comment_pages * len(opts['platforms'])
        + int('wechat_channels' in opts['platforms'])
        + int(douyin_needs_profile)
        + int(data.enrich_authors and 'xiaohongshu' in opts['platforms'])
    )
    opts['fixed_search_calls'] = fixed_search
    opts['dynamic_max_calls'] = dynamic_max
    opts['estimated_calls'] = fixed_search + dynamic_max
    return opts


class CommentInput(BaseModel):
    pages: int = Field(default=1, ge=1, le=5)
    comment_limit: int | None = Field(default=None, ge=1, le=100)


class BatchCommentInput(BaseModel):
    material_ids: list[str] | None = Field(default=None, max_length=20)
    limit: int = Field(default=10, ge=1, le=20)
    comment_limit: int = Field(default=20, ge=1, le=100)
    include_skipped: bool = True


class SyncInput(BaseModel):
    ip_id: str | None = None
    all_scopes: bool = False
    writable_scopes: bool = False
    include_library: bool = False


class AuthorLinkImportInput(BaseModel):
    source: str = Field(min_length=1, max_length=2000)
    ip_id: str | None = None
    tier: str = Field(default='未分层', max_length=40)
    note: str = Field(default='', max_length=2000)
    enabled: bool = True
    is_own: bool = False

    @field_validator('ip_id')
    @classmethod
    def empty_author_ip(cls, value):
        return value or None


class MaterialLinkImportInput(BaseModel):
    source: str = Field(min_length=1, max_length=2000)
    ip_id: str | None = None

    @field_validator('ip_id')
    @classmethod
    def empty_material_ip(cls, value):
        return value or None


class BackfillFollowersInput(BaseModel):
    limit: int = Field(default=15, ge=1, le=30)
    platform: str | None = None
    include_channels: bool = False


class PersonaCalibrateInput(BaseModel):
    keywords: str = Field(min_length=1, max_length=300)
    ip_id: str | None = None

    @field_validator('ip_id')
    @classmethod
    def empty_calibrate_ip(cls, value):
        return value or None


def register(app, get_db, current, audit):
    def settings(db, section):
        row = db.get(Record, 'system-settings')
        return row.payload.get(section, {}) if row else {}

    def ready(db):
        cfg = settings(db, 'collection')
        backup_ok, _, _ = backup_providers.backup_provider_ready(cfg)
        if not cfg.get('enabled') or (not cfg.get('api_key_encrypted') and not backup_ok):
            raise HTTPException(409, '请管理员在系统设置中配置并启用采集服务')

    def require_budget(db, user):
        cfg = settings(db, 'collection')
        daily_budget = int(cfg.get('daily_budget') or 100)
        used = tikhub_budget_calls(db, user.id)
        if used >= daily_budget:
            raise HTTPException(
                429,
                f'当前账号今日采集服务调用次数已用满（{used}/{daily_budget} 次），明日 00:00（北京时间）自动重置，或联系管理员在系统设置调高每日配额',
            )

    def enqueue(db, user, ip_id, task, opts):
        if ip_id:
            require_ip(db, user, ip_id)
        active = [r for r in db.scalars(select(Record).where(Record.kind == 'collection_runs', Record.ip_id == ip_id)) if r.owner_id == user.id and r.payload.get('status') in ('queued', 'running') and r.payload.get('task') == task]
        if len(active) >= 3:
            raise HTTPException(409, '当前范围已有3个等待或运行中的任务，请稍后提交')
        opts_with_credits = dict(opts or {})
        credits_svc = getattr(app.state, 'credits', None)
        if task == 'collection' and credits_svc is not None and not opts_with_credits.get('credits_op_id'):
            hold = credits_svc.reserve_credits(
                user_id=user.id,
                user_role=user.role,
                team_id=user.team_id,
                action_key='biz_material_collect',
                ref_kind='collection_run',
                ref_id=str(opts_with_credits.get('material_id') or opts_with_credits.get('keywords') or 'batch'),
            )
            opts_with_credits['credits_op_id'] = hold.op_id
        result = queue(db, user.id, ip_id, task, opts_with_credits)
        audit(db, user, '提交' + task + '任务', result['id'])
        return result

    @app.get('/api/collection/status')
    def status(user=Depends(current), db=Depends(get_db)):
        from . import transcript as transcript_mod

        cfg = settings(db, 'collection')
        fs = settings(db, 'feishu')
        budget_date = business_today()
        feishu_ready = bool(
            fs.get('enabled')
            and (fs.get('auth_mode') == 'cli' or (fs.get('app_id') and fs.get('app_secret_encrypted')))
        )
        whisper_spec = transcript_mod.local_whisper()
        whisper_engine = (
            'faster-whisper' if whisper_spec and whisper_spec[0] == 'faster-whisper'
            else ('cli' if whisper_spec else None)
        )
        backup_ok, backup_id, backup_label = backup_providers.backup_provider_ready(cfg)
        return {'configured': bool(cfg.get('api_key_encrypted') or backup_ok), 'enabled': bool(cfg.get('enabled')),
                'daily_budget': int(cfg.get('daily_budget') or 100), 'today_calls': tikhub_budget_calls(db, user.id, budget_date),
                'budget_date': budget_date, 'budget_scope': 'user',
                'backup_provider': backup_id, 'backup_enabled': bool(cfg.get('backup_enabled')),
                'backup_configured': bool(backup_ok), 'backup_label': backup_label,
                'feishu_enabled': bool(fs.get('enabled')), 'feishu_ready': feishu_ready,
                'local_whisper_ready': bool(whisper_spec), 'whisper_engine': whisper_engine,
                'ffmpeg_ready': bool(transcript_mod.ffmpeg_executable() or transcript_mod.pyav_available()),
                'low_fan_rules': low_fan_rules_for(cfg),
                'platforms': list(PLATFORMS.values()), 'platform_ids': list(PLATFORMS)}

    @app.get('/api/collection/usage-log')
    def usage_log(date: str | None = None, user=Depends(current), db=Depends(get_db)):
        budget_date = (date or business_today()).strip()
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', budget_date):
            raise HTTPException(422, '日期格式须为 YYYY-MM-DD')
        shanghai = ZoneInfo('Asia/Shanghai')
        try:
            day_start = datetime.strptime(budget_date, '%Y-%m-%d').replace(tzinfo=shanghai).astimezone(timezone.utc)
        except ValueError:
            raise HTTPException(422, '无效日期') from None
        day_end = day_start + timedelta(days=1)

        def parse_utc(ts):
            if not ts or not isinstance(ts, str):
                return None
            try:
                dt = datetime.fromisoformat(ts.replace('Z', '+00:00'))
                return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
            except ValueError:
                return None

        def in_day(ts):
            dt = parse_utc(ts)
            return dt is not None and day_start <= dt < day_end

        cfg = settings(db, 'collection')
        daily_budget = int(cfg.get('daily_budget') or 100)
        is_admin = user.role == 'admin'
        users_by_id = {u.id: u for u in db.scalars(select(User))}

        def user_info(uid_val):
            u = users_by_id.get(uid_val) if uid_val else None
            if u:
                return u.name or u.username, u.role
            return ('共享配额（历史记录）' if not uid_val else '已删除用户'), 'system'

        prefix = f'tikhub-budget-{budget_date}'
        all_ledgers = list(db.scalars(
            select(Record).where(Record.kind == 'integration_budget')
        ))
        day_ledgers = []
        for ledger in all_ledgers:
            if ledger.id != prefix and not ledger.id.startswith(prefix + ':'):
                continue
            owner_id = ledger.owner_id or (ledger.payload or {}).get('user_id')
            if not is_admin and owner_id != user.id:
                continue
            day_ledgers.append((owner_id, ledger))

        summary = []
        items = []
        reconstruct_owners = set()
        for owner_id, ledger in day_ledgers:
            payload = ledger.payload or {}
            calls = int(payload.get('calls') or 0)
            uname, urole = user_info(owner_id)
            events = [e for e in (payload.get('events') or []) if isinstance(e, dict)]
            summary.append({
                'user_id': owner_id,
                'user_name': uname,
                'role': urole,
                'calls': calls,
                'daily_budget': daily_budget,
                'first_call_at': ledger.created_at,
                'last_call_at': ledger.updated_at,
                'recorded_events': len(events),
            })
            recorded_net = 0
            for ev in events:
                delta = int(ev.get('delta') or 1)
                recorded_net += delta
                items.append({
                    'at': ev.get('at') or ledger.updated_at or ledger.created_at,
                    'user_id': owner_id,
                    'user_name': uname,
                    'role': urole,
                    'feature': ev.get('feature') or '采集接口调用',
                    'api_path': ev.get('api_path') or '',
                    'target_id': ev.get('target_id'),
                    'target_label': ev.get('target_label') or '',
                    'calls': delta,
                    'status': '已退回' if delta < 0 else '已计次',
                    'source': 'recorded',
                })
            if calls > recorded_net:
                reconstruct_owners.add(owner_id)

        if reconstruct_owners:
            seen_targets = set()
            # 1. Collection runs in that Beijing day
            for run in db.scalars(select(Record).where(Record.kind == 'collection_runs')):
                if run.owner_id not in reconstruct_owners:
                    continue
                p = run.payload or {}
                if p.get('task') != 'collection' or int(p.get('calls') or 0) <= 0:
                    continue
                if not (in_day(run.created_at) or in_day(run.updated_at) or in_day(p.get('finished_at'))):
                    continue
                uname, urole = user_info(run.owner_id)
                opts = p.get('options') or {}
                feature = '作品评论补采' if opts.get('material_id') else ('采集手动重试' if opts.get('retry_of') else '关键词搜索采集')
                label = opts.get('keywords') or opts.get('material_id') or ''
                seen_targets.add(('run', run.id))
                items.append({
                    'at': p.get('finished_at') or run.updated_at or run.created_at,
                    'user_id': run.owner_id,
                    'user_name': uname,
                    'role': urole,
                    'feature': feature,
                    'api_path': 'POST /api/collection/search',
                    'target_id': run.id,
                    'target_label': str(label)[:80],
                    'calls': int(p.get('calls') or 0),
                    'status': p.get('status') or 'completed',
                    'source': 'reconstructed',
                })

            # 2. Material transcript extractions / retries in that Beijing day
            audit_by_mat: dict[tuple[str | None, str], list[str]] = {}
            for aud in db.scalars(select(Record).where(Record.kind == 'audit')):
                if aud.owner_id not in reconstruct_owners or not in_day(aud.created_at):
                    continue
                ap = aud.payload or {}
                if ap.get('action') == '提取素材逐字稿' and ap.get('object_id'):
                    audit_by_mat.setdefault((aud.owner_id, ap['object_id']), []).append(aud.created_at)

            for tr in db.scalars(select(Record).where(Record.kind == 'material_transcript')):
                if tr.owner_id not in reconstruct_owners:
                    continue
                p = tr.payload or {}
                mat_id = p.get('material_id')
                audit_times = audit_by_mat.get((tr.owner_id, mat_id), []) if mat_id else []
                if not (in_day(tr.updated_at) or in_day(tr.created_at) or audit_times):
                    continue
                mat = db.get(Record, mat_id) if mat_id else None
                mp = (mat.payload or {}) if mat else {}
                title = mp.get('title') or '视频素材'
                plat = mp.get('platform') or ''
                uname, urole = user_info(tr.owner_id)
                retries = int(p.get('retries') or 0)
                status = p.get('status') or 'unknown'
                if status == 'completed':
                    est_calls = max(1, len(audit_times))
                    status_label = '转写完成（含后台自动/重试）'
                elif status == 'failed':
                    est_calls = max(1, retries + 1)
                    status_label = f'提取失败（重试 {retries} 次）' if retries else '提取失败'
                else:
                    est_calls = max(1, retries)
                    status_label = p.get('stage') or status
                seen_targets.add(('mat', mat_id))
                items.append({
                    'at': (audit_times[-1] if audit_times else None) or tr.updated_at or tr.created_at,
                    'user_id': tr.owner_id,
                    'user_name': uname,
                    'role': urole,
                    'feature': '视频逐字稿提取（调用 TikHub 解析媒体地址）',
                    'api_path': 'POST /api/materials/{id}/transcript',
                    'target_id': mat_id,
                    'target_label': f'[{plat}] {title}'[:80] if plat else str(title)[:80],
                    'calls': est_calls,
                    'status': status_label,
                    'source': 'reconstructed',
                })

            # 3. Remaining audit rows for transcript/collection if material_transcript row was replaced
            for aud in db.scalars(select(Record).where(Record.kind == 'audit')):
                if aud.owner_id not in reconstruct_owners or not in_day(aud.created_at):
                    continue
                ap = aud.payload or {}
                action = str(ap.get('action') or '')
                obj_id = ap.get('object_id')
                if action == '提取素材逐字稿' and ('mat', obj_id) not in seen_targets:
                    uname, urole = user_info(aud.owner_id)
                    mat = db.get(Record, obj_id) if obj_id else None
                    title = ((mat.payload or {}).get('title') if mat else None) or str(obj_id or '视频素材')
                    items.append({
                        'at': aud.created_at,
                        'user_id': aud.owner_id,
                        'user_name': uname,
                        'role': urole,
                        'feature': '视频逐字稿提取',
                        'api_path': 'POST /api/materials/{id}/transcript',
                        'target_id': obj_id,
                        'target_label': title[:80],
                        'calls': 1,
                        'status': '已完成',
                        'source': 'reconstructed',
                    })

        summary.sort(key=lambda s: (-s['calls'], str(s.get('last_call_at') or '')))
        items.sort(key=lambda it: str(it.get('at') or ''), reverse=True)
        return {
            'date': budget_date,
            'scope': 'all' if is_admin else 'self',
            'daily_budget': daily_budget,
            'summary': summary,
            'items': items,
        }

    @app.get('/api/collection/persona-context')
    def collection_persona_context(ip_id: str | None = None, user=Depends(current), db=Depends(get_db)):
        if ip_id:
            require_ip(db, user, ip_id)
        persona = persona_search.resolve_user_persona(db, user, ip_id=ip_id)
        model_cfg = settings(db, 'model')
        ai_available = bool(
            model_cfg.get('enabled')
            and model_cfg.get('api_key_encrypted')
            and model_cfg.get('base_url')
            and model_cfg.get('model')
        )
        return {
            **{k: v for k, v in persona.items() if k != 'owner_manual_excerpt'},
            'ai_available': ai_available,
        }

    @app.post('/api/collection/persona-calibrate')
    def collection_persona_calibrate(data: PersonaCalibrateInput, user=Depends(current), db=Depends(get_db)):
        if data.ip_id:
            require_ip(db, user, data.ip_id)
        return persona_search.calibrate_keywords_with_persona(
            app, db, user, data.keywords, ip_id=data.ip_id
        )

    @app.post('/api/collection/search')
    def search(data: SearchInput, user=Depends(current), db=Depends(get_db)):
        if data.ip_id:
            require_ip(db, user, data.ip_id)
        ready(db)
        require_budget(db, user)
        opts = search_options(data)
        opts['low_fan_rules'] = low_fan_rules_for(settings(db, 'collection'))
        if opts.get('persona_filter_enabled'):
            persona = persona_search.resolve_user_persona(db, user, ip_id=data.ip_id)
            custom_excludes = [str(x).strip() for x in (opts.get('persona_exclude_terms') or []) if str(x).strip()]
            opts['persona_exclude_terms'] = custom_excludes if custom_excludes else list(persona.get('default_exclude_terms') or [])
            opts['persona_hard_excludes'] = list(persona.get('hard_exclude_terms') or [])
            opts['persona_positive_terms'] = list(persona.get('positive_terms') or [])
            opts['persona_summary'] = persona.get('summary') or ''
            opts['persona_source_label'] = persona.get('source_label') or ''
        return enqueue(db, user, data.ip_id, 'collection', opts)

    @app.post('/api/authors/import-link')
    def import_author_link(data: AuthorLinkImportInput, user=Depends(current), db=Depends(get_db)):
        from .link_import import import_author_by_link
        if not has_feature(db, user, 'authors'):
            raise HTTPException(403, '当前账号无权新增对标博主')
        if data.ip_id:
            require_ip(db, user, data.ip_id)
        result = import_author_by_link(
            app,
            db,
            user,
            data.source,
            ip_id=data.ip_id,
            tier=data.tier,
            note=data.note,
            enabled=data.enabled,
            is_own=data.is_own,
        )
        audit(db, user, '链接导入对标博主', result['author']['id'])
        return result

    @app.post('/api/authors/{key}/refresh-profile')
    def refresh_author_profile_route(key: str, user=Depends(current), db=Depends(get_db)):
        from .author_profile import refresh_single_author
        if not has_feature(db, user, 'authors'):
            raise HTTPException(403, '当前账号无权刷新对标博主资料')
        result = refresh_single_author(app, db, user, key)
        audit(db, user, '刷新对标博主粉丝资料', key)
        return result

    @app.post('/api/authors/backfill-followers')
    def backfill_author_followers_route(data: BackfillFollowersInput, user=Depends(current), db=Depends(get_db)):
        from .author_profile import backfill_missing_followers
        if not has_feature(db, user, 'authors'):
            raise HTTPException(403, '当前账号无权批量补全对标博主粉丝数')
        result = backfill_missing_followers(
            app,
            db,
            user,
            limit=data.limit,
            platform=data.platform,
            include_channels=data.include_channels,
        )
        audit(db, user, '批量补全对标博主粉丝数', f"updated={result['updated']}/attempted={result['attempted']}")
        return result

    @app.get('/api/materials/{key}/cover')
    def material_cover_proxy(key: str, idx: int | None = None, user=Depends(current), db=Depends(get_db)):
        import shutil
        import subprocess
        import tempfile
        from pathlib import Path
        import httpx
        from fastapi.responses import Response
        from ..customer_corrections import build_svg_cover_placeholder
        from .common import client as http_client
        from .platforms import upgrade_xhs_cover_url

        row = db.get(Record, key)
        if not row or row.kind != 'materials' or (row.payload or {}).get('deleted_at'):
            raise HTTPException(404, '素材不存在')
        require_record(db, user, row)
        p = row.payload or {}
        platform = str(p.get('platform') or '')
        title = str(p.get('title') or p.get('body') or '精选笔记')
        images = p.get('images') if isinstance(p.get('images'), list) else []
        if idx is not None and 0 <= idx < len(images):
            raw_cover = upgrade_xhs_cover_url(images[idx])
        else:
            raw_cover = upgrade_xhs_cover_url(p.get('cover') or (images[0] if images else ''))

        def svg_fallback() -> Response:
            svg = build_svg_cover_placeholder(platform, title)
            return Response(
                content=svg.encode('utf-8'),
                media_type='image/svg+xml; charset=utf-8',
                headers={'Cache-Control': 'public, max-age=1800'},
            )

        if not raw_cover or not raw_cover.startswith(('https://', 'http://')):
            return svg_fallback()

        referer_map = {
            '小红书': 'https://www.xiaohongshu.com/',
            '抖音': 'https://www.douyin.com/',
            '视频号': 'https://channels.weixin.qq.com/',
        }
        headers = {
            'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36',
            'Accept': 'image/webp,image/apng,image/jpeg,image/png,image/*,*/*;q=0.8',
        }
        if platform in referer_map:
            headers['Referer'] = referer_map[platform]

        db.commit()
        urls_to_try = [raw_cover]
        if 'format/heif' in raw_cover:
            urls_to_try.insert(0, raw_cover.replace('format/heif', 'format/webp'))

        img_bytes = b''
        ctype = ''
        with http_client(app, timeout=10) as h:
            for candidate_url in dict.fromkeys(urls_to_try):
                try:
                    resp = h.get(candidate_url, headers=headers, follow_redirects=True)
                except httpx.HTTPError:
                    continue
                if resp.status_code == 200 and resp.content and len(resp.content) <= 12 * 1024 * 1024:
                    rc_type = (resp.headers.get('content-type') or '').split(';')[0].strip().lower()
                    if rc_type.startswith('image/') or resp.content[:12]:
                        img_bytes = resp.content
                        ctype = rc_type or 'image/jpeg'
                        if 'heif' not in ctype and 'heic' not in ctype and b'ftypheic' not in img_bytes[:32] and b'ftypmif1' not in img_bytes[:32]:
                            break

        if not img_bytes:
            return svg_fallback()

        is_heif = (
            'heif' in ctype
            or 'heic' in ctype
            or b'ftypheic' in img_bytes[:32]
            or b'ftypheix' in img_bytes[:32]
            or b'ftypmif1' in img_bytes[:32]
        )
        if is_heif:
            converted = b''
            with tempfile.TemporaryDirectory(prefix='xhs-cov-') as td:
                src_p = Path(td) / 'in.heic'
                dst_p = Path(td) / 'out.jpg'
                src_p.write_bytes(img_bytes)
                sips_bin = shutil.which('sips')
                ffmpeg_bin = shutil.which('ffmpeg')
                if sips_bin:
                    subprocess.run(
                        [sips_bin, '-s', 'format', 'jpeg', str(src_p), '--out', str(dst_p)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=6,
                        check=False,
                    )
                if (not dst_p.is_file() or dst_p.stat().st_size == 0) and ffmpeg_bin:
                    subprocess.run(
                        [ffmpeg_bin, '-y', '-i', str(src_p), '-frames:v', '1', str(dst_p)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=6,
                        check=False,
                    )
                if dst_p.is_file() and dst_p.stat().st_size > 0:
                    converted = dst_p.read_bytes()
            if not converted:
                return svg_fallback()
            return Response(
                content=converted,
                media_type='image/jpeg',
                headers={'Cache-Control': 'public, max-age=86400'},
            )

        return Response(
            content=img_bytes,
            media_type=ctype if ctype.startswith('image/') else 'image/jpeg',
            headers={'Cache-Control': 'public, max-age=86400'},
        )

    @app.get('/api/materials/{key}/source-preview')
    def material_source_preview(key: str, refresh: bool = False, user=Depends(current), db=Depends(get_db)):
        from urllib.parse import quote
        from .common import IntegrationError
        from .link_import import XHS_IMAGE_DETAIL, _TikHubLinkClient, _parse_xhs_note
        from .transcript import XHS_DETAIL

        row = db.get(Record, key)
        if not row or row.kind != 'materials' or (row.payload or {}).get('deleted_at'):
            raise HTTPException(404, '素材不存在')
        require_record(db, user, row)
        p = dict(row.payload or {})
        platform = str(p.get('platform') or '')
        pid = str(p.get('platform_id') or '').strip()
        is_xhs = '小红书' in platform or 'xiaohongshu' in str(p.get('source') or '').lower()
        existing_images = p.get('images') if isinstance(p.get('images'), list) else []
        refreshed = False
        refresh_note = ''

        should_fetch_xhs = (
            is_xhs
            and bool(pid)
            and (refresh or (not existing_images and not p.get('_xhs_detail_fetched')))
        )
        if should_fetch_xhs:
            th = _TikHubLinkClient(app, db, user.id, '小红书原文预览', str(p.get('title') or pid))
            try:
                if th.enabled:
                    fetched_mat = None
                    for ep in (XHS_IMAGE_DETAIL, XHS_DETAIL):
                        try:
                            data = th.request(ep, note_id=pid)
                        except (IntegrationError, Exception):
                            continue
                        if isinstance(data, dict):
                            cand_mat, _ = _parse_xhs_note(data, str(p.get('source') or ''))
                            if cand_mat and (cand_mat.get('images') or cand_mat.get('body') or cand_mat.get('xsec_token')):
                                fetched_mat = cand_mat
                                break
                    if fetched_mat:
                        if fetched_mat.get('images'):
                            p['images'] = fetched_mat['images']
                            if not p.get('cover'):
                                p['cover'] = fetched_mat['images'][0]
                        if fetched_mat.get('body') and len(str(fetched_mat['body'])) > len(str(p.get('body') or '')):
                            p['body'] = fetched_mat['body']
                        if fetched_mat.get('xsec_token'):
                            p['xsec_token'] = fetched_mat['xsec_token']
                            p['source'] = fetched_mat['source']
                        p['_xhs_detail_fetched'] = True
                        row.payload = p
                        row.updated_at = now()
                        db.commit()
                        refreshed = True
                        existing_images = p.get('images') if isinstance(p.get('images'), list) else []
                    else:
                        refresh_note = '小红书详情接口暂未返回额外多图，已展示采集时保存的原文与封面。'
                        if not p.get('_xhs_detail_fetched'):
                            p['_xhs_detail_fetched'] = True
                            row.payload = p
                            db.commit()
            except Exception:
                refresh_note = '当前网络拉取小红书详情超时，已展示系统已保存的原文与封面。'
            finally:
                try:
                    th.http.close()
                except Exception:
                    pass

        title = str(p.get('title') or '无标题笔记')
        body = str(p.get('body') or '')
        source_url = str(p.get('source') or '')
        has_xsec = 'xsec_token=' in source_url or bool(p.get('xsec_token'))
        search_kw = (title or body[:30]).strip()[:40]
        xhs_search_url = (
            f'https://www.xiaohongshu.com/search_result?keyword={quote(search_kw)}&source=web_search_result_notes'
            if (is_xhs and search_kw) else ''
        )
        encoded_id = quote(str(row.id), safe='')
        if existing_images:
            proxy_images = [f'/api/materials/{encoded_id}/cover?idx={i}' for i in range(len(existing_images))]
        elif p.get('cover'):
            proxy_images = [f'/api/materials/{encoded_id}/cover']
        else:
            proxy_images = []

        return {
            'id': row.id,
            'platform': platform,
            'platform_id': pid,
            'content_type': str(p.get('content_type') or 'normal'),
            'title': title,
            'body': body,
            'author': str(p.get('author') or ''),
            'likes': p.get('likes'),
            'comments_count': p.get('comments_count'),
            'collects': p.get('collects'),
            'shares': p.get('shares'),
            'published_at': p.get('published_at'),
            'source': source_url,
            'has_xsec_token': has_xsec,
            'xhs_search_url': xhs_search_url,
            'images': proxy_images,
            'refreshed': refreshed,
            'refresh_note': refresh_note,
        }

    @app.post('/api/materials/import-link')
    def import_material_link(data: MaterialLinkImportInput, user=Depends(current), db=Depends(get_db)):
        from .link_import import import_material_by_link
        if not has_feature(db, user, 'materials'):
            raise HTTPException(403, '当前账号无权新增素材')
        if data.ip_id:
            require_ip(db, user, data.ip_id)
        result = import_material_by_link(
            app,
            db,
            user,
            data.source,
            ip_id=data.ip_id,
        )
        audit(db, user, '链接导入素材', result['material']['id'])
        return result

    @app.get('/api/discovery/rules')
    def discovery_rules(user=Depends(current), db=Depends(get_db)):
        row = db.get(Record, 'system-settings')
        return rules_for(row.payload if row else {})

    @app.post('/api/discovery/verify')
    def verify_discovery_rules(user=Depends(current), db=Depends(get_db)):
        from ..discovery import LOW_FAN_PLATFORMS, LOW_FAN_PLATFORM_LABELS, discovery_records, score_material
        from .platforms import raw_passes_prefilter

        admin_only(user)
        row = db.get(Record, 'system-settings')
        all_settings = row.payload if row else {}
        active_rules = rules_for(all_settings)
        col_low_fan = low_fan_rules_for(all_settings.get('collection') or {})

        # 1. Score live persisted materials in DB using the active per-platform rules
        material_rows = [
            r for r in db.scalars(select(Record).where(Record.kind == 'materials'))
            if not (r.payload or {}).get('deleted_at')
        ]
        author_rows = [
            r for r in db.scalars(select(Record).where(Record.kind == 'authors'))
            if not (r.payload or {}).get('deleted_at')
        ]
        scored_materials, _ = discovery_records(material_rows, author_rows, active_rules)
        at_dt = datetime.now(timezone.utc)
        now_ts = at_dt.timestamp()

        per_platform = {}
        all_ok = True
        for plat in LOW_FAN_PLATFORMS:
            cn_label = LOW_FAN_PLATFORM_LABELS[plat]
            pr = active_rules['platform_rules'][plat]
            clf = col_low_fan[plat]

            plat_mats = [m for m in scored_materials if m.get('platform') == cn_label]
            db_stats = {
                'total': len(plat_mats),
                'recommended': sum(1 for m in plat_mats if m['discovery']['recommended']),
                'low_fan_hits': sum(1 for m in plat_mats if m['discovery']['low_fan_hit']),
                'high_likes': sum(1 for m in plat_mats if m['discovery']['like_level'] == '高赞'),
                'high_comment_ratio': sum(1 for m in plat_mats if m['discovery']['high_comment_ratio']),
                'rising': sum(1 for m in plat_mats if m['discovery']['rising']),
                'stale': sum(1 for m in plat_mats if m['discovery']['freshness'] == 'stale'),
            }

            # 2. Deterministic live probes directly exercising score_material() & raw_passes_prefilter()
            hit_likes = max(int(pr['likes_high']) + 10, int(pr['low_fan_min_likes']) + 10, int(pr['rise_new_likes']) + 10, 100)
            hit_fans = max(1, int(hit_likes / max(float(pr['low_fan_ratio']) + 0.5, 1.0)))
            hit_comments = max(int(pr['min_comments']) + 2, int(hit_likes * min(1.0, float(pr['traffic_high']) + 0.02)) + 2)
            probe_hit = score_material(
                {
                    'platform': cn_label,
                    'likes': hit_likes,
                    'comments_count': hit_comments,
                    'published_at': now_ts - 3600,
                },
                {'followers': hit_fans, 'platform': cn_label},
                active_rules,
                at_dt,
            )

            miss_likes = max(0, min(int(pr['likes_mid']), int(pr['low_fan_min_likes']), int(pr['rise_new_likes'])) - 1)
            miss_comments = max(0, int(pr['min_comments']) - 1)
            probe_miss = score_material(
                {
                    'platform': cn_label,
                    'likes': miss_likes,
                    'comments_count': miss_comments,
                    'published_at': now_ts - max(1, int(pr['stale_days']) + 5) * 86400,
                },
                {'followers': max(100000, hit_fans * 100), 'platform': cn_label},
                active_rules,
                at_dt,
            )

            # Collection prefilter probe
            prefilter_opts = {'low_fan_only': True, 'low_fan_rules': col_low_fan}
            pf_pass_likes = max(int(clf['min_likes']) + 20, 50)
            pf_pass_cmts = max(int(clf['min_comments']) + 2, 1)
            pf_max_fans = int(clf['max_followers'])
            pf_ratio = float(clf.get('min_like_fan_ratio') or 0.0)
            pf_pass_fans = max(1, min(pf_max_fans - 1 if pf_max_fans > 1 else 500, int(pf_pass_likes / max(pf_ratio + 0.1, 0.1))))
            if plat == 'douyin':
                raw_pass = {'aweme_id': 'probe-1', 'author': {'follower_count': pf_pass_fans}, 'statistics': {'digg_count': pf_pass_likes, 'comment_count': pf_pass_cmts}}
                raw_block = {'aweme_id': 'probe-0', 'author': {'follower_count': (pf_max_fans + 1000) if pf_max_fans > 0 else 500}, 'statistics': {'digg_count': max(0, int(clf['min_likes']) - 1), 'comment_count': 0}}
            elif plat == 'xiaohongshu':
                raw_pass = {'note': {'id': 'probe-1', 'user': {'fans': pf_pass_fans}, 'interact_info': {'liked_count': pf_pass_likes, 'comment_count': pf_pass_cmts}}}
                raw_block = {'note': {'id': 'probe-0', 'user': {'fans': (pf_max_fans + 1000) if pf_max_fans > 0 else 500}, 'interact_info': {'liked_count': max(0, int(clf['min_likes']) - 1), 'comment_count': 0}}}
            else:
                raw_pass = {'like_count': pf_pass_likes, 'comment_count': pf_pass_cmts, 'contact': {'fansCount': pf_pass_fans}}
                raw_block = {'like_count': max(0, int(clf['min_likes']) - 1), 'comment_count': 0, 'contact': {'fansCount': (pf_max_fans + 1000) if pf_max_fans > 0 else 500}}

            has_block_threshold = int(clf['min_likes']) > 0 or int(clf['min_comments']) > 0 or pf_max_fans > 0 or pf_ratio > 0
            prefilter_pass_ok = raw_passes_prefilter(plat, raw_pass, prefilter_opts) is True
            prefilter_block_ok = (raw_passes_prefilter(plat, raw_block, prefilter_opts) is False) if has_block_threshold else True

            discovery_hit_ok = (
                probe_hit['rule_platform'] == plat
                and probe_hit['like_level'] == '高赞'
                and probe_hit['low_fan_hit'] is True
                and probe_hit['high_comment_ratio'] is True
                and probe_hit['rising'] is True
                and probe_hit['recommended'] is True
            )
            discovery_miss_ok = (
                probe_miss['rule_platform'] == plat
                and probe_miss['low_fan_hit'] is False
                and probe_miss['high_comment_ratio'] is False
                and probe_miss['freshness'] == 'stale'
                and probe_miss['recommended'] is False
            )
            plat_ok = discovery_hit_ok and discovery_miss_ok and prefilter_pass_ok and prefilter_block_ok
            if not plat_ok:
                all_ok = False
            per_platform[plat] = {
                'label': cn_label,
                'ok': plat_ok,
                'discovery_hit_ok': discovery_hit_ok,
                'discovery_miss_ok': discovery_miss_ok,
                'prefilter_pass_ok': prefilter_pass_ok,
                'prefilter_block_ok': prefilter_block_ok,
                'active_discovery_rules': pr,
                'active_collection_low_fan': clf,
                'db_stats': db_stats,
            }

        return {
            'ok': all_ok,
            'rules_version': active_rules.get('version', 1),
            'platforms': per_platform,
            'summary': (
                f"三平台（抖音 / 小红书 / 视频号）作品推荐规则 v{active_rules.get('version', 1)} 与低粉爆款筛选已全部连通生效"
                if all_ok else "部分平台规则校验未通过，请检查阈值配置"
            ),
        }

    @app.get('/api/discovery/searches')
    def saved_searches(user=Depends(current), db=Depends(get_db)):
        return [as_record(r) for r in db.scalars(select(Record).where(Record.kind == 'search_plans', Record.owner_id == user.id).order_by(Record.created_at.desc())) if not r.ip_id or can_ip(db, user, r.ip_id)]

    @app.post('/api/discovery/searches')
    def save_search(data: SavedSearchInput, user=Depends(current), db=Depends(get_db)):
        if data.options.ip_id:
            require_ip(db, user, data.options.ip_id)
        if not data.name.strip():
            raise HTTPException(422, '请填写方案名称')
        opts = search_options(data.options)
        count = len(list(db.scalars(select(Record).where(Record.kind == 'search_plans', Record.owner_id == user.id))))
        if count >= 30:
            raise HTTPException(409, '最多保存30个私人搜索方案，请先删除不用的方案')
        row = Record(kind='search_plans', ip_id=data.options.ip_id, owner_id=user.id, payload={'name': data.name.strip(), 'options': opts})
        db.add(row)
        db.flush()
        audit(db, user, '保存私人搜索方案', row.id)
        return as_record(row)

    @app.delete('/api/discovery/searches/{key}')
    def delete_search(key: str, user=Depends(current), db=Depends(get_db)):
        row = db.get(Record, key)
        if not row or row.kind != 'search_plans' or row.owner_id != user.id:
            raise HTTPException(404, '搜索方案不存在')
        db.delete(row)
        audit(db, user, '删除私人搜索方案', key)
        return {'ok': True}

    @app.get('/api/collection/runs')
    def runs(user=Depends(current), db=Depends(get_db)):
        return [as_record(r) for r in db.scalars(select(Record).where(Record.kind == 'collection_runs').order_by(Record.created_at.desc())) if can_record(db, user, r)]

    @app.post('/api/collection/retry/{key}')
    def retry(key: str, user=Depends(current), db=Depends(get_db)):
        row = db.get(Record, key)
        if not row or row.kind != 'collection_runs':
            raise HTTPException(404, '任务不存在')
        require_record(db, user, row, write=True)
        if row.payload.get('status') not in ('partial', 'failed'):
            raise HTTPException(409, '只能重试失败或部分完成任务')
        if row.payload['task'] == 'collection':
            ready(db)
            require_budget(db, user)
            retry_opts = {
                **row.payload['options'],
                'low_fan_rules': low_fan_rules_for(settings(db, 'collection')),
                'retry_of': key,
            }
            return enqueue(db, user, row.ip_id, row.payload['task'], retry_opts)
        return enqueue(db, user, row.ip_id, row.payload['task'], {**row.payload['options'], 'retry_of': key})

    @app.post('/api/collection/materials/{key}/comments')
    def comments(key: str, data: CommentInput, user=Depends(current), db=Depends(get_db)):
        row = db.get(Record, key)
        if not row or row.kind != 'materials':
            raise HTTPException(404, '素材不存在')
        require_record(db, user, row, write=True)
        ready(db)
        require_budget(db, user)
        if row.payload.get('source_type') != 'tikhub' or not row.payload.get('platform_id'):
            raise HTTPException(422, '仅支持TikHub获取的作品')
        eff_pages = min(5, max(1, (data.comment_limit + 19) // 20)) if data.comment_limit is not None else data.pages
        opts = {'material_id': key, 'pages': eff_pages, 'estimated_calls': eff_pages}
        if data.comment_limit is not None:
            opts['comment_limit'] = data.comment_limit
        return enqueue(db, user, row.ip_id, 'collection', opts)

    @app.post('/api/collection/materials/batch-comments')
    def batch_comments(data: BatchCommentInput, user=Depends(current), db=Depends(get_db)):
        if not has_feature(db, user, 'materials'):
            raise HTTPException(403, '当前账号无权批量补采评论')
        ready(db)
        require_budget(db, user)
        cfg = settings(db, 'collection')
        daily_budget = int(cfg.get('daily_budget') or 100)
        remaining = max(0, daily_budget - tikhub_budget_calls(db, user.id))
        pages_per_work = min(5, max(1, (data.comment_limit + 19) // 20))
        max_works_by_budget = max(1, remaining // pages_per_work)

        allowed_statuses = {'failed', 'skipped'} if data.include_skipped else {'failed'}
        candidates: list[Record] = []
        if data.material_ids:
            for mid in dict.fromkeys(data.material_ids):
                row = db.get(Record, mid)
                if not row or row.kind != 'materials' or row.payload.get('deleted_at'):
                    continue
                if not can_record(db, user, row, write=True):
                    continue
                if row.payload.get('source_type') != 'tikhub' or not row.payload.get('platform_id'):
                    continue
                candidates.append(row)
        else:
            for row in db.scalars(select(Record).where(Record.kind == 'materials').order_by(Record.created_at.desc())):
                if row.payload.get('deleted_at') or not can_record(db, user, row, write=True):
                    continue
                p = row.payload or {}
                if p.get('status') == 'excluded':
                    continue
                if p.get('source_type') != 'tikhub' or not p.get('platform_id'):
                    continue
                if p.get('comments_status') not in allowed_statuses:
                    continue
                if p.get('comments_count') == 0:
                    continue
                candidates.append(row)
        if not candidates:
            raise HTTPException(409, '当前没有需要补采评论的素材')

        selected = candidates[:min(data.limit, max_works_by_budget)]
        est_calls = len(selected) * pages_per_work
        target_ip = selected[0].ip_id if len({r.ip_id for r in selected}) == 1 else None
        opts = {
            'batch_material_ids': [r.id for r in selected],
            'pages': pages_per_work,
            'comment_limit': data.comment_limit,
            'estimated_calls': est_calls,
            'fixed_search_calls': 0,
            'dynamic_max_calls': est_calls,
        }
        job = enqueue(db, user, target_ip, 'collection', opts)
        return {
            **job,
            'selected_count': len(selected),
            'total_candidates': len(candidates),
            'estimated_calls': est_calls,
            'notice': f'已提交批量补采评论任务：本次处理 {len(selected)} 条素材（每条最多 {data.comment_limit} 条评论，预计消耗约 {est_calls} 次当日额度）',
        }

    def schema_action(db, prepare=False):
        connection = None
        try:
            connection = Feishu(app, settings(db, 'feishu'))
            return connection.prepare() if prepare else connection.schema()
        except IntegrationError as exc:
            raise HTTPException(409, str(exc)) from None
        except Exception:
            raise HTTPException(409, '飞书连接或字段映射无效，请核对系统设置') from None
        finally:
            if connection:
                connection.http.close()

    @app.get('/api/integrations/feishu/schema')
    def schema(user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        return schema_action(db)

    @app.post('/api/integrations/feishu/prepare')
    def prepare(user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        feishu_cfg = settings(db, 'feishu')
        # Release write lock before calling external Feishu API.
        db.rollback()
        connection = None
        try:
            connection = Feishu(app, feishu_cfg)
            result = connection.prepare()
        except IntegrationError as exc:
            raise HTTPException(409, str(exc)) from None
        except Exception:
            raise HTTPException(409, '飞书连接或字段映射无效，请核对系统设置') from None
        finally:
            if connection:
                connection.http.close()
        db.connection().exec_driver_sql('BEGIN IMMEDIATE')
        audit(db, user, '准备飞书同步字段（保留原字段和公式）')
        return result

    @app.post('/api/integrations/feishu/library/prepare')
    def prepare_library(user=Depends(current), db=Depends(get_db)):
        from .feishu_library import schema as library_schema
        admin_only(user)
        feishu_cfg = settings(db, 'feishu')
        db.rollback()
        connection=None
        try:
            connection=Feishu(app, feishu_cfg)
            connection.prepare()
            result=library_schema(connection,prepare=True)
        except IntegrationError as exc:
            raise HTTPException(409,str(exc)) from None
        except Exception:
            raise HTTPException(409,'飞书材料表结构读取失败，请核对模板与字段配置') from None
        finally:
            if connection:
                connection.http.close()
        db.connection().exec_driver_sql('BEGIN IMMEDIATE')
        audit(db,user,'准备飞书材料表（知识库、写手SKILL、改写任务、IP账号）')
        return result

    @app.post('/api/integrations/feishu/preview')
    def preview(data: SyncInput, user=Depends(current), db=Depends(get_db)):
        from .feishu import KINDS, sync_rows
        if data.all_scopes or data.include_library:
            admin_only(user)
        if data.ip_id:
            require_ip(db, user, data.ip_id)
        run={'ip_id':data.ip_id,'owner_id':user.id,'options':{'all_scopes':data.all_scopes,'writable_scopes':data.writable_scopes}}
        counts={name:len(sync_rows(db,kind,run)) for name,kind in KINDS.items()}
        unmapped={kind:len(sync_rows(db,kind,run)) for kind in ('knowledge','writers','drafts')}
        from .feishu_library import counts as library_counts
        library=library_counts(db,run) if data.include_library else None
        return {'counts':counts,'unmapped_counts':unmapped,'library_counts':library,
                'notice':('全部材料同步包含知识库、8个系统写手、专属写手、稿件和IP账号。' if data.include_library else '三表同步包括博主、作品、平台原始评论。其他材料可由管理员使用全部材料同步。')}

    @app.post('/api/integrations/feishu/sync')
    def sync(data: SyncInput, user=Depends(current), db=Depends(get_db)):
        if data.all_scopes or data.include_library:
            admin_only(user)
        if data.ip_id:
            require_ip(db, user, data.ip_id)
        cfg = settings(db, 'feishu')
        if not cfg.get('enabled') or (cfg.get('auth_mode') != 'cli' and (not cfg.get('app_id') or not cfg.get('app_secret_encrypted'))):
            raise HTTPException(409, '请管理员配置并启用飞书同步')
        return enqueue(db, user, data.ip_id, 'feishu_sync', {'all_scopes':data.all_scopes,'writable_scopes':data.writable_scopes,'include_library':data.include_library})
