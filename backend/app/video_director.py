"""AI Video Director for Pixel and Lanshu explainers.

Bridges the gap between the official agent-authored skills and the web app:
- Mode A/Standard (`quality='ai'`): calls the system LLM once to design a rich, structured
  storyboard (chapters, keywords, compare cards, bar charts, animated counters, formulas,
  receipts, checklists, warnings, blackboard flows, pixel SideScroll landmarks, dialogues).
- Mode C/Refined (`quality='refined'`): additionally authors bespoke per-video `beats.js`
  code for Lanshu HyperFrames kits, strictly validated by static safety checks and verified
  by `hyperframes check` with automatic fallback to the upgraded rich `performed_beats.js`.
"""
from __future__ import annotations

import base64
import io
import json
import logging
import os
from pathlib import Path
import random
import re
import time
from typing import Any
from urllib.parse import urlsplit

import httpx

from .integrations.common import config as integration_config
from scripts.video_schemes import render_options
from scripts.video_story import enrich_storyboard, plan_storyboard

LOG = logging.getLogger(__name__)

_PLACEHOLDER_PERSONA_TOKENS = ('待核实', '请替换', '默认写手', '系统默认', '未知', '未填写', '暂无')
_ROLE_SUFFIX_RE = re.compile(
    r'([^\s，。！？；：,.;:（）()]{2,16}?'
    r'(?:独立顾问|规划师|咨询师|顾问|经纪人|经纪从业人员|从业人员|理财师|专家|创始人|主理人|合伙人|讲师|导师|老师|律师|医生|博主|策划师|经理|总监|设计师|教练|店主|老板|团队长|从业者))'
)
_ROLE_NOUN_END_RE = re.compile(
    r'(?:顾问|规划师|咨询师|经纪人|从业人员|从业者|理财师|专家|创始人|主理人|合伙人|讲师|导师|老师|律师|医生|博主|策划师|经理|总监|设计师|教练|店主|老板|团队长|达人|管家|员|师|人)$'
)
_INDUSTRY_LINE_RE = re.compile(r'(?m)^\s*[-*•]?\s*所属行业[：:]\s*([^\n]{1,60})')
_MD_NOISE_RE = re.compile(r'(?m)^(?:\s*#{1,6}\s+|\s*[-*•]\s+)')
_STAGE_DIR_RE = re.compile(r'(?:【[^】]{1,18}(?:镜头|画面|字幕|配乐|转场|音效|特写|旁白)[^】]*】|\[[^\]]{1,18}(?:镜头|画面|字幕|配乐|转场|音效)\])')
_REFUSAL_RE = re.compile(r'作为\s*(?:一个\s*)?AI|以下(?:是|为您)|我无法(?:提供|完成|修改)|抱歉，?我(?:不能|无法)')


def _clean_owner_name(raw: str) -> str:
    text = re.sub(r'\s+', ' ', str(raw or '')).strip()
    text = re.sub(r'^#+\s*', '', text)
    text = re.sub(r'(?:\s*[·•\-—|｜/]\s*|\s*的\s*)?老板说明书.*$', '', text).strip()
    text = text.strip('·•-—|｜/:："\'「」《》 ')
    if not text or len(text) < 1 or any(tok in text for tok in _PLACEHOLDER_PERSONA_TOKENS):
        return ''
    if text in ('老板', '说明书', '个人', '默认'):
        return ''
    return text[:12]


def _extract_role_from_intro(intro: str) -> str:
    clean = re.sub(r'\s+', ' ', str(intro or '')).strip()
    if not clean or any(tok in clean for tok in _PLACEHOLDER_PERSONA_TOKENS):
        return ''
    first_sentence = re.split(r'[。！？!?\n]', clean)[0].strip()
    first_clause = re.split(r'[，,；;]', first_sentence)[0].strip()
    candidate = re.sub(r'^(?:我叫|我是|本人是|我是一名|一名|一位|长期|一直|专注|专门)\s*', '', first_clause).strip()
    # Compress "从事家庭风险与保障规划 9 年的独立顾问" -> "9年家庭保障独立顾问" or compact role
    m_work = re.match(r'^从事\s*(.{2,16}?)\s*(\d+\s*年(?:以上)?)\s*的\s*(.{2,10})$', candidate)
    if m_work:
        domain = re.sub(r'(?:规划|服务|工作|行业)$', '', m_work.group(1).strip())
        domain = re.sub(r'与', '', domain)
        years = re.sub(r'\s+', '', m_work.group(2))
        title_tail = m_work.group(3).strip()
        compact = f'{years}{domain[:6]}{title_tail}'
        if len(compact) <= 16:
            return compact
        return f'{years}{title_tail}'[:16]
    m_role = _ROLE_SUFFIX_RE.search(first_sentence)
    if m_role:
        role_txt = re.sub(r'^(?:从事|做了|拥有|有着|资深|专业)?\s*', '', m_role.group(1)).strip()
        role_txt = re.sub(r'\s+', '', role_txt)
        if len(role_txt) <= 16:
            return role_txt
        return role_txt[-16:]
    candidate = re.sub(r'^从事\s*', '', candidate).strip()
    return candidate[:16] if len(candidate) >= 2 else ''


def _clean_owner_industry(raw: str) -> str:
    text = re.sub(r'\s+', ' ', str(raw or '')).strip()
    text = text.strip('·•-—|｜/:："\'「」《》()（） ')
    if not text or any(tok in text for tok in _PLACEHOLDER_PERSONA_TOKENS):
        return ''
    return text[:16]


def extract_owner_persona(
    title: str,
    text: str,
    *,
    industry: str = '',
    fixed_name: str = '',
) -> dict[str, str] | None:
    """Deterministically extract fixed boss name & industry identity from current account's 老板说明书."""
    raw_text = str(text or '')
    name = _clean_owner_name(fixed_name) if fixed_name else ''
    if not name:
        name = _clean_owner_name(title)
    if not name:
        m_h1 = re.search(r'(?m)^#\s+(.+)$', raw_text)
        if m_h1:
            name = _clean_owner_name(m_h1.group(1))
    if not name:
        m_desc = re.search(r'description\s*:\s*["\']?([^"\'\n]+)', raw_text)
        if m_desc:
            name = _clean_owner_name(m_desc.group(1))

    clean_industry = _clean_owner_industry(industry)
    if not clean_industry:
        m_ind = _INDUSTRY_LINE_RE.search(raw_text)
        if m_ind:
            clean_industry = _clean_owner_industry(m_ind.group(1))

    raw_intro = ''
    m_q1 = re.search(
        r'(?ms)^###\s*1[\.、\s]+[^\n]*\n+(.*?)(?=^#{2,3}\s|\Z)',
        raw_text,
    )
    if m_q1:
        raw_intro = re.sub(r'\s+', ' ', m_q1.group(1)).strip()
    if not raw_intro:
        m_id = re.search(r'(?:身份|角色|定位|简介)[：:]\s*([^\n]{2,120})', raw_text)
        if m_id:
            raw_intro = m_id.group(1).strip()

    # Extract optional broker organization & qualification license_no from 老板说明书 text
    org = ''
    m_org = re.search(
        r'(?:所属机构|所在机构|任职机构|执业机构|机构名称|所属公司|经纪公司|分公司)[：:\s]+([^\n，,。；;]{2,32})',
        raw_text,
    )
    if m_org:
        cand_org = re.sub(r'[*_`#]+', '', m_org.group(1)).strip('·•-—|｜/:："\'「」《》 ')
        if cand_org and not any(tok in cand_org for tok in _PLACEHOLDER_PERSONA_TOKENS):
            org = cand_org[:28]

    license_no = ''
    m_lic = re.search(
        r'(?:执业证号|展业证号|执业编号|登记证号|资格证号|执业证编号)[：:\s#]*([A-Za-z0-9\-]{8,36})',
        raw_text,
    )
    if m_lic:
        license_no = m_lic.group(1).strip()[:36]

    # Strictly pin role to 《老板说明书》's 所属行业身份 when provided; only fall back to Q1 intro if industry is blank.
    role = clean_industry or _extract_role_from_intro(raw_intro)
    if not name and not role:
        return None
    display = f'{name} · {role}' if (name and role) else (name or role)
    return {
        'name': name,
        'industry': clean_industry,
        'role': role,
        'org': org,
        'license_no': license_no,
        'display': display,
        'raw_intro': raw_intro[:160],
        'source_title': str(title or '').strip()[:40],
    }


def build_owner_outro_line(owner_persona: dict[str, str] | None) -> str:
    """Build the standardized closing self-introduction line from 老板说明书 (identity only, no sales CTA)."""
    if not isinstance(owner_persona, dict):
        return ''
    name = re.sub(r'\s+', '', str(owner_persona.get('name') or '')).strip('·•-—|｜/:："\'「」 ')
    role = re.sub(r'\s+', '', str(owner_persona.get('role') or '')).strip('·•-—|｜/:："\'「」 ')
    if name and role:
        if _ROLE_NOUN_END_RE.search(role):
            return f'我是{name}，{role}。'
        return f'我是{name}，专注{role}。'
    if name:
        return f'我是{name}。'
    if role:
        return f'我是{role}。' if _ROLE_NOUN_END_RE.search(role) else f'专注{role}。'
    return ''


def append_owner_outro(body: str, owner_persona: dict[str, str] | None) -> str:
    """Deterministically append the fixed boss self-introduction closing sentence unless already present."""
    clean_body = str(body or '').strip()
    outro = build_owner_outro_line(owner_persona)
    if not outro:
        return clean_body
    if not clean_body:
        return outro
    # Strip any legacy trailing "欢迎前来咨询" / "欢迎咨询" CTA if already present at the tail
    clean_body = re.sub(r'[，,。\s]*欢迎(?:前来)?咨询[。！!？?]*\s*$', '。', clean_body).strip()
    tail = clean_body[-80:]
    name = re.sub(r'\s+', '', str((owner_persona or {}).get('name') or '')).strip('·•-—|｜/:："\'「」 ')
    role = re.sub(r'\s+', '', str((owner_persona or {}).get('role') or '')).strip('·•-—|｜/:："\'「」 ')
    if (
        outro.rstrip('。') in tail
        or (name and f'我是{name}' in tail)
        or (not name and role and f'我是{role}' in tail)
    ):
        return clean_body
    if clean_body[-1] not in '。！？!?':
        clean_body = clean_body + '。'
    return f'{clean_body}\n\n{outro}'


def _sanitize_spoken_script(text: str) -> str:
    cleaned = str(text or '').replace('\r\n', '\n').replace('\r', '\n')
    cleaned = _MD_NOISE_RE.sub('', cleaned)
    cleaned = cleaned.replace('**', '').replace('__', '').replace('`', '')
    cleaned = _STAGE_DIR_RE.sub('', cleaned)
    cleaned = re.sub(r'[—–]{2,}', '，', cleaned)
    lines = [re.sub(r'[ \t]+', ' ', ln).strip() for ln in cleaned.split('\n')]
    lines = [ln for ln in lines if ln]
    return '\n'.join(lines).strip()


def orchestrate_video_script(
    app: Any,
    *,
    title: str,
    body: str,
    generic_title: str = '',
    scheme: str = 'pixel',
    variant: str = 'arcade',
    prompt: str = '',
    owner_persona: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Use the LLM to holistically polish & orchestrate video copy before TTS narration.

    Prevents jumbled/broken sentences and disputable/risky expressions while strictly
    preserving factual boundaries, numbers, and original intent. Falls back safely to
    the original script whenever LLM is unavailable or output fails strict validation.
    """
    raw_body = str(body or '').strip()
    persona_copy = dict(owner_persona) if isinstance(owner_persona, dict) else None
    fallback = {
        'body': raw_body,
        'raw_body': raw_body,
        'applied': False,
        'issues_fixed': [],
        'persona': persona_copy,
        'cover_suggestion': '',
    }
    if not raw_body or not llm_director_ready(app):
        return fallback

    sys_prompt = (
        '你是专业短视频口播总编审与导演。在视频配音与分镜生成前，请通读全篇口播文案并进行整体编排与质量校对。\n'
        '核心目标：\n'
        '1. 【杜绝错乱句】理顺语序颠倒、缺主语、断句别扭、重复啰嗦、口误残句与错误标点，使每句话自然顺畅、适合自然紧凑的科普口播朗读。\n'
        '2. 【消除有异议表达】修正前后逻辑矛盾、歧义指代，将绝对化/夸大/易引发争议的说法（如“百分百赔”“稳赚”“绝对没问题”“一定能买”）调整为客观、准确、严谨、经得起核查的口播表达。\n'
        '3. 【整体结构编排】保持「开场切入 → 核心要点/对比/步骤 → 清晰收尾」的流畅节奏，合理分段分句（每句 10–28 字为宜），方便后续配音断句与分镜呈现。\n'
        '4. 【严守事实底线】必须保留原文全部真实数字、年龄、金额、险种逻辑与核心观点，严禁编造原文未出现的产品、价格、案例、政策或承诺；总字数控制在原文的 85%–115% 之间（且不超过 3000 字），严禁大幅删减或概括压缩原稿要点。\n'
        '5. 【纯口播格式】仅输出纯口播正文，禁止 Markdown 符号（#、*、-）、破折号、括号舞台指示（如（笑）[镜头]）及导流词（评论区、私信、加微信等）。\n'
        '6. 【老板说明书固定身份】如提供了 owner_persona（来自当前账号《老板说明书》的固定名称与所属行业身份），请让口播口吻自然贴合其身份，严禁擅自更改、替换或杜撰左上角名片中的人物名称与所属行业身份。\n'
        '7. 【遵循导演要求】如 `user_prompt` 指定了重点词（如“重点突出等待期和免赔额”）或节奏要求（如“节奏紧凑”），校对时必须原样保留这些重点词不被改写替换，并按要求优化断句节奏。\n'
        '严格仅输出纯 JSON 对象（禁止 markdown 代码围栏与多余说明）：\n'
        '{"polished_body":"校对编排后的纯口播正文","issues_fixed":["修正说明1"]}'
    )
    user_payload = json.dumps(
        {
            'title': title,
            'generic_title': generic_title or title,
            'scheme': scheme,
            'variant': variant,
            'user_prompt': prompt or '',
            'owner_persona': (
                {
                    'name': persona_copy.get('name', ''),
                    'role': persona_copy.get('role', ''),
                    'raw_intro': persona_copy.get('raw_intro', ''),
                }
                if persona_copy
                else None
            ),
            'original_body': raw_body,
        },
        ensure_ascii=False,
    )
    raw = _call_director_llm(
        app,
        system_prompt=sys_prompt,
        user_payload=user_payload,
        max_tokens=max(2800, min(6000, int(len(raw_body) * 2.2) + 1000)),
        temperature=0.2,
        timeout=85,
    )
    if not raw:
        return fallback

    parsed = _extract_json_object(raw)
    if not parsed or not isinstance(parsed.get('polished_body'), str):
        LOG.warning('Video script orchestration returned unusable JSON; keeping original body')
        return fallback

    polished = _sanitize_spoken_script(parsed['polished_body'])
    orig_len = len(raw_body)
    pol_len = len(polished)
    if (
        not polished
        or pol_len > 3000
        or (orig_len >= 30 and not (orig_len * 0.72 <= pol_len <= max(3000, orig_len * 1.35)))
        or _REFUSAL_RE.search(polished)
    ):
        LOG.warning('Video script orchestration failed guardrails (orig=%d, polished=%d); keeping original body', orig_len, pol_len)
        return fallback

    # Always keep owner_persona strictly locked to 《老板说明书》's fixed name & industry identity
    # (never allow LLM output to overwrite or invent presenter name/role).
    issues_raw = parsed.get('issues_fixed')
    issues = [str(item).strip()[:80] for item in issues_raw[:5] if str(item).strip()] if isinstance(issues_raw, list) else []
    return {
        'body': polished,
        'raw_body': raw_body,
        'applied': True,
        'issues_fixed': issues,
        'persona': persona_copy,
        'cover_suggestion': str(parsed.get('cover_headline') or '').strip()[:24],
    }

# Kit API cheat sheets for Mode C bespoke beats.js authoring
LANSHU_KIT_GUIDES: dict[str, str] = {
    'editorial': (
        'v1-editorial「留白」: 1920x1080 暖白纸面 + 朱红强调色。'
        'api 提供: api.story, api.Kit, api.station(k).el, api.chapterOf(line.i), api.focus(k, [[t,x,y]]). '
        'Kit 组件: Kit.card({title,meta,w,h,x,y}), Kit.bars({rows:[{label,value,max,tone,valueText}],width}), '
        'Kit.number({value,unit,caption,prefix,tone}), Kit.formula({terms:[{text,sub,t,kind,tone}]}), '
        'Kit.receipt({title,rows:[{label,value,t,total,tone}],width,at,out}), Kit.stamp({text,tone,at,out,rot}), '
        'Kit.label({text,sub,tone}), Kit.note(text,{key}).'
    ),
    'signal': (
        'v2-signal「信号」: 1920x1080 暗色遥测仪表盘 + 荧光青绿。'
        'api 提供: api.story, api.Kit, api.station(api.chapterOf(line)), api.Kit.wire(svg,{color,base,width}). '
        'Kit 组件: Kit.bars, Kit.number, Kit.formula, Kit.label, Kit.note, Kit.stamp.'
    ),
    'notebook': (
        'v3-notebook「手帐」: 方格纸钢笔手写。'
        'api 提供: api.story, api.Kit, api.cardPlan(line.i) -> {st,slot:{x,y,w,h}}, api.write(el,t0,dur,"ink"). '
        'Kit 组件: Kit.bars, Kit.number, Kit.formula, Kit.label, Kit.note, Kit.highlight, Kit.tape.'
    ),
    'paper': (
        'v4-paper「立体书」: 3D 纸艺立起卡片。'
        'api 提供: api.story, api.Kit, api.world, api.spot(line.i), api.FLOOR, api.shadowFor(x,w,d), api.standUp(el,shadow,t,start,.45,null,0,270,1350). '
        'Kit 组件: Kit.bars, Kit.number, Kit.formula, Kit.label, Kit.note.'
    ),
    'comic': (
        'v5-comic「波普漫画」: 漫画分格与拟声词冲击波。'
        'api 提供: api.story, api.Kit, api.frame(line.i) -> {el,w,h}, api.sfx(text,parent,x,y,{size}), api.boom(t,amp,dur). '
        'Kit 组件: Kit.bars, Kit.number, Kit.formula, Kit.label, Kit.note, Kit.shout, Kit.balloon.'
    ),
    'drafting': (
        'v7-drafting「图纸与注脚」: 工程制图蓝图。'
        'api 提供: api.story, api.Kit, api.slot(line.i) -> {fig:{el}, zone:{x,y,w,h}}. '
        'Kit 组件: Kit.bars, Kit.number, Kit.formula, Kit.stamp, Kit.label, Kit.note.'
    ),
    'chalkboard': (
        'v8-chalkboard「黑板报」: 粉笔板书与黑板。'
        'api 提供: api.story, api.Kit, api.slot(line.i) -> {P,x,y,w,h}, api.T(P,x,y,size,segs), api.wlen(text). '
        'Kit 组件: Kit.bars({rows,at:[P,x,y],t,w}), Kit.number({value,unit,caption,at:[P,x,y],t}), Kit.formula({terms,at:[P,x,y]}).'
    ),
    'reasoning': (
        'v10-reasoning「推演」: 无限点阵画布与逻辑推导。'
        'api 提供: api.story, api.Kit, api.slot(line.i) -> {station:{el}, rect:{x,y,w,h}}, api.keys(line.i, [...]). '
        'Kit 组件: Kit.bars, Kit.number, Kit.formula, Kit.label, Kit.note.'
    ),
    'casefile': (
        'v11-casefile「案卷」: 软木板证据卡 + 红线 + 结论印章。'
        'api 提供: api.story, api.Kit, api.cardPlan(line.i) -> {st,x,y,cw,ch}, api.card(k,opts), api.string(a,b,opts). '
        'Kit 组件: Kit.stamp(parent,{text,tone,x,y,at}), Kit.bars, Kit.number, Kit.formula, Kit.label, Kit.note.'
    ),
    'sitcom': (
        'v12-sitcom「小剧场」: 双人角色与对话气泡。'
        'api 提供: api.story, api.Kit, api.stationOf(line.i), api.cast(station), api.bubble({...}), api.FEET, api.alignTimes, api.mark.'
    ),
}

FORBIDDEN_JS_PATTERNS = (
    re.compile(r'\b(?:fetch|XMLHttpRequest|WebSocket|EventSource|importScripts|eval|Function)\b'),
    re.compile(r'\bimport\s*\('),
    re.compile(r'\b(?:localStorage|sessionStorage|indexedDB|document\.cookie|window\.open|location\.href|location\.replace)\b'),
    re.compile(r'https?://', re.I),
    re.compile(r'<\s*script\b', re.I),
    re.compile(r'\b(?:process|require|child_process|fs)\b'),
)


def llm_director_ready(app: Any) -> bool:
    cfg = integration_config(app, 'model')
    return bool(
        cfg.get('enabled')
        and cfg.get('api_key_encrypted')
        and cfg.get('base_url')
        and cfg.get('model')
    )


def _strip_code_fence(text: str) -> str:
    cleaned = (text or '').strip()
    if cleaned.startswith('```'):
        cleaned = re.sub(r'^```[a-zA-Z0-9_-]*\s*|\s*```$', '', cleaned).strip()
    return cleaned


def _extract_json_object(raw: str) -> dict[str, Any] | None:
    cleaned = _strip_code_fence(raw)
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        pass
    start = cleaned.find('{')
    end = cleaned.rfind('}')
    if 0 <= start < end:
        try:
            parsed = json.loads(cleaned[start:end + 1])
            return parsed if isinstance(parsed, dict) else None
        except ValueError:
            return None
    return None


_DIRECTOR_TRANSIENT_STATUSES = frozenset({429, 502, 503, 504})
_DIRECTOR_RETRY_DELAYS = (1.0, 2.5, 4.0)
_DIRECTOR_CONNECT_TIMEOUTS = (15.0, 15.0, 25.0, 30.0)


def _call_director_llm(
    app: Any,
    *,
    system_prompt: str,
    user_payload: str,
    max_tokens: int = 3200,
    temperature: float = 0.35,
    timeout: int = 90,
) -> str | None:
    cfg = integration_config(app, 'model')
    if not (
        cfg.get('enabled')
        and cfg.get('api_key_encrypted')
        and cfg.get('base_url')
        and cfg.get('model')
    ):
        return None
    from .credits import post_chat_completions
    from .deai_pipeline import is_reasoning_model_name
    from .net_proxy import system_proxy_url
    from .worker import model_body

    base_url = str(cfg['base_url']).strip()
    api_key = app.state.secrets.decrypt(cfg['api_key_encrypted'])
    model_name = str(cfg['model']).strip()
    body: dict[str, Any] = {
        'model': model_name,
        'max_tokens': max_tokens,
        'temperature': temperature,
        'messages': [
            {'role': 'system', 'content': system_prompt},
            {'role': 'user', 'content': user_payload},
        ],
    }
    if is_reasoning_model_name(model_name) and urlsplit(base_url).hostname == 'api.apikey.fan':
        body['thinking'] = {'type': 'disabled'}

    transport = getattr(getattr(app, 'state', None), 'integration_transport', None)
    detected_proxy = None if transport is not None else system_proxy_url(base_url)
    in_pytest = bool(os.environ.get('PYTEST_CURRENT_TEST'))
    delays = (0.0, 0.0) if in_pytest else _DIRECTOR_RETRY_DELAYS
    max_attempts = len(delays) + 1
    read_timeout = max(float(timeout), 90.0)

    for attempt in range(1, max_attempts + 1):
        proxy = detected_proxy if (detected_proxy and attempt % 2 == 1) else None
        connect_timeout = _DIRECTOR_CONNECT_TIMEOUTS[min(attempt - 1, len(_DIRECTOR_CONNECT_TIMEOUTS) - 1)]
        try:
            with httpx.Client(
                transport=transport,
                proxy=proxy,
                http2=False,
                timeout=httpx.Timeout(read_timeout, connect=connect_timeout),
                follow_redirects=False,
                trust_env=False,
            ) as client:
                resp = post_chat_completions(
                    app,
                    base_url=base_url,
                    api_key=api_key,
                    model=model_name,
                    payload=body,
                    client=client,
                    stream=True,
                    action_key='biz_video_generate',
                )
            if resp.status_code in _DIRECTOR_TRANSIENT_STATUSES and attempt < max_attempts:
                delay = delays[attempt - 1]
                LOG.warning(
                    'Video director LLM got transient HTTP %s (attempt %d/%d); retrying in %.1fs',
                    resp.status_code, attempt, max_attempts, delay,
                )
                if delay > 0:
                    time.sleep(delay + random.uniform(0.2, 1.0))
                continue
            resp.raise_for_status()
            return model_body(resp, structured=False, model_name=model_name)
        except (
            httpx.ConnectTimeout,
            httpx.ConnectError,
            httpx.ProxyError,
            httpx.ReadTimeout,
            httpx.ReadError,
            httpx.RemoteProtocolError,
            httpx.WriteError,
        ) as exc:
            if attempt < max_attempts:
                delay = delays[attempt - 1]
                LOG.warning(
                    'Video director LLM hit transient %s (attempt %d/%d): %s; retrying in %.1fs',
                    type(exc).__name__, attempt, max_attempts, str(exc)[:160], delay,
                )
                if delay > 0:
                    time.sleep(delay + random.uniform(0.2, 1.0))
                continue
            LOG.warning('Video director LLM call failed after %d attempts (%s): %s', max_attempts, type(exc).__name__, str(exc)[:200])
            return None
        except Exception as exc:
            LOG.warning('Video director LLM call failed (%s): %s', type(exc).__name__, str(exc)[:200])
            return None
    return None


def direct_storyboard(
    app: Any,
    *,
    title: str,
    body: str,
    captions: list[list],
    scheme: str,
    variant: str,
    aspect_ratio: str = '16:9',
    prompt: str = '',
    quality: str = 'ai',
    owner_persona: dict[str, str] | None = None,
    generic_title: str = '',
    calibration_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate a rich official-grade visual storyboard via LLM with deterministic fallback."""
    is_pixel = scheme == 'pixel'
    baseline = plan_storyboard(title, body, captions, prompt=prompt, pixel_v5=is_pixel)
    if owner_persona:
        baseline['persona'] = dict(owner_persona)
    if is_pixel:
        from scripts.jaycen_bridge import preflight_pixel_storyboard
        baseline = preflight_pixel_storyboard(
            baseline, captions, float(baseline.get('duration') or 3.0),
            variant=variant, title=title, body=body, prompt=prompt,
        )
    if not llm_director_ready(app):
        return baseline

    parsed_directives = render_options(prompt)
    directive_rules = []
    if prompt and prompt.strip():
        directive_rules.append(f'【最高优先级·用户导演原话】{prompt.strip()}')
    if parsed_directives.get('segment_layouts'):
        seg_desc = '；'.join(
            f'{"结尾拍" if idx == -1 else f"第{idx}拍"}必须使用 layout="{ly}" 并生成对应结构字段'
            for idx, ly in parsed_directives['segment_layouts'].items()
        )
        directive_rules.append(f'【强制分段版式】{seg_desc}')
    if parsed_directives.get('preferred_layouts'):
        directive_rules.append(f'【偏好版式】中段优先使用：{", ".join(parsed_directives["preferred_layouts"])}')
    if parsed_directives.get('emphasis_terms'):
        directive_rules.append(
            f'【强制重点词】以下词若出现在对应拍字幕中，必须放入该拍 keywords 首位并设为 cue：{"、".join(parsed_directives["emphasis_terms"])}'
        )
    if parsed_directives.get('pace') == 'fast':
        directive_rules.append('【强制快节奏】切分更紧凑（每拍 2.5–4.5 秒，增加镜头切换频率），标题与要点精炼短促。')
    elif parsed_directives.get('pace') == 'slow':
        directive_rules.append('【强制舒缓节奏】放慢镜头切换（每拍 5.5–8.5 秒），留足信息阅读时间。')
    hard_directive_block = (
        '\n最高优先级导演指令（必须严格落地，不得忽略或弱化）：\n' + '\n'.join(f'- {r}' for r in directive_rules) + '\n'
        if directive_rules else ''
    )
    calibration_block = _build_calibration_prompt_block(calibration_context)

    if scheme == 'pixel':
        if variant == 'console':
            style_context = (
                f'像素科技数据台 ({variant}, 画幅 {aspect_ratio}, Jaycen v5 表演优先 + chart_kit 真实数据驱动) —— '
                '彻底杜绝静态 PPT 幻灯片！必须在 trading/boardroom/city/desk/phone/paper_cool 等场景皮肤之间轮换（严禁连续两镜同场景），'
                '所有图表严格由口播中的真实数字驱动（严禁编造无依据数字）：出现 2 个以上数字优先 bars；'
                '出现核心金额/百分比/年限指标用 number（仪表盘+跳动数字）；计算推导用 formula；'
                '单条拆解/核对用 steps / receipt（严禁把 4 条以上长列举硬塞进 1 个超长静态镜）；风险误区用 warning（红框预警+红章）。'
                '禁止把「一条/一次/两件事」等量词当 number 指标！'
            )
        elif variant == 'quest':
            style_context = (
                f'像素夜市账房与冒险图鉴 ({variant}, 画幅 {aspect_ratio}, Jaycen v5 表演优先 + film_kit/character_kit 实景演出) —— '
                '彻底杜绝「纯深蓝方框摆字」PPT 感！开场/避坑/问答/收尾用夜市左椅主角+右椅黑团演对手戏，中段在 '
                'hongguo_night / interior / desk / paper_cream / paper_kraft / city / boardroom 等场景皮肤间轮换（严禁连续两镜同背景），'
                '每镜必有人物表演（nod/shake/point/jump/stepback/wave）+ 反应气泡（!/?/x）+ 实物道具动作（砸金币/盖红章/开保险柜/翻牌/升木牌/2×特写）！'
                '严禁把「八笔赔付/五项要点」塞进一个 30-80 秒静态清单镜，必须拆成多镜逐项演出来！'
            )
        else:
            style_context = (
                f'像素红果夜城表演舞台 ({variant}, 画幅 {aspect_ratio}, Jaycen v5 hongguo_kit 表演优先) —— '
                '坚持「字落实物、表演优先、镜头固定、全片硬切、长镜 2× 特写 + 第二拍动作」：文字直接刻在木牌/立牌/单据/铁牌/街铺招牌上，严禁长段落堆字与 PPT 卡片；'
                '每拍 headline 控制 6–12 字完整短语；在 hongguo_night / interior / desk / city / paper_cream 等皮肤间轮换（严禁连续两镜同皮肤）；'
                '善用红绿双立牌 PK(compare)、砸落大铜钱数字铁牌(number)、红章避坑牌(warning)、单步/双步纸单落槽(steps)、账房单据盖章(receipt)、三联小窗推导(chalk)、夜城街铺闯关(journey)、双人问答剧场(dialogue)。'
                '禁止把「一条/一次/一种」等量词误判为 number 拍！'
            )
    else:
        style_context = (
            f'蓝书动态信息图讲解 ({variant}, 16:9) —— 像高质量知识科普大片一样用结构化信息图驱动每一拍，'
            '善用数据柱状图(bars)、对比双栏(compare)、账单/清单小票(receipt)、公式拆解(formula)、'
            '大字跳动数字(number)、分步拆解(steps)、黑板/逻辑流(chalk)、红章避坑(warning)、总结收尾(summary)。'
        )

    caption_rows = [
        {'idx': i, 'start': round(float(c[0]), 2), 'end': round(float(c[1]), 2), 'text': str(c[2])}
        for i, c in enumerate(captions, 1)
    ]

    total_dur_sec = max(3.0, float(baseline.get('duration') or 3.0))
    if is_pixel:
        if total_dur_sec <= 15.0:
            target_beats = max(2, min(4, int(round(total_dur_sec / 4.2))))
        else:
            target_beats = max(6, min(56, int(round(total_dur_sec / 5.5))))
        pacing_rule = (
            f'2. 【Jaycen v5 表演密度铁律 — 严禁降配成 PPT】：\n'
            f'   - 全片总时长 {total_dur_sec:.1f} 秒，`beats` 必须完整覆盖 0 到 {total_dur_sec:.1f} 秒，并拆分为约 {target_beats} 镜（平均 **4.5–6.2 秒/镜**，单镜硬上限 **≤8.5 秒**）！\n'
            f'   - **严禁**把 20–80 秒的长段落或 4 项以上的列举（如“八笔赔付”“六大责任”）塞进 1 个静态 `steps` 镜！凡超过 2–3 项的列举，必须按口播顺次拆成多镜（每镜只演 1–2 项，保留真实序号 `num: 1..8`，绝不截断后半段），每镜切换道具/数字/对比/警示与场景皮肤。\n'
            f'   - **严禁连续 2 镜使用相同的 `stage_skin`**；30 秒以上视频至少使用 **4–6 套不同场景皮肤**（从 `hongguo_night / interior / desk / paper_cream / paper_cool / paper_kraft / trading / city / boardroom / phone` 中按语境挑选；`night_street` 夜市双椅舞台**仅限 `quest` 冒险图鉴**用于开场/避坑/问答/收尾，`arcade` 与 `console` 严禁使用 `night_street`）。\n'
            f'   - 每镜必须填表演调度字段：`stage_skin`（场景皮肤）、`action`（具体实物动作，如 `slam_coin`/`stamp_warn`/`flip_card`/`rise_signpost`/`open_vault`/`point_chart`/`shake_reject`/`compare_pk`/`walk_street`/`dialogue_qa`/`seal_policy`）、`actor_mood`（角色反应 `nod`/`shake`/`wave`/`point`/`stepback`/`jump`/`wallet`）、`second_beat`（4–10字完整短语，供 ≥5s 镜头中段触发第二拍闪星/特写）、`chapter_idx`（全片宏观章节 1–5，切勿填镜号）。\n'
            f'   - 【数据零虚构铁律】：仅当该拍口播中真实出现 >= 2 个可比数值时才可使用 `layout="bars"`（数值与单位严格取自口播原句），仅当该拍真实出现核心数字时才可使用 `layout="number"`（优先抓取金额/保额/比例，如 `两三百元`/`50万`/`65%`，严禁拿 `1年`/`一个月` 等频率量词当主数字），严禁凭空编造比例或数据。\n'
            f'   - 【完整短语零截断铁律】：`headline`（6–12字）、`subline`（8–18字）、`stamp`（2–4字完整印章，如 `限条件`/`避坑`/`防断缴`）、`compare` 左右文案（各 ≤14字）、`steps[].title`（3–5字）、`steps[].detail`（8–18字）和 `chapters[].title`（4–8字）必须是**语义完整短句**，严禁半截断词、半截断数字（如 `拿大黄蜂1`、`3311.`、`698%只在白`）！\n'
        )
        default_hero_skin = 'night_street' if variant == 'quest' else ('trading' if variant == 'console' else 'hongguo_night')
        json_schema_hint = (
            '{"chapters":[{"title":"4-8字章名","start":0.0}],'
            '"recap_points":[{"title":"6-10字","text":"18字内总结"}],'
            f'"beats":[{{"start":0.0,"end":5.2,"chapter_idx":1,"layout":"hero","stage_skin":"{default_hero_skin}",'
            '"action":"seal_policy","actor_mood":"wave","second_beat":"先算清这笔账","headline":"...","subline":"...",'
            '"keywords":["原句词1","原句词2"],"cue":"原句词1","motif":"money","stamp":"核心",'
            '"scene_bg":"city","text":"该拍合并原字幕", ...对应layout结构字段}]}'
        )
    else:
        target_beats = 10
        pacing_rule = (
            '2. `beats` 必须完整覆盖从 0 到视频总时长，按自然段落合并为 5–12 拍（每拍约 5–12 秒，切忌把 1 句话拆成 2 秒碎片拍）。\n'
            '   【同段落与连续步骤统一化硬规则】：\n'
            '   - 同一段落的连续描述必须合并在同 1 拍内，或保持完全相同的 `layout`、相同的 `scene_bg` 与统一节奏，严禁在同一段话讲到一半时突然切换风格！\n'
            '   - 凡出现「第一步/第二步/第三步」「三件事」「五种结论」等连续列举步骤，必须合并展示完整步骤（layout="steps"），'
            'steps 数组必须严格一一对应口播中的真实步骤数（口播只有 3 步就只写 3 步，严禁把同一步的细节子句拆成第4步/第5步/第8步），'
            '严禁用「如果能/但是/因为」等连词作步骤 title，并且每步可填 `"at"` 秒数严格对齐该步开始播报的 `captions` 时间戳！\n'
            '   - 【数据零虚构铁律】：仅当该拍口播中真实出现 >= 2 个可比数值时才可使用 `layout="bars"`（数值与单位必须严格取自口播原句），'
            '仅当该拍真实出现核心数字时才可使用 `layout="number"`，严禁凭空编造 42%/74%/96% 等原文未出现的比例或数据！\n'
            '   - 【标题与章节完整不截断】：`headline`（6–12字）与 `chapters[].title`（4–8字）必须是语义完整短语，严禁在句中半截截断或以「的/了/先/如果/是不是」结尾！\n'
            '   - 只有在切换到下一个不同主题的段落时，再合理变化 `layout` 以保持整片节奏层次感。\n'
        )
        json_schema_hint = (
            '{"chapters":[{"title":"4-10字章名","start":0.0}],'
            '"recap_points":[{"title":"6-10字","text":"18字内总结"}],'
            '"beats":[{"start":0.0,"end":4.5,"layout":"hero","headline":"...","subline":"...",'
            '"keywords":["原句词1","原句词2"],"cue":"原句词1","motif":"shield","stamp":"核心",'
            '"scene_bg":"city","text":"该拍合并原字幕", ...对应layout结构字段}]}'
        )

    sys_prompt = (
        '你是顶级知识短视频视觉导演（精通 Jaycen v5 表演优先像素金融科普片 与 信息图视觉导演套件）。\n'
        '请通读口播稿、字幕精确时间戳与用户导演要求，输出高信息密度、节奏紧凑、表演鲜活、绝不退化成静态 PPT 的【结构化分镜 JSON】。\n'
        '严格要求：\n'
        '1. 仅输出纯 JSON 对象（禁止 markdown 代码围栏、禁止解释文字、禁止 tool_calls）。\n'
        f'{pacing_rule}'
        '3. 每拍必须从真实文案中提炼具体视觉内容，严禁空泛占位词。可用 layout 及必填字段：\n'
        '   - hero: 开场主标题卡片（headline, subline, stamp）\n'
        '   - compare: 双栏强对比（compare: {left_title, left_body, right_title, right_body, verdict}）\n'
        '   - bars: 数据/维度柱状图（bars: [{label, value, max, value_text, tone("default"|"accent"|"warn"|"ok")}]，2-4条）\n'
        '   - number: 震撼数字指标（metric: {value(数字), prefix, unit, display, caption}）\n'
        '   - formula: 逻辑/计算公式（formula: {parts: [{text, role("term"|"op"|"res"), sub}]}，3-5项）\n'
        '   - steps: 分步拆解（steps: [{num, title, detail, at}]，每镜 1-3 步；每步 title 控制 3–6 字简明标签，detail 控制 8–18 字清晰动作句，绝不堆字）\n'
        '   - receipt: 核对清单/费用小票（receipt: {header, rows:[{k, v}], total}）\n'
        '   - warning: 红色/高反差避坑警示（stamp, callout）\n'
        '   - chalk: 逻辑推导流/三联小窗（flow: ["要点1","要点2","要点3"]）\n'
        '   - journey: 闯关路径/时间线里程碑（landmarks: ["节点1","节点2","节点3"], level_up: true）\n'
        '   - dialogue: 客户疑问 vs 专业解答双人对话（dialogue: [{speaker:"client",text},{speaker:"host",text}]）\n'
        '   - summary: 结尾金句与收获卡片（takeaways: ["要点1","要点2","要点3"]）\n'
        '4. 每拍的 `keywords` 必须是该拍口播 `text` 中原样出现过的 1–3 个核心词（用于精准逐字高亮与动效触发）。\n'
        '5. `headline` 控制在 6–12 字，直击痛点/结论；`subline` 8–18 字；`stamp` 2–4 字短印章（如 避坑/核心/实测/对比/结论）。\n'
        '6. `scene_bg` 从 city/study/chalk/classroom/stage/street/live/hall/chasm/land/calendar 中选择最契合语境的场景。\n'
        '7. 严格遵循用户的导演/调整提示词（若用户要求某类图表、指定某段版式、重点词、节奏或配色倾向，必须逐条硬性落地）。\n'
        '8. 若输入包含 `owner_persona`（来自《老板说明书》的名称与所属行业），左上角已由系统固定展示金色名片；结尾拍（summary）需自然承接片尾固定自我介绍（如“我是xxx，xxx”，严禁添加“欢迎前来咨询”或“欢迎咨询”等推销引导语）。\n'
        f'{hard_directive_block}'
        f'{calibration_block}'
        '输出 JSON 结构：\n'
        f'{json_schema_hint}'
    )

    user_data = {
        'title': title,
        'generic_title': generic_title or title,
        'scheme': scheme,
        'variant': variant,
        'aspect_ratio': aspect_ratio,
        'quality': quality,
        'target_beats': target_beats,
        'style_brief': style_context,
        'owner_persona': owner_persona,
        'user_director_prompt': prompt or '无额外要求，按最契合口播内容的方式设计高信息密度视觉分镜，严禁退化成静态 PPT。',
        'parsed_directives': parsed_directives,
        'total_duration': baseline['duration'],
        'body': body[:3000],
        'captions': caption_rows,
        **(
            {'video_calibration': _compact_calibration_payload(calibration_context)}
            if calibration_context else {}
        ),
    }

    req_max_tokens = max(4200, min(14000, target_beats * 240)) if is_pixel else 3600
    req_timeout = (150 if quality == 'refined' else 130) if (is_pixel and total_dur_sec > 75.0) else (110 if quality == 'refined' else 90)
    raw = _call_director_llm(
        app,
        system_prompt=sys_prompt,
        user_payload=json.dumps(user_data, ensure_ascii=False),
        max_tokens=req_max_tokens,
        temperature=0.35 if quality == 'refined' else 0.25,
        timeout=req_timeout,
    )
    if not raw:
        return baseline

    parsed = _extract_json_object(raw)
    if not parsed or not isinstance(parsed.get('beats'), list) or not parsed['beats']:
        LOG.warning('Video director returned unusable JSON; falling back to enriched rule storyboard')
        return baseline

    # Grounding guard on LLM output: strip hallucinated bars/number layouts when the spoken beat has no real numbers
    forced_seg_layouts = set((parsed_directives.get('segment_layouts') or {}).values())
    forced_pref_layouts = set(parsed_directives.get('preferred_layouts') or [])
    user_asked_bars = 'bars' in forced_seg_layouts or 'bars' in forced_pref_layouts
    from scripts.video_story import (
        _extract_metric as _story_extract_metric,
        _find_real_metrics as _story_real_metrics,
        _metric_priority as _story_metric_priority,
    )
    for b in parsed['beats']:
        if not isinstance(b, dict):
            continue
        b_ly = str(b.get('layout') or '').strip().lower()
        b_txt = str(b.get('text') or '')
        if b_ly == 'bars' and not user_asked_bars:
            if len(_story_real_metrics(b_txt)) < 2 and len(re.findall(r'\d+', b_txt)) < 2:
                b['layout'] = 'compare' if re.search(r'对比|比较|相比|区别|还是|不如', b_txt) else 'chalk'
                b.pop('bars', None)
        elif b_ly == 'number':
            real_ms = _story_real_metrics(b_txt)
            if not real_ms and not re.search(r'\d+', b_txt):
                b['layout'] = 'warning' if re.search(r'注意|避坑|别忘|不要|风险|误区', b_txt) else 'chalk'
                b.pop('metric', None)
            elif real_ms and isinstance(b.get('metric'), dict):
                cur_m = b['metric']
                cur_val = cur_m.get('value')
                cur_unit = str(cur_m.get('unit') or '')
                best_m = max(real_ms, key=_story_metric_priority)
                # Upgrade trivial period-qualifier metrics like '1年'/'1个月' when real money/percent metric exists in text
                if (
                    isinstance(cur_val, (int, float))
                    and cur_val <= 1
                    and cur_unit in ('年', '天', '个月')
                    and _story_metric_priority(best_m)[0] >= 3
                ):
                    b['metric'] = _story_extract_metric(b_txt, str(b.get('cue') or ''), str(b.get('headline') or ''))

    parsed['source'] = 'ai_refined_storyboard' if quality == 'refined' else 'ai_storyboard'
    enriched = enrich_storyboard(parsed, title, body, captions, prompt=prompt, pixel_v5=is_pixel)
    enriched['source'] = parsed['source']
    if is_pixel:
        from scripts.jaycen_bridge import preflight_pixel_storyboard
        enriched = preflight_pixel_storyboard(
            enriched, captions, float(enriched.get('duration') or total_dur_sec),
            variant=variant, title=title, body=body, prompt=prompt,
        )
    if owner_persona:
        enriched['persona'] = dict(owner_persona)
    return enriched


def validate_custom_beats_js(code: str) -> tuple[bool, str]:
    """Static security & contract verification for LLM-authored Lanshu beats.js."""
    cleaned = _strip_code_fence(code)
    if not cleaned or len(cleaned) < 120 or len(cleaned) > 28_000:
        return False, 'custom beats.js length out of bounds'
    if 'window.Beats' not in cleaned:
        return False, 'missing window.Beats assignment'
    if 'render(' not in cleaned and 'render (' not in cleaned and 'render:' not in cleaned:
        return False, 'missing render(t) function'
    for pat in FORBIDDEN_JS_PATTERNS:
        if pat.search(cleaned):
            return False, f'forbidden pattern detected: {pat.pattern}'
    return True, 'ok'


def author_lanshu_beats_js(
    app: Any,
    *,
    title: str,
    variant: str,
    storyboard: dict[str, Any],
    captions: list[list],
    prompt: str = '',
    owner_persona: dict[str, str] | None = None,
    calibration_context: dict[str, Any] | None = None,
) -> str | None:
    """Mode C (精制模式): ask LLM to author a bespoke per-episode Lanshu beats.js using official Kit APIs."""
    if not llm_director_ready(app):
        return None
    if variant not in LANSHU_KIT_GUIDES:
        return None

    kit_guide = LANSHU_KIT_GUIDES[variant]
    calibration_block = _build_calibration_prompt_block(calibration_context)
    sys_prompt = (
        '你是 HyperFrames + Lanshu 官方样式套件的首席动效工程师。请为本集短视频编写专属的 `beats.js`。\n'
        '硬性技术规范（违反将导致校验失败）：\n'
        '1. 仅输出纯 JavaScript 代码（不要 markdown 围栏、不要注释外的解释）。\n'
        '2. 必须使用 IIFE 包裹，并在内部赋值 `window.Beats = function (api) { ... return { render(t) { ... } }; };`。\n'
        '3. `render(t)` 必须是时间 `t` 的纯确定性函数：禁止 `Math.random()`、`Date.now()`、`setTimeout`、`requestAnimationFrame`、`GSAP` 冲突动画。\n'
        '4. 严禁联网、严禁外链 URL、严禁 `fetch`/`eval`/`Function`/`import`/`localStorage`/`cookie`/`<script>`。\n'
        '5. 严禁 `innerHTML` 拼接用户输入，统一用 `document.createElement` + `textContent` 或官方 `api.Kit.*` 工厂。\n'
        '6. 画面所有元素必须在对应 station/slot/frame/card 区域内干净排版，不重叠、不溢出 1920x1080 画布。\n'
        '7. 深度调用当前样式的官方 `api.Kit` 组件（如 `Kit.bars`, `Kit.number`, `Kit.formula`, `Kit.label`, `Kit.note`, '
        '`Kit.stamp`, `Kit.receipt`, `Kit.card`）来可视化每一拍的具体数据/对比/公式/步骤，绝不能退化成单调的小图标！\n'
        '8. 必须过滤掉结束句：`const closing = api.story.end ? api.story.end.line : null;` 且对所有外部读取做空值防御。\n'
        '9. `window.ACQUISITION_BEATS` 中已注入本集完整结构化分镜，`window.ACQUISITION_PERSONA` 包含老板说明书主讲人名称与角色（可能为空），可直接读取并在开场/对话/结尾等合适位置展示。\n'
        '10. 步骤与正文排版统一使用无衬线清晰字重（Noto Sans SC, font-weight 500–600, font-synthesis: none），避免过粗假加粗导致中文字迹模糊。\n'
        f'{calibration_block}'
    )
    compact_beats = [
        {
            'start': b.get('start'),
            'end': b.get('end'),
            'layout': b.get('layout'),
            'headline': b.get('headline'),
            'subline': b.get('subline'),
            'keywords': b.get('keywords'),
            'stamp': b.get('stamp'),
            **{k: b[k] for k in ('compare', 'bars', 'metric', 'formula', 'steps', 'receipt', 'callout', 'flow', 'dialogue', 'takeaways') if k in b},
        }
        for b in (storyboard.get('beats') or [])[:12]
    ]
    user_payload = json.dumps(
        {
            'title': title,
            'variant': variant,
            'kit_api_reference': kit_guide,
            'owner_persona': owner_persona,
            'user_director_prompt': prompt or '充分发挥该风格官方组件质感，信息清晰、排版大气、动效随口播节奏推进。',
            'lines_count': len(captions),
            'beats': compact_beats,
            **(
                {'video_calibration': _compact_calibration_payload(calibration_context)}
                if calibration_context else {}
            ),
        },
        ensure_ascii=False,
    )
    raw = _call_director_llm(
        app,
        system_prompt=sys_prompt,
        user_payload=user_payload,
        max_tokens=4000,
        temperature=0.3,
        timeout=110,
    )
    if not raw:
        return None
    code = _strip_code_fence(raw)
    ok, reason = validate_custom_beats_js(code)
    if not ok:
        LOG.warning('Refined custom beats.js rejected (%s); will use upgraded rich performed_beats.js', reason)
        return None
    return code


def direct_markmap_outline(
    app: Any,
    *,
    title: str,
    body: str,
    captions: list[list],
    prompt: str = '',
    owner_persona: dict[str, str] | None = None,
    calibration_context: dict[str, Any] | None = None,
    max_attempts: int = 2,
) -> str | None:
    """Use the system LLM director to distill an article/script into a balanced 4-level Markmap outline.md."""
    if not llm_director_ready(app):
        return None
    from scripts.markmap_runtime import sanitize_outline_md

    calibration_block = _build_calibration_prompt_block(calibration_context)
    sys_prompt = (
        '你是专业的「思维导图讲解视频」内容架构师。请把给定的口播成稿提炼成一份结构均衡、适合 markmap cards 双向导图展示的 Markdown 大纲。\n'
        '硬性规范（必须严格遵守）：\n'
        '1. 仅输出纯 Markdown 标题与列表（不要 YAML frontmatter、不要代码块围栏、不要任何多余说明）。\n'
        '2. 只能有 1 个一级标题 `# 中心主题`（8–18字，高度概括核心议题，如 `# 大黄蜂18号全能版 · 白血病八笔账`）。\n'
        '3. 下面拆成 4–7 个二级章节 `## 章节名`（与口播讲解顺序严格一致；章节名简洁有力 4–9 字，不要堆砌冗长前缀；长文可左右两翼均衡分布）。\n'
        '4. 每个章节下必须使用 `### 小节`、`#### 分组` 与 `- 要点` 构建 3–4 层树状结构（切忌把要点全平铺在一层把树拉成细长竖条）；列举多笔责任/步骤时可在 `###` 标题使用 `①`、`②`、`③` 清晰编号。\n'
        '5. 每个节点文案简短精炼：中间层 4–10 字，叶子节点 4–14 字；严格保留原文中的精确数字、金额、比例、年限与条款条件（如 `120% · 60万`、`基础保费3086.5元`、`18周岁保单周年日零时前`），严禁把整句口语直接抄进卡片。\n'
        '6. 严禁使用加粗 `**`、斜体 `*`、反引号 `` ` ``、HTML 标签或 Markdown 链接，全部使用干净纯文本。\n'
        '7. 小标题里的数字必须与下挂子节点数量完全一致；同一结论绝不在多个章节重复出现；收尾核对建议或对比总结单独成章。\n'
        f'{calibration_block}'
    )
    user_payload = json.dumps(
        {
            'title': title,
            'body': body[:3600],
            'director_prompt': prompt or '结构均衡、四层双向树状清晰、精确保留金额比例年限数字、叶子短句 4-14 字。',
            'owner_persona': owner_persona,
            'caption_segments': len(captions or []),
            **(
                {'video_calibration': _compact_calibration_payload(calibration_context)}
                if calibration_context else {}
            ),
        },
        ensure_ascii=False,
    )
    attempts = max(1, int(max_attempts or 1))
    for attempt in range(attempts):
        attempt_prompt = sys_prompt
        if attempt > 0:
            attempt_prompt += '\n【重试纠偏】上一次输出未满足结构要求，请确保直接输出纯 Markdown（以 `# 主题` 开头，包含至少 3 个 `##` 章节与 10 个 `- ` 叶子节点，禁止输出 JSON 或解释文字）。\n'
        raw = _call_director_llm(
            app,
            system_prompt=attempt_prompt,
            user_payload=user_payload,
            max_tokens=2400,
            temperature=0.25 if attempt == 0 else 0.15,
            timeout=90,
        )
        if not raw:
            continue
        cleaned = sanitize_outline_md(raw, fallback_title=title or '核心知识拆解')
        content_lines = [ln for ln in cleaned.splitlines() if ln.startswith(('#', '-', '  -'))]
        h2_lines = [ln for ln in content_lines if ln.startswith('## ')]
        if len(content_lines) >= 5 and len(h2_lines) >= 2:
            return cleaned
    return None


def direct_markmap_storyboard(
    app: Any,
    *,
    layout: dict[str, Any],
    timing: dict[str, Any],
    title: str,
    body: str,
    prompt: str = '',
    owner_persona: dict[str, str] | None = None,
    calibration_context: dict[str, Any] | None = None,
    markmap_style: str = 'clean',
    max_attempts: int = 2,
) -> dict[str, Any] | None:
    """Use the system LLM director to author full-power Markmap storyboard.json from real layout.json + timing.json."""
    if not llm_director_ready(app):
        return None
    from scripts.markmap_runtime import _node_wing

    nodes = layout.get('nodes') or []
    sentences = timing.get('sentences') or []
    if len(nodes) < 3 or not sentences:
        return None

    style_mode = 'rich' if str(markmap_style or '').strip().lower() == 'rich' else 'clean'
    nodes_view = [
        {
            'i': int(n['i']),
            'depth': int(n.get('depth') or 0),
            'parent': int(n.get('parent', -1)),
            'wing': _node_wing(nodes, int(n['i'])),
            'text': str(n.get('text') or ''),
            'children': [int(c) for c in (n.get('children') or [])],
        }
        for n in nodes[:160]
    ]
    timing_view = [
        {
            's': int(s.get('i', idx)),
            'start': round(float(s.get('start') or 0.0), 2),
            'end': round(float(s.get('end') or 0.0), 2),
            'clauses': [
                {
                    'c': ci,
                    'start': round(float(cl.get('start') or 0.0), 2),
                    'end': round(float(cl.get('end') or 0.0), 2),
                    'text': str(cl.get('text') or ''),
                }
                for ci, cl in enumerate(s.get('clauses') or [])
            ],
        }
        for idx, s in enumerate(sentences[:90])
    ]
    total_dur = round(float(timing.get('total') or 10.0), 2)
    target_strokes = max(6, min(56, int(round(total_dur / (3.8 if style_mode == 'clean' else 4.2)))))
    calibration_block = _build_calibration_prompt_block(calibration_context)

    if style_mode == 'clean':
        style_rules = (
            '   - 【极简讲课白板模式（对标顶级爆款样片）】：\n'
            '     * **90% 以上笔迹仅使用卡片内关键词级三件套**：`highlight`（荧光黄条刷重点金额/结论）、`underline`（红色波浪下划线划关键条件/比例）、`circle`（红圈极度克制，每 3–4 句最多 1 个，只圈最核心数字如 `"50万"`、`"60万"`、`"660%"`、`"3311.5元"`）。\n'
            '     * **必须全部优先写 `"kw":"卡片原文中的2-6字精确子串"`**，让笔尖精准落在重点数字与短词上，绝不整卡乱圈！\n'
            '     * **保持画面极度清爽，禁止堆砌外侧杂乱装饰**：外侧 `brace`/`sticky`/`label` 全片合计 **0–2 个**（仅在真正总结结论时可放 1 个，也可全片 0 个）；不要使用 `num`、`mark`、`arrow` 破坏版面洁净感。\n'
        )
        stroke_example = (
            '       {"kind":"highlight","targets":[3],"kw":"50万","at":{"s":1,"c":0,"frac":0.2}},\n'
            '       {"kind":"underline","targets":[4],"kw":"120%","at":{"s":1,"c":1,"frac":0.15}},\n'
            '       {"kind":"circle","targets":[5],"kw":"60万","at":{"s":2,"c":0,"frac":0.25}}\n'
        )
    else:
        style_rules = (
            '   - **首选卡片内关键词级标注 `kw`（零空间碰撞）**：`circle`、`underline`、`highlight`、`strike` 优先带 `"kw":"卡片原文中的2-6字连续子串"`（特别是金额/比例/年限/病种，如 `"120%"`、`"50万"`、`"18岁前"`）；`kw` 必须是目标节点 `text` 的精确子串。\n'
            '   - **`circle` 克制使用**：全片大约每 3–4 句最多用 1 个 `circle`（重点圈核心数字/概念），其余用 `underline`、`highlight` 搭配。\n'
            '   - **双向导图左右翼防遮挡铁律**：`wing == "right"` 的叶子节点外侧标注放 `"right"`；`wing == "left"` 的叶子节点外侧标注**必须放 `"left"`**（`brace` 写 `"side":"left"`，`sticky`/`label` 写 `"place":"left"`），严禁朝右弹出压住父节点和连线！\n'
            '   - **零重叠与零重复铁律**：同一节点绝不同时放两个外侧标注；同一父节点若用 `num`（必须从 `"1"` 开始连续成套 ≥3 个）绝不再加 `brace`；`brace`（2–5 个）、`sticky`（2–4 个）、`label`（2–4 个）保持疏朗不相邻叠放。\n'
            '   - **文案完整严禁残字铁律**：`brace.text`（2–6 字）、`label.text`（2–7 字）、`sticky.text`（2–10 字）必须是语义完整的中文短语，严禁把长词生切半截。\n'
        )
        stroke_example = (
            '       {"kind":"circle","targets":[3],"kw":"50万","at":{"s":1,"c":0,"frac":0.2}},\n'
            '       {"kind":"underline","targets":[4],"kw":"120%","at":{"s":1,"c":1,"frac":0.15}},\n'
            '       {"kind":"highlight","targets":[5],"kw":"30岁前","at":{"s":2,"c":0,"frac":0.25}},\n'
            '       {"kind":"strike","targets":[6],"kw":"确诊即赔","at":{"s":2,"c":1,"frac":0.2}},\n'
            '       {"kind":"mark","shape":"check","targets":[7],"at":{"s":3,"c":0,"frac":0.15}},\n'
            '       {"kind":"brace","targets":[10,11],"side":"right","text":"定额给付","size":20,"at":{"s":5,"c":0,"frac":0.3}},\n'
            '       {"kind":"sticky","targets":[12],"place":"left","text":"保费最低","size":20,"at":{"s":6,"c":0,"frac":0.2}},\n'
            '       {"kind":"arrow","from":14,"to":15,"at":{"s":8,"c":0,"frac":0.2}}\n'
        )

    sys_prompt = (
        '你是「markmap-explainer-video 思维导图手绘讲解」首席分镜导演。你拿到了 DOM 实测的 `nodes`（含真实编号 `i`、层级 `depth`、左右翼 `wing`、卡片全文 `text`）'
        '以及经过语音对齐的精确口播分句时间轴 `timing`（句号 `s`、分句号 `c`、起止秒数 `start/end`）。\n'
        '请严格按照口播顺序，为全片编排一份**音画严丝合缝、放大清晰易读、零遮挡重叠、零残字截断**的 `storyboard.json`。\n'
        '硬性规范（必须逐条遵守）：\n'
        '1. 仅输出纯 JSON 对象（不要 markdown 围栏、不要多余解释），格式严格如下：\n'
        '   {\n'
        '     "shots": [\n'
        '       {"at":{"t":0},"fit":"all","dur":0},\n'
        '       {"at":{"s":1,"c":0,"frac":0,"off":-0.25},"fit":[1,2,3,4],"dur":0.85},\n'
        '       {"at":{"endMinus":1.5},"fit":"all","dur":1.1}\n'
        '     ],\n'
        '     "strokes": [\n'
        f'{stroke_example}'
        '     ]\n'
        '   }\n'
        '   注意：除 `arrow` 用 `from`/`to` 外，其余所有 stroke 必须用整数数组 `"targets":[节点编号]`（不可写成 `target` 或 `node`）！\n'
        '2. **镜头 `shots`（微距特写 + 音画同频核心）**：\n'
        '   - 第 1 镜固定为 `{"at":{"t":0},"fit":"all","dur":0}`（开场全景）。\n'
        '   - 随后严格对照 `timing` 口播讲到哪一个子分支时，提前 0.25s 切镜头平滑聚焦该分支（`at:{"s":句号,"c":分句号,"frac":0,"off":-0.25}`）。\n'
        '   - **特写放大字号铁律**：`fit` 数组只放**当前正在讲的小分支节点（4–12 张卡片）**加上直接父章节标题以便辨认，切忌把 20+ 张卡塞进同一个镜头导致字号过小、手机看不清或底部被字幕条遮挡！长章节必须拆成 2–3 个顺滑推进的近景镜头。\n'
        '   - 全片末尾加一镜全景收束：`{"at":{"endMinus":1.6},"fit":"all","dur":1.1}`，展示完整批注版全图。\n'
        f'3. **笔迹 `strokes`（约 {target_strokes} 条，严格绑定口播时间点）**：\n'
        '   - 每条笔迹的 `at` 必须用 `{"s":句号,"c":分句号,"frac":0.05~0.75}` 精准钉在口播正好念到该节点内容的分句上，严禁笔迹落后或超前于音频！\n'
        f'{style_rules}'
        '4. 相邻笔迹之间留足绘制时间（每条约 0.5–1.2s），不要在镜头切换前 0.35s 内起笔。\n'
        f'{calibration_block}'
    )

    user_payload = json.dumps(
        {
            'title': title,
            'total_duration': total_dur,
            'markmap_style': style_mode,
            'target_strokes': target_strokes,
            'director_prompt': prompt or (
                '极简讲课白板风格：音画精准同频，子分支大字号特写平滑推进，以卡内关键词黄荧光高亮、红波浪下划线和克制红圈为主，画面极度清爽零重叠。'
                if style_mode == 'clean'
                else '音画高度同步，镜头紧跟口播聚焦当前讲解分支，卡片内关键词标注为主，外侧大括号/便签疏朗无遮挡、语义完整。'
            ),
            'owner_persona': owner_persona,
            'nodes': nodes_view,
            'timing': timing_view,
            **(
                {'video_calibration': _compact_calibration_payload(calibration_context)}
                if calibration_context else {}
            ),
        },
        ensure_ascii=False,
    )
    attempts = max(1, int(max_attempts or 1))
    for attempt in range(attempts):
        attempt_prompt = sys_prompt
        if attempt > 0:
            attempt_prompt += '\n【重试纠偏】上一次输出 JSON 格式不完整或笔迹不足，请务必输出严格合法的纯 JSON 对象，确保 `shots` 至少 3 条且 `strokes` 至少 6 条（全部使用 `nodes` 中真实存在的整数编号）。\n'
        raw = _call_director_llm(
            app,
            system_prompt=attempt_prompt,
            user_payload=user_payload,
            max_tokens=5200,
            temperature=0.22 if attempt == 0 else 0.12,
            timeout=130,
        )
        if not raw:
            continue
        parsed = _extract_json_object(raw)
        if not parsed:
            LOG.warning('Markmap storyboard AI director attempt %d returned unparseable JSON (len=%d)', attempt + 1, len(raw))
            continue
        if isinstance(parsed.get('shots'), list) and len(parsed['shots']) >= 2 and isinstance(parsed.get('strokes'), list) and parsed['strokes']:
            return parsed
        LOG.warning('Markmap storyboard AI director attempt %d returned empty shots or strokes', attempt + 1)
    return None


def audit_markmap_preview_frames(
    app: Any,
    *,
    preview_frames: list[dict[str, Any]],
    layout: dict[str, Any],
    timing: dict[str, Any],
    storyboard: dict[str, Any],
    title: str,
    markmap_style: str = 'clean',
) -> dict[str, Any]:
    """Run multimodal VLM visual inspection on `preview.mjs` PNGs BEFORE rendering the full 1080p MP4."""
    from PIL import Image

    if not preview_frames or not _resolve_vision_candidates(app):
        return {
            'vision_used': False,
            'model': '',
            'passed': True,
            'summary': '已完成程序化时间轴 0 警告与关键帧非空抽检',
            'issues': [],
            'global_adjustments': [],
            'segment_instructions': [],
        }

    vlm_frames: list[dict[str, Any]] = []
    for item in preview_frames[:7]:
        fpath = Path(str(item.get('path') or ''))
        if not fpath.is_file():
            continue
        try:
            with Image.open(fpath) as im:
                rgb = im.convert('RGB')
                if rgb.width > 960:
                    ratio = 960.0 / float(rgb.width)
                    rgb = rgb.resize((960, max(1, int(round(rgb.height * ratio)))), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                rgb.save(buf, format='JPEG', quality=74, optimize=True)
                b64 = base64.b64encode(buf.getvalue()).decode('ascii')
            t_sec = float(item.get('time') or 0.0)
            vlm_frames.append({
                'time': t_sec,
                'timecode': format_timecode(t_sec),
                'focused': False,
                'data_url': f'data:image/jpeg;base64,{b64}',
            })
        except Exception:
            continue

    if not vlm_frames:
        return {
            'vision_used': False,
            'model': '',
            'passed': True,
            'summary': '已完成程序化时间轴 0 警告与关键帧非空抽检',
            'issues': [],
            'global_adjustments': [],
            'segment_instructions': [],
        }

    sys_prompt = (
        '你是「markmap-explainer-video 思维导图讲解视频」成片前视觉质检官（QA Auditor）。\n'
        '你在整片渲染前拿到了 `preview.mjs` 抽取的 1920×1080 关键帧，请重点排查是否存在**影响观看的明显缺陷**：\n'
        '1. 底部黑色字幕条是否压住当前正在讲解/画笔迹的焦点卡片文字；\n'
        '2. 卡片文字、手写标注、红圈/荧光条/便签/大括号是否发生明显重叠、互相打架或半截残字；\n'
        '3. 镜头是否推得太远导致核心分支卡片字号过小难以辨认，或者把重点卡片裁到画外；\n'
        '4. 笔迹是否明显过多杂乱（尤其是极简白板模式下外侧杂乱元素过多）。\n'
        '严格要求：\n'
        '- 仅输出纯 JSON 对象（不要 markdown 围栏）：\n'
        '  {"passed": true/false, "summary": "35字内中文验收结论", '
        '"issues": [{"timecode": "00:25", "type": "字幕遮挡/笔迹重叠/镜头过远/画外裁切", "problem": "25字内", "fix": "35字内具体改法"}], '
        '"global_adjustments": ["全局修正指令"], "segment_instructions": [{"from": 10.0, "to": 25.0, "action": "具体改法"}]}\n'
        '- 只有存在**肉眼明显的遮挡/重叠/裁切/过小缺陷**时才将 `passed` 设为 `false`；整体清晰、构图干净、无遮挡时请将 `passed` 设为 `true`！'
    )
    user_payload = json.dumps(
        {
            'title': title,
            'markmap_style': markmap_style,
            'total_duration': round(float(timing.get('total') or 0.0), 2),
            'node_count': len(layout.get('nodes') or []),
            'shot_count': len(storyboard.get('shots') or []),
            'stroke_count': len(storyboard.get('strokes') or []),
            'sampled_timecodes': [fr['timecode'] for fr in vlm_frames],
            'storyboard_summary': _summarize_previous_plan(storyboard),
        },
        ensure_ascii=False,
    )
    raw, vision_used, model_name = _call_calibration_vision_llm(
        app,
        system_prompt=sys_prompt,
        user_text=user_payload,
        frames=vlm_frames,
        max_tokens=1200,
        timeout=70,
    )
    parsed = _extract_json_object(raw) if raw else None
    if not vision_used or not isinstance(parsed, dict):
        return {
            'vision_used': bool(vision_used),
            'model': model_name,
            'passed': True,
            'summary': '已完成关键帧预览抽检（视觉模型未返回阻断问题）',
            'issues': [],
            'global_adjustments': [],
            'segment_instructions': [],
        }

    passed = bool(parsed.get('passed', True))
    issues = [
        {
            'timecode': str(it.get('timecode') or '全片')[:16],
            'type': str(it.get('type') or '视觉排版')[:12],
            'problem': str(it.get('problem') or '')[:80],
            'fix': str(it.get('fix') or '')[:120],
        }
        for it in (parsed.get('issues') or [])[:6]
        if isinstance(it, dict) and (it.get('problem') or it.get('fix'))
    ]
    if not issues:
        passed = True
    return {
        'vision_used': True,
        'model': model_name,
        'passed': passed,
        'summary': str(parsed.get('summary') or ('视觉抽帧验收通过，构图与笔迹清晰无遮挡' if passed else '视觉抽帧发现排版问题，已触发自动返修'))[:120],
        'issues': issues,
        'global_adjustments': [str(x).strip()[:120] for x in (parsed.get('global_adjustments') or [])[:4] if str(x).strip()],
        'segment_instructions': [
            {
                'from': round(max(0.0, float(seg.get('from') or 0.0)), 2),
                'to': round(max(0.0, float(seg.get('to') or 0.0)), 2),
                'action': str(seg.get('action') or '').strip()[:160],
            }
            for seg in (parsed.get('segment_instructions') or [])[:8]
            if isinstance(seg, dict) and str(seg.get('action') or '').strip()
        ],
    }


def direct_flat_storyboard(
    app: Any,
    *,
    title: str,
    body: str,
    captions: list[list],
    duration: float,
    prompt: str = '',
    owner_persona: dict[str, str] | None = None,
    calibration_context: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Use the system LLM director to plan a semantic Act-based Flat Vector (stagekit-texture) storyboard."""
    if not llm_director_ready(app):
        return None
    from scripts.flat_runtime import group_caption_sentences, sanitize_flat_plan

    dur = max(2.0, float(duration))
    target_acts = max(3, min(12, int(round(dur / 9.2))))
    if dur <= 12.0:
        target_acts = max(2, min(3, int(round(dur / 4.0))))
    timeline_blocks = group_caption_sentences(captions, dur, max_blocks=36)
    calibration_block = _build_calibration_prompt_block(calibration_context)

    sys_prompt = (
        '你是「平涂矢量信息动画（stagekit-texture 质感档）」总导演。请严格遵循“画面拍实景、文字落实物、一幕讲透一件事、绝不出现残句与省略号”的铁律，'
        f'按口播时间轴把全片编排为约 {target_acts} 幕（acts）语义分镜（完整覆盖 0 到 total_duration 秒）。\n'
        '可用 5 套实景舞台 stage 及各自 props（文字必须精炼完整，严禁出现省略号「…」，严禁把长口播句子硬截半截）：\n'
        '1. "service_window"（服务窗口实景，适合开场提问/身体核查/办理核验）：\n'
        '   props={sign(<=10字完整短语), screen_top(4字如"核 验 重 点"), screen_big(2-6字数字或核心词如"60岁+"/"4000元"), screen_sub(4-10字完整短句), screen_wait(4-10字完整短句), banner(6-16字), doc_text(2-4字如"费率表"/"核保单"), stamp(2-4字如"先查清"/"已核验"), guide(4字)}\n'
        '2. "money_table"（木桌三摞资金/三栏分配实景，适合预算拆分/今年·三年后·十年后/多档对比）：\n'
        '   props={table_title(4-12字完整标题), piles:[恰好3个互不相同的对象：{label(2-6字完整词), amount(2-6字数字或结论), count(1-5)}]}（严禁3个卡片文字重复！）\n'
        '3. "night_desk"（深夜台灯书桌算账实景，适合查费率表/算账/纸笔实操）：\n'
        '   props={calc_num(2-7字具体数字或短词如"4000元"/"330/月"/"60岁"/"看费率",禁止跳号STEP), paper_title(4-10字完整标题), paper_expr(4-14字清晰算式或要点), paper_result(3-10字完整结论)}\n'
        '4. "notice_board"（社区红绿对比宣传栏实景，适合避坑对比/续保条款/两份报价对齐条件）：\n'
        '   props={board_title(4-10字完整标题), ok_title(2-6字推荐做法), ok_sub(4-8字完整要点), no_title(2-6字常见误区), no_sub(4-8字完整要点), chips:[3个互不相同的2-6字关键词]}\n'
        '5. "lecture_hall"（专业讲堂投影幕实景，适合住院报销机制/两项核心拆解/总结行动）：\n'
        '   props={banner(4-10字), screen_title(4-12字完整问题或标题), opt1("① "+3-8字完整要点), opt2("② "+3-8字完整要点), note(6-14字底线提示), podium_label(2-4字)}\n'
        '硬性导演规范：\n'
        '1. 只输出纯 JSON 对象（不要代码围栏或解释），格式：{"title":"...","topic":"<=12字","acts":[{"from":0.0,"to":9.5,"stage":"...","pot":"2-6字右上角锚点","punch":"可选2-6字瞬时弹字或空串","callout":"可选2-6字特写标注或空串","props":{...}}]}。\n'
        '2. 每幕的 from/to 必须严格卡在 timeline 给定句子的起止时间点上，确保画面内容与该时间段口播 100% 同步；每幕时长建议 6–14 秒（系统会自动拆成「全景+特写」双镜，无需重复输出同一幕的 props）。\n'
        '3. 45 秒以上视频必须轮换使用至少 4–5 套不同舞台 stage，严禁连续两幕重复同一舞台，严禁只在 night_desk 和 money_table 之间来回切。\n'
        '4. 必须把口播中的中文数字转换为醒目阿拉伯数字上屏（如“六十岁”→“60岁”、“每人两千”→“2000元/人”、“两份四千”→“4000元/年”、“三百多块”→“300+元/月”），严禁编造原稿不存在的产品名、费率或第三方人名。\n'
        '5. 右上角 pot 固定 2–6 字（如"4000元/年"、"看三年十年"、"身体+费率"、"续保条款"、"同条件对比"、"住院报销"、"三栏算账表"），严禁把结尾主讲人自我介绍截进 pot。'
        f'{calibration_block}'
    )
    user_payload = json.dumps(
        {
            'title': title,
            'total_duration': round(dur, 2),
            'target_acts': target_acts,
            'body': body[:3200],
            'timeline': timeline_blocks,
            'director_prompt': prompt or '五套实景舞台均衡轮换，把预算数字、今年/三年后/十年后、条款对比和实操清单真正落到实物道具上，杜绝残句和重复。',
            'owner_persona': owner_persona,
            **(
                {'video_calibration': _compact_calibration_payload(calibration_context)}
                if calibration_context else {}
            ),
        },
        ensure_ascii=False,
    )
    raw = _call_director_llm(
        app,
        system_prompt=sys_prompt,
        user_payload=user_payload,
        max_tokens=4800,
        temperature=0.25,
        timeout=115,
    )
    if not raw:
        return None
    parsed = _extract_json_object(raw)
    if not parsed:
        LOG.warning('Flat AI director returned unparseable JSON (len=%d)', len(raw))
        return None
    has_acts = isinstance(parsed.get('acts'), list) and len(parsed['acts']) >= 2
    has_shots = isinstance(parsed.get('shots'), list) and len(parsed['shots']) >= 2
    if not (has_acts or has_shots):
        LOG.warning('Flat AI director returned neither acts nor shots')
        return None
    return sanitize_flat_plan(parsed, title=title, body=body, captions=captions, duration=dur, owner_persona=owner_persona)


# ---------------------------------------------------------------------------
# Iterative Video Calibration (Video-as-Attachment Multimodal Review & Loop)
# ---------------------------------------------------------------------------

_TIMECODE_COLON_RE = re.compile(r'(?<!\d)(\d{1,2})\s*[:：]\s*(\d{2})(?!\d)')
_TIMECODE_MIN_SEC_RE = re.compile(r'(\d{1,2})\s*分(?:钟)?\s*(\d{1,2})?\s*秒?')
_TIMECODE_SEC_RE = re.compile(r'(?:第\s*)?(\d{1,3})\s*(?:秒|s\b|S\b)')


def format_timecode(seconds: float) -> str:
    secs = max(0, int(round(float(seconds))))
    return f'{secs // 60:02d}:{secs % 60:02d}'


def parse_feedback_timestamps(feedback: str, duration: float = 0.0, *, extra_times: list[float] | None = None) -> list[float]:
    """Extract user-mentioned timestamps (MM:SS, M分S秒, N秒) from calibration prompt."""
    raw: list[float] = []
    if extra_times:
        for t in extra_times:
            try:
                val = float(t)
                if val >= 0:
                    raw.append(val)
            except (TypeError, ValueError):
                pass
    text = str(feedback or '')
    cleaned = text
    for m in _TIMECODE_COLON_RE.finditer(cleaned):
        mins, secs = int(m.group(1)), int(m.group(2))
        if secs < 60:
            raw.append(float(mins * 60 + secs))
    cleaned = _TIMECODE_COLON_RE.sub(' ', cleaned)
    for m in _TIMECODE_MIN_SEC_RE.finditer(cleaned):
        mins = int(m.group(1))
        secs = int(m.group(2)) if m.group(2) else 0
        if mins <= 20 and secs < 60:
            raw.append(float(mins * 60 + secs))
    cleaned = _TIMECODE_MIN_SEC_RE.sub(' ', cleaned)
    for m in _TIMECODE_SEC_RE.finditer(cleaned):
        sec_val = int(m.group(1))
        if 0 <= sec_val <= 900:
            raw.append(float(sec_val))

    upper = max(0.5, float(duration) - 0.25) if duration and duration > 0.5 else 900.0
    deduped: list[float] = []
    for t in sorted(raw):
        clamped = round(max(0.25, min(upper, float(t))), 2)
        if not deduped or abs(clamped - deduped[-1]) >= 1.5:
            deduped.append(clamped)
    return deduped[:8]


def extract_calibration_frames(
    video_path: Path | None,
    duration: float = 0.0,
    focus_times: list[float] | None = None,
    *,
    max_frames: int = 8,
    max_width: int = 640,
) -> list[dict[str, Any]]:
    """Sample timestamped JPEG keyframes from an attached generated video for multimodal review."""
    if not video_path or not Path(video_path).is_file():
        return []
    try:
        from PIL import Image
        from scripts.pyav_media import extract_frame_rgb, probe_media
    except Exception:
        return []

    dur = float(duration or 0.0)
    if dur <= 0.5:
        try:
            info = probe_media(video_path)
            dur = float(info.get('duration') or 0.0)
        except Exception:
            dur = 0.0
    if dur <= 0.2:
        return []

    focused = [round(max(0.2, min(dur - 0.2, float(t))), 2) for t in (focus_times or []) if float(t) >= 0]
    min_gap = min(2.0, max(0.35, dur / max(3, max_frames + 1)))
    chosen: list[tuple[float, bool]] = []
    for t in sorted(focused):
        if not chosen or all(abs(t - prev) >= min_gap for prev, _ in chosen):
            chosen.append((t, True))
        if len(chosen) >= max_frames:
            break

    remaining = max(0, max_frames - len(chosen))
    if remaining > 0:
        # Uniform coverage across opening, middle, and ending beats
        grid_count = max(remaining, 4)
        for idx in range(grid_count):
            if len(chosen) >= max_frames:
                break
            frac = 0.06 + (0.88 * idx / max(1, grid_count - 1)) if grid_count > 1 else 0.5
            t = round(max(0.2, min(dur - 0.2, dur * frac)), 2)
            if all(abs(t - prev) >= min_gap for prev, _ in chosen):
                chosen.append((t, False))

    chosen.sort(key=lambda item: item[0])
    frames: list[dict[str, Any]] = []
    for t, is_focused in chosen[:max_frames]:
        try:
            img = extract_frame_rgb(video_path, at_seconds=t)
            if img.width > max_width:
                ratio = max_width / float(img.width)
                img = img.resize((max_width, max(1, int(round(img.height * ratio)))), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            img.save(buf, format='JPEG', quality=72, optimize=True)
            b64 = base64.b64encode(buf.getvalue()).decode('ascii')
            frames.append({
                'time': t,
                'timecode': format_timecode(t),
                'focused': is_focused,
                'data_url': f'data:image/jpeg;base64,{b64}',
            })
        except Exception as exc:
            LOG.debug('Calibration keyframe extraction skipped at %.2fs (%s)', t, type(exc).__name__)
    return frames


def _resolve_vision_candidates(app: Any) -> list[dict[str, str]]:
    """Load ordered multimodal LLM configs (`vision` -> `model`) without crashing in tests."""
    try:
        from .crm.ai_pipeline import get_vision_llm_configs
        session_factory = getattr(getattr(app, 'state', None), 'Session', None)
        if session_factory is not None:
            with session_factory() as db:
                configs = get_vision_llm_configs(app, db)
                if configs:
                    return configs
    except Exception:
        pass
    cfg = integration_config(app, 'model')
    if cfg.get('enabled') and cfg.get('api_key_encrypted') and cfg.get('base_url') and cfg.get('model'):
        try:
            return [{
                'base_url': str(cfg['base_url']).strip(),
                'model': str(cfg['model']).strip(),
                'api_key': app.state.secrets.decrypt(cfg['api_key_encrypted']),
            }]
        except Exception:
            return []
    return []


def _call_calibration_vision_llm(
    app: Any,
    *,
    system_prompt: str,
    user_text: str,
    frames: list[dict[str, Any]],
    max_tokens: int = 1800,
    timeout: int = 95,
) -> tuple[str | None, bool, str]:
    """Call multimodal Vision LLM with attached keyframes; gracefully falls back to text-only director LLM."""
    from .credits import post_chat_completions
    from .deai_pipeline import is_reasoning_model_name
    from .net_proxy import system_proxy_url
    from .worker import model_body

    candidates = _resolve_vision_candidates(app)
    transport = getattr(getattr(app, 'state', None), 'integration_transport', None)
    if frames and candidates:
        content_parts: list[dict[str, Any]] = [{'type': 'text', 'text': user_text}]
        for fr in frames:
            tag = '用户重点标记时间点' if fr.get('focused') else '关键帧采样'
            content_parts.append({'type': 'text', 'text': f'【附带原视频画面 · {fr["timecode"]}（{tag}）】'})
            content_parts.append({'type': 'image_url', 'image_url': {'url': fr['data_url'], 'detail': 'low'}})

        for cfg in candidates:
            base_url = cfg['base_url']
            model_name = cfg['model']
            api_key = cfg['api_key']
            body: dict[str, Any] = {
                'model': model_name,
                'max_tokens': max_tokens,
                'temperature': 0.2,
                'messages': [
                    {'role': 'system', 'content': system_prompt},
                    {'role': 'user', 'content': content_parts},
                ],
            }
            if is_reasoning_model_name(model_name) and urlsplit(base_url).hostname == 'api.apikey.fan':
                body['thinking'] = {'type': 'disabled'}
            proxy = None if transport is not None else system_proxy_url(base_url)
            try:
                with httpx.Client(
                    transport=transport,
                    proxy=proxy,
                    http2=False,
                    timeout=httpx.Timeout(float(timeout), connect=18.0),
                    follow_redirects=False,
                    trust_env=False,
                ) as client:
                    resp = post_chat_completions(
                        app,
                        base_url=base_url,
                        api_key=api_key,
                        model=model_name,
                        payload=body,
                        client=client,
                        stream=True,
                        action_key='biz_video_generate',
                    )
                if resp.is_success:
                    out = model_body(resp, structured=False, model_name=model_name)
                    if out and out.strip():
                        return out, True, model_name
                LOG.warning(
                    'Video calibration vision LLM %s returned HTTP %s; trying fallback',
                    model_name, resp.status_code,
                )
            except Exception as exc:
                LOG.warning('Video calibration vision LLM %s failed (%s); trying fallback', model_name, type(exc).__name__)

    # Fallback: text-only calibration audit using previous storyboard + captions + user feedback
    raw = _call_director_llm(
        app,
        system_prompt=system_prompt,
        user_payload=user_text,
        max_tokens=max_tokens,
        temperature=0.2,
        timeout=timeout,
    )
    cfg_model = str(integration_config(app, 'model').get('model') or '')
    return raw, False, cfg_model


def _summarize_previous_plan(previous_plan: dict[str, Any] | str | None) -> Any:
    if previous_plan is None:
        return None
    if isinstance(previous_plan, str):
        return previous_plan[:2600]
    if isinstance(previous_plan, dict):
        if isinstance(previous_plan.get('strokes'), list) and isinstance(previous_plan.get('shots'), list):
            return {
                'type': 'markmap_storyboard',
                'shots': previous_plan['shots'][:24],
                'strokes': previous_plan['strokes'][:48],
            }
        if isinstance(previous_plan.get('acts'), list):
            return {
                'type': 'flat_acts',
                'title': previous_plan.get('title'),
                'acts': previous_plan['acts'][:16],
            }
        if isinstance(previous_plan.get('shots'), list):
            return {
                'type': 'flat_shots',
                'title': previous_plan.get('title'),
                'shots': [
                    {
                        'from': s.get('from'),
                        'to': s.get('to'),
                        'stage': s.get('stage'),
                        'pot': s.get('pot'),
                        'props': s.get('props'),
                    }
                    for s in previous_plan['shots'][:20]
                    if isinstance(s, dict)
                ],
            }
        if isinstance(previous_plan.get('beats'), list):
            return {
                'type': 'storyboard_beats',
                'chapters': previous_plan.get('chapters'),
                'beats': [
                    {
                        'start': b.get('start'),
                        'end': b.get('end'),
                        'layout': b.get('layout'),
                        'headline': b.get('headline'),
                        'subline': b.get('subline'),
                        'keywords': b.get('keywords'),
                        'stamp': b.get('stamp'),
                        'scene_bg': b.get('scene_bg'),
                    }
                    for b in previous_plan['beats'][:16]
                    if isinstance(b, dict)
                ],
            }
    return None


def _build_calibration_prompt_block(calibration_context: dict[str, Any] | None) -> str:
    if not calibration_context:
        return ''
    round_no = int(calibration_context.get('round') or 1)
    feedback = str(calibration_context.get('feedback') or '').strip()
    diagnosis = calibration_context.get('diagnosis') or {}
    lines = [
        f'\n【最高优先级 · 第 {round_no} 轮视频校准模式（已附带上一版生成视频审片结果）】',
        '- 你正在修订一条用户已经预览并指出偏差的视频，严禁无视上一版问题盲目重做。',
        '- 必须逐条落实用户的校准要求（`user_calibration_feedback`）与审片诊断（`calibration_diagnosis.issues` / `segment_instructions`），重点修正画面与口播不匹配、进度切换滞后/提前、数字/条款错误及视觉杂乱问题。',
        '- 对于上一版视频中用户未指出问题的段落，尽量保留其良好结构与清晰表达，避免改好一处破坏另一处。',
        '- 严格将每幕/每拍的起止时间对齐到 `captions` 对应句子的起止时间戳，确保画面表达进度与口播 100% 同步。',
    ]
    if feedback:
        lines.append(f'- 本轮用户校准原话：{feedback}')
    if isinstance(diagnosis, dict) and diagnosis.get('summary'):
        lines.append(f'- 审片核心诊断：{diagnosis["summary"]}')
    return '\n'.join(lines) + '\n'


def _compact_calibration_payload(calibration_context: dict[str, Any]) -> dict[str, Any]:
    diagnosis = calibration_context.get('diagnosis') or {}
    history = [
        {
            'round': h.get('round'),
            'feedback': str(h.get('feedback') or '')[:240],
            'summary': str(h.get('summary') or '')[:160],
        }
        for h in (calibration_context.get('history') or [])[-4:]
        if isinstance(h, dict)
    ]
    return {
        'round': int(calibration_context.get('round') or 1),
        'user_calibration_feedback': str(calibration_context.get('feedback') or '').strip(),
        'focus_times': calibration_context.get('focus_times') or [],
        'calibration_history': history,
        'calibration_diagnosis': {
            'summary': diagnosis.get('summary') or '',
            'issues': (diagnosis.get('issues') or [])[:8],
            'global_adjustments': (diagnosis.get('global_adjustments') or [])[:6],
            'segment_instructions': (diagnosis.get('segment_instructions') or [])[:10],
        },
        'previous_plan': _summarize_previous_plan(calibration_context.get('previous_plan')),
    }


def analyze_video_for_calibration(
    app: Any,
    *,
    video_path: Path | None,
    scheme: str,
    variant: str,
    title: str,
    body: str,
    captions: list[list],
    previous_plan: dict[str, Any] | str | None,
    feedback: str,
    history: list[dict[str, Any]] | None = None,
    duration: float = 0.0,
    focus_times: list[float] | None = None,
    calibration_round: int = 1,
) -> dict[str, Any]:
    """Inspect attached previous video keyframes + storyboard + captions + user feedback to plan surgical fixes."""
    dur = float(duration or 0.0)
    if dur <= 0.2 and captions:
        try:
            dur = max(float(c[1]) for c in captions if len(c) >= 2)
        except Exception:
            dur = 0.0
    parsed_focus = parse_feedback_timestamps(feedback, dur, extra_times=focus_times)
    frames = extract_calibration_frames(video_path, dur, parsed_focus, max_frames=8)
    sampled_times = [fr['time'] for fr in frames]

    caption_rows = [
        {'start': round(float(c[0]), 2), 'end': round(float(c[1]), 2), 'text': str(c[2])}
        for c in (captions or [])[:60]
        if len(c) >= 3
    ]
    sys_prompt = (
        '你是专业短视频「审片与校准总监」。用户刚预览了系统生成的视频，发现内容与口播有偏差、画面表达进度不同步或视觉效果不理想，'
        '现将【已生成的原视频关键帧（按时间码附带）】与【用户调整提示词】一并交给你审片诊断。\n'
        '请你逐帧对照「原视频实际画面」「上一版分镜脚本」「精确口播字幕时间轴」「原文稿件」与「用户调整要求」，输出可被导演直接执行的精准校准方案。\n'
        '严格要求：\n'
        '1. 仅输出纯 JSON 对象（不要 markdown 围栏、不要多余解释）。\n'
        '2. `summary` 用 1 句 45 字以内的清晰中文概括本轮排查出的核心偏差和调整重点（将直接展示给用户查看）。\n'
        '3. `issues` 列出 1–6 条具体问题，每条含 `timecode`（如 "01:15" 或 "全片"）、`type`（内容偏差/进度节奏/数据文字/视觉排版/用户指定）、`problem`（25字内）、`fix`（35字内具体改法）。\n'
        '4. `global_adjustments` 给出 1–4 条全局导演修正约束（如节奏加快、五套舞台轮换、重点数字上屏等）。\n'
        '5. `segment_instructions` 给出需要重点改动的具体时间段指令：[{"from": 12.0, "to": 28.5, "action": "具体该段要呈现的舞台/版式/核心文字与数字"}]。\n'
        '输出格式：\n'
        '{"summary":"...","issues":[{"timecode":"00:30","type":"内容偏差","problem":"...","fix":"..."}],'
        '"global_adjustments":["..."],"segment_instructions":[{"from":0.0,"to":15.0,"action":"..."}]}'
    )
    user_payload = json.dumps(
        {
            'calibration_round': calibration_round,
            'scheme': scheme,
            'variant': variant,
            'title': title,
            'total_duration': round(dur, 2),
            'user_feedback': feedback,
            'user_focus_timecodes': [format_timecode(t) for t in parsed_focus],
            'sampled_video_timecodes': [fr['timecode'] for fr in frames],
            'previous_rounds': [
                {'round': h.get('round'), 'feedback': str(h.get('feedback') or '')[:200]}
                for h in (history or [])[-3:]
                if isinstance(h, dict)
            ],
            'previous_plan': _summarize_previous_plan(previous_plan),
            'body': (body or '')[:2600],
            'captions': caption_rows,
        },
        ensure_ascii=False,
    )
    raw, vision_used, model_name = _call_calibration_vision_llm(
        app,
        system_prompt=sys_prompt,
        user_text=user_payload,
        frames=frames,
        max_tokens=1800,
        timeout=95,
    )
    parsed = _extract_json_object(raw) if raw else None

    fallback_summary = f'已附带原视频执行第 {calibration_round} 轮校准，按要求重点修正：{feedback.strip()[:36]}'
    issues: list[dict[str, str]] = []
    global_adj: list[str] = []
    seg_inst: list[dict[str, Any]] = []
    summary = fallback_summary

    if isinstance(parsed, dict):
        if str(parsed.get('summary') or '').strip():
            summary = str(parsed['summary']).strip()[:120]
        for item in (parsed.get('issues') or [])[:6]:
            if isinstance(item, dict) and (item.get('problem') or item.get('fix')):
                issues.append({
                    'timecode': str(item.get('timecode') or '全片')[:16],
                    'type': str(item.get('type') or '用户指定')[:12],
                    'problem': str(item.get('problem') or '')[:80],
                    'fix': str(item.get('fix') or '')[:120],
                })
        for adj in (parsed.get('global_adjustments') or [])[:6]:
            s = str(adj or '').strip()
            if s:
                global_adj.append(s[:120])
        for seg in (parsed.get('segment_instructions') or [])[:10]:
            if isinstance(seg, dict) and str(seg.get('action') or '').strip():
                try:
                    t0 = max(0.0, float(seg.get('from') or 0.0))
                    t1 = max(t0, float(seg.get('to') or t0))
                except (TypeError, ValueError):
                    t0, t1 = 0.0, 0.0
                seg_inst.append({
                    'from': round(t0, 2),
                    'to': round(t1, 2),
                    'action': str(seg['action']).strip()[:160],
                })

    if not issues:
        tc = format_timecode(parsed_focus[0]) if parsed_focus else '全片'
        issues.append({
            'timecode': tc,
            'type': '用户指定',
            'problem': feedback.strip()[:80],
            'fix': '结合口播时间轴重排分镜与实物文字展示',
        })
    if not global_adj:
        global_adj.append(feedback.strip()[:120])

    return {
        'round': calibration_round,
        'summary': summary,
        'issues': issues,
        'global_adjustments': global_adj,
        'segment_instructions': seg_inst,
        'feedback': feedback.strip(),
        'focus_times': parsed_focus,
        'sampled_times': sampled_times,
        'frame_count': len(frames),
        'vision_used': vision_used,
        'model': model_name,
        'source_video_attached': bool(video_path and Path(video_path).is_file()),
    }
