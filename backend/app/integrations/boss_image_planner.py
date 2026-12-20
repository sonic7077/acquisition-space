"""Boss-Manual (`老板说明书`) visual query planner and Knowledge Base image library taxonomy."""
from __future__ import annotations

import hashlib
import json
import re
import time
from typing import Any

import httpx

STRUCTURE_TYPES: tuple[str, ...] = (
    '人设场景图',
    '行业实拍图',
    '封面主图',
    '封面对',
    '干货组图',
    '对比清单卡',
    '金句观点卡',
    '正文信息卡',
    '背景素材图',
    '通用配图',
)

MEDIA_CHANNELS: list[dict[str, str]] = [
    {'id': 'boss', 'label': '老板人设与行业实拍', 'category_id': 'production-images-boss'},
    {'id': 'wechat', 'label': '公众号', 'category_id': 'production-images-wechat'},
    {'id': 'xhs', 'label': '小红书图文', 'category_id': 'production-images-xhs'},
    {'id': 'moments', 'label': '朋友圈', 'category_id': 'production-images-moments'},
    {'id': 'video', 'label': '短视频封面', 'category_id': 'production-images-video'},
]

MEDIA_CHANNEL_LABELS = {m['id']: m['label'] for m in MEDIA_CHANNELS}
CATEGORY_TO_MEDIA_CHANNEL = {m['category_id']: m['id'] for m in MEDIA_CHANNELS}

_BOSS_PLAN_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}

# Signal-driven visual scenes: ONLY activated when the boss manual actually mentions
# that audience / service / scenario (prevents unrelated senior/retirement shots when
# the boss serves young parents with kids, or vice versa).
_SIGNAL_SCENE_CATALOG: tuple[dict[str, Any], ...] = (
    {
        'key': 'baby_toddler',
        'triggers': ('宝宝', '婴儿', '新生儿', '满月', '幼儿', '少儿', '宝妈', '孕妈', '母婴', '入园', '0到6岁', '0-6岁'),
        'query': '温馨宝宝 亲子家庭 成长陪伴',
        'query_en': 'baby mother family',
        'category_id': 'production-images-boss',
        'media_channel': 'boss',
        'structure_type': '人设场景图',
        'reason': '老板说明书 · 婴幼儿/亲子客群',
    },
    {
        'key': 'young_family',
        'triggers': ('有娃', '一家三口', '孩子', '家庭支柱', '已婚', '子女', '儿童', '亲子', '奶爸', '家长', '家庭全险', '家庭保障'),
        'query': '温馨一家三口 亲子家庭 居家陪伴',
        'query_en': 'happy family child home',
        'category_id': 'production-images-boss',
        'media_channel': 'boss',
        'structure_type': '人设场景图',
        'reason': '老板说明书 · 有娃家庭支柱客群',
    },
    {
        'key': 'advisor_consult',
        'triggers': ('顾问', '经纪人', '保单体检', '方案配置', '保单托管', '咨询', '面谈', '定制规划', '客户沟通', '一对一'),
        'query': '专业顾问 客户沟通 笔记本办公',
        'query_en': 'business meeting laptop coffee',
        'category_id': 'production-images-wechat',
        'media_channel': 'wechat',
        'structure_type': '封面主图',
        'reason': '老板说明书 · 顾问咨询与方案沟通',
    },
    {
        'key': 'medical_checkup',
        'triggers': ('结节', '体检', '百万医疗', '医疗险', '重疾', '带病投保', '健康告知', '住院', '诊室', '医院', '医生', '肿瘤', '癌症', '慢病', '看病'),
        'query': '健康体检 医生问诊 医疗关怀',
        'query_en': 'doctor patient medical clinic',
        'category_id': 'production-images-xhs',
        'media_channel': 'xhs',
        'structure_type': '行业实拍图',
        'reason': '老板说明书 · 健康体检/带病核保高频问题',
    },
    {
        'key': 'policy_desk',
        'triggers': ('保单', '条款', '理赔', '合同', '预算', '清单', '拆账', '对比', '避坑', '返还型', '退保', '停售', '核对'),
        'query': '保单条款整理 桌面笔记 规划清单',
        'query_en': 'writing desk notebook laptop',
        'category_id': 'production-images-wechat',
        'media_channel': 'wechat',
        'structure_type': '背景素材图',
        'reason': '老板说明书 · 条款拆解与方案核对',
    },
    {
        'key': 'enterprise_team',
        'triggers': ('企业团险', '企业', '团险', '团队', '创业', '公司', '高管', '财税', '法务', '管理', 'SaaS'),
        'query': '现代企业 商务会议 团队协作',
        'query_en': 'team meeting office laptop',
        'category_id': 'production-images-moments',
        'media_channel': 'moments',
        'structure_type': '行业实拍图',
        'reason': '老板说明书 · 企业客户/团险场景',
    },
    {
        'key': 'retirement_senior',
        'triggers': ('老人', '退休', '养老', '年金', '长辈', '高龄', '银发', '爸妈', '父母养老', '空巢'),
        'query': '退休养老 父母陪伴 安心生活',
        'query_en': 'happy senior couple home',
        'category_id': 'production-images-moments',
        'media_channel': 'moments',
        'structure_type': '行业实拍图',
        'reason': '老板说明书 · 养老/父母保障场景',
    },
    {
        'key': 'education_study',
        'triggers': ('教育金', '教育', '升学', '考证', '留学', '学习', '培训', '书房', '阅读'),
        'query': '亲子阅读 学习成长 温馨书房',
        'query_en': 'parent child reading study',
        'category_id': 'production-images-xhs',
        'media_channel': 'xhs',
        'structure_type': '行业实拍图',
        'reason': '老板说明书 · 教育规划场景',
    },
    {
        'key': 'interior_home',
        'triggers': ('装修', '家装', '设计', '全屋定制', '房产', '建筑', '软装', '客厅'),
        'query': '极简原木 客厅装修 室内设计',
        'query_en': 'modern cozy living room interior',
        'category_id': 'production-images-boss',
        'media_channel': 'boss',
        'structure_type': '人设场景图',
        'reason': '老板说明书 · 家居/房产设计场景',
    },
)

_DEFAULT_BOSS_SLOTS: tuple[tuple[str, str, str, str, str], ...] = (
    ('专业顾问 商务沟通 办公笔记本', 'business meeting laptop coffee', 'production-images-boss', 'boss', '人设场景图'),
    ('极简桌面 笔记本 方案规划', 'writing desk notebook laptop', 'production-images-wechat', 'wechat', '封面主图'),
    ('温馨家庭 居家沟通 安心生活', 'happy family home living room', 'production-images-xhs', 'xhs', '行业实拍图'),
    ('现代职场 团队协作 办公会议', 'team meeting office laptop', 'production-images-moments', 'moments', '行业实拍图'),
)


def _extract_boss_manual_core_answers(owner_manual_text: str) -> str:
    """Strip boilerplate system rules from 老板说明书 and keep only the boss's real persona answers."""
    text = (owner_manual_text or '').strip()
    if not text:
        return ''
    text = re.sub(r'^---[\s\S]*?---\s*', '', text)
    sections = re.split(r'(?m)^##\s+', text)
    kept: list[str] = []
    for sec in sections:
        s = sec.strip()
        if not s:
            continue
        first_line = s.splitlines()[0].strip()
        if any(skip in first_line for skip in ('死规矩', '语感规则', '结构与节奏', '评论与需求')):
            continue
        kept.append(s)
    core = '\n'.join(kept).strip() or text
    cleaned_lines: list[str] = []
    for line in core.splitlines():
        if re.match(r'^\s*###\s*\d+\.', line):
            continue
        cleaned_lines.append(line)
    return '\n'.join(cleaned_lines).strip()


def _plan_boss_queries_with_llm(
    boss_core_text: str,
    industry: str,
    boss_name: str,
    excluded: list[str],
    *,
    llm_config: dict[str, str],
    max_queries: int,
) -> list[dict[str, Any]] | None:
    """Use configured LLM to synthesize concrete visual scenes tightly bound to 老板说明书."""
    cache_key = hashlib.sha256(
        json.dumps([boss_core_text[:1500], industry, boss_name, excluded[:8], max_queries], ensure_ascii=False).encode('utf-8')
    ).hexdigest()
    cached = _BOSS_PLAN_CACHE.get(cache_key)
    if cached and (time.monotonic() - cached[0]) < 900:
        return [dict(item) for item in cached[1]]

    prompt = (
        f'你是一位擅长给个人IP品牌匹配摄影实拍图的视觉总监。\n'
        f'请仔细阅读下方老板说明书的真实人设、目标客户、主营业务和高频问题，规划 {max_queries} 组高度贴合的**具体可拍摄摄影画面**搜图方案。\n'
        '硬性规则：\n'
        '1. 严格忠于老板说明书里的真实人群与场景：如果客户是「30-45岁已婚有娃家庭支柱」，就聚焦年轻父母与孩子、顾问面谈、体检问诊、家庭保单整理、企业团险会议，**严禁**出现说明书未提及的无关人群（例如未提养老/老人时绝不出现 senior/elderly）；\n'
        '2. `query_en` 必须是 **2 个最常见的高频摄影标签词**（如 "happy family"、"baby mother"、"parents child"、"business meeting"、"doctor patient"、"writing desk"、"team meeting"），不要使用生僻词；\n'
        '3. 严禁在 `query_en` 中使用抽象金融词（禁止 insurance、financial、finance、policy、claim、protection、building、skyscraper）；\n'
        '4. `media_channel` 从 ["boss","wechat","xhs","moments","video"] 中选最合适的，`structure_type` 从 ["人设场景图","封面主图","行业实拍图","背景素材图"] 中选；\n'
        '5. 只输出纯 JSON 数组，不要代码围栏：[{"query":"简洁中文场景词","query_en":"2-3 english nouns","media_channel":"boss","structure_type":"人设场景图","reason":"对应说明书里的哪条特征"}]。\n\n'
        f'老板称呼：{boss_name or "主理人"}；行业：{industry or "专业顾问"}\n'
        + (f'排除词：{", ".join(excluded[:8])}\n' if excluded else '')
        + f'老板说明书核心内容：\n{boss_core_text[:1500]}\n'
    )
    from ..credits import post_chat_completions
    try:
        with httpx.Client(timeout=httpx.Timeout(18.0, connect=6.0), follow_redirects=False, trust_env=False) as client:
            resp = post_chat_completions(
                None,
                base_url=llm_config['base_url'],
                api_key=llm_config['api_key'],
                model=llm_config['model'],
                payload={
                    'model': llm_config['model'],
                    'messages': [
                        {'role': 'system', 'content': '只输出合法 JSON 数组，不要输出任何额外说明或代码围栏。'},
                        {'role': 'user', 'content': prompt},
                    ],
                    'max_tokens': 650,
                    'temperature': 0.2,
                },
                client=client,
                action_key='non_billable_wechat_layout',
            )
            if not resp.is_success:
                return None
            content = ((resp.json().get('choices') or [{}])[0].get('message') or {}).get('content') or ''
            text = re.sub(r'^```(?:json)?\s*|\s*```$', '', content.strip(), flags=re.I)
            m = re.search(r'\[[\s\S]*\]', text)
            if not m:
                return None
            arr = json.loads(m.group(0))
            if not isinstance(arr, list):
                return None
            ch_to_cat = {
                'boss': 'production-images-boss',
                'wechat': 'production-images-wechat',
                'xhs': 'production-images-xhs',
                'moments': 'production-images-moments',
                'video': 'production-images-video',
            }
            out: list[dict[str, Any]] = []
            seen_en: set[str] = set()
            for item in arr:
                if not isinstance(item, dict):
                    continue
                q_zh = str(item.get('query') or '').strip()[:60]
                q_en = re.sub(
                    r'\b(?:insurance|financial|finance|policy|banking|skyscraper|building|claim|protection)\b',
                    '',
                    str(item.get('query_en') or ''),
                    flags=re.I,
                )
                q_en = re.sub(r'\s+', ' ', q_en).strip()[:80]
                if not q_zh or not q_en or len(q_en) < 3 or q_en.lower() in seen_en:
                    continue
                seen_en.add(q_en.lower())
                ch = str(item.get('media_channel') or 'boss').strip()
                if ch not in ch_to_cat:
                    ch = 'boss'
                out.append({
                    'query': q_zh,
                    'query_en': q_en,
                    'category_id': ch_to_cat[ch],
                    'media_channel': ch,
                    'structure_type': str(item.get('structure_type') or '人设场景图')[:24],
                    'reason': str(item.get('reason') or f'老板说明书 · {boss_name or industry or "人设匹配"}')[:60],
                })
                if len(out) >= max_queries:
                    break
            if out:
                _BOSS_PLAN_CACHE[cache_key] = (time.monotonic(), [dict(x) for x in out])
                return out
    except Exception:
        return None
    return None


def plan_boss_image_queries(
    persona: dict[str, Any],
    owner_manual_text: str = '',
    *,
    custom_keywords: list[str] | None = None,
    target_category_id: str | None = None,
    max_queries: int = 6,
    llm_config: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Derive tightly aligned visual search plans from 老板说明书 + 老板档案 persona."""
    from . import web_images as _wi

    industry = str(persona.get('industry') or '').strip()
    boss_name = str(persona.get('boss_name') or '').strip()
    excluded = [str(x).strip().lower() for x in (persona.get('excluded_terms') or []) if str(x).strip()]
    core_manual = _extract_boss_manual_core_answers(owner_manual_text)
    has_rich_manual = len(core_manual) >= 60 and '待核实，请替换为本人资料' not in core_manual
    corpus = (
        '\n'.join(filter(None, [industry, boss_name, core_manual[:2500]]))
        if has_rich_manual
        else '\n'.join(filter(None, [
            industry,
            boss_name,
            str(persona.get('summary') or ''),
            ' '.join(persona.get('positive_terms') or []),
            core_manual[:2500],
        ]))
    )

    def is_excluded(q: str) -> bool:
        low = q.lower()
        return any(ex and ex in low for ex in excluded)

    plans: list[dict[str, Any]] = []
    seen_q: set[str] = set()
    seen_en: set[str] = set()

    def push(query: str, query_en: str, cat_id: str, media_channel: str, structure_type: str, reason: str) -> None:
        q = str(query or '').strip()
        en = (query_en or '').strip() or _wi.chinese_to_visual_en(q, corpus[:240])
        if not q or q in seen_q or is_excluded(q):
            return
        if en and en.lower() in seen_en and not (custom_keywords and q in custom_keywords):
            return
        seen_q.add(q)
        if en:
            seen_en.add(en.lower())
        final_cat = (target_category_id or '').strip() or cat_id
        final_media = CATEGORY_TO_MEDIA_CHANNEL.get(final_cat, media_channel)
        plans.append({
            'query': q[:60],
            'query_en': en[:80],
            'category_id': final_cat,
            'media_channel': final_media,
            'structure_type': structure_type,
            'reason': reason,
        })

    for kw in (custom_keywords or []):
        cleaned = str(kw or '').strip()
        if cleaned:
            push(cleaned, _wi.chinese_to_visual_en(cleaned, corpus[:200]), 'production-images-boss', 'boss', '人设场景图', '自定义补充关键词')

    remaining = max(1, min(10, int(max_queries))) - len(plans)

    if remaining > 0 and llm_config and len(core_manual) >= 30:
        llm_plans = _plan_boss_queries_with_llm(
            core_manual,
            industry,
            boss_name,
            excluded,
            llm_config=llm_config,
            max_queries=remaining,
        )
        if llm_plans:
            for item in llm_plans:
                push(
                    item['query'],
                    item['query_en'],
                    item['category_id'],
                    item['media_channel'],
                    item['structure_type'],
                    item['reason'],
                )

    if len(plans) < max_queries:
        scored_rules: list[tuple[int, int, dict[str, Any]]] = []
        for idx, rule in enumerate(_SIGNAL_SCENE_CATALOG):
            hits = sum(1 for t in rule['triggers'] if t in corpus)
            if hits > 0:
                scored_rules.append((hits, -idx, rule))
        scored_rules.sort(reverse=True)
        for _hits, _neg_idx, rule in scored_rules:
            if len(plans) >= max_queries:
                break
            push(
                rule['query'],
                rule['query_en'],
                rule['category_id'],
                rule['media_channel'],
                rule['structure_type'],
                rule['reason'],
            )

    if len(plans) < min(3, max_queries):
        for q_zh, q_en, cat_id, media_ch, struct_type in _DEFAULT_BOSS_SLOTS:
            if len(plans) >= max_queries:
                break
            push(q_zh, q_en, cat_id, media_ch, struct_type, f'老板人设通用配图 · {industry or "专业服务"}')

    return plans[:max(1, min(10, int(max_queries)))]
