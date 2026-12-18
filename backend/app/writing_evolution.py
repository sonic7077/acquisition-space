"""Phase-2 (P1 + P2) Writing Evolution Engine:
  - P1-1: Confirmed final draft loop (every approved draft recorded per account & style;
          triggers 1-click preference distillation at >=5 undistilled drafts, zero re-distillation,
          strictly account-isolated, never mutating shared anonymous style packs).
  - P1-2: 38-topic read-only corpus index + authorized corpus upload + on-demand
          anonymized writing-crystal distillation (Step 3.5).
  - P2-1: 16-dimension Style DNA analysis + 6-dimension radar scores + personal custom style packs.
"""
from __future__ import annotations

import collections
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import threading
import time
from typing import Any
import zipfile

from fastapi import Depends, File, Form, HTTPException, UploadFile
import httpx
from pydantic import BaseModel, Field
from sqlalchemy import select

from .db import Record, User, live_record, now, uid
from .integrations.common import config as integration_config
from .integrations import writing_skills as ws

LOG = logging.getLogger(__name__)

FINAL_DRAFT_KIND = 'final_draft_entry'
USER_PREF_KIND = 'user_writing_preference'
DISTILL_BATCH_KIND = 'preference_distill_batch'
CRYSTAL_KIND = 'writing_crystal'
CUSTOM_PACK_KIND = 'custom_style_pack'
WRITER_OVERLAY_KIND = 'writer_personal_evolution'
EVOLVE_HUB_KIND = 'writer_evolve_hub'
EVOLVE_SCHED_KIND = 'writer_evolve_schedule'
_CN_TZ = timezone(timedelta(hours=8))
_EVOLVE_RUN_LOCK = threading.Lock()

EVOLVABLE_WRITERS: tuple[tuple[str, str, str], ...] = (
    ('original-video-writer', '短视频写手', '短视频口播通用'),
    ('viral-rewrite-writer', '爆款复刻写手', '短视频口播通用'),
    ('gzh-writer', '公众号写手', '公众号通用'),
    ('tietu-writer', '图文贴写手', '图文贴通用'),
    ('moments-writer', '朋友圈写手', '朋友圈通用'),
)
EVOLVABLE_WRITER_MAP: dict[str, tuple[str, str]] = {
    skill: (name, skey) for skill, name, skey in EVOLVABLE_WRITERS
}

PREF_DISTILL_THRESHOLD = 5
_CORPUS_SUMMARY_PATH = ws.WAP_SKILL_ROOT / 'assets' / 'corpus_topic_summary.json'

# 38-topic rules from `skills/writing-agent-pro/assets/index_quality.py`
TOPIC_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ('重疾险', ('重疾', '大病', '癌症', '防癌', '重症')),
    ('医疗险', ('医疗险', '高端医疗', '百万医疗', '住院')),
    ('养老年金', ('养老', '年金', '退休', '养老金', '领取')),
    ('增额寿', ('增额', '终身寿', '定额寿')),
    ('分红险', ('分红', '红利', '演示利率')),
    ('储蓄险', ('储蓄', '存钱', '攒钱', '理财险', '固收')),
    ('寿险', ('定期寿', '杠杆寿', '身故')),
    ('意外险', ('意外险', '意外伤害')),
    ('教育金', ('教育金', '孩子', '少儿', '儿童保险', '娃')),
    ('客户案例', ('客户', '签单', '成交', '方案', '投保', '理赔案例')),
    ('咨询费', ('咨询费', '付费咨询', '收咨询')),
    ('活动量', ('活动量', '触达', '拜访', '1000个人')),
    ('保单梳理', ('保单整理', '保单梳理', '保单托管')),
    ('核保', ('核保', '健康告知', '体检')),
    ('理赔', ('理赔', '拒赔', '报案')),
    ('职业方法论', ('卖保险', '做保险', '保险人', '经纪人', '代理人', '行业', '业绩', '同行', '续期')),
    ('自媒体运营', ('公众号', '视频号', '小红书', '直播', '拍视频', '朋友圈', '自媒体', '流量', '粉丝', '账号')),
    ('日更', ('日更', '更新', '暴力更新', '连续', '打卡', '坚持')),
    ('内容方法论', ('写作', '内容', '网感', '风格', '创作', '文案', '钩子', '标题')),
    ('个人品牌', ('个人IP', '个人品牌', '自我介绍', '人设', '定位')),
    ('团队管理', ('团队', '管理', '招募', '组员', '主管', '增员', '私董会')),
    ('财富心理', ('配得感', '不配得', '赚钱羞耻', '金钱观', '金钱', '财富', '心虚', '愧疚')),
    ('知识商品化', ('咨询费', '付费', '知识付费', '会员', '频道', '订阅', '课程')),
    ('职业转型', ('转型', '裸辞', '辞职', '转行', '副业', '自由职业', '不上班', '个人事业')),
    ('小众赛道', ('小众', '蓝海', '细分', '疗愈师', '新职业', '100种职业')),
    ('年龄焦虑', ('30岁', '35岁', '40岁', '中年', '年龄', '老了', '人到中年')),
    ('疗愈', ('疗愈', '心理', '情绪', '能量', '冥想', '正念', '灵数', '家族业力')),
    ('热爱探索', ('热爱', '天赋', '兴趣', '喜欢', '天命', '找到')),
    ('AI反思', ('AI', 'ai', '人工智能', 'GPT', 'skill', 'token', 'Claude', '大模型')),
    ('理财投资', ('理财', '投资', '基金', '定投', '股票', '指数', '股息', '收租', '资产配置')),
    ('极简方案', ('极简', '简单', '1+1', '组合', '下有保底')),
    ('真诚哲学', ('真诚', '坦诚', '懒', '笨办法', '老实')),
    ('长期主义', ('长期', '复利', '坚持', '时间的朋友', '1000次', '质变')),
    ('反权威', ('反权威', '批判', '拆穿', '割韭菜', '套路')),
    ('年度总结', ('2024', '2025', '2026', '年度', '复盘', '总结', '新年', '计划')),
    ('学员故事', ('学员故事', '学员', '行动营', '陪跑')),
    ('建议清单', ('建议', '条建议', '指南', '步骤', '方法')),
    ('趋势预判', ('未来', '趋势', '预判', '5年', '10年', '方向')),
)

_SKILL_DEFAULT_STYLE_KEY = {
    'original-video-writer': '短视频口播通用',
    'viral-rewrite-writer': '短视频口播通用',
    'gzh-writer': '公众号通用',
    'tietu-writer': '图文贴通用',
    'moments-writer': '朋友圈通用',
}

_PII_RE = re.compile(
    r'(?:1[3-9]\d{9}|https?://\S+|wxid_[A-Za-z0-9_-]+|[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}|'
    r'(?:加|联系|扫码|关注)(?:我|微信|V|v|公众号|助理)[^，。！？\n]{0,16})'
)


def classify_corpus_topic(title: str, head_text: str = '') -> str:
    hay = f'{title or ""} {head_text or ""}'
    for topic, kws in TOPIC_RULES:
        if any(kw in hay for kw in kws):
            return topic
    return '未分类'


def _resolve_llm_config(app) -> dict[str, str] | None:
    try:
        cfg = integration_config(app, 'model')
        if cfg.get('enabled') and cfg.get('base_url') and cfg.get('model') and cfg.get('api_key_encrypted'):
            key = app.state.secrets.decrypt(cfg['api_key_encrypted'])
            if key:
                return {'base_url': str(cfg['base_url']).strip().rstrip('/'), 'model': str(cfg['model']).strip(), 'api_key': key}
    except Exception:
        pass
    return None


def _try_llm_json(llm_cfg: dict[str, str] | None, system_prompt: str, user_prompt: str, timeout: float = 20.0) -> dict[str, Any] | None:
    if not llm_cfg:
        return None
    endpoint = llm_cfg['base_url'] if llm_cfg['base_url'].endswith('/chat/completions') else llm_cfg['base_url'] + '/chat/completions'
    from .credits import post_chat_completions
    try:
        with httpx.Client(timeout=httpx.Timeout(timeout, connect=5.0), trust_env=False) as client:
            resp = post_chat_completions(
                None,
                base_url=llm_cfg['base_url'],
                api_key=llm_cfg['api_key'],
                model=llm_cfg['model'],
                payload={
                    'model': llm_cfg['model'],
                    'temperature': 0.25,
                    'messages': [
                        {'role': 'system', 'content': system_prompt},
                        {'role': 'user', 'content': user_prompt},
                    ],
                },
                client=client,
                action_key='non_billable_rule_extract',
            )
            if not resp.is_success:
                return None
            raw = resp.json()['choices'][0]['message']['content']
        m = re.search(r'\{[\s\S]*\}', raw or '')
        if not m:
            return None
        parsed = json.loads(m.group(0))
        return parsed if isinstance(parsed, dict) else None
    except Exception as exc:
        LOG.info('Writing evolution LLM call skipped (%s: %s); using deterministic analyzer', type(exc).__name__, exc)
        return None


# ---------------------------------------------------------------------------
# P1-1: Confirmed Final Draft Loop & 5-Draft Auto Preference Distillation
# ---------------------------------------------------------------------------

def _resolve_draft_style_key(payload: dict[str, Any]) -> str:
    ws_cfg = payload.get('writing_strategy') or {}
    pri = ((ws_cfg.get('style_pack') or {}).get('primary_style') or '').strip()
    if pri:
        return pri
    skill = str(payload.get('skill') or 'original-video-writer')
    return _SKILL_DEFAULT_STYLE_KEY.get(skill, '通用文风')


def _extract_initial_body(payload: dict[str, Any]) -> str:
    final_body = str(payload.get('body') or '')
    for entry in (payload.get('history') or []):
        if isinstance(entry, dict) and entry.get('body') and entry['body'] != final_body:
            return str(entry['body'])
    return ''


def record_approved_final_draft(db, user: User, draft_row: Record) -> dict[str, Any]:
    """Idempotently record an approved draft into the user's isolated confirmed-final-draft pool."""
    p = draft_row.payload or {}
    skill = str(p.get('skill') or '')
    if skill in ('customer-needs-miner', 'ip-writer-skill-builder', 'writer-self-evolve'):
        return {'recorded': False, 'reason': 'assistant_skill'}
    ver = int(p.get('approved_version') or p.get('version') or 1)
    style_key = _resolve_draft_style_key(p)

    # Idempotency: skip if already recorded for this (user, draft_id, draft_version)
    existing_rows = list(db.scalars(
        select(Record).where(Record.kind == FINAL_DRAFT_KIND, Record.owner_id == user.id)
    ))
    already = any(
        live_record(r, FINAL_DRAFT_KIND)
        and (r.payload or {}).get('draft_id') == draft_row.id
        and int((r.payload or {}).get('draft_version') or 0) == ver
        for r in existing_rows
    )
    if not already:
        entry = Record(
            id=uid(),
            kind=FINAL_DRAFT_KIND,
            ip_id=draft_row.ip_id,
            owner_id=user.id,
            payload={
                'draft_id': draft_row.id,
                'draft_version': ver,
                'title': str(p.get('title') or '')[:120],
                'body': str(p.get('body') or '')[:12000],
                'original_body': _extract_initial_body(p)[:12000],
                'skill': skill,
                'style_key': style_key,
                'secondary_style': ((p.get('writing_strategy') or {}).get('style_pack') or {}).get('secondary_style') or '',
                'distilled': False,
                'batch_id': None,
                'approved_at': p.get('approved_at') or now(),
            },
        )
        db.add(entry)
        db.flush()
        existing_rows.append(entry)

    undistilled = sum(
        1 for r in existing_rows
        if live_record(r, FINAL_DRAFT_KIND)
        and (r.payload or {}).get('style_key') == style_key
        and not (r.payload or {}).get('distilled')
    )
    return {
        'recorded': not already,
        'style_key': style_key,
        'undistilled_count': undistilled,
        'threshold': PREF_DISTILL_THRESHOLD,
        'distill_ready': undistilled >= PREF_DISTILL_THRESHOLD,
    }


def _split_cn_sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r'[。！？!?\n]+', text or '') if len(s.strip()) >= 3]


def _deterministic_distill_preferences(style_key: str, entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Deterministic stylistic & edit-diff distiller when LLM is unavailable."""
    bodies = [str(e.get('body') or '') for e in entries]
    all_sents: list[str] = []
    openings: list[str] = []
    genres: collections.Counter[str] = collections.Counter()
    removed_terms: collections.Counter[str] = collections.Counter()
    kept_patterns: list[str] = []

    for e in entries:
        b = str(e.get('body') or '')
        orig = str(e.get('original_body') or '')
        sents = _split_cn_sentences(b)
        all_sents.extend(sents)
        if sents:
            openings.append(sents[0][:24])
        genres[str(e.get('skill') or 'general')] += 1
        if orig and orig != b:
            for probe in ('底层逻辑', '赋能', '抓手', '拉满', '稳稳地', '核保', '一定赔', '欢迎咨询', '限时优惠', '——', '；'):
                if probe in orig and probe not in b:
                    removed_terms[probe] += 1

    avg_len = round(sum(len(s) for s in all_sents) / max(1, len(all_sents)), 1)
    short_ratio = round(sum(1 for s in all_sents if len(s) <= 20) / max(1, len(all_sents)) * 100)
    second_person = sum(b.count('你') for b in bodies)
    first_person = sum(b.count('我') for b in bodies)
    has_disclaimer = sum(1 for b in bodies if any(k in b for k in ('为准', '条款', '实际', '健康状况')))

    stable: list[str] = [
        f'平均句长约 {avg_len} 字（短句占比 {short_ratio}%），整体偏向{"利落短句节奏" if short_ratio >= 55 else "稳健说明节奏"}。',
        f'人称倾向：{"第二人称对话感强（贴近读者提问）" if second_person >= first_person else "第一人称顾问视角（强调亲历与陪伴）"}。',
    ]
    if has_disclaimer >= max(1, len(entries) // 2):
        stable.append('收尾习惯补充合规边界提醒（如“具体以条款/实际情况为准”），不作绝对化承诺。')

    if openings:
        kept_patterns.append(f'常用开场节奏示例：{" / ".join(openings[:3])}')
    if any(re.search(r'第[一二三四]|1[、.]', b) for b in bodies):
        kept_patterns.append('偏好用序号或分点把关键限制/步骤拆清，降低阅读门槛。')
    if any(re.search(r'\d+(?:\.\d+)?\s*(?:%|万|元|年)', b) for b in bodies):
        kept_patterns.append('习惯用具体数字/保额/比例锚定结论，先算清楚再给判断。')

    removed_list = [f'改稿中高频删去「{term}」（{cnt} 次）' for term, cnt in removed_terms.most_common(5)]
    if not removed_list:
        removed_list = ['避免空泛营销套词与冗长铺垫，保留平实具体的业务判断。']

    forbidden = [
        '禁用硬推销 CTA（如“快来找我买/限时优惠/马上停售”）',
        '不承诺收益、不承诺必赔或必过审核',
    ]
    if removed_terms:
        forbidden.append('慎用/禁用历史删改词：' + '、'.join(t for t, _ in removed_terms.most_common(4)))

    skill_names = {
        'original-video-writer': '短视频口播',
        'viral-rewrite-writer': '复刻口播',
        'gzh-writer': '公众号长文',
        'tietu-writer': '图文贴',
        'moments-writer': '朋友圈',
    }
    by_genre = {
        skill_names.get(sk, sk): [f'已沉淀 {cnt} 篇定稿样本，沿用当前句长与边界表达习惯。']
        for sk, cnt in genres.items()
    }

    return {
        'stable_preferences': stable,
        'kept_expressions': kept_patterns or ['偏好直接切入具体场景与明确边界判断。'],
        'removed_or_softened': removed_list,
        'forbidden_or_caution': forbidden,
        'by_genre': by_genre,
        'ai_distilled': False,
    }


def _merge_unique_list(old: list[str], new: list[str], limit: int = 12) -> list[str]:
    out: list[str] = []
    for item in [*(new or []), *(old or [])]:
        s = str(item or '').strip()
        if s and s not in out:
            out.append(s)
        if len(out) >= limit:
            break
    return out


def distill_user_preferences(
    app,
    db,
    user: User,
    *,
    style_key: str,
    max_drafts: int = 8,
    force: bool = False,
) -> dict[str, Any]:
    """Distill 5-8 undistilled confirmed final drafts into the user's isolated preference record."""
    clean_style = (style_key or '').strip()
    if not clean_style:
        raise HTTPException(422, '请指定要蒸馏的主风格')

    candidates = [
        r for r in db.scalars(
            select(Record)
            .where(Record.kind == FINAL_DRAFT_KIND, Record.owner_id == user.id)
            .order_by(Record.created_at.asc(), Record.id.asc())
        )
        if live_record(r, FINAL_DRAFT_KIND)
        and (r.payload or {}).get('style_key') == clean_style
        and not (r.payload or {}).get('distilled')
    ]
    if not candidates:
        raise HTTPException(422, f'风格「{clean_style}」下暂无未蒸馏的已批准定稿')
    if len(candidates) < PREF_DISTILL_THRESHOLD and not force:
        raise HTTPException(
            422,
            f'风格「{clean_style}」当前仅有 {len(candidates)} 篇未蒸馏定稿，默认满 {PREF_DISTILL_THRESHOLD} 篇触发蒸馏（如需提前蒸馏请勾选立即蒸馏）。',
        )

    picked = candidates[:max(1, min(8, int(max_drafts)))]
    entries = [r.payload or {} for r in picked]

    llm_cfg = _resolve_llm_config(app)
    distilled: dict[str, Any] | None = None
    if llm_cfg:
        sample_block = '\n\n'.join(
            f'=== 定稿 {i}（{e.get("skill")} · {e.get("title")}）===\n'
            + (f'[改前初稿摘录]\n{str(e.get("original_body") or "")[:500]}\n' if e.get('original_body') else '')
            + f'[最终定稿]\n{str(e.get("body") or "")[:900]}'
            for i, e in enumerate(entries, start=1)
        )
        llm_res = _try_llm_json(
            llm_cfg,
            '你是 writing-agent-pro 个人偏好蒸馏专家。请只提炼这位作者自己的写作习惯，不要修改公共风格包。返回严格 JSON。',
            f'风格：{clean_style}，本次定稿篇数：{len(entries)}。\n{sample_block}\n\n'
            '请输出 JSON：{"stable_preferences": ["..."], "kept_expressions": ["..."], "removed_or_softened": ["..."], "forbidden_or_caution": ["..."], "by_genre": {"文体名": ["..."]}}',
        )
        if llm_res and isinstance(llm_res.get('stable_preferences'), list):
            distilled = {**llm_res, 'ai_distilled': True}

    if not distilled:
        distilled = _deterministic_distill_preferences(clean_style, entries)

    ts = now()
    batch_code = f'batch-{datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")}-{clean_style[:12]}'

    # Find or create user's isolated preference record for `clean_style`
    pref_row = next(
        (
            r for r in db.scalars(select(Record).where(Record.kind == USER_PREF_KIND, Record.owner_id == user.id))
            if live_record(r, USER_PREF_KIND) and (r.payload or {}).get('style_key') == clean_style
        ),
        None,
    )
    prev_p = (pref_row.payload or {}) if pref_row else {}
    merged_by_genre = dict(prev_p.get('by_genre') or {})
    for g_name, g_rules in (distilled.get('by_genre') or {}).items():
        if isinstance(g_rules, list):
            merged_by_genre[g_name] = _merge_unique_list(merged_by_genre.get(g_name, []), g_rules, 6)

    new_pref_payload = {
        'style_key': clean_style,
        'stable_preferences': _merge_unique_list(prev_p.get('stable_preferences', []), distilled.get('stable_preferences', []), 10),
        'kept_expressions': _merge_unique_list(prev_p.get('kept_expressions', []), distilled.get('kept_expressions', []), 10),
        'removed_or_softened': _merge_unique_list(prev_p.get('removed_or_softened', []), distilled.get('removed_or_softened', []), 10),
        'forbidden_or_caution': _merge_unique_list(prev_p.get('forbidden_or_caution', []), distilled.get('forbidden_or_caution', []), 10),
        'by_genre': merged_by_genre,
        'distilled_count': int(prev_p.get('distilled_count') or 0) + len(picked),
        'batch_count': int(prev_p.get('batch_count') or 0) + 1,
        'last_batch_id': batch_code,
        'ai_distilled': bool(distilled.get('ai_distilled')),
        'updated_at': ts,
    }
    if pref_row is None:
        pref_row = Record(id=uid(), kind=USER_PREF_KIND, ip_id=None, owner_id=user.id, payload=new_pref_payload)
        db.add(pref_row)
    else:
        pref_row.payload = new_pref_payload
        pref_row.updated_at = ts

    # Record immutable batch log
    batch_row = Record(
        id=uid(),
        kind=DISTILL_BATCH_KIND,
        ip_id=None,
        owner_id=user.id,
        payload={
            'batch_code': batch_code,
            'style_key': clean_style,
            'draft_count': len(picked),
            'draft_ids': [str((r.payload or {}).get('draft_id') or r.id) for r in picked],
            'draft_titles': [str((r.payload or {}).get('title') or '') for r in picked],
            'ai_distilled': bool(distilled.get('ai_distilled')),
            'created_at': ts,
        },
    )
    db.add(batch_row)

    # Mark source entries as distilled (never re-distilled!)
    for r in picked:
        r.payload = {**(r.payload or {}), 'distilled': True, 'batch_id': batch_code, 'distilled_at': ts}
        r.updated_at = ts

    evolve_sync = sync_distillation_to_writer_evolve(
        db,
        user,
        style_key=clean_style,
        pref_payload=new_pref_payload,
        batch_payload=batch_row.payload or {},
        entries=entries,
    )

    db.add(Record(
        kind='audit',
        owner_id=user.id,
        payload={
            'actor': user.name or user.username,
            'action': f'蒸馏「{clean_style}」个人写作偏好并同步至写手进化 Skill（{len(picked)} 篇定稿 · {batch_code}）',
            'object_id': pref_row.id,
        },
    ))
    db.commit()
    return {
        'batch': {'id': batch_row.id, **(batch_row.payload or {})},
        'preference': {'id': pref_row.id, **(pref_row.payload or {})},
        'evolve_sync': evolve_sync,
    }


def get_preferences_overview(db, user: User) -> dict[str, Any]:
    """Return strictly user-isolated final-draft counts, personal preferences, and batch logs."""
    entries = [
        r for r in db.scalars(
            select(Record).where(Record.kind == FINAL_DRAFT_KIND, Record.owner_id == user.id)
            .order_by(Record.created_at.desc())
        )
        if live_record(r, FINAL_DRAFT_KIND)
    ]
    prefs = [
        {'id': r.id, **(r.payload or {})}
        for r in db.scalars(
            select(Record).where(Record.kind == USER_PREF_KIND, Record.owner_id == user.id)
            .order_by(Record.updated_at.desc())
        )
        if live_record(r, USER_PREF_KIND)
    ]
    batches = [
        {'id': r.id, **(r.payload or {})}
        for r in db.scalars(
            select(Record).where(Record.kind == DISTILL_BATCH_KIND, Record.owner_id == user.id)
            .order_by(Record.created_at.desc())
        )
        if live_record(r, DISTILL_BATCH_KIND)
    ][:15]

    pref_by_style = {p['style_key']: p for p in prefs if p.get('style_key')}
    buckets: dict[str, dict[str, Any]] = {}
    for r in entries:
        p = r.payload or {}
        sk = str(p.get('style_key') or '通用文风')
        b = buckets.setdefault(sk, {'style_key': sk, 'undistilled_count': 0, 'distilled_count': 0, 'total_count': 0, 'recent_titles': []})
        b['total_count'] += 1
        if p.get('distilled'):
            b['distilled_count'] += 1
        else:
            b['undistilled_count'] += 1
            if len(b['recent_titles']) < 5:
                b['recent_titles'].append(str(p.get('title') or '未命名定稿'))

    for sk in pref_by_style:
        buckets.setdefault(sk, {'style_key': sk, 'undistilled_count': 0, 'distilled_count': 0, 'total_count': 0, 'recent_titles': []})

    styles = []
    for sk, b in buckets.items():
        b['ready'] = b['undistilled_count'] >= PREF_DISTILL_THRESHOLD
        b['has_preference'] = sk in pref_by_style
        styles.append(b)
    styles.sort(key=lambda x: (not x['ready'], -x['undistilled_count'], -x['total_count']))

    return {
        'threshold': PREF_DISTILL_THRESHOLD,
        'total_final_drafts': len(entries),
        'ready_styles': [s['style_key'] for s in styles if s['ready']],
        'styles': styles,
        'preferences': prefs,
        'batches': batches,
    }


def _writer_overlay_record_id(user_id: str, skill: str) -> str:
    return f'writer-evo-{user_id}-{skill}'


def _serialize_writer_overlay(skill: str, payload: dict[str, Any] | None, *, available_style_keys: list[str] | None = None) -> dict[str, Any]:
    name, default_key = EVOLVABLE_WRITER_MAP.get(skill, (skill, ''))
    spec = ws.WRITER_SKILL_SPECS.get(skill, {})
    p = payload if isinstance(payload, dict) else {}
    history = p.get('history') if isinstance(p.get('history'), list) else []
    return {
        'skill': skill,
        'writer_name': name,
        'default_style_key': default_key,
        'core_engine': spec.get('engine', ''),
        'core_engine_label': spec.get('engine_label', ''),
        'version': int(p.get('version') or 0),
        'adopted_count': int(p.get('adopted_count') or 0),
        'adopted_style_keys': list(p.get('adopted_style_keys') or []),
        'default_style_pack': str(p.get('default_style_pack') or '').strip(),
        'stable_preferences': list(p.get('stable_preferences') or []),
        'kept_expressions': list(p.get('kept_expressions') or []),
        'removed_or_softened': list(p.get('removed_or_softened') or []),
        'forbidden_or_caution': list(p.get('forbidden_or_caution') or []),
        'writing_norms': list(p.get('writing_norms') or []),
        'structure_rules': list(p.get('structure_rules') or []),
        'evolved_by_skill': bool(p.get('evolved_by_skill')),
        'last_evolved_at': p.get('last_evolved_at'),
        'evolve_summary': str(p.get('evolve_summary') or ''),
        'history_count': len(history),
        'can_rollback': len(history) > 0,
        'updated_at': p.get('updated_at'),
        'available_style_keys': list(available_style_keys or []),
    }


def get_user_writer_overlay(db, user: User | None, skill: str) -> dict[str, Any] | None:
    if not user or skill not in EVOLVABLE_WRITER_MAP:
        return None
    row = db.get(Record, _writer_overlay_record_id(user.id, skill))
    if not live_record(row, WRITER_OVERLAY_KIND) or row.owner_id != user.id:
        return None
    return _serialize_writer_overlay(skill, row.payload or {})


def list_user_writer_overlays(db, user: User) -> list[dict[str, Any]]:
    pref_keys = [
        str((r.payload or {}).get('style_key') or '')
        for r in db.scalars(select(Record).where(Record.kind == USER_PREF_KIND, Record.owner_id == user.id))
        if live_record(r, USER_PREF_KIND) and (r.payload or {}).get('style_key')
    ]
    out: list[dict[str, Any]] = []
    for skill, _, default_key in EVOLVABLE_WRITERS:
        row = db.get(Record, _writer_overlay_record_id(user.id, skill))
        payload = (row.payload or {}) if (live_record(row, WRITER_OVERLAY_KIND) and row.owner_id == user.id) else None
        matching = [k for k in pref_keys if k == default_key] + [k for k in pref_keys if k != default_key]
        out.append(_serialize_writer_overlay(skill, payload, available_style_keys=matching))
    return out


def _snapshot_overlay(p: dict[str, Any]) -> dict[str, Any]:
    return {
        'version': int(p.get('version') or 0),
        'adopted_count': int(p.get('adopted_count') or 0),
        'adopted_style_keys': list(p.get('adopted_style_keys') or []),
        'default_style_pack': str(p.get('default_style_pack') or ''),
        'stable_preferences': list(p.get('stable_preferences') or []),
        'kept_expressions': list(p.get('kept_expressions') or []),
        'removed_or_softened': list(p.get('removed_or_softened') or []),
        'forbidden_or_caution': list(p.get('forbidden_or_caution') or []),
        'writing_norms': list(p.get('writing_norms') or []),
        'structure_rules': list(p.get('structure_rules') or []),
        'evolved_by_skill': bool(p.get('evolved_by_skill')),
        'last_evolved_at': p.get('last_evolved_at'),
        'evolve_summary': str(p.get('evolve_summary') or ''),
        'saved_at': p.get('updated_at') or now(),
    }


def adopt_preference_into_writer(
    db,
    user: User,
    *,
    skill: str,
    style_key: str | None = None,
    default_style_pack: str | None = None,
) -> dict[str, Any]:
    if skill not in EVOLVABLE_WRITER_MAP:
        raise HTTPException(422, f'不支持的默认写手能力：{skill}')
    writer_name, default_key = EVOLVABLE_WRITER_MAP[skill]
    target_key = (style_key or '').strip() or default_key

    pref_row = next(
        (
            r for r in db.scalars(select(Record).where(Record.kind == USER_PREF_KIND, Record.owner_id == user.id))
            if live_record(r, USER_PREF_KIND) and (r.payload or {}).get('style_key') == target_key
        ),
        None,
    )
    if pref_row is None:
        raise HTTPException(404, f'当前账号尚未蒸馏「{target_key}」的个人偏好，请先点击一键蒸馏')
    pp = pref_row.payload or {}

    rec_id = _writer_overlay_record_id(user.id, skill)
    row = db.get(Record, rec_id)
    prev = dict(row.payload or {}) if (live_record(row, WRITER_OVERLAY_KIND) and row.owner_id == user.id) else {}
    history = list(prev.get('history') or []) if isinstance(prev.get('history'), list) else []
    if prev.get('version'):
        history.append(_snapshot_overlay(prev))
        history = history[-8:]

    ts = now()
    next_ver = int(prev.get('version') or 0) + 1
    adopted_keys = _merge_unique_list(prev.get('adopted_style_keys', []), [target_key], 12)
    merged: dict[str, Any] = {
        'skill': skill,
        'version': next_ver,
        'adopted_count': max(int(prev.get('adopted_count') or 0), int(pp.get('distilled_count') or 0)),
        'adopted_style_keys': adopted_keys,
        'default_style_pack': (
            str(default_style_pack).strip()
            if default_style_pack is not None
            else str(prev.get('default_style_pack') or '')
        ),
        'stable_preferences': _merge_unique_list(prev.get('stable_preferences', []), pp.get('stable_preferences', []), 12),
        'kept_expressions': _merge_unique_list(prev.get('kept_expressions', []), pp.get('kept_expressions', []), 12),
        'removed_or_softened': _merge_unique_list(prev.get('removed_or_softened', []), pp.get('removed_or_softened', []), 12),
        'forbidden_or_caution': _merge_unique_list(prev.get('forbidden_or_caution', []), pp.get('forbidden_or_caution', []), 12),
        'writing_norms': list(prev.get('writing_norms') or []),
        'structure_rules': list(prev.get('structure_rules') or []),
        'evolved_by_skill': bool(prev.get('evolved_by_skill')),
        'last_evolved_at': prev.get('last_evolved_at'),
        'evolve_summary': str(prev.get('evolve_summary') or ''),
        'history': history,
        'updated_at': ts,
    }
    if row and row.owner_id == user.id:
        row.payload = merged
        row.updated_at = ts
    else:
        db.add(Record(id=rec_id, kind=WRITER_OVERLAY_KIND, ip_id=None, owner_id=user.id, payload=merged))
    db.add(Record(
        kind='audit',
        owner_id=user.id,
        payload={
            'actor': user.name or user.username,
            'action': f'默认写手「{writer_name}」采纳个人偏好「{target_key}」进化至 v{next_ver}',
            'object_id': rec_id,
        },
    ))
    db.commit()
    return _serialize_writer_overlay(skill, merged)


def update_user_writer_overlay(db, user: User, *, skill: str, data: dict[str, Any]) -> dict[str, Any]:
    if skill not in EVOLVABLE_WRITER_MAP:
        raise HTTPException(422, f'不支持的默认写手能力：{skill}')
    writer_name, _ = EVOLVABLE_WRITER_MAP[skill]
    rec_id = _writer_overlay_record_id(user.id, skill)
    row = db.get(Record, rec_id)
    prev = dict(row.payload or {}) if (live_record(row, WRITER_OVERLAY_KIND) and row.owner_id == user.id) else {}
    history = list(prev.get('history') or []) if isinstance(prev.get('history'), list) else []
    if prev.get('version'):
        history.append(_snapshot_overlay(prev))
        history = history[-8:]

    # Validate optional default_style_pack if non-empty
    next_pack = str(prev.get('default_style_pack') or '')
    if 'default_style_pack' in data:
        cand = str(data.get('default_style_pack') or '').strip()
        if cand:
            custom_names = {str(p['name']) for p in list_user_custom_style_packs(db, user) if p.get('name')}
            builtin_names = {p['id'] for p in ws.load_style_packs()}
            if cand not in custom_names and cand not in builtin_names:
                raise HTTPException(422, f'风格包「{cand}」不存在或不属于当前账号')
        next_pack = cand

    def _clean_list(key: str) -> list[str]:
        if key not in data:
            return list(prev.get(key) or [])
        raw = data.get(key)
        if not isinstance(raw, list):
            raise HTTPException(422, f'字段 {key} 必须为列表')
        return _merge_unique_list([], [str(x).strip()[:160] for x in raw if str(x).strip()], 12)

    ts = now()
    next_ver = int(prev.get('version') or 0) + 1
    merged: dict[str, Any] = {
        'skill': skill,
        'version': next_ver,
        'adopted_count': int(prev.get('adopted_count') or 0),
        'adopted_style_keys': list(prev.get('adopted_style_keys') or []),
        'default_style_pack': next_pack,
        'stable_preferences': _clean_list('stable_preferences'),
        'kept_expressions': _clean_list('kept_expressions'),
        'removed_or_softened': _clean_list('removed_or_softened'),
        'forbidden_or_caution': _clean_list('forbidden_or_caution'),
        'writing_norms': _clean_list('writing_norms'),
        'structure_rules': _clean_list('structure_rules'),
        'evolved_by_skill': bool(prev.get('evolved_by_skill')),
        'last_evolved_at': prev.get('last_evolved_at'),
        'evolve_summary': str(prev.get('evolve_summary') or ''),
        'history': history,
        'updated_at': ts,
    }
    if row and row.owner_id == user.id:
        row.payload = merged
        row.updated_at = ts
    else:
        db.add(Record(id=rec_id, kind=WRITER_OVERLAY_KIND, ip_id=None, owner_id=user.id, payload=merged))
    db.add(Record(
        kind='audit',
        owner_id=user.id,
        payload={
            'actor': user.name or user.username,
            'action': f'更新默认写手「{writer_name}」个人进化规则至 v{next_ver}',
            'object_id': rec_id,
        },
    ))
    db.commit()
    return _serialize_writer_overlay(skill, merged)


def rollback_user_writer_overlay(db, user: User, *, skill: str) -> dict[str, Any]:
    if skill not in EVOLVABLE_WRITER_MAP:
        raise HTTPException(422, f'不支持的默认写手能力：{skill}')
    writer_name, _ = EVOLVABLE_WRITER_MAP[skill]
    rec_id = _writer_overlay_record_id(user.id, skill)
    row = db.get(Record, rec_id)
    if not live_record(row, WRITER_OVERLAY_KIND) or row.owner_id != user.id:
        raise HTTPException(404, '该写手尚无个人进化记录')
    cur = dict(row.payload or {})
    history = list(cur.get('history') or []) if isinstance(cur.get('history'), list) else []
    if not history:
        raise HTTPException(409, '没有可回滚的历史进化版本')
    prev_snap = history.pop()
    ts = now()
    restored: dict[str, Any] = {
        'skill': skill,
        'version': int(prev_snap.get('version') or 1),
        'adopted_count': int(prev_snap.get('adopted_count') or 0),
        'adopted_style_keys': list(prev_snap.get('adopted_style_keys') or []),
        'default_style_pack': str(prev_snap.get('default_style_pack') or ''),
        'stable_preferences': list(prev_snap.get('stable_preferences') or []),
        'kept_expressions': list(prev_snap.get('kept_expressions') or []),
        'removed_or_softened': list(prev_snap.get('removed_or_softened') or []),
        'forbidden_or_caution': list(prev_snap.get('forbidden_or_caution') or []),
        'writing_norms': list(prev_snap.get('writing_norms') or []),
        'structure_rules': list(prev_snap.get('structure_rules') or []),
        'evolved_by_skill': bool(prev_snap.get('evolved_by_skill')),
        'last_evolved_at': prev_snap.get('last_evolved_at'),
        'evolve_summary': str(prev_snap.get('evolve_summary') or ''),
        'history': history,
        'updated_at': ts,
    }
    row.payload = restored
    row.updated_at = ts
    db.add(Record(
        kind='audit',
        owner_id=user.id,
        payload={
            'actor': user.name or user.username,
            'action': f'默认写手「{writer_name}」个人进化回滚至 v{restored["version"]}',
            'object_id': rec_id,
        },
    ))
    db.commit()
    return _serialize_writer_overlay(skill, restored)


def build_user_preference_prompt_block(db, user: User, *, primary_style: str | None, skill: str) -> tuple[str, list[str]]:
    """Load strictly account-isolated adopted writer evolution rules + distilled preferences into writing prompt."""
    lines: list[str] = []
    used_keys: list[str] = []

    overlay = get_user_writer_overlay(db, user, skill)
    has_overlay_rules = bool(
        overlay
        and any(
            overlay.get(k)
            for k in (
                'stable_preferences',
                'kept_expressions',
                'removed_or_softened',
                'forbidden_or_caution',
                'writing_norms',
                'structure_rules',
            )
        )
    )
    if has_overlay_rules and overlay is not None:
        lines.append(
            f'\n【默认写手个人进化规则（{overlay["writer_name"]} · 个人进化 v{overlay["version"]}，仅当前登录账号生效）】'
        )
        used_keys.append(f'{overlay["writer_name"]}·进化v{overlay["version"]}')
        if overlay.get('writing_norms'):
            lines.append('  写手进化专项规范：' + '；'.join(overlay['writing_norms'][:6]))
        if overlay.get('structure_rules'):
            lines.append('  结构与节奏规范：' + '；'.join(overlay['structure_rules'][:5]))
        if overlay.get('stable_preferences'):
            lines.append('  稳定偏好：' + '；'.join(overlay['stable_preferences'][:5]))
        if overlay.get('kept_expressions'):
            lines.append('  常保留表达：' + '；'.join(overlay['kept_expressions'][:4]))
        if overlay.get('removed_or_softened'):
            lines.append('  常删改/弱化：' + '；'.join(overlay['removed_or_softened'][:4]))
        if overlay.get('forbidden_or_caution'):
            lines.append('  个人禁用/慎用：' + '；'.join(overlay['forbidden_or_caution'][:4]))

    targets = []
    if primary_style:
        targets.append(primary_style.strip())
    fallback_key = _SKILL_DEFAULT_STYLE_KEY.get(skill)
    if fallback_key and fallback_key not in targets:
        targets.append(fallback_key)

    adopted_keys = set((overlay or {}).get('adopted_style_keys') or []) if has_overlay_rules else set()
    matched: list[dict[str, Any]] = []
    for r in db.scalars(select(Record).where(Record.kind == USER_PREF_KIND, Record.owner_id == user.id)):
        if not live_record(r, USER_PREF_KIND):
            continue
        p = r.payload or {}
        sk = p.get('style_key')
        if sk in targets and sk not in adopted_keys:
            matched.append(p)
    if matched:
        lines.append('\n【个人历史定稿蒸馏偏好（仅当前登录账号生效，不改动公共风格包）】')
        for p in matched[:2]:
            sk = str(p.get('style_key') or '')
            used_keys.append(sk)
            lines.append(f'— 偏好来源：{sk}（基于 {p.get("distilled_count", 0)} 篇历史定稿）')
            if p.get('stable_preferences'):
                lines.append('  稳定偏好：' + '；'.join(p['stable_preferences'][:4]))
            if p.get('kept_expressions'):
                lines.append('  常保留表达：' + '；'.join(p['kept_expressions'][:3]))
            if p.get('removed_or_softened'):
                lines.append('  常删改/弱化：' + '；'.join(p['removed_or_softened'][:3]))
            if p.get('forbidden_or_caution'):
                lines.append('  个人禁用/慎用：' + '；'.join(p['forbidden_or_caution'][:3]))

    if not lines:
        return '', []
    return '\n'.join(lines) + '\n', used_keys


# ---------------------------------------------------------------------------
# P1-2: 38-Topic Read-Only Corpus Index + On-Demand Crystal Distillation
# ---------------------------------------------------------------------------

def _corpus_base_dir(app) -> Path:
    env_dir = (os.environ.get('ACQ_WAP_CORPUS_DIR') or '').strip()
    if env_dir:
        p = Path(env_dir)
        if p.exists():
            return p
    d = app.state.data_dir / 'wap-corpus'
    d.mkdir(parents=True, exist_ok=True)
    return d


def _user_corpus_dir(app, user: User, style_pack: str) -> Path:
    safe_pack = re.sub(r'[^\w\u4e00-\u9fa5\-]+', '_', style_pack.strip()) or 'default'
    d = app.state.data_dir / 'wap-corpus' / f'user-{user.id}' / safe_pack
    d.mkdir(parents=True, exist_ok=True)
    return d


def _system_corpus_zip(app) -> Path | None:
    base = _corpus_base_dir(app)
    for cand in (base / 'writing-agent-pro-corpus.zip', app.state.data_dir / 'wap-corpus' / 'writing-agent-pro-corpus.zip'):
        if cand.is_file():
            return cand
    return None


def _fix_zip_name(info: zipfile.ZipInfo) -> str:
    fn = info.filename
    if info.flag_bits & 0x800:
        return fn
    try:
        return fn.encode('cp437').decode('utf-8')
    except Exception:
        return fn


def _sanitize_corpus_text(raw: str) -> str:
    cleaned = _PII_RE.sub('[已脱敏]', raw or '')
    cleaned = re.sub(r'!\[[^\]]*\]\([^)]*\)', '', cleaned)
    cleaned = re.sub(r'<[^>]+>', ' ', cleaned)
    cleaned = re.sub(r'\s+', ' ', cleaned).strip()
    return cleaned


def _iter_available_corpus_articles(app, user: User, style_pack: str, query: str, skip_sources: set[str], limit: int = 3) -> list[dict[str, str]]:
    """Search user's authorized corpus dir first, then read-only system corpus zip/dir."""
    tokens = {t for t in re.findall(r'[\u4e00-\u9fa5]{2,4}|[A-Za-z0-9]{2,}', query or '') if len(t) >= 2}
    q_topic = classify_corpus_topic(query, '')
    scored: list[tuple[int, str, str, str]] = []  # (score, source_key, title, raw_text_or_marker)

    # 1. User-uploaded authorized corpus dir (priority)
    udir = _user_corpus_dir(app, user, style_pack)
    if udir.is_dir():
        for f in sorted(udir.glob('*')):
            if not f.is_file() or f.suffix.lower() not in ('.md', '.txt'):
                continue
            src_key = f'user:{style_pack}/{f.name}'
            if src_key in skip_sources:
                continue
            txt = f.read_text(encoding='utf-8', errors='ignore')[:4000]
            stem = f.stem
            score = sum(3 for t in tokens if t in stem) + sum(1 for t in tokens if t in txt[:1200])
            if q_topic != '未分类' and classify_corpus_topic(stem, txt[:600]) == q_topic:
                score += 5
            scored.append((score + 1, src_key, stem, txt))

    # 2. Read-only system corpus zip (12,170 real insurance/finance articles when staged)
    sys_zip = _system_corpus_zip(app)
    if len(scored) < limit and sys_zip is not None:
        prefix = f'语料库/{style_pack}/'
        title_hits: list[tuple[int, zipfile.ZipInfo, str, str]] = []
        try:
            with zipfile.ZipFile(sys_zip) as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    fn = _fix_zip_name(info)
                    if '__MACOSX' in fn or prefix not in fn:
                        continue
                    fname = fn.rsplit('/', 1)[-1]
                    if not (fname.endswith('.md') or fname.endswith('.txt')):
                        continue
                    src_key = f'system:{style_pack}/{fname}'
                    if src_key in skip_sources:
                        continue
                    stem = fname.rsplit('.', 1)[0]
                    sc = sum(3 for t in tokens if t in stem)
                    if q_topic != '未分类' and classify_corpus_topic(stem, '') == q_topic:
                        sc += 4
                    if sc > 0 or len(title_hits) < 12:
                        title_hits.append((sc, info, src_key, stem))
                title_hits.sort(key=lambda x: x[0], reverse=True)
                for sc, info, src_key, stem in title_hits[:max(limit * 2, 6)]:
                    raw = zf.read(info)[:4500].decode('utf-8', errors='ignore')
                    body_sc = sc + sum(1 for t in tokens if t in raw[:1200])
                    scored.append((body_sc, src_key, stem, raw))
        except Exception as exc:
            LOG.warning('Read-only corpus zip lookup warning: %s', exc)

    scored.sort(key=lambda x: x[0], reverse=True)
    return [
        {'source_key': src_key, 'title': title, 'text': _sanitize_corpus_text(raw)}
        for _sc, src_key, title, raw in scored[:limit]
        if raw.strip()
    ]


def _deterministic_distill_crystal(style_pack: str, topic: str, article: dict[str, str], crystal_seq: int) -> dict[str, Any]:
    """Distill an anonymized abstract structure skeleton (never copying author identity or prose)."""
    text = article['text']
    sents = _split_cn_sentences(text)
    t_label = classify_corpus_topic(article['title'], text[:500])
    topic_tags = list(dict.fromkeys([t for t in (t_label, classify_corpus_topic(topic, '')) if t and t != '未分类'])) or ['通用主题']

    # Classify hook style abstractly
    first = sents[0] if sents else ''
    if '?' in first or '？' in first or '为什么' in first:
        hook_type = '疑问切入'
    elif re.search(r'\d+(?:\.\d+)?(?:%|万|元|岁|年)', first):
        hook_type = '数字锚点'
    elif any(k in first for k in ('不是', '别急', '先不聊', '其实')):
        hook_type = '反共识判断'
    else:
        hook_type = '日常场景代入'

    # Classify progression & closing
    has_list = bool(re.search(r'第[一二三]|1[、.]|①', text))
    progression = '分点拆解事实边界与核心差异' if has_list else '由具体生活处境推进至底层选择逻辑'
    last = sents[-1] if sents else ''
    closing = '落回可执行小动作与边界提醒' if any(k in last for k in ('建议', '先', '可以', '核对', '为准')) else '克制观点收尾，不硬推销'

    templates = [
        f'【开场骨架 · {hook_type}】先抛一个围绕「[核心痛点/常见误区]」的具体处境，不直接推产品。',
        f'【展开骨架】把「[产品/决策对象]」拆成「能解决什么 / 边界在哪里 / 什么人不适合」三段说清。',
        f'【收尾骨架】回到读者当下最担心的那一件事，给出今天可核对的 1–2 个动作，附“具体以条款与实际情况为准”。',
    ]
    md = (
        f'## 结构拆解（脱敏骨架）\n'
        f'- 钩子类型：{hook_type}\n'
        f'- 中段展开：{progression}\n'
        f'- 收尾方式：{closing}\n\n'
        f'## 可复用句式骨架\n'
        + '\n'.join(f'- {t}' for t in templates)
        + f'\n\n## 适用场景\n适合「{style_pack}」围绕「{topic[:30]}（{"/".join(topic_tags)}）」创作时复用结构节奏，禁止照搬原文。'
    )
    return {
        'crystal_id': f'{crystal_seq:03d}',
        'style_pack': style_pack,
        'crystal_type': '原文结构',
        'title': f'{crystal_seq:03d}_{topic_tags[0]}-{hook_type}',
        'topic_tags': topic_tags,
        'hook_type': hook_type,
        'structure_type': f'{hook_type} → {progression} → {closing}',
        'templates': templates,
        'text': md,
        'source_key': article['source_key'],
        'source_hash': hashlib.sha256(article['source_key'].encode('utf-8')).hexdigest()[:16],
    }


def distill_crystals_for_topic(
    app,
    db,
    user: User,
    *,
    style_pack: str,
    topic: str,
    max_sources: int = 2,
) -> dict[str, Any]:
    """Step 3.5 On-Demand Style Crystal Distillation from authorized/read-only corpus."""
    pack = (style_pack or '').strip()
    q = (topic or '').strip()
    if not pack or not q:
        raise HTTPException(422, '请填写目标风格包和补蒸馏主题')

    existing = [
        r for r in db.scalars(select(Record).where(Record.kind == CRYSTAL_KIND, Record.owner_id == user.id))
        if live_record(r, CRYSTAL_KIND) and (r.payload or {}).get('style_pack') == pack
    ]
    skip_sources = {str((r.payload or {}).get('source_key') or '') for r in existing}
    articles = _iter_available_corpus_articles(app, user, pack, q, skip_sources, limit=max(1, min(3, max_sources)))
    if not articles:
        raise HTTPException(
            404,
            f'风格「{pack}」下未找到可补蒸馏的未处理语料。请先上传该风格的授权参考语料（.md/.txt/.zip）或更换主题词。',
        )

    llm_cfg = _resolve_llm_config(app)
    created: list[dict[str, Any]] = []
    seq = len(existing) + 4  # built-in has 001..003

    for art in articles:
        crystal = _deterministic_distill_crystal(pack, q, art, seq)
        if llm_cfg:
            llm_res = _try_llm_json(
                llm_cfg,
                '你是 writing-agent-pro 写法晶体蒸馏专家。严禁保留作者名、品牌词、联系方式或原句，只提炼抽象骨架与带[占位符]的可复用句式模板。输出严格 JSON。',
                f'风格包：{pack}，目标主题：{q}\n脱敏参考语料节选：\n{art["text"][:1800]}\n\n'
                '输出 JSON：{"hook_type": "...", "structure_type": "钩子→展开→收尾", "templates": ["含[占位符]句式1", "句式2", "句式3"], "applicable_scene": "一句话适用场景"}',
                timeout=16.0,
            )
            if llm_res and isinstance(llm_res.get('templates'), list) and llm_res['templates']:
                crystal['hook_type'] = str(llm_res.get('hook_type') or crystal['hook_type'])[:24]
                crystal['structure_type'] = str(llm_res.get('structure_type') or crystal['structure_type'])[:80]
                crystal['templates'] = [str(t)[:120] for t in llm_res['templates'][:4]]
                scene = str(llm_res.get('applicable_scene') or q)[:80]
                crystal['text'] = (
                    f'## 结构拆解（AI 脱敏蒸馏）\n- 钩子类型：{crystal["hook_type"]}\n- 结构骨架：{crystal["structure_type"]}\n\n'
                    f'## 可复用句式骨架\n' + '\n'.join(f'- {t}' for t in crystal['templates'])
                    + f'\n\n## 适用场景\n{scene}'
                )
        row = Record(id=uid(), kind=CRYSTAL_KIND, ip_id=None, owner_id=user.id, payload={**crystal, 'created_at': now()})
        db.add(row)
        db.flush()
        created.append({'id': row.id, **(row.payload or {})})
        seq += 1

    db.add(Record(
        kind='audit',
        owner_id=user.id,
        payload={
            'actor': user.name or user.username,
            'action': f'按主题「{q[:20]}」为「{pack}」补蒸馏 {len(created)} 条脱敏写法晶体',
            'object_id': created[0]['id'],
        },
    ))
    db.commit()
    return {'distilled': len(created), 'items': created}


def load_user_crystals(db, user: User | None, style_pack: str | None = None) -> list[dict[str, str]]:
    if not user:
        return []
    out: list[dict[str, str]] = []
    for r in db.scalars(
        select(Record).where(Record.kind == CRYSTAL_KIND, Record.owner_id == user.id).order_by(Record.created_at.desc())
    ):
        if not live_record(r, CRYSTAL_KIND):
            continue
        p = r.payload or {}
        if style_pack and p.get('style_pack') != style_pack:
            continue
        out.append({
            'id': r.id,
            'title': str(p.get('title') or r.id),
            'topic': str(p.get('topic') or ''),
            'style_pack': str(p.get('style_pack') or ''),
            'text': str(p.get('text') or ''),
        })
    return out


def corpus_index_overview(app, db, user: User) -> dict[str, Any]:
    summary: dict[str, Any] = {'total_articles': 0, 'topic_rule_count': len(TOPIC_RULES), 'topics': [], 'by_style_pack': {}}
    if _CORPUS_SUMMARY_PATH.is_file():
        try:
            summary = json.loads(_CORPUS_SUMMARY_PATH.read_text(encoding='utf-8'))
        except Exception:
            pass

    sys_zip = _system_corpus_zip(app)
    user_crystals = [
        {'id': r.id, **(r.payload or {})}
        for r in db.scalars(
            select(Record).where(Record.kind == CRYSTAL_KIND, Record.owner_id == user.id)
            .order_by(Record.created_at.desc())
        )
        if live_record(r, CRYSTAL_KIND)
    ]
    user_uploads_by_pack: dict[str, int] = {}
    u_root = app.state.data_dir / 'wap-corpus' / f'user-{user.id}'
    if u_root.is_dir():
        for sub in u_root.iterdir():
            if sub.is_dir():
                cnt = sum(1 for f in sub.iterdir() if f.is_file() and f.suffix.lower() in ('.md', '.txt'))
                if cnt:
                    user_uploads_by_pack[sub.name] = cnt

    return {
        'summary': summary,
        'system_corpus_ready': sys_zip is not None,
        'user_uploads_by_pack': user_uploads_by_pack,
        'user_crystals': user_crystals[:50],
        'user_crystal_total': len(user_crystals),
    }


# ---------------------------------------------------------------------------
# P2-1: 16-Dimension Style DNA Analysis + 6-Dimension Radar + Custom Style Packs
# ---------------------------------------------------------------------------

def _clamp_score(v: float) -> int:
    return max(1, min(10, int(round(v))))


def analyze_style_dna(
    app,
    *,
    samples: list[str],
    name: str = '',
    domain: str = '保险与家庭理财',
) -> dict[str, Any]:
    """Run 16-dimension Style DNA analysis (LLM-enriched + exact deterministic linguistic metrics & 6-axis radar)."""
    cleaned = [s.strip() for s in samples if isinstance(s, str) and len(s.strip()) >= 20]
    if not cleaned:
        raise HTTPException(422, '请提供至少 1 段不少于 20 字的样稿文本进行文风 DNA 解析')

    joined = '\n\n'.join(cleaned)
    sents = _split_cn_sentences(joined)
    n_sents = max(1, len(sents))
    total_chars = len(re.sub(r'\s+', '', joined))
    avg_len = round(sum(len(s) for s in sents) / n_sents, 1)
    short_cnt = sum(1 for s in sents if len(s) < 20)
    med_cnt = sum(1 for s in sents if 20 <= len(s) <= 35)
    long_cnt = sum(1 for s in sents if len(s) > 35)
    short_pct = round(short_cnt / n_sents * 100, 1)
    med_pct = round(med_cnt / n_sents * 100, 1)
    long_pct = round(long_cnt / n_sents * 100, 1)

    # Quantitative signals for 6-dimension radar
    num_hits = len(re.findall(r'\d+(?:\.\d+)?\s*(?:%|％|万|元|年|岁|倍|天|个月)', joined))
    excl_hits = joined.count('！') + joined.count('!')
    quest_hits = joined.count('？') + joined.count('?')
    first_p = joined.count('我')
    second_p = joined.count('你')
    logic_hits = len(re.findall(r'因为|所以|但是|第一|第二|第三|如果|那么|逻辑|前提|核心|结论', joined))
    action_hits = len(re.findall(r'先做|第一步|核对|检查|建议|立刻|清单|步骤|怎么选|先看|先买|准备', joined))
    auth_hits = len(re.findall(r'必须|一定|记住|千万别|说白了|听我的|直接告诉你', joined))
    soft_hits = len(re.findall(r'其实|也许|慢慢|陪你|如果你也|别急|聊聊|温和', joined))
    detail_hits = len(re.findall(r'客户|案例|保单|住院|体检|医院|合同|条款|发票|家里|妈妈|孩子', joined))

    k_chars = max(0.3, total_chars / 500.0)
    radar = {
        '真实性': _clamp_score(5.5 + min(4.0, (num_hits + detail_hits * 0.7) / k_chars * 0.6)),
        '权力姿态': _clamp_score(5.0 + (auth_hits - soft_hits) / k_chars * 0.9),
        '情感浓度': _clamp_score(3.5 + (excl_hits * 1.2 + quest_hits * 0.4 + soft_hits * 0.5) / k_chars * 0.8),
        '逻辑严密': _clamp_score(4.5 + (logic_hits * 0.9 + (1.5 if med_pct + long_pct >= 45 else 0)) / k_chars * 0.7),
        '具体细节': _clamp_score(4.0 + (detail_hits * 0.8 + num_hits * 0.9) / k_chars * 0.7),
        '行动导向': _clamp_score(3.5 + action_hits / k_chars * 1.1),
    }

    # Extract top Chinese 2-4 char characteristic words (simple stopword filter)
    stop = {'我们', '你们', '他们', '这个', '那个', '就是', '不是', '可以', '什么', '怎么', '一个', '如果', '因为', '所以', '但是', '还是', '其实', '已经', '自己', '很多', '没有', '需要', '时候', '问题'}
    words = [w for w in re.findall(r'[\u4e00-\u9fa5]{2,4}', joined) if w not in stop]
    top_words = [w for w, _ in collections.Counter(words).most_common(12)]

    posture = '平等对话与陪伴感' if radar['权力姿态'] <= 4 else ('专家教练与清晰判断' if radar['权力姿态'] >= 7 else '客观中立与理性分析')
    rhythm = '短句利落、停顿紧凑' if short_pct >= 55 else ('长短交错、论证充分' if med_pct >= 30 else '偏长句深度展开')
    suggested_name = (name or '').strip() or f'{domain[:6]}·{"短句行动型" if radar["行动导向"] >= 7 else ("理性测评型" if radar["逻辑严密"] >= 7 else "温和陪伴型")}'

    report: dict[str, Any] = {
        'suggested_name': suggested_name[:32],
        'domain': domain,
        'sample_count': len(cleaned),
        'summary': f'以{posture}为主导，{rhythm}（平均句长 {avg_len} 字），兼具{"强实操动作导向" if radar["行动导向"] >= 6 else "重事实细节与逻辑拆解"}特征。',
        'keywords': [posture[:6], rhythm[:6], f'短句{int(short_pct)}%', '数据具象' if radar['具体细节'] >= 7 else '观点驱动'],
        'radar_scores': radar,
        'sentence_stats': {
            'char_count': total_chars,
            'sentence_count': len(sents),
            'avg_sentence_len': avg_len,
            'short_pct': short_pct,
            'medium_pct': med_pct,
            'long_pct': long_pct,
            'first_person_count': first_p,
            'second_person_count': second_p,
            'top_words': top_words,
        },
        'dimensions': [
            {'group': '哲学与实在观', 'detail': '偏经验事实与生活细节驱动，用真实案例/数字建立可信度' if radar['真实性'] >= 7 else '偏观点与认知框架驱动，擅长提炼判断句'},
            {'group': '权力姿态', 'detail': f'{radar["权力姿态"]}/10 分 · {posture}'},
            {'group': '修辞与句法', 'detail': f'平均句长 {avg_len} 字（短句 {short_pct}% / 中句 {med_pct}% / 长句 {long_pct}%），问句 {quest_hits} 处、感叹 {excl_hits} 处'},
            {'group': '情感浓度', 'detail': f'{radar["情感浓度"]}/10 分 · {"克制专业，靠事实说服" if radar["情感浓度"] <= 5 else "情绪共鸣明显，善用场景切入"}'},
            {'group': '行动导向', 'detail': f'{radar["行动导向"]}/10 分 · {"强步骤与核对动作" if radar["行动导向"] >= 6 else "侧重认知启发与温和收尾"}'},
        ],
        'suggested_recipe': {
            'tagline': f'基于 {len(cleaned)} 篇样稿提炼的个人专属文风（{posture} · {rhythm}）',
            'opening': '真实客户场景或核心数字判断直接开场' if radar['具体细节'] >= 6 else '先抛反常识判断或高频疑问开场',
            'rhetoric': '短句对比 + 条款/规则大白话转译 + 明确边界提示',
            'taboo': '禁用硬推销 CTA、禁用绝对化收益/理赔承诺、避免模板化 AI 腔',
            'recipe_markdown': (
                f'# {suggested_name}｜个人专属写作配方\n\n'
                f'## 定位\n{posture}，{rhythm}（平均句长约 {avg_len} 字）。\n\n'
                f'## 结构\n1. 用贴近目标客户的真实问题或场景开场。\n2. 结合具体数字/边界把核心逻辑拆成 2–3 点。\n3. 落回读者当下能做的动作或克制判断，保留合规边界提醒。\n\n'
                f'## 句式特征\n- 高频特征词参考：{"、".join(top_words[:8]) or "平实口语"}\n'
                f'- 句式节奏：短句 {short_pct}% / 中句 {med_pct}% / 长句 {long_pct}%\n\n'
                f'## 禁忌\n- 不承诺一定赔、保证收益或必过审核。\n- 不写硬推销话术，不照搬他人标识。'
            ),
        },
        'ai_analyzed': False,
    }

    llm_cfg = _resolve_llm_config(app)
    if llm_cfg:
        dna_prompt_ref = (ws.WAP_SKILL_ROOT / 'assets' / '文风DNA分析提示词.md')
        dna_excerpt = dna_prompt_ref.read_text(encoding='utf-8')[:1600] if dna_prompt_ref.is_file() else ''
        llm_res = _try_llm_json(
            llm_cfg,
            '你是 16 维文风 DNA 解析专家。基于以下文风DNA分析框架，分析样稿并输出严格 JSON（禁止泄露真实人名/账号名）。\n' + dna_excerpt,
            f'领域：{domain}，样稿共 {len(cleaned)} 篇：\n{joined[:3200]}\n\n'
            '输出 JSON：{"summary": "一句话文风核心", "keywords": ["3-5个关键词"], "tagline": "一句话定位", "opening": "开头方式", "rhetoric": "核心修辞", "taboo": "禁忌", "radar_scores": {"真实性": 7, "权力姿态": 5, "情感浓度": 4, "逻辑严密": 8, "具体细节": 7, "行动导向": 6}}',
            timeout=20.0,
        )
        if llm_res and isinstance(llm_res.get('summary'), str):
            report['summary'] = llm_res['summary'][:160]
            if isinstance(llm_res.get('keywords'), list) and llm_res['keywords']:
                report['keywords'] = [str(k)[:16] for k in llm_res['keywords'][:5]]
            if isinstance(llm_res.get('radar_scores'), dict):
                for k in report['radar_scores']:
                    if k in llm_res['radar_scores']:
                        try:
                            report['radar_scores'][k] = _clamp_score(float(llm_res['radar_scores'][k]))
                        except (TypeError, ValueError):
                            pass
            for rk in ('tagline', 'opening', 'rhetoric', 'taboo'):
                if isinstance(llm_res.get(rk), str) and llm_res[rk].strip():
                    report['suggested_recipe'][rk] = llm_res[rk].strip()[:120]
            report['ai_analyzed'] = True
    return report


def list_user_custom_style_packs(db, user: User | None) -> list[dict[str, Any]]:
    if not user:
        return []
    out: list[dict[str, Any]] = []
    for r in db.scalars(
        select(Record).where(Record.kind == CUSTOM_PACK_KIND, Record.owner_id == user.id)
        .order_by(Record.updated_at.desc())
    ):
        if not live_record(r, CUSTOM_PACK_KIND):
            continue
        p = r.payload or {}
        out.append({
            'id': str(p.get('name') or r.id),
            'record_id': r.id,
            'name': str(p.get('name') or '个人专属风格'),
            'fit': str(p.get('fit') or p.get('domain') or '个人定制'),
            'tagline': str(p.get('tagline') or ''),
            'opening': str(p.get('opening') or ''),
            'rhetoric': str(p.get('rhetoric') or ''),
            'taboo': str(p.get('taboo') or ''),
            'recipe': str(p.get('recipe') or ''),
            'radar_scores': p.get('radar_scores') or {},
            'crystal_count': int(p.get('crystal_count') or 0),
            'is_custom': True,
            'updated_at': r.updated_at,
        })
    return out


# ---------------------------------------------------------------------------
# P3: `writer-self-evolve` Distillation Sync Hub & Daily Scheduled Evolution
# ---------------------------------------------------------------------------

def _evolve_hub_id(user_id: str) -> str:
    return f'writer-evolve-hub-{user_id}'


def _evolve_sched_id(user_id: str) -> str:
    return f'writer-evolve-sched-{user_id}'


def _writer_evolve_skill_md() -> str:
    p = Path(__file__).resolve().parents[2] / 'docs' / 'AI写手进化_可分享包' / 'writer-self-evolve' / 'SKILL.md'
    try:
        return p.read_text(encoding='utf-8').strip() if p.is_file() else ''
    except OSError:
        return ''


def _next_daily_run_iso(daily_hour: int = 3, daily_minute: int = 0, *, from_dt: datetime | None = None) -> str:
    now_cn = (from_dt or datetime.now(timezone.utc)).astimezone(_CN_TZ)
    h = max(0, min(23, int(daily_hour)))
    m = max(0, min(59, int(daily_minute)))
    target = now_cn.replace(hour=h, minute=m, second=0, microsecond=0)
    if target <= now_cn:
        target = target + timedelta(days=1)
    return target.astimezone(timezone.utc).isoformat()


def _target_skills_for_distillation(style_key: str, entries: list[dict[str, Any]] | None = None) -> list[str]:
    targets: list[str] = []
    for entry in (entries or []):
        sk = str(entry.get('skill') or '').strip()
        if sk in EVOLVABLE_WRITER_MAP and sk not in targets:
            targets.append(sk)
    skey = (style_key or '').strip()
    if skey == '短视频口播通用':
        for sk in ('original-video-writer', 'viral-rewrite-writer'):
            if sk not in targets:
                targets.append(sk)
    elif skey == '公众号通用':
        if 'gzh-writer' not in targets:
            targets.append('gzh-writer')
    elif skey == '图文贴通用':
        if 'tietu-writer' not in targets:
            targets.append('tietu-writer')
    elif skey == '朋友圈通用':
        if 'moments-writer' not in targets:
            targets.append('moments-writer')
    elif not targets:
        # Built-in `writing-agent-pro` or custom style pack defaults to article/social writers
        targets.extend(['gzh-writer', 'tietu-writer', 'moments-writer'])
    return targets


def _ensure_evolve_schedule_row(db, user: User) -> Record:
    sid = _evolve_sched_id(user.id)
    row = db.get(Record, sid)
    if live_record(row, EVOLVE_SCHED_KIND) and row.owner_id == user.id:
        return row
    ts = now()
    payload = {
        'enabled': True,
        'daily_hour': 3,
        'daily_minute': 0,
        'timezone': 'Asia/Shanghai',
        'next_run_at': _next_daily_run_iso(3, 0),
        'last_run_at': None,
        'last_status': 'idle',
        'last_summary': '已开启每日定时进化，将按蒸馏结果自动完善各对应写手规则与规范',
        'updated_at': ts,
    }
    if row is not None:
        row.kind = EVOLVE_SCHED_KIND
        row.owner_id = user.id
        row.payload = payload
        row.updated_at = ts
    else:
        row = Record(id=sid, kind=EVOLVE_SCHED_KIND, ip_id=None, owner_id=user.id, payload=payload)
        db.add(row)
    return row


def sync_distillation_to_writer_evolve(
    db,
    user: User,
    *,
    style_key: str,
    pref_payload: dict[str, Any],
    batch_payload: dict[str, Any],
    entries: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Sync every completed distillation into the user's `writer-self-evolve` hub so the daily
    evolution scheduler can synthesize & upgrade each corresponding writer's rules and norms."""
    hid = _evolve_hub_id(user.id)
    row = db.get(Record, hid)
    hub = dict(row.payload or {}) if (live_record(row, EVOLVE_HUB_KIND) and row.owner_id == user.id) else {}
    ts = now()
    target_skills = _target_skills_for_distillation(style_key, entries)
    batch_code = str(batch_payload.get('batch_code') or pref_payload.get('last_batch_id') or f'sync-{uid()[:8]}')
    draft_count = int(batch_payload.get('draft_count') or pref_payload.get('distilled_count') or 0)
    draft_titles = [str(t) for t in (batch_payload.get('draft_titles') or []) if str(t).strip()][:8]

    writer_summaries: dict[str, dict[str, Any]] = dict(hub.get('writer_summaries') or {})
    for sk in target_skills:
        w_name, _ = EVOLVABLE_WRITER_MAP[sk]
        prev = dict(writer_summaries.get(sk) or {})
        spec = ws.WRITER_SKILL_SPECS.get(sk, {})
        writer_summaries[sk] = {
            'skill': sk,
            'writer_name': w_name,
            'core_engine': spec.get('engine', ''),
            'core_engine_label': spec.get('engine_label', ''),
            'style_keys': _merge_unique_list(prev.get('style_keys', []), [style_key], 12),
            'synced_batches': _merge_unique_list(prev.get('synced_batches', []), [batch_code], 30),
            'synced_drafts': int(prev.get('synced_drafts') or 0) + draft_count,
            'sample_titles': _merge_unique_list(prev.get('sample_titles', []), draft_titles, 12),
            'stable_preferences': _merge_unique_list(prev.get('stable_preferences', []), pref_payload.get('stable_preferences', []), 12),
            'kept_expressions': _merge_unique_list(prev.get('kept_expressions', []), pref_payload.get('kept_expressions', []), 12),
            'removed_or_softened': _merge_unique_list(prev.get('removed_or_softened', []), pref_payload.get('removed_or_softened', []), 12),
            'forbidden_or_caution': _merge_unique_list(prev.get('forbidden_or_caution', []), pref_payload.get('forbidden_or_caution', []), 12),
            'pending_consolidation': True,
            'last_synced_at': ts,
        }

    synced_batches = list(hub.get('synced_batches') or [])
    if not any(b.get('batch_code') == batch_code for b in synced_batches):
        synced_batches.insert(0, {
            'batch_code': batch_code,
            'style_key': style_key,
            'target_skills': target_skills,
            'target_writer_names': [EVOLVABLE_WRITER_MAP[sk][0] for sk in target_skills],
            'draft_count': draft_count,
            'draft_titles': draft_titles,
            'synced_at': ts,
            'consolidated': False,
        })
    synced_batches = synced_batches[:30]

    new_hub = {
        'skill': 'writer-self-evolve',
        'writer_summaries': writer_summaries,
        'synced_batches': synced_batches,
        'daily_runs': list(hub.get('daily_runs') or [])[:15],
        'total_synced_drafts': sum(int(b.get('draft_count') or 0) for b in synced_batches),
        'total_evolve_runs': int(hub.get('total_evolve_runs') or 0),
        'last_sync_at': ts,
        'last_daily_run_at': hub.get('last_daily_run_at'),
        'last_daily_summary': hub.get('last_daily_summary') or '',
        'updated_at': ts,
    }
    if row is not None and row.owner_id == user.id:
        row.kind = EVOLVE_HUB_KIND
        row.payload = new_hub
        row.updated_at = ts
    else:
        db.add(Record(id=hid, kind=EVOLVE_HUB_KIND, ip_id=None, owner_id=user.id, payload=new_hub))

    _ensure_evolve_schedule_row(db, user)
    return {
        'synced': True,
        'batch_code': batch_code,
        'target_skills': target_skills,
        'target_writer_names': [EVOLVABLE_WRITER_MAP[sk][0] for sk in target_skills],
        'pending_writers': [sk for sk, info in writer_summaries.items() if info.get('pending_consolidation')],
    }


def _backfill_evolve_hub_from_existing_prefs(db, user: User) -> bool:
    """If the user already has distilled preferences created before `writer-self-evolve` sync existed,
    automatically sync them once into `writer_evolve_hub`."""
    hid = _evolve_hub_id(user.id)
    row = db.get(Record, hid)
    existing_hub = dict(row.payload or {}) if (live_record(row, EVOLVE_HUB_KIND) and row.owner_id == user.id) else {}
    existing_batches = {str(b.get('batch_code') or '') for b in (existing_hub.get('synced_batches') or [])}
    existing_styles = {str(b.get('style_key') or '') for b in (existing_hub.get('synced_batches') or [])}
    prefs = [
        r for r in db.scalars(select(Record).where(Record.kind == USER_PREF_KIND, Record.owner_id == user.id))
        if live_record(r, USER_PREF_KIND)
    ]
    changed = False
    for pr in prefs:
        pp = pr.payload or {}
        sk = str(pp.get('style_key') or '').strip()
        bcode = str(pp.get('last_batch_id') or '').strip() or f'legacy-{pr.id[:8]}'
        if not sk:
            continue
        if bcode in existing_batches or (sk in existing_styles and not bcode):
            continue
        sync_distillation_to_writer_evolve(
            db,
            user,
            style_key=sk,
            pref_payload=pp,
            batch_payload={'batch_code': bcode, 'draft_count': int(pp.get('distilled_count') or 0), 'draft_titles': []},
            entries=None,
        )
        existing_batches.add(bcode)
        existing_styles.add(sk)
        changed = True
    return changed


def _deterministic_synthesize_writer_norms(skill: str, summary: dict[str, Any], prev_overlay: dict[str, Any]) -> dict[str, Any]:
    """Deterministic `writer-self-evolve` synthesis upgrading a writer's norms & structure rules."""
    spec = ws.WRITER_SKILL_SPECS.get(skill, {})
    w_name = EVOLVABLE_WRITER_MAP.get(skill, (skill, ''))[0]
    stable = list(summary.get('stable_preferences') or [])
    kept = list(summary.get('kept_expressions') or [])
    removed = list(summary.get('removed_or_softened') or [])
    forbidden = list(summary.get('forbidden_or_caution') or [])

    base_norms: list[str] = []
    if spec.get('norms'):
        base_norms.append(spec['norms'])
    if skill in ('original-video-writer', 'viral-rewrite-writer'):
        base_norms.append('口播进化规范：始终执行 gameworld-science-koubo 五分法，正文 0 分号、避用「核」字、价格给量级+上限+摊月。')
        structure_defaults = [
            '开场 3 秒直接抛具体场景或反差判断句，不铺垫空泛背景。',
            '中段按「痛点/机制 → 条款或动作边界 → 具体示例」推进，每句控制在口语易读长度。',
            '结尾落回 1–3 条今日可执行动作与合规边界提示，不写硬推销 CTA。',
        ]
    elif skill == 'gzh-writer':
        base_norms.append('公众号进化规范：采用 writing-agent-pro 风格骨架，观点清晰、数字与条款注明口径边界、严禁绝对承诺与硬广。')
        structure_defaults = [
            '开篇用真实家庭/业务场景切入痛点，前两段亮出核心判断。',
            '正文按 2–4 个层次清晰的小节展开，逐条拆清条件、限制与适用人群。',
            '收尾回归读者行动清单或克制观点，保持专业顾问信任感。',
        ]
    elif skill == 'tietu-writer':
        base_norms.append('图文贴进化规范：采用 writing-agent-pro 风格骨架，聚焦 1 个高频搜索问题，短句分点高信息密度，便于卡片化呈现。')
        structure_defaults = [
            '标题与首图短字直接命中搜索痛点或反差结论。',
            '正文拆为 3–5 条精炼要点，每点控制在 1–2 句，避免大段散文。',
            '结尾附一条自查/核对提醒，不强拉私信或违禁导流。',
        ]
    else:
        base_norms.append('朋友圈进化规范：采用 writing-agent-pro 风格骨架，3–12 行精炼篇幅、留呼吸空行、只说透一件事、熟人真诚口吻。')
        structure_defaults = [
            '首行直接抛真实工作片段或一句话观点，抓住刷屏注意力。',
            '中段用 2–3 段短句讲清一个洞察或避坑点，不堆砌保险黑话。',
            '末行自然收束或留温和互动空间，绝不硬销。',
        ]

    for s in stable[:3]:
        base_norms.append(f'定稿规律沉淀：{s}')
    if removed:
        base_norms.append(f'高频改稿纠偏：{"；".join(removed[:2])}')

    return {
        'writing_norms': _merge_unique_list(prev_overlay.get('writing_norms', []), base_norms, 8),
        'structure_rules': _merge_unique_list(prev_overlay.get('structure_rules', []), structure_defaults, 6),
        'stable_preferences': _merge_unique_list(prev_overlay.get('stable_preferences', []), stable, 12),
        'kept_expressions': _merge_unique_list(prev_overlay.get('kept_expressions', []), kept, 12),
        'removed_or_softened': _merge_unique_list(prev_overlay.get('removed_or_softened', []), removed, 12),
        'forbidden_or_caution': _merge_unique_list(prev_overlay.get('forbidden_or_caution', []), forbidden, 12),
        'summary': f'已吸收「{"、".join(summary.get("style_keys") or [])}」累计 {int(summary.get("synced_drafts") or 0)} 篇蒸馏定稿，完善「{w_name}」写作规范与结构规则。',
        'ai_synthesized': False,
    }


def run_writer_evolve_for_user(
    app,
    user_id: str,
    *,
    trigger: str = 'daily_schedule',
    force: bool = False,
) -> dict[str, Any]:
    """Execute `writer-self-evolve` consolidation for one user: reads all synced distillation
    summaries, synthesizes targeted upgrades per writer (LLM + deterministic fallback),
    updates each writer's personal evolution overlay with version rollback history, and advances schedule."""
    with _EVOLVE_RUN_LOCK:
        with app.state.Session() as db:
            user = db.get(User, user_id)
            if not user or not user.active:
                return {'skipped': True, 'reason': 'user_inactive'}
            _backfill_evolve_hub_from_existing_prefs(db, user)
            sched_row = _ensure_evolve_schedule_row(db, user)
            hid = _evolve_hub_id(user.id)
            hub_row = db.get(Record, hid)
            hub = dict(hub_row.payload or {}) if (live_record(hub_row, EVOLVE_HUB_KIND) and hub_row.owner_id == user.id) else {}
            writer_summaries: dict[str, dict[str, Any]] = dict(hub.get('writer_summaries') or {})

            targets = [
                sk for sk, info in writer_summaries.items()
                if sk in EVOLVABLE_WRITER_MAP and (force or info.get('pending_consolidation'))
            ]
            ts = now()
            sched_p = dict(sched_row.payload or {})
            next_iso = _next_daily_run_iso(int(sched_p.get('daily_hour') or 3), int(sched_p.get('daily_minute') or 0))

            if not targets:
                sched_row.payload = {
                    **sched_p,
                    'last_run_at': ts,
                    'next_run_at': next_iso,
                    'last_status': 'skipped',
                    'last_summary': '当前暂无新增待消化的蒸馏记录，等待下次蒸馏同步后自动进化',
                    'updated_at': ts,
                }
                sched_row.updated_at = ts
                db.commit()
                return {
                    'ran': False,
                    'skipped': True,
                    'updated_writers': [],
                    'summary': sched_row.payload['last_summary'],
                    'next_run_at': next_iso,
                }

            use_llm = (not os.environ.get('PYTEST_CURRENT_TEST')) or bool(getattr(app.state, 'enable_evolve_llm', False))
            llm_cfg = _resolve_llm_config(app) if use_llm else None
            evolve_skill_md = _writer_evolve_skill_md()[:1200]
            updated_writers: list[dict[str, Any]] = []
            any_ai = False

            for sk in targets:
                w_name, _ = EVOLVABLE_WRITER_MAP[sk]
                summary = dict(writer_summaries.get(sk) or {})
                ov_id = _writer_overlay_record_id(user.id, sk)
                ov_row = db.get(Record, ov_id)
                prev_ov = dict(ov_row.payload or {}) if (live_record(ov_row, WRITER_OVERLAY_KIND) and ov_row.owner_id == user.id) else {}

                synthesized: dict[str, Any] | None = None
                if llm_cfg:
                    spec = ws.WRITER_SKILL_SPECS.get(sk, {})
                    llm_res = _try_llm_json(
                        llm_cfg,
                        '你是获客空间「写手进化（writer-self-evolve）」总控专家。请吸收当前写手已同步的蒸馏偏好，'
                        '结合该写手专属核心规范，输出全面且可执行的写手规则与规范升级方案。严禁编造事实或污染其他写手，只输出严格 JSON。',
                        f'目标写手：{w_name}（{sk}）\n'
                        f'写手专属核心引擎：{spec.get("engine_label", "")}\n'
                        f'核心规范基线：{spec.get("norms", "")}\n'
                        f'已同步蒸馏总结：\n{json.dumps(summary, ensure_ascii=False)[:1800]}\n'
                        f'写手进化方法论摘录：\n{evolve_skill_md}\n\n'
                        '请输出严格 JSON：'
                        '{"writing_norms": ["4-6条具体写作规范与合规条款"], "structure_rules": ["3-5条开头/中段/结尾结构规范"], '
                        '"stable_preferences": ["..."], "kept_expressions": ["..."], "removed_or_softened": ["..."], '
                        '"forbidden_or_caution": ["..."], "summary": "30-60字本次进化总结"}',
                        timeout=22.0,
                    )
                    if llm_res and isinstance(llm_res.get('writing_norms'), list):
                        det = _deterministic_synthesize_writer_norms(sk, summary, prev_ov)
                        synthesized = {
                            'writing_norms': _merge_unique_list(det['writing_norms'], llm_res.get('writing_norms', []), 10),
                            'structure_rules': _merge_unique_list(det['structure_rules'], llm_res.get('structure_rules', []), 8),
                            'stable_preferences': _merge_unique_list(det['stable_preferences'], llm_res.get('stable_preferences', []), 12),
                            'kept_expressions': _merge_unique_list(det['kept_expressions'], llm_res.get('kept_expressions', []), 12),
                            'removed_or_softened': _merge_unique_list(det['removed_or_softened'], llm_res.get('removed_or_softened', []), 12),
                            'forbidden_or_caution': _merge_unique_list(det['forbidden_or_caution'], llm_res.get('forbidden_or_caution', []), 12),
                            'summary': str(llm_res.get('summary') or det['summary'])[:180],
                            'ai_synthesized': True,
                        }
                        any_ai = True

                if not synthesized:
                    synthesized = _deterministic_synthesize_writer_norms(sk, summary, prev_ov)

                history = list(prev_ov.get('history') or []) if isinstance(prev_ov.get('history'), list) else []
                if prev_ov.get('version'):
                    history.append(_snapshot_overlay(prev_ov))
                    history = history[-8:]

                next_ver = int(prev_ov.get('version') or 0) + 1
                merged_ov = {
                    'skill': sk,
                    'version': next_ver,
                    'adopted_count': max(int(prev_ov.get('adopted_count') or 0), int(summary.get('synced_drafts') or 0)),
                    'adopted_style_keys': _merge_unique_list(prev_ov.get('adopted_style_keys', []), summary.get('style_keys', []), 12),
                    'default_style_pack': str(prev_ov.get('default_style_pack') or ''),
                    'stable_preferences': synthesized['stable_preferences'],
                    'kept_expressions': synthesized['kept_expressions'],
                    'removed_or_softened': synthesized['removed_or_softened'],
                    'forbidden_or_caution': synthesized['forbidden_or_caution'],
                    'writing_norms': synthesized['writing_norms'],
                    'structure_rules': synthesized['structure_rules'],
                    'evolved_by_skill': True,
                    'last_evolved_at': ts,
                    'evolve_summary': synthesized['summary'],
                    'history': history,
                    'updated_at': ts,
                }
                if ov_row is not None and ov_row.owner_id == user.id:
                    ov_row.payload = merged_ov
                    ov_row.updated_at = ts
                else:
                    db.add(Record(id=ov_id, kind=WRITER_OVERLAY_KIND, ip_id=None, owner_id=user.id, payload=merged_ov))

                summary['pending_consolidation'] = False
                summary['last_evolved_at'] = ts
                summary['evolved_version'] = next_ver
                writer_summaries[sk] = summary
                updated_writers.append({
                    'skill': sk,
                    'writer_name': w_name,
                    'version': next_ver,
                    'norms_count': len(merged_ov['writing_norms']),
                    'structure_count': len(merged_ov['structure_rules']),
                    'summary': synthesized['summary'],
                })

            synced_batches = [
                {**b, 'consolidated': True}
                for b in (hub.get('synced_batches') or [])
            ]
            run_summary = (
                f'已通过写手进化 Skill 完善 {len(updated_writers)} 个写手规范：'
                + '、'.join(f'{w["writer_name"]}(v{w["version"]})' for w in updated_writers)
            )
            daily_runs = list(hub.get('daily_runs') or [])
            daily_runs.insert(0, {
                'run_id': uid()[:12],
                'trigger': trigger,
                'updated_writers': updated_writers,
                'summary': run_summary,
                'ai_synthesized': any_ai,
                'ran_at': ts,
            })
            daily_runs = daily_runs[:15]

            new_hub = {
                **hub,
                'skill': 'writer-self-evolve',
                'writer_summaries': writer_summaries,
                'synced_batches': synced_batches,
                'daily_runs': daily_runs,
                'total_evolve_runs': int(hub.get('total_evolve_runs') or 0) + 1,
                'last_daily_run_at': ts,
                'last_daily_summary': run_summary,
                'updated_at': ts,
            }
            if hub_row is not None and hub_row.owner_id == user.id:
                hub_row.payload = new_hub
                hub_row.updated_at = ts
            else:
                db.add(Record(id=hid, kind=EVOLVE_HUB_KIND, ip_id=None, owner_id=user.id, payload=new_hub))

            sched_row.payload = {
                **sched_p,
                'last_run_at': ts,
                'next_run_at': next_iso,
                'last_status': 'ok',
                'last_summary': run_summary,
                'updated_at': ts,
            }
            sched_row.updated_at = ts

            db.add(Record(
                kind='audit',
                owner_id=user.id,
                payload={
                    'actor': '写手进化定时任务' if trigger == 'daily_schedule' else (user.name or user.username),
                    'action': run_summary,
                    'object_id': hid,
                },
            ))
            db.commit()
            return {
                'ran': True,
                'skipped': False,
                'trigger': trigger,
                'ai_synthesized': any_ai,
                'updated_writers': updated_writers,
                'summary': run_summary,
                'next_run_at': next_iso,
            }


def get_evolve_hub_status(db, user: User) -> dict[str, Any]:
    """Return user's `writer-self-evolve` distillation sync hub & daily schedule status."""
    changed = _backfill_evolve_hub_from_existing_prefs(db, user)
    sched_row = _ensure_evolve_schedule_row(db, user)
    if changed:
        db.commit()
    else:
        db.flush()
    hid = _evolve_hub_id(user.id)
    hub_row = db.get(Record, hid)
    hub = dict(hub_row.payload or {}) if (live_record(hub_row, EVOLVE_HUB_KIND) and hub_row.owner_id == user.id) else {
        'skill': 'writer-self-evolve',
        'writer_summaries': {},
        'synced_batches': [],
        'daily_runs': [],
        'total_synced_drafts': 0,
        'total_evolve_runs': 0,
        'last_sync_at': None,
        'last_daily_run_at': None,
        'last_daily_summary': '',
    }
    summaries = hub.get('writer_summaries') or {}
    pending_writers = [
        {'skill': sk, 'writer_name': info.get('writer_name') or sk, 'synced_drafts': info.get('synced_drafts') or 0}
        for sk, info in summaries.items()
        if info.get('pending_consolidation')
    ]
    return {
        'skill_installed': bool(_writer_evolve_skill_md()),
        'hub': hub,
        'pending_writers': pending_writers,
        'schedule': dict(sched_row.payload or {}),
        'writer_specs': ws.WRITER_SKILL_SPECS,
    }


def update_evolve_schedule(
    db,
    user: User,
    *,
    enabled: bool | None = None,
    daily_hour: int | None = None,
    daily_minute: int | None = None,
) -> dict[str, Any]:
    sched_row = _ensure_evolve_schedule_row(db, user)
    cur = dict(sched_row.payload or {})
    new_enabled = bool(enabled) if enabled is not None else bool(cur.get('enabled', True))
    new_hour = max(0, min(23, int(daily_hour))) if daily_hour is not None else int(cur.get('daily_hour') or 3)
    new_min = max(0, min(59, int(daily_minute))) if daily_minute is not None else int(cur.get('daily_minute') or 0)
    ts = now()
    sched_row.payload = {
        **cur,
        'enabled': new_enabled,
        'daily_hour': new_hour,
        'daily_minute': new_min,
        'timezone': 'Asia/Shanghai',
        'next_run_at': _next_daily_run_iso(new_hour, new_min) if new_enabled else None,
        'updated_at': ts,
    }
    sched_row.updated_at = ts
    db.add(Record(
        kind='audit',
        owner_id=user.id,
        payload={
            'actor': user.name or user.username,
            'action': f'更新写手进化每日定时任务（{"已开启" if new_enabled else "已暂停"} · 每天 {new_hour:02d}:{new_min:02d}）',
            'object_id': sched_row.id,
        },
    ))
    db.commit()
    return dict(sched_row.payload)


def run_due_writer_evolve_schedules(app) -> int:
    """Check all enabled daily `writer-self-evolve` schedules and execute any due ones."""
    now_dt = datetime.now(timezone.utc)
    due_users: list[str] = []
    with app.state.Session() as db:
        for row in db.scalars(select(Record).where(Record.kind == EVOLVE_SCHED_KIND)):
            if not live_record(row, EVOLVE_SCHED_KIND) or not row.owner_id:
                continue
            p = row.payload or {}
            if not p.get('enabled', True):
                continue
            next_iso = p.get('next_run_at')
            is_due = not next_iso
            if next_iso:
                try:
                    is_due = datetime.fromisoformat(str(next_iso).replace('Z', '+00:00')) <= now_dt
                except ValueError:
                    is_due = True
            if is_due:
                due_users.append(str(row.owner_id))
    executed = 0
    for uid_item in due_users:
        try:
            res = run_writer_evolve_for_user(app, uid_item, trigger='daily_schedule', force=False)
            if res.get('ran'):
                executed += 1
        except Exception:
            LOG.exception('Daily writer-self-evolve run failed for user=%s', uid_item)
    return executed


def start_writer_evolve_schedule_loop(app) -> None:
    """Background daemon checking due daily `writer-self-evolve` schedules every 60 seconds."""
    if os.environ.get('PYTEST_CURRENT_TEST') or os.environ.get('ACQ_DISABLE_EVOLVE_SCHEDULER') == '1':
        return
    if getattr(app.state, '_writer_evolve_scheduler_started', False):
        return
    app.state._writer_evolve_scheduler_started = True

    def _loop():
        time.sleep(45)
        while True:
            try:
                run_due_writer_evolve_schedules(app)
            except Exception:
                LOG.exception('Scheduled writer-self-evolve loop error')
            time.sleep(60)

    threading.Thread(target=_loop, name='writer-evolve-daily-scheduler', daemon=True).start()


# ---------------------------------------------------------------------------
# FastAPI Request Schemas & Route Registration
# ---------------------------------------------------------------------------

class EvolveScheduleInput(BaseModel):
    enabled: bool | None = None
    daily_hour: int | None = Field(default=None, ge=0, le=23)
    daily_minute: int | None = Field(default=None, ge=0, le=59)


class EvolveRunInput(BaseModel):
    force: bool = True

class DistillPrefInput(BaseModel):
    style_key: str = Field(min_length=1, max_length=60)
    max_drafts: int = Field(default=8, ge=1, le=8)
    force: bool = False


class DistillCrystalInput(BaseModel):
    style_pack: str = Field(min_length=1, max_length=60)
    topic: str = Field(min_length=1, max_length=200)
    max_sources: int = Field(default=2, ge=1, le=3)


class StyleDnaInput(BaseModel):
    name: str = Field(default='', max_length=60)
    domain: str = Field(default='保险与家庭理财', max_length=60)
    samples: list[str] = Field(min_length=1, max_length=8)


class CustomStylePackInput(BaseModel):
    name: str = Field(min_length=2, max_length=40)
    domain: str = Field(default='保险与家庭理财', max_length=60)
    tagline: str = Field(default='', max_length=160)
    opening: str = Field(default='', max_length=120)
    rhetoric: str = Field(default='', max_length=160)
    taboo: str = Field(default='', max_length=160)
    recipe: str = Field(min_length=10, max_length=6000)
    radar_scores: dict[str, int] = Field(default_factory=dict)


def register(app, get_db, current, audit):
    @app.get('/api/writing/preferences/status')
    def writing_preferences_status(user=Depends(current), db=Depends(get_db)):
        return get_preferences_overview(db, user)

    @app.post('/api/writing/preferences/distill')
    def writing_preferences_distill(data: DistillPrefInput, user=Depends(current), db=Depends(get_db)):
        return distill_user_preferences(
            app, db, user, style_key=data.style_key, max_drafts=data.max_drafts, force=data.force,
        )

    @app.get('/api/writing/corpus/index')
    def writing_corpus_index(user=Depends(current), db=Depends(get_db)):
        return corpus_index_overview(app, db, user)

    @app.post('/api/writing/corpus/upload')
    async def writing_corpus_upload(
        style_pack: str = Form(...),
        files: list[UploadFile] = File(...),
        user=Depends(current),
        db=Depends(get_db),
    ):
        pack = style_pack.strip()
        if not pack:
            raise HTTPException(422, '请选择目标风格包')
        if not files or len(files) > 20:
            raise HTTPException(422, '单次最多上传 20 个语料文件或压缩包')
        dest = _user_corpus_dir(app, user, pack)
        saved = 0
        topic_counts: collections.Counter[str] = collections.Counter()
        for up in files:
            raw = await up.read()
            if not raw or len(raw) > 20 * 1024 * 1024:
                continue
            fname = Path(up.filename or 'corpus.md').name
            suffix = Path(fname).suffix.lower()
            if suffix in ('.md', '.txt'):
                txt = raw.decode('utf-8', errors='ignore')
                safe_fn = re.sub(r'[^\w\u4e00-\u9fa5.\-]+', '_', fname)[:80]
                (dest / safe_fn).write_text(txt, encoding='utf-8')
                topic_counts[classify_corpus_topic(Path(fname).stem, txt[:600])] += 1
                saved += 1
            elif suffix == '.zip':
                from io import BytesIO
                try:
                    with zipfile.ZipFile(BytesIO(raw)) as zf:
                        for info in zf.infolist():
                            if info.is_dir() or saved >= 200:
                                continue
                            zname = _fix_zip_name(info)
                            if '__MACOSX' in zname:
                                continue
                            base = Path(zname).name
                            if Path(base).suffix.lower() not in ('.md', '.txt'):
                                continue
                            txt = zf.read(info).decode('utf-8', errors='ignore')
                            safe_fn = re.sub(r'[^\w\u4e00-\u9fa5.\-]+', '_', base)[:80]
                            (dest / safe_fn).write_text(txt, encoding='utf-8')
                            topic_counts[classify_corpus_topic(Path(base).stem, txt[:600])] += 1
                            saved += 1
                except zipfile.BadZipFile:
                    raise HTTPException(422, f'压缩包 {fname} 格式无效') from None
        if not saved:
            raise HTTPException(422, '未检测到有效的 .md / .txt 语料文件')
        audit(db, user, f'为「{pack}」导入 {saved} 篇授权参考语料（仅用于脱敏晶体补蒸馏）', pack)
        db.commit()
        return {
            'style_pack': pack,
            'saved': saved,
            'topics': [{'topic': t, 'count': c} for t, c in topic_counts.most_common(12)],
        }

    @app.post('/api/writing/crystals/distill')
    def writing_crystals_distill(data: DistillCrystalInput, user=Depends(current), db=Depends(get_db)):
        return distill_crystals_for_topic(
            app, db, user, style_pack=data.style_pack, topic=data.topic, max_sources=data.max_sources,
        )

    @app.delete('/api/writing/crystals/{crystal_id}')
    def writing_crystals_delete(crystal_id: str, user=Depends(current), db=Depends(get_db)):
        row = db.get(Record, crystal_id)
        if not live_record(row, CRYSTAL_KIND) or row.owner_id != user.id:
            raise HTTPException(404, '写法晶体不存在')
        db.delete(row)
        db.commit()
        return {'deleted': True, 'id': crystal_id}

    @app.post('/api/writing/style-dna/analyze')
    def writing_style_dna_analyze(data: StyleDnaInput, user=Depends(current)):
        return analyze_style_dna(app, samples=data.samples, name=data.name, domain=data.domain)

    @app.get('/api/writing/style-packs/custom')
    def writing_custom_packs_list(user=Depends(current), db=Depends(get_db)):
        return {'items': list_user_custom_style_packs(db, user)}

    @app.post('/api/writing/style-packs/custom')
    def writing_custom_packs_save(data: CustomStylePackInput, user=Depends(current), db=Depends(get_db)):
        clean_name = data.name.strip()
        if clean_name in ws.STYLE_PACK_BRIEF:
            raise HTTPException(422, f'「{clean_name}」与系统内置风格包重名，请换一个专属名称')
        existing = next(
            (
                r for r in db.scalars(select(Record).where(Record.kind == CUSTOM_PACK_KIND, Record.owner_id == user.id))
                if live_record(r, CUSTOM_PACK_KIND) and (r.payload or {}).get('name') == clean_name
            ),
            None,
        )
        payload = {
            'name': clean_name,
            'domain': data.domain.strip() or '个人定制',
            'fit': data.domain.strip() or '个人定制',
            'tagline': data.tagline.strip(),
            'opening': data.opening.strip(),
            'rhetoric': data.rhetoric.strip(),
            'taboo': data.taboo.strip(),
            'recipe': data.recipe.strip(),
            'radar_scores': data.radar_scores,
            'crystal_count': 0,
        }
        ts = now()
        if existing is None:
            row = Record(id=uid(), kind=CUSTOM_PACK_KIND, ip_id=None, owner_id=user.id, payload=payload)
            db.add(row)
        else:
            row = existing
            row.payload = payload
            row.updated_at = ts
        audit(db, user, f'保存个人专属风格包：{clean_name}', row.id)
        db.commit()
        return {'id': row.id, **payload, 'is_custom': True}

    @app.delete('/api/writing/style-packs/custom/{pack_id}')
    def writing_custom_packs_delete(pack_id: str, user=Depends(current), db=Depends(get_db)):
        row = db.get(Record, pack_id)
        if not live_record(row, CUSTOM_PACK_KIND) or row.owner_id != user.id:
            raise HTTPException(404, '个人风格包不存在')
        db.delete(row)
        audit(db, user, f'删除个人专属风格包：{(row.payload or {}).get("name") or pack_id}', pack_id)
        db.commit()
        return {'deleted': True, 'id': pack_id}

    @app.get('/api/writing/writer-overlays')
    def writing_writer_overlays_list(user=Depends(current), db=Depends(get_db)):
        custom_packs = list_user_custom_style_packs(db, user)
        builtin_packs = [
            {'id': p['id'], 'name': p['id'], 'is_custom': False, 'tagline': p.get('tagline') or ''}
            for p in ws.load_style_packs()
        ]
        avail_packs = [
            {'id': p['name'], 'name': p['name'], 'is_custom': True, 'tagline': p.get('tagline') or ''}
            for p in custom_packs
            if p.get('name')
        ] + builtin_packs
        return {
            'items': list_user_writer_overlays(db, user),
            'available_packs': avail_packs,
        }

    @app.post('/api/writing/writer-overlays/{skill}/adopt')
    def writing_writer_overlay_adopt(skill: str, data: dict | None = None, user=Depends(current), db=Depends(get_db)):
        body = data or {}
        return adopt_preference_into_writer(
            db,
            user,
            skill=skill,
            style_key=body.get('style_key'),
            default_style_pack=body.get('default_style_pack') if 'default_style_pack' in body else None,
        )

    @app.put('/api/writing/writer-overlays/{skill}')
    def writing_writer_overlay_update(skill: str, data: dict, user=Depends(current), db=Depends(get_db)):
        return update_user_writer_overlay(db, user, skill=skill, data=data or {})

    @app.post('/api/writing/writer-overlays/{skill}/rollback')
    def writing_writer_overlay_rollback(skill: str, user=Depends(current), db=Depends(get_db)):
        return rollback_user_writer_overlay(db, user, skill=skill)

    @app.get('/api/writing/evolve-hub')
    def writing_evolve_hub_status(user=Depends(current), db=Depends(get_db)):
        return get_evolve_hub_status(db, user)

    @app.put('/api/writing/evolve-hub/schedule')
    def writing_evolve_hub_schedule_update(data: EvolveScheduleInput, user=Depends(current), db=Depends(get_db)):
        return update_evolve_schedule(
            db,
            user,
            enabled=data.enabled,
            daily_hour=data.daily_hour,
            daily_minute=data.daily_minute,
        )

    @app.post('/api/writing/evolve-hub/run')
    def writing_evolve_hub_run_now(data: EvolveRunInput | None = None, user=Depends(current)):
        force = bool(data.force) if data is not None else True
        return run_writer_evolve_for_user(app, user.id, trigger='manual', force=force)
