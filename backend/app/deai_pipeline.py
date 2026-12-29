"""Two-stage de-AI copywriting pipeline: extract clean logic outline first, then write off-script.

Why two stages:
1. Feeding a 2,400-char verbatim transcript alongside 16,000+ chars of stacked defensive rules forces
   LLMs into a lose-lose tradeoff: either obey every defensive rule and produce robotic legal-disclaimer
   prose ("AI flavor"), or write naturally and copy 25%–70% of the source phrasing (failing overlap checks).
2. Stage 1 (thinking disabled on reasoning models, ~5s) extracts a pure structural logic & numerical
   ledger with zero verbatim sentences copied from the source.
3. Stage 2 (low reasoning effort + slimmed ~4,500-char prompt, ~18–22s) writes completely off-script
   from the outline + Boss Manual + human-voice calibration, achieving <5% overlap, 85%–115% length
   fidelity, and authentic advisor tone simultaneously.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any
from urllib.parse import urlsplit

from .credits import post_chat_completions
from .integrations.transcript_corrector import apply_asr_glossary_fixes
from .writing import PUBLISH_COPY_INSTRUCTION, SKILLS, length_instruction, spoken_length

LOGGER = logging.getLogger(__name__)

TWO_STAGE_MIN_REFERENCE_CHARS = 300

DEAI_VOICE_CALIBRATION = (
    '\n【真人口播人味校准（核心要求 · 严禁 AI 客服腔）】\n'
    '你要像干了多年的熟人顾问面对面喝茶算账一样说话：直接、有态度、有生活画面感、句子长短错落。\n'
    '对比示范：\n'
    '- ❌ AI 客服腔（严禁这么写）：「三千九百一十三元摊到每个月大约是三百二十六元，这个数仅作家庭预算参考，不代表保费可以按月交。建议您联系参保地经办人员确认参保状态。今晚请拿出纸笔写下一个数。」\n'
    '- ✅ 真人顾问腔（要这样写）：「一年三千九百多块，摊下来其实不重，关键是这笔钱不能买偏了。先把医保这道地基打稳，地基不垫，后面买商业医疗险的价格和报销完全是两码事。」\n'
    '去 AI 味红线：\n'
    '1. 不要在正文每段后面插免责补丁（禁止反复写「以下仅作演示」「不代表实时报价」「问参保地经办人员」「请留好书面答复」）；合规边界只在整篇结尾用 1 句自然口语点明（如「具体能不能买、怎么报，还是以合同条款和最终承保结果为准」），把详细待核事项全部放进 fact_check 字段。\n'
    '2. 禁用 AI 套词与模板句：接住、稳稳地、拉满、极其、松弛、给到、扎心、硬核、反直觉、反常识、算一笔账、立住了、兜底、钩子、锚点、底层逻辑、收束、口径；禁用「不是……而是……」「先说结论」「不绕弯子」「今晚拿纸笔写下」和排比说教。\n'
    '3. 保留核心生活比喻和算账逻辑，用大白话把道理讲透，绝不洗成空洞的条款说明书。'
)


def is_reasoning_model_name(model_name: str) -> bool:
    low = (model_name or '').lower()
    return any(tok in low for tok in ('deepseek-flash', 'deepseek-v4', 'deepseek-r1', 'reasoner', 'qwq'))


def needs_large_output_budget(model_name: str) -> bool:
    """Models whose internal reasoning/thinking tokens count against `max_tokens`."""
    low = (model_name or '').lower()
    return is_reasoning_model_name(low) or any(tok in low for tok in ('gemini-3.1-pro', 'gemini-3-pro', 'gemini-3.5'))


def _is_apikey_fan(base_url: str) -> bool:
    try:
        return urlsplit(base_url or '').hostname == 'api.apikey.fan'
    except ValueError:
        return False


def should_run_two_stage_deai(ctx: dict[str, Any]) -> bool:
    """Enable two-stage off-script rewriting for material-backed copywriting with substantial transcripts."""
    if not isinstance(ctx, dict) or not ctx.get('structured_output'):
        return False
    skill = str(ctx.get('skill') or '')
    if skill not in ('viral-rewrite-writer', 'original-video-writer', 'gzh-writer', 'tietu-writer', 'moments-writer'):
        return False
    # Publish derivatives adapt the user's own approved generic draft; keep direct fidelity to parent draft.
    if ctx.get('publish_derivative'):
        return False
    ref = str(ctx.get('reference') or '').strip()
    return len(ref) >= TWO_STAGE_MIN_REFERENCE_CHARS


def extract_deai_logic_outline(
    app,
    *,
    base_url: str,
    api_key: str,
    model_name: str,
    reference_text: str,
    topic: str,
    skill: str,
    user_id: str = 'system',
    user_role: str = 'member',
) -> str | None:
    """Stage 1: Distill a verbatim transcript into a clean, sentence-free structural & factual outline."""
    cleaned_ref, _ = apply_asr_glossary_fixes(str(reference_text or '').strip())
    if len(cleaned_ref) < TWO_STAGE_MIN_REFERENCE_CHARS:
        return None
    ref_len = spoken_length(cleaned_ref)
    sys_prompt = (
        '你是内容结构拆解师。请把下面这段口播逐字稿拆解成一份「纯逻辑骨架与信息账本」，供另一位写手完全脱稿重写。\n'
        '硬性要求：\n'
        '1. 必须完整保留原视频的全部核心论点、分档/分类条件、关键数字与金额拆分关系、产品或方案对比逻辑、避坑细节以及生活化比喻的底层原理，绝不遗漏干货！\n'
        '2. 【严格脱稿防重合】：严禁摘抄原稿中任何连续 6 字以上的原话或原句式！所有要点必须改用第三人称笔记体/概念概括语来记录（例如用「用盖房子打地基类比医保对商业医疗险报价与报销的前置影响」代替原句）。\n'
        '3. 剥离原博主的个人隐私/家庭身份经历（如「我妈」「我很多客户」），只保留客观通用的行业规则、机制和场景痛点。\n'
        '4. 输出结构清晰的分点笔记（600–1200 字），包含：一、开场痛点与反差判断；二、逐段推进顺序与每段信息密度（标注对应占比）；三、关键数字/对比/分档清单；四、必保避坑点与结尾落点。直接输出纯文本笔记，不要写多余寒暄。'
    )
    user_prompt = (
        f'目标主题：{topic}\n'
        f'目标文体：{SKILLS.get(skill, (skill,))[0]}\n'
        f'原逐字稿总字数：约 {ref_len} 字\n\n'
        f'【原始口播逐字稿】\n{cleaned_ref[:12000]}'
    )
    payload: dict[str, Any] = {
        'model': model_name,
        'temperature': 0.2,
        'max_tokens': 2200,
        'messages': [
            {'role': 'system', 'content': sys_prompt},
            {'role': 'user', 'content': user_prompt},
        ],
    }
    if is_reasoning_model_name(model_name) and _is_apikey_fan(base_url):
        payload['thinking'] = {'type': 'disabled'}
    import httpx
    from .net_proxy import system_proxy_url

    transport = getattr(getattr(app, 'state', None), 'integration_transport', None) if app is not None else None
    detected_proxy = None if transport is not None else system_proxy_url(base_url)
    for attempt in range(1, 3):
        try:
            proxy = detected_proxy if (detected_proxy and attempt % 2 == 1) else None
            with httpx.Client(
                transport=transport,
                proxy=proxy,
                http2=False,
                timeout=httpx.Timeout(60.0, connect=25.0),
                follow_redirects=False,
                trust_env=False,
            ) as cli:
                resp = post_chat_completions(
                    app,
                    base_url=base_url,
                    api_key=api_key,
                    model=model_name,
                    payload=payload,
                    client=cli,
                    user_id=user_id,
                    user_role=user_role,
                    action_key='non_billable_rule_extract',
                    ref_kind='deai_outline_extract',
                    ref_id=skill,
                )
            if not resp.is_success:
                LOGGER.warning('Stage-1 deai outline extract returned HTTP %s; falling back to single-pass', resp.status_code)
                return None
            data = resp.json()
            content = str(((data.get('choices') or [{}])[0].get('message') or {}).get('content') or '').strip()
            if len(content) < 120:
                LOGGER.warning('Stage-1 deai outline too short (%d chars); falling back to single-pass', len(content))
                return None
            return content[:4500]
        except (httpx.ConnectTimeout, httpx.ConnectError, httpx.ProxyError, httpx.ReadTimeout, httpx.RemoteProtocolError) as exc:
            if attempt < 2:
                LOGGER.warning('Stage-1 deai outline extract transient error (%s); retrying once', type(exc).__name__)
                continue
            LOGGER.warning('Stage-1 deai outline extract failed (%s); falling back to single-pass', type(exc).__name__)
            return None
        except Exception as exc:
            LOGGER.warning('Stage-1 deai outline extract failed (%s); falling back to single-pass', type(exc).__name__)
            return None
    return None


def _extract_owner_manual_brief(ctx: dict[str, Any]) -> str:
    """Pull a single concise persona summary from prompt or writer snapshot without duplicating 5k JSON blobs."""
    prompt = str(ctx.get('prompt') or '')
    m = re.search(
        r'【已集成《老板说明书》[^\n]*】\n([\s\S]*?)(?=\n【|\n当前写手已审核|\n规则支持|\Z)',
        prompt,
    )
    if m and m.group(1).strip():
        return m.group(1).strip()[:1600]
    ws = ctx.get('writer_snapshot') or {}
    if not ws.get('is_system') and ws.get('skill_text'):
        return str(ws['skill_text']).strip()[:1600]
    for doc in ctx.get('sources') or []:
        if (doc.get('category_id') == 'owner-manual' or '老板说明书' in str(doc.get('title') or '')) and doc.get('excerpt'):
            return str(doc['excerpt']).strip()[:1600]
    return ''


def _extract_non_owner_sources(ctx: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for doc in ctx.get('sources') or []:
        if doc.get('category_id') == 'owner-manual' or '老板说明书' in str(doc.get('title') or ''):
            continue
        out.append({
            'id': doc.get('id'),
            'title': doc.get('title'),
            'excerpt': str(doc.get('excerpt') or '')[:1200],
        })
    return out[:6]


def _extract_avoid_titles(ctx: dict[str, Any]) -> str:
    prompt = str(ctx.get('prompt') or '')
    m = re.search(r'(【标题与表达差异化要求】[\s\S]*?)(?=\n选题口播审稿要求|\n【|\Z)', prompt)
    return m.group(1).strip()[:700] if m else ''


def _extract_strategy_brief(ctx: dict[str, Any]) -> str:
    strat = ctx.get('writing_strategy') or {}
    parts: list[str] = []
    koubo = strat.get('koubo')
    if isinstance(koubo, dict) and koubo.get('name'):
        parts.append(
            f'口播题材分型：{koubo["name"]}\n'
            + (f'分流依据：{koubo["reason"]}\n' if koubo.get('reason') else '')
            + (f'开场与切入角度：{koubo["audience_angle"]}\n' if koubo.get('audience_angle') else '')
            + '说明：各段篇幅按逻辑骨架中的相对占比自然展开，严禁套用生硬小标题或世界观模板；'
            '涉及体况核保时说清常见结论边界但用大白话表达，不要写成刻板条目。'
        )
    pack = strat.get('style_pack')
    if isinstance(pack, dict) and pack.get('primary_style'):
        parts.append(
            f'目标风格包：{pack["primary_style"]}'
            + (f'（辅风格：{pack["secondary_style"]}）' if pack.get('secondary_style') else '')
            + (f'\n切入重点：{pack["content_focus"]}' if pack.get('content_focus') else '')
        )
    return '\n'.join(parts).strip()


def build_deai_writing_prompt(ctx: dict[str, Any], outline: str) -> tuple[str, str]:
    """Stage 2: Build a sleek, non-duplicated, off-script writing prompt that avoids both AI flavor and overlap."""
    skill = str(ctx.get('skill') or 'viral-rewrite-writer')
    skill_label = SKILLS.get(skill, (skill,))[0]
    topic = str(ctx.get('topic') or '').strip()
    is_oral = skill in ('viral-rewrite-writer', 'original-video-writer')
    title_limit = 30 if skill in ('gzh-writer', 'tietu-writer') else 16

    system_prompt = (
        '你是经验丰富的中文内容主笔写手，擅长把复杂的专业问题讲成老朋友聊天一样自然、干脆、有温度的高转化内容。'
        '当前环境没有任何可用工具，严禁返回 tool_calls/function_call，必须直接输出合法纯 JSON 对象，不要加代码围栏。'
    )

    sections: list[str] = [
        f'【本次创作任务】\n文体：{skill_label}\n主题方向：{topic}',
    ]

    persona = _extract_owner_manual_brief(ctx)
    if persona:
        sections.append(
            '【写手人设与口吻边界（来自《老板说明书》— 请完全代入该口吻说话，未记载的资质/经历/具体公司费率不编造）】\n'
            + persona
        )

    strategy_brief = _extract_strategy_brief(ctx)
    if strategy_brief:
        sections.append('【结构与切入指引（相对占比参考）】\n' + strategy_brief)

    sections.append(DEAI_VOICE_CALIBRATION.strip())

    # Outline replaces raw verbatim transcript so the model writes completely off-script!
    sections.append(
        '【脱稿逻辑骨架与信息账本（已去除原话，请完全用你自己的口语重新讲透，绝不遗漏核心论点、数字关系与避坑逻辑）】\n'
        + outline
    )

    # Quantitative 85%–115% length anchor based on original transcript length
    len_block = length_instruction(ctx).strip()
    if len_block:
        sections.append(len_block)
    elif ctx.get('word_limit'):
        sections.append(f'【字数参考】正文上限 {ctx["word_limit"]} 字（含标点），按内容完整讲透自然展开。')

    # Verified knowledge (non-owner-manual only, avoiding triple duplication)
    kb_sources = _extract_non_owner_sources(ctx)
    if kb_sources:
        sections.append(
            '【已核验参考知识（事实依据请保留 [知识ID] 写入 fact_check，不放进 body）】\n'
            + json.dumps(kb_sources, ensure_ascii=False)
        )

    # Comments & demand (only if selected)
    comments = ctx.get('comments') or []
    if comments:
        sections.append('【读者评论视角（用于贴近真实疑问，不证明事实）】\n' + json.dumps(comments[:8], ensure_ascii=False))
    if ctx.get('demand_snapshot'):
        sections.append('【关联客户需求】\n' + json.dumps(ctx['demand_snapshot'], ensure_ascii=False))
    if ctx.get('topic_title'):
        sections.append(f'【二次改稿融合选题】\n{ctx["topic_title"]}')

    avoid_titles = _extract_avoid_titles(ctx)
    if avoid_titles:
        sections.append(avoid_titles)

    # Oral hygiene & format discipline (clean, concise, no redundant bloat)
    hygiene = [
        f'标题不超过 {title_limit} 字，自然抓人，不要跟历史标题撞车；封面字精炼补充痛点或反差，不复述标题。',
        '全程纯文本，不加 Markdown 井号、加粗星号或代码围栏，不加僵硬小标题，不用破折号（— / --），不写「评论区 / 私信领 / 加微信 / 扣1」等导流话术。',
    ]
    if is_oral:
        hygiene.append(
            '口播洁净要求：正文分号（；）必须为 0（改用句号或逗号）；正文避用「核」字'
            '（「核保」说「看身体状况/能不能过」，「核对」说「对一遍/查一遍」，「核心」说「关键」）；'
            '直接用短句自然口播，只放拍摄时可直接朗读的正文，不放 #话题 标签。'
        )
    hygiene.append('严禁承诺「一定赔 / 保证收益 / 绝对能过」；结尾用一句自然口语提醒以合同条款和最终承保结果为准即可。')
    sections.append('【格式与合规底线】\n' + '\n'.join(f'{i}. {line}' for i, line in enumerate(hygiene, 1)))

    demand_hl_hint = (
        '、demand_highlights（字符串数组，3–6 条核心客户需求要点）'
        if ctx.get('demand_mining_enabled')
        else ''
    )
    sections.append(
        '【输出 JSON 格式（直接返回纯 JSON，无代码围栏）】\n'
        f'字段：title（标题）、cover（封面文字）、body（纯正文）、publish_copy（发布配文简介）、'
        f'comment_insights（评论洞察）、fact_check（事实依据 [知识ID] 与待核清单）、extras（补充说明），均为字符串；'
        f'tags 为字符串数组{demand_hl_hint}。'
        + PUBLISH_COPY_INSTRUCTION
    )

    return system_prompt, '\n\n'.join(sections)
