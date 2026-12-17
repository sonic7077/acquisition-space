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

import json
import logging
import re
from typing import Any

from .integrations.common import client as http_client, config as integration_config
from scripts.video_story import enrich_storyboard, plan_storyboard

LOG = logging.getLogger(__name__)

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
    'cinematic': (
        'v6-cinematic「一镜到底」: Three.js 3D 深色舞台。'
        'api 提供: api.story, api.THREE, api.stationOf(line.i) -> {group,fit,at}, api.text(str,w,h,{font,tint}), api.hot(u,pos). '
        '注意：3D 标题宽度不可超出 x∈[-5.5, 5.5] 安全区。'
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
    'clay': (
        'v9-clay「黏土小城」: Three.js 黏土城镇。'
        'api 提供: api.story, api.THREE, api.Kit, api.CL, api.C, api.V, api.M, api.rbox, api.mesh, api.slotOf(line.i), api.station(k), api.face(g), api.stick(label,fn).'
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


def _call_director_llm(
    app: Any,
    *,
    system_prompt: str,
    user_payload: str,
    max_tokens: int = 3200,
    temperature: float = 0.35,
    timeout: int = 60,
) -> str | None:
    cfg = integration_config(app, 'model')
    if not (
        cfg.get('enabled')
        and cfg.get('api_key_encrypted')
        and cfg.get('base_url')
        and cfg.get('model')
    ):
        return None
    from .worker import model_body

    endpoint = str(cfg['base_url']).rstrip('/') + '/chat/completions'
    api_key = app.state.secrets.decrypt(cfg['api_key_encrypted'])
    model_name = str(cfg['model'])
    body: dict[str, Any] = {
        'model': model_name,
        'max_tokens': max_tokens,
        'temperature': temperature,
        'messages': [
            {'role': 'system', 'content': system_prompt},
            {'role': 'user', 'content': user_payload},
        ],
    }
    from .credits import post_chat_completions
    try:
        with http_client(app, timeout=timeout) as client:
            resp = post_chat_completions(
                app,
                base_url=str(cfg['base_url']),
                api_key=api_key,
                model=model_name,
                payload=body,
                client=client,
                action_key='biz_video_generate',
            )
            resp.raise_for_status()
            return model_body(resp, structured=False, model_name=model_name)
    except Exception as exc:
        LOG.warning('Video director LLM call failed (%s): %s', type(exc).__name__, str(exc)[:200])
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
) -> dict[str, Any]:
    """Generate a rich official-grade visual storyboard via LLM with deterministic fallback."""
    baseline = plan_storyboard(title, body, captions)
    if not llm_director_ready(app):
        return baseline

    style_context = (
        f'像素风讲解 ({variant}, 画幅 {aspect_ratio}) —— 像复古游戏通关一样用视觉隐喻讲解，'
        '善用横版闯关(journey)、双卡对比(compare)、像素柱状图(bars)、全屏黑板推导(chalk)、'
        '滚动数字(number)、公式拼块(formula)、双人对话气泡(dialogue)、避坑警告(warning)、奖杯总结(summary)。'
        if scheme == 'pixel'
        else f'蓝书动态信息图讲解 ({variant}, 16:9) —— 像高质量知识科普大片一样用结构化信息图驱动每一拍，'
        '善用数据柱状图(bars)、对比双栏(compare)、账单/清单小票(receipt)、公式拆解(formula)、'
        '大字跳动数字(number)、分步拆解(steps)、黑板/逻辑流(chalk)、红章避坑(warning)、总结收尾(summary)。'
    )

    caption_rows = [
        {'idx': i, 'start': round(float(c[0]), 2), 'end': round(float(c[1]), 2), 'text': str(c[2])}
        for i, c in enumerate(captions, 1)
    ]

    sys_prompt = (
        '你是顶级知识短视频视觉导演（精通 pixel-explainer-video 与 lanshu 12套官方信息图套件）。\n'
        '请通读口播稿、字幕精确时间戳与用户导演要求，输出高信息密度、节奏变化丰富、画面绝不单调的【结构化分镜 JSON】。\n'
        '严格要求：\n'
        '1. 仅输出纯 JSON 对象（禁止 markdown 代码围栏、禁止解释文字、禁止 tool_calls）。\n'
        '2. `beats` 必须完整覆盖从 0 到视频总时长，按语义合并为 4–12 拍（每拍约 3–7 秒）；相邻两拍的 `layout` 尽量不同，杜绝全片重复同一模板！\n'
        '3. 每拍必须从真实文案中提炼具体视觉内容，严禁空泛占位词。可用 layout 及必填字段：\n'
        '   - hero: 开场主标题卡片（headline, subline, stamp）\n'
        '   - compare: 双栏强对比（compare: {left_title, left_body, right_title, right_body, verdict}）\n'
        '   - bars: 数据/维度柱状图（bars: [{label, value, max, value_text, tone("default"|"accent"|"warn"|"ok")}]，2-4条）\n'
        '   - number: 震撼数字指标（metric: {value(数字), prefix, unit, display, caption}）\n'
        '   - formula: 逻辑/计算公式（formula: {parts: [{text, role("term"|"op"|"res"), sub}]}，3-5项）\n'
        '   - steps: 分步拆解（steps: [{title, detail}]，2-4步）\n'
        '   - receipt: 核对清单/费用小票（receipt: {header, rows:[{k, v}], total}）\n'
        '   - warning: 红色/高反差避坑警示（stamp, callout）\n'
        '   - chalk: 黑板报/逻辑推导流（flow: ["要点1","要点2","要点3"]）\n'
        '   - journey: 闯关路径/时间线里程碑（landmarks: ["节点1","节点2","节点3"], level_up: true）\n'
        '   - dialogue: 客户疑问 vs 专业解答双人对话（dialogue: [{speaker:"client",text},{speaker:"host",text}]）\n'
        '   - summary: 结尾金句与收获卡片（takeaways: ["要点1","要点2","要点3"]）\n'
        '4. 每拍的 `keywords` 必须是该拍口播 `text` 中原样出现过的 1–3 个核心词（用于精准逐字高亮与动效触发）。\n'
        '5. `headline` 控制在 6–14 字，直击痛点/结论；`subline` 10–22 字；`stamp` 2–4 字短印章（如 避坑/核心/实测/对比/结论）。\n'
        '6. `scene_bg` 从 city/study/chalk/classroom/stage/street/live/hall/chasm/land/calendar 中选择最契合语境的场景。\n'
        '7. 严格遵循用户的导演/调整提示词（若用户要求某类图表、重点词、节奏或风格倾向，优先体现）。\n'
        '输出 JSON 结构：\n'
        '{"chapters":[{"title":"4-10字章名","start":0.0}],'
        '"recap_points":[{"title":"6-10字","text":"18字内总结"}],'
        '"beats":[{"start":0.0,"end":4.5,"layout":"hero","headline":"...","subline":"...",'
        '"keywords":["原句词1","原句词2"],"cue":"原句词1","motif":"shield","stamp":"核心",'
        '"scene_bg":"city","text":"该拍合并原字幕", ...对应layout结构字段}]}'
    )

    user_data = {
        'title': title,
        'scheme': scheme,
        'variant': variant,
        'aspect_ratio': aspect_ratio,
        'quality': quality,
        'style_brief': style_context,
        'user_director_prompt': prompt or '无额外要求，按最契合口播内容的方式设计高信息密度视觉分镜。',
        'total_duration': baseline['duration'],
        'body': body[:1500],
        'captions': caption_rows,
    }

    raw = _call_director_llm(
        app,
        system_prompt=sys_prompt,
        user_payload=json.dumps(user_data, ensure_ascii=False),
        max_tokens=3600 if quality == 'refined' else 2600,
        temperature=0.35 if quality == 'refined' else 0.25,
        timeout=75 if quality == 'refined' else 50,
    )
    if not raw:
        return baseline

    parsed = _extract_json_object(raw)
    if not parsed or not isinstance(parsed.get('beats'), list) or not parsed['beats']:
        LOG.warning('Video director returned unusable JSON; falling back to enriched rule storyboard')
        return baseline

    parsed['source'] = 'ai_refined_storyboard' if quality == 'refined' else 'ai_storyboard'
    enriched = enrich_storyboard(parsed, title, body, captions)
    enriched['source'] = parsed['source']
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
) -> str | None:
    """Mode C (精制模式): ask LLM to author a bespoke per-episode Lanshu beats.js using official Kit APIs."""
    if not llm_director_ready(app):
        return None
    if variant not in LANSHU_KIT_GUIDES:
        return None
    # v9-clay and v6-cinematic are Three.js 3D worlds where our upgraded deterministic 3D
    # choreographer is much safer & richer than arbitrary generated Three.js code; focus
    # bespoke code authoring on the DOM/SVG editorial/chalkboard/casefile/comic/signal/reasoning kits,
    # while still allowing refined storyboard data to drive 3D clay/cinematic scenes.
    if variant in ('clay', 'cinematic'):
        return None

    kit_guide = LANSHU_KIT_GUIDES[variant]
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
        '9. `window.ACQUISITION_BEATS` 中已注入本集完整结构化分镜，可直接读取也可结合 `api.story.lines` 渲染。\n'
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
            'user_director_prompt': prompt or '充分发挥该风格官方组件质感，信息清晰、排版大气、动效随口播节奏推进。',
            'lines_count': len(captions),
            'beats': compact_beats,
        },
        ensure_ascii=False,
    )
    raw = _call_director_llm(
        app,
        system_prompt=sys_prompt,
        user_payload=user_payload,
        max_tokens=4000,
        temperature=0.3,
        timeout=75,
    )
    if not raw:
        return None
    code = _strip_code_fence(raw)
    ok, reason = validate_custom_beats_js(code)
    if not ok:
        LOG.warning('Refined custom beats.js rejected (%s); will use upgraded rich performed_beats.js', reason)
        return None
    return code
