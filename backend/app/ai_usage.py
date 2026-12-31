"""Admin-only AI consumption panel: static inventory of every AI-consuming feature + live telemetry aggregation.

Telemetry source: credits_meta.db `external_op_records` (one business operation) and `external_sub_calls`
(each provider/model request with tokens). Every AI call site in the system reports through
`credits.ai_gateway` (fail-open), so this panel reflects real consumption per feature and per model.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import Depends, HTTPException, Query
from sqlalchemy import select

from .db import Record
from .security import admin_only

# Providers that represent real AI model consumption (others are data/collection APIs).
AI_PROVIDERS = {'apikey_fan_text', 'apikey_fan_image', 'cloud_asr', 'minimax_tts', 'chanjing', 'local_whisper'}

PROVIDER_LABELS = {
    'apikey_fan_text': '文本大模型',
    'apikey_fan_image': '生图模型',
    'cloud_asr': '云端语音识别',
    'local_whisper': '本机 Whisper',
    'minimax_tts': 'MiniMax 语音合成',
    'chanjing': '禅境数字人 / 音频',
    'web_images': '联网图库',
    'tikhub': 'TikHub 采集',
    'justoneapi': 'JustOneAPI 采集',
    'wechat_official': '微信公众号官方接口',
    'feishu': '飞书',
}

# model_section -> label (matches 系统设置 › AI 模型 分类)
MODEL_SECTIONS = {
    'model': '通用模型',
    'copywriting': '文案转写模型',
    'copywriting_stage2': '文案脱稿成文模型（混搭第二段）',
    'vision': '视觉识别模型',
    'image_generation': '封面生图模型',
    'minimax_tts': 'MiniMax 配音',
    'chanjing': '禅境数字人 / 禅境音频',
    'whisper': 'Whisper 语音转写（本机/线上统一）',
}

# Complete inventory of AI-consuming features in the system.
AI_FEATURE_CATALOG: list[dict[str, Any]] = [
    # ── 素材与研究 ──
    {'id': 'material_collect', 'module': '选题库 · 素材采集', 'feature': '关键词采集爆款素材（人设 AI 过滤）',
     'action_keys': ['biz_material_collect'], 'sections': ['model'], 'billing': 'B01 素材采集', 'trigger': '手动 / 定时采集'},
    {'id': 'persona_calibrate', 'module': '选题库 · 搜索', 'feature': '按关键词联想校准搜索词',
     'action_keys': ['non_billable_persona_calibrate'], 'sections': ['model'], 'billing': '收费外', 'trigger': '手动点击'},
    {'id': 'topic_keywords', 'module': '线索 · 评论', 'feature': '评论提炼搜词',
     'action_keys': ['non_billable_topic_keywords'], 'sections': ['model'], 'billing': '收费外', 'trigger': '手动点击'},
    {'id': 'link_import', 'module': '选题库 · 链接导入', 'feature': '链接导入素材智能解析',
     'action_keys': ['non_billable_link_import'], 'sections': ['model'], 'billing': '收费外', 'trigger': '手动导入'},
    {'id': 'transcript', 'module': '选题库 · 逐字稿', 'feature': '视频逐字稿提取 / 图片 OCR',
     'action_keys': ['biz_transcript_extract'], 'sections': ['whisper', 'vision'], 'billing': 'B02 文案转写', 'trigger': '自动入队 / 手动提取'},
    {'id': 'transcript_proofread', 'module': '选题库 · 逐字稿', 'feature': '逐字稿错别字纠错',
     'action_keys': ['non_billable_transcript_proofread'], 'sections': ['copywriting'], 'billing': '收费外', 'trigger': '提取后自动'},
    {'id': 'lead_review', 'module': '线索池', 'feature': '线索批量 AI 语义复判',
     'action_keys': ['biz_ai_lead_review'], 'sections': ['model'], 'billing': 'B05 线索复判', 'trigger': '手动批量'},
    # ── 内容生产 ──
    {'id': 'copywriting', 'module': '内容创作 · 写手', 'feature': '调用写手 / 通用母稿 / 二创改编 / 一稿多发（混搭两段：拆骨架 + 脱稿成文 + 去 AI 味）',
     'action_keys': ['biz_ai_copywriting'], 'sections': ['copywriting', 'copywriting_stage2', 'model'], 'billing': 'B03 AI 文案', 'trigger': '手动生成'},
    {'id': 'review_fix', 'module': '审稿', 'feature': 'AI 审稿一键改稿建议',
     'action_keys': ['biz_ai_review_fix'], 'sections': ['model'], 'billing': 'B04 审稿改稿', 'trigger': '手动点击'},
    {'id': 'rule_extract', 'module': '规则管理 · 写手', 'feature': '老板说明书 / 写手规则提炼、范文学习、写作进化',
     'action_keys': ['non_billable_rule_extract'], 'sections': ['model'], 'billing': '收费外', 'trigger': '手动 / 学习进化'},
    {'id': 'career_growth', 'module': '老板档案', 'feature': '职业资历成长分析',
     'action_keys': ['non_billable_career_growth_analyze'], 'sections': ['model'], 'billing': '收费外', 'trigger': '自动评估'},
    # ── 媒体制作 ──
    {'id': 'video_generate', 'module': '待发布任务 · 短视频', 'feature': '短视频生成（AI 导演分镜 + 配音 + 像素 Jaycen / 蓝书 / 平涂矢量 / 思维导图渲染）',
     'action_keys': ['biz_video_generate'], 'sections': ['model', 'minimax_tts', 'chanjing', 'whisper'], 'billing': 'B07 短视频', 'trigger': '手动生成'},
    {'id': 'digital_human', 'module': '待发布任务 · 数字人', 'feature': '禅境数字人口播视频 / 禅境音频合成',
     'action_keys': ['biz_digital_human_video'], 'sections': ['chanjing'], 'billing': 'B08 数字人', 'trigger': '手动生成'},
    {'id': 'image_generate', 'module': '待发布任务 · 图文贴 / 封面', 'feature': '宝玉图文工坊完全体（baoyu-xhs-images / infographic / cover-image）与短视频/朋友圈封面生图',
     'action_keys': ['biz_ai_image_generate'], 'sections': ['image_generation', 'copywriting'], 'billing': 'B06 封面配图', 'trigger': '手动 / 视频任务附带'},
    {'id': 'web_images', 'module': '图文贴 · 配图', 'feature': '联网搜图与配图匹配',
     'action_keys': ['non_billable_web_images'], 'sections': ['model'], 'billing': '收费外', 'trigger': '手动 / 自动配图'},
    {'id': 'wechat_layout', 'module': '公众号 · 42-魔方完全体', 'feature': '42-魔方排版完全体（爆款骨架抽取 / 风格描述配色 / 逐组件复刻 / 局部修订）',
     'action_keys': ['non_billable_wechat_layout', 'non_billable_kb_images'], 'sections': ['model'], 'billing': '收费外', 'trigger': '手动排版'},
    {'id': 'voice_clone', 'module': '个人配置', 'feature': 'MiniMax 专属声音克隆',
     'action_keys': ['biz_voice_clone'], 'sections': ['minimax_tts'], 'billing': 'B09 声音克隆', 'trigger': '手动上传'},
    {'id': 'local_workshop', 'module': '本机工坊', 'feature': '本机工坊文案增强 / 参考图风格识别',
     'action_keys': ['non_billable_local_workshop', 'non_billable_local_workshop_vision'], 'sections': ['model', 'vision'], 'billing': '收费外', 'trigger': '手动生成'},
    # ── 客户关系 CRM ──
    {'id': 'crm_followup', 'module': 'CRM · 微信同步', 'feature': '聊天记录 insurance-crm-followup v3 跟进总结 / 客户意向研判',
     'action_keys': ['non_billable_crm_ai'], 'sections': ['model'], 'billing': '收费外', 'trigger': 'WorkBuddy 每日导出后自动'},
    {'id': 'crm_vision', 'module': 'CRM · 客户档案', 'feature': '保单 / 体检报告 / 附件图片视觉 OCR',
     'action_keys': ['non_billable_crm_vision'], 'sections': ['vision'], 'billing': '收费外', 'trigger': '附件导入自动'},
    {'id': 'crm_policy', 'module': 'CRM · 保单', 'feature': '保单字段智能识别抽取',
     'action_keys': ['non_billable_crm_policy_extract'], 'sections': ['model'], 'billing': '收费外', 'trigger': '保单上传自动'},
    # ── 运营 / 其他 ──
    {'id': 'ops_wechat', 'module': '运营 · 公众号', 'feature': '公众号草稿 AI 辅助',
     'action_keys': ['non_billable_ops_wechat'], 'sections': ['model'], 'billing': '收费外', 'trigger': '手动'},
    {'id': 'admin_op', 'module': '管理员', 'feature': '管理员测试 / 模型连通性检测',
     'action_keys': ['non_billable_admin_op'], 'sections': ['model'], 'billing': '收费外', 'trigger': '手动'},
]

_KEY_TO_FEATURE = {k: f['id'] for f in AI_FEATURE_CATALOG for k in f['action_keys']}


def _model_settings(db) -> dict[str, dict[str, Any]]:
    row = db.get(Record, 'system-settings') or db.get(Record, 'settings')
    payload = row.payload if row and isinstance(row.payload, dict) else {}
    out: dict[str, dict[str, Any]] = {}
    for sec in ('model', 'copywriting', 'vision', 'image_generation', 'minimax_tts'):
        cfg = payload.get(sec) if isinstance(payload.get(sec), dict) else {}
        out[sec] = {
            'label': MODEL_SECTIONS.get(sec, sec),
            'model': str(cfg.get('model') or ''),
            'enabled': cfg.get('enabled') is not False and bool(cfg.get('model') or cfg.get('base_url')),
        }
    cw = payload.get('copywriting') if isinstance(payload.get('copywriting'), dict) else {}
    out['copywriting_stage2'] = {
        'label': MODEL_SECTIONS['copywriting_stage2'],
        'model': str(cw.get('stage2_model') or ''),
        'enabled': bool(cw.get('enabled') and cw.get('stage2_enabled') and cw.get('stage2_model')),
    }
    out['chanjing'] = {'label': MODEL_SECTIONS['chanjing'], 'model': '禅境开放平台', 'enabled': True}
    out['whisper'] = {'label': MODEL_SECTIONS['whisper'], 'model': 'faster-whisper（本机免费）', 'enabled': True}
    return out


def aggregate_usage(app, db, *, days: int) -> dict[str, Any]:
    from .credits.db import ExternalOpRecord, ExternalSubCall, from_precise

    svc = getattr(app.state, 'credits', None)
    session_factory = getattr(svc, 'CreditsSession', None) or getattr(app.state, 'credits_Session', None)
    if session_factory is None:
        raise HTTPException(503, '消耗统计服务未初始化')

    now_dt = datetime.now(timezone.utc)
    since = (now_dt - timedelta(days=days)).isoformat() if days > 0 else ''

    with session_factory() as cdb:
        op_stmt = select(ExternalOpRecord)
        sc_stmt = select(ExternalSubCall)
        if since:
            op_stmt = op_stmt.where(ExternalOpRecord.started_at >= since)
            sc_stmt = sc_stmt.where(ExternalSubCall.created_at >= since)
        ops = list(cdb.scalars(op_stmt).all())
        subs = list(cdb.scalars(sc_stmt).all())

    op_by_id = {o.id: o for o in ops}
    feat: dict[str, dict[str, Any]] = {}

    def _bucket(fid: str) -> dict[str, Any]:
        return feat.setdefault(fid, {
            'ops': 0, 'succeeded': 0, 'failed': 0, 'billed_credits': 0.0,
            'ai_calls': 0, 'input_tokens': 0, 'output_tokens': 0, 'images': 0,
            'models': {}, 'last_used_at': '', 'users': set(),
        })

    for o in ops:
        fid = _KEY_TO_FEATURE.get(o.action_key, f'other:{o.action_key}')
        b = _bucket(fid)
        b['ops'] += 1
        if o.op_status in ('succeeded', 'partial'):
            b['succeeded'] += 1
        elif o.op_status in ('failed', 'cancelled'):
            b['failed'] += 1
        b['billed_credits'] += from_precise(o.billed_precise or 0)
        b['users'].add(o.user_id)
        if (o.started_at or '') > b['last_used_at']:
            b['last_used_at'] = o.started_at or ''

    model_totals: dict[str, dict[str, Any]] = {}
    daily: dict[str, dict[str, int]] = {}
    for s in subs:
        if s.provider not in AI_PROVIDERS:
            continue
        op = op_by_id.get(s.op_id)
        fid = _KEY_TO_FEATURE.get(op.action_key, f'other:{op.action_key}') if op else 'other:unlinked'
        b = _bucket(fid)
        b['ai_calls'] += 1
        b['input_tokens'] += int(s.input_tokens or 0)
        b['output_tokens'] += int(s.output_tokens or 0)
        if s.unit_type == 'images':
            b['images'] += int(s.units or 0)
        mname = s.model or PROVIDER_LABELS.get(s.provider, s.provider)
        b['models'][mname] = b['models'].get(mname, 0) + 1
        mt = model_totals.setdefault(mname, {
            'model': mname, 'provider': PROVIDER_LABELS.get(s.provider, s.provider),
            'calls': 0, 'input_tokens': 0, 'output_tokens': 0, 'failed_calls': 0,
        })
        mt['calls'] += 1
        mt['input_tokens'] += int(s.input_tokens or 0)
        mt['output_tokens'] += int(s.output_tokens or 0)
        if int(s.http_status or 200) >= 400:
            mt['failed_calls'] += 1
        day = (s.created_at or '')[:10]
        if day:
            d = daily.setdefault(day, {'calls': 0, 'tokens': 0})
            d['calls'] += 1
            d['tokens'] += int(s.input_tokens or 0) + int(s.output_tokens or 0)

    settings_map = _model_settings(db)
    rows: list[dict[str, Any]] = []
    for f in AI_FEATURE_CATALOG:
        b = feat.pop(f['id'], None) or _bucket('__tmp__')
        feat.pop('__tmp__', None)
        rows.append({
            'id': f['id'], 'module': f['module'], 'feature': f['feature'], 'billing': f['billing'],
            'trigger': f['trigger'], 'action_keys': f['action_keys'],
            'configured_models': [
                {'section': sec, 'label': settings_map.get(sec, {}).get('label', MODEL_SECTIONS.get(sec, sec)),
                 'model': settings_map.get(sec, {}).get('model', '')}
                for sec in f['sections']
            ],
            **{k: v for k, v in b.items() if k not in ('users', 'models')},
            'active_users': len(b['users']),
            'models_used': sorted(({'model': k, 'calls': v} for k, v in b['models'].items()), key=lambda x: -x['calls']),
        })
    for fid, b in feat.items():
        if fid == '__tmp__':
            continue
        key = fid.split(':', 1)[1] if ':' in fid else fid
        if b['ai_calls'] == 0:
            continue  # non-AI external ops (pure data APIs) are excluded from this AI panel
        rows.append({
            'id': fid, 'module': '未归类', 'feature': key, 'billing': '-', 'trigger': '-', 'action_keys': [key],
            'configured_models': [],
            **{k: v for k, v in b.items() if k not in ('users', 'models')},
            'active_users': len(b['users']),
            'models_used': sorted(({'model': k, 'calls': v} for k, v in b['models'].items()), key=lambda x: -x['calls']),
        })

    totals = {
        'features': len(AI_FEATURE_CATALOG),
        'active_features': sum(1 for r in rows if r['ops'] or r['ai_calls']),
        'ops': sum(r['ops'] for r in rows),
        'ai_calls': sum(r['ai_calls'] for r in rows),
        'input_tokens': sum(r['input_tokens'] for r in rows),
        'output_tokens': sum(r['output_tokens'] for r in rows),
        'billed_credits': round(sum(r['billed_credits'] for r in rows), 2),
    }
    return {
        'days': days,
        'generated_at': now_dt.isoformat(),
        'totals': totals,
        'model_settings': [{'section': k, **v} for k, v in settings_map.items()],
        'features': rows,
        'models': sorted(model_totals.values(), key=lambda x: -x['calls']),
        'daily': [{'date': k, **v} for k, v in sorted(daily.items())],
    }


def register(app, get_db, current):
    @app.get('/api/admin/ai-usage')
    def admin_ai_usage(days: int = Query(30, ge=0, le=3650), user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        return aggregate_usage(app, db, days=days)
