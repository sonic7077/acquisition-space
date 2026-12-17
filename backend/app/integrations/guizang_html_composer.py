"""Official Guizang HTML template composer & semantic deck planner.

Composes authentic HTML decks directly on top of the installed
`skills/guizang-social-card-skill/assets/template-editorial-card.html` (Editorial Magazine x E-ink
with WebGL `inkflow` + grain) and `template-swiss-card.html` (Swiss International grid),
supporting:
  - Optional LLM-powered semantic decomposition across Guizang layout archetypes
    (cover / stats / compare / process / ledger / quote / figure / wechat_pair / video_cover)
  - Zero-latency deterministic smart planner fallback
  - Automatic R1-R9 compliance (Chinese char-band wrapping, mobile readable floors, >=75% vertical fill)
  - Local CJK Serif + Sans `@font-face` injection for headless Linux parity
"""
from __future__ import annotations

from datetime import datetime
from html import escape
import json
import logging
from pathlib import Path
import re
from typing import Any

import httpx

from scripts import social_cards as base_cards
from .guizang_runtime import SKILL_ROOT, find_local_cjk_fonts

LOG = logging.getLogger(__name__)

TEMPLATE_EDITORIAL = SKILL_ROOT / 'assets' / 'template-editorial-card.html'
TEMPLATE_SWISS = SKILL_ROOT / 'assets' / 'template-swiss-card.html'

_NUM_STAT_RE = re.compile(
    r'([^\n，。；：、0-9]{2,12}?)(?:按|为|对应|总额是|低|高|达|约|占|最多|上限|以)?\s*([0-9]+(?:\.[0-9]+)?)\s*(%|％|万元|万|元|倍|年|天|项|点|条|种)'
)
_STAT_AFTER_RE = re.compile(
    r'(?:以|按|约|达|共)?\s*([0-9]+(?:\.[0-9]+)?)\s*(%|％|万元|万|元|倍|年|天)\s*([\u4e00-\u9fa5]{2,6})'
)
_STEP_RE = re.compile(r'^(?:第[一二三四五六七八九十0-9]+[点步项条]?|[0-9]+[、.．):：]|[一二三四五六七八九十]+[、.．:：])[，,：:\s]*(.+)$')
_COMPARE_SPLIT_RE = re.compile(r'(?:再和|相比|对比|比起|VS|vs|两款思路不同|区别在于)')


def _break_cjk_title(title: str, max_per_line: int = 8, max_lines: int = 2) -> str:
    """Insert semantic <br> breaks honoring Guizang Chinese char-band rules."""
    clean = re.sub(r'\s+', ' ', (title or '').strip())
    if not clean:
        return '核心要点拆解'
    # Try splitting on natural Chinese punctuation first
    parts = [p.strip() for p in re.split(r'[：:，,。！？!?·—\-/]+', clean) if p.strip()]
    if len(parts) >= 2 and len(parts[0]) <= max_per_line + 2:
        first = parts[0][:max_per_line + 2]
        second = parts[1][:max_per_line + 3]
        return f'{escape(first)}<br>{escape(second)}'
    if len(clean) <= max_per_line:
        return escape(clean)
    lines: list[str] = []
    rest = clean
    while rest and len(lines) < max_lines:
        if len(rest) <= max_per_line or len(lines) == max_lines - 1:
            chunk = rest[:max_per_line + 2]
            if len(rest) > max_per_line + 2:
                chunk = chunk.rstrip('，。、；： ') + '…'
            lines.append(chunk)
            break
        lines.append(rest[:max_per_line])
        rest = rest[max_per_line:].lstrip('，。、；： ')
    return '<br>'.join(escape(ln) for ln in lines)


def _extract_stats_from_text(body: str) -> list[dict[str, Any]]:
    stats: list[dict[str, Any]] = []
    seen: set[str] = set()
    _strip_prefix = re.compile(r'^[，。；：、\s的了是从在有以按约为对达把将再和还有另有]+')
    _strip_suffix = re.compile(r'[的是在有按为约达以]+$')
    for m in _NUM_STAT_RE.finditer(body or ''):
        label_raw = _strip_suffix.sub('', _strip_prefix.sub('', m.group(1).strip()))
        label = label_raw[-8:] if len(label_raw) > 8 else label_raw
        val = m.group(2)
        unit = m.group(3).replace('％', '%')
        key = f'{val}{unit}'
        if not label or len(label) < 2 or key in seen:
            continue
        seen.add(key)
        stats.append({
            'label': label,
            'value': val,
            'unit': unit,
            'note': f'{label}核心数值参考',
            'accent': len(stats) == 1,
        })
        if len(stats) >= 3:
            break
    if len(stats) < 3:
        for m in _STAT_AFTER_RE.finditer(body or ''):
            val = m.group(1)
            unit = m.group(2).replace('％', '%')
            label = _strip_suffix.sub('', _strip_prefix.sub('', m.group(3).strip()))[:8]
            key = f'{val}{unit}'
            if not label or len(label) < 2 or key in seen:
                continue
            seen.add(key)
            stats.append({
                'label': label,
                'value': val,
                'unit': unit,
                'note': f'{label}核心数值参考',
                'accent': len(stats) == 1,
            })
            if len(stats) >= 3:
                break
    return stats


def _try_llm_plan_deck(
    *,
    title: str,
    body: str,
    media_type: str,
    family: str,
    page_count: int,
    llm_config: dict[str, str] | None,
) -> dict[str, Any] | None:
    """Use configured system AI model to semantically plan Guizang card pages (fast 15s budget)."""
    if not llm_config:
        return None
    base_url = (llm_config.get('base_url') or '').strip().rstrip('/')
    api_key = (llm_config.get('api_key') or '').strip()
    model = (llm_config.get('model') or '').strip()
    if not (base_url and api_key and model):
        return None

    system_prompt = (
        '你是归藏社交卡片（guizang-social-card-skill）的资深视觉编辑。'
        '将用户文案压缩拆解为严格遵循移动可读性与高视觉密度的卡片组 JSON。'
        '只返回合法 JSON，不要 markdown 代码块。禁止编造文案中没有的数字或事实。'
    )
    user_prompt = (
        f'目标媒体：{media_type}，视觉体系：{family}，期望总页数：{page_count}。\n'
        f'标题：{title}\n正文：\n{body[:2400]}\n\n'
        '请输出如下 JSON 结构：\n'
        '{\n'
        '  "kicker": "2-6字栏目眉题",\n'
        '  "cover_title": "8-14字有力封面主标题",\n'
        '  "short_title": "4-8字1:1方图短标题",\n'
        '  "cover_sub": "20-38字导语",\n'
        '  "pages": [\n'
        '    {"type": "stats", "recipe": "S09", "heading": "6-10字页标题", "lead": "18-32字引导", "stats": [{"label": "2-6字", "value": "数字", "unit": "单位", "note": "8-16字"}]},\n'
        '    {"type": "ledger", "recipe": "M05", "heading": "6-10字页标题", "rows": [{"title": "4-10字", "note": "12-26字后果/解释", "value": "2-4字标签"}]},\n'
        '    {"type": "compare", "recipe": "S03", "heading": "6-10字页标题", "before": {"tag": "对比项A", "title": "4-10字", "list": ["10-22字要点"]}, "after": {"tag": "对比项B", "title": "4-10字", "list": ["10-22字要点"]}},\n'
        '    {"type": "process", "recipe": "M14", "heading": "6-10字页标题", "steps": [{"title": "4-8字", "desc": "12-24字"}]},\n'
        '    {"type": "quote", "recipe": "M04", "heading": "核心结论", "text": "16-36字金句结论", "source": "尾注或风险提示"}\n'
        '  ]\n'
        '}\n'
        f'注意：pages 数组请输出 {max(1, page_count - 1)} 页，内容页多样化组合，每页信息饱满避免留白。'
    )
    from ..credits import post_chat_completions
    try:
        with httpx.Client(timeout=httpx.Timeout(18.0, connect=5.0), trust_env=False) as client:
            resp = post_chat_completions(
                None,
                base_url=base_url,
                api_key=api_key,
                model=model,
                payload={
                    'model': model,
                    'temperature': 0.3,
                    'messages': [
                        {'role': 'system', 'content': system_prompt},
                        {'role': 'user', 'content': user_prompt},
                    ],
                },
                client=client,
                action_key='non_billable_wechat_layout',
            )
            if not resp.is_success:
                return None
            raw = resp.json()['choices'][0]['message']['content']
        m = re.search(r'\{[\s\S]*\}', raw or '')
        if not m:
            return None
        parsed = json.loads(m.group(0))
        if isinstance(parsed, dict) and isinstance(parsed.get('pages'), list) and parsed['pages']:
            parsed['_ai_planned'] = True
            return parsed
    except Exception as exc:
        LOG.info('Guizang LLM semantic planner skipped (%s: %s); using deterministic planner', type(exc).__name__, exc)
    return None


def plan_guizang_deck(
    *,
    title: str,
    body: str,
    media_type: str,
    family: str,
    recipe_id: str = '',
    page_count: int = 5,
    cover_title: str = '',
    short_title: str = '',
    llm_config: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Build a multi-archetype Guizang page plan (AI-first when configured, deterministic fallback)."""
    clean_title = base_cards._trim_sentence(cover_title or title or '核心要点拆解', 26)
    derived_short = (short_title or '').strip() or base_cards.shorten_title_for_square(cover_title or title or clean_title)

    llm_plan = _try_llm_plan_deck(
        title=clean_title,
        body=body,
        media_type=media_type,
        family=family,
        page_count=page_count,
        llm_config=llm_config,
    )
    if llm_plan:
        return {
            'kicker': str(llm_plan.get('kicker') or ('SWISS · 深度拆解' if family == 'swiss' else '专题拆解 · ISSUE')),
            'cover_title': str(cover_title or llm_plan.get('cover_title') or clean_title)[:28],
            'short_title': str(short_title or llm_plan.get('short_title') or derived_short)[:14],
            'cover_sub': str(llm_plan.get('cover_sub') or '')[:64],
            'pages': llm_plan['pages'],
            'ai_planned': True,
        }

    # Deterministic smart multi-archetype planner
    raw_lines = [base_cards._clean_text(p) for p in re.split(r'\n\s*\n+|\r?\n', body or '') if len(p.strip()) >= 4]
    raw_lines = [p for p in raw_lines if p]
    sentences: list[str] = []
    for ln in raw_lines:
        for seg in re.split(r'(?<=[。！？!?])', ln):
            s = seg.strip()
            if len(s) >= 6:
                sentences.append(s)
    if not sentences:
        sentences = [clean_title]

    cover_sub = base_cards._trim_sentence(sentences[0], 46)
    stats = _extract_stats_from_text(body)
    step_items: list[dict[str, str]] = []
    for ln in raw_lines:
        m = _STEP_RE.match(ln)
        if m:
            txt = m.group(1).strip()
            head, _, tail = txt.partition('，')
            if not tail:
                head, _, tail = txt.partition('：')
            step_items.append({
                'title': base_cards._trim_sentence(head, 12),
                'note': base_cards._trim_sentence(tail or txt, 36),
                'value': f'要点 {len(step_items) + 1:02d}',
            })

    # Detect comparison segment
    substantive = [s for s in sentences if len(s) >= 10] or sentences
    compare_page = None
    comp_idx = next((i for i, ln in enumerate(raw_lines) if _COMPARE_SPLIT_RE.search(ln)), None)
    if comp_idx is not None or recipe_id == 'xhs_swiss_compare':
        before_pts = [base_cards._trim_sentence(s, 38) for s in substantive[:3]]
        after_pool = [ln for ln in (raw_lines[comp_idx:comp_idx + 4] if comp_idx is not None else substantive[3:6]) if len(ln) >= 10]
        after_pts = [base_cards._trim_sentence(s, 38) for s in after_pool[:3]]
        if not after_pts:
            after_pts = ['逐项核对核心条款与适用边界', '按家庭实际顾虑选择对应方案']
        compare_page = {
            'type': 'compare',
            'recipe': 'S03' if family == 'swiss' else 'M11',
            'heading': '两套思路核心对比',
            'before': {'tag': '方案聚焦 / 容易忽略', 'title': '定向专项限制', 'list': before_pts[:3]},
            'after': {'tag': '灵活兜底 / 关键判断', 'title': '看清边界再决定', 'list': after_pts[:3]},
        }

    # Build rich, varied content pages
    content_pages: list[dict[str, Any]] = []
    need_content = max(1, int(page_count) - 1)

    if stats and recipe_id != 'xhs_editorial_ledger':
        content_pages.append({
            'type': 'stats',
            'recipe': 'S09' if family == 'swiss' else 'M08',
            'heading': '先把核心数字看清',
            'lead': base_cards._trim_sentence(sentences[1] if len(sentences) > 1 else cover_sub, 42),
            'stats': stats[:3],
            'rows': [
                {'title': s['label'], 'note': base_cards._trim_sentence(sentences[min(i + 1, len(sentences) - 1)], 32), 'value': f"{s['value']}{s['unit']}"}
                for i, s in enumerate(stats[:3])
            ],
        })

    if step_items:
        content_pages.append({
            'type': 'ledger',
            'recipe': 'M05' if family == 'magazine' else 'S02',
            'heading': f'必须核对的 {len(step_items)} 处关键点',
            'rows': step_items[:5],
        })

    if compare_page:
        content_pages.append(compare_page)

    # Fill remaining content pages with structured process / ledger / closing quote
    used_cursor = 1
    while len(content_pages) < max(1, need_content - 1):
        chunk = sentences[used_cursor:used_cursor + 4] or sentences[:3]
        used_cursor += 3
        if len(content_pages) % 2 == 1:
            content_pages.append({
                'type': 'process',
                'recipe': 'M14' if family == 'magazine' else 'S04',
                'heading': '三步判断怎么选更稳妥',
                'steps': [
                    {'title': f'第 {i + 1} 步', 'desc': base_cards._trim_sentence(pt, 32)}
                    for i, pt in enumerate(chunk[:4])
                ],
            })
        else:
            content_pages.append({
                'type': 'ledger',
                'recipe': 'M08' if family == 'magazine' else 'S02',
                'heading': '重点条款拆解台账',
                'rows': [
                    {'title': f'关键核对 0{i + 1}', 'note': base_cards._trim_sentence(pt, 36), 'value': '必看'}
                    for i, pt in enumerate(chunk[:4])
                ],
            })

    # Always finish with a strong editorial closing / thesis quote card
    closing_sent = sentences[-2] if len(sentences) >= 2 and ('以保险条款' in sentences[-1] or '为准' in sentences[-1]) else sentences[-1]
    disclaimer = sentences[-1] if ('为准' in sentences[-1] or '条款' in sentences[-1]) else '建议结合自身需求核对条款细节'
    closing_rows = [
        {'title': f'行动清单 0{i + 1}', 'note': base_cards._trim_sentence(pt, 34), 'value': '核对'}
        for i, pt in enumerate(sentences[-4:-1] or sentences[:3])
    ]
    if recipe_id == 'moments_quote_single':
        content_pages = [{
            'type': 'quote',
            'recipe': 'M04',
            'heading': clean_title,
            'text': base_cards._trim_sentence(closing_sent, 48),
            'source': base_cards._trim_sentence(disclaimer, 38),
        }]
    else:
        content_pages.append({
            'type': 'closing',
            'recipe': 'M07' if family == 'magazine' else 'S12',
            'heading': '一句话决策总结',
            'quote': base_cards._trim_sentence(closing_sent, 44),
            'rows': closing_rows[:4],
            'source': base_cards._trim_sentence(disclaimer, 42),
        })

    return {
        'kicker': 'SWISS · 专业拆解' if family == 'swiss' else '专题精编 · EDITORIAL',
        'cover_title': clean_title,
        'short_title': derived_short,
        'cover_sub': cover_sub,
        'pages': content_pages[:max(1, need_content)],
        'ai_planned': False,
    }


def _build_local_font_css(data_dir: Path | None) -> str:
    fonts = find_local_cjk_fonts(data_dir)
    rules: list[str] = []
    if 'serif' in fonts:
        uri = fonts['serif'].resolve().as_uri()
        rules.append(
            f"@font-face {{ font-family: 'Noto Serif SC'; src: url('{uri}'); font-weight: 200 900; font-display: swap; }}"
        )
    if 'sans' in fonts:
        uri = fonts['sans'].resolve().as_uri()
        rules.append(
            f"@font-face {{ font-family: 'Noto Sans SC'; src: url('{uri}'); font-weight: 100 900; font-display: swap; }}"
        )
    return '\n'.join(rules)


def _bg_layers(family: str, strength: str = '.34') -> str:
    if family == 'swiss':
        return ''
    return f'<canvas class="mag-bg" data-bg="ink-flow" data-strength="{strength}" data-frozen="12.5"></canvas><div class="grain"></div>'


def _chrome_top(family: str, left_tag: str, right_tag: str) -> str:
    if family == 'swiss':
        return f'<div class="chrome-min"><span>{escape(left_tag)}</span><span>{escape(right_tag)}</span></div>'
    return (
        f'<div class="gz-chrome gz-t-meta" data-pos="top">'
        f'<div class="gz-chrome__group"><span class="gz-chrome__accent">{escape(left_tag)}</span></div>'
        f'<div class="gz-chrome__group"><span>{escape(right_tag)}</span></div>'
        f'</div>'
    )


def _chrome_foot(family: str, left_text: str, right_text: str) -> str:
    if family == 'swiss':
        return (
            f'<div class="gz-chrome gz-t-meta" style="margin-top:auto;padding-top:16px;border-top:1px solid var(--line);">'
            f'<div class="gz-chrome__group"><span>{escape(left_text)}</span></div>'
            f'<div class="gz-chrome__group"><span>{escape(right_text)}</span></div>'
            f'</div>'
        )
    return (
        f'<div class="issue-strip">'
        f'<span>{escape(left_text)}</span><span>—</span><span>{escape(right_text)}</span>'
        f'</div>'
    )


def _render_poster_cover_html(
    *,
    poster_id: str,
    board_cls: str,
    family: str,
    theme_name: str,
    kicker: str,
    title: str,
    subtitle: str,
    highlights: list[str],
    photo_rel: str | None,
    page_tag: str,
    total_pages: int,
) -> str:
    date_str = datetime.now().strftime('%Y.%m')
    title_html = _break_cjk_title(title, max_per_line=8 if family == 'swiss' else 9, max_lines=3)
    chars_val = max(6, min(11, len(title) // 2 + 1))

    if photo_rel:
        middle_html = (
            f'<figure class="gz-figure" data-kind="photo" data-ratio="16x10">'
            f'<div class="gz-figure__well"><img src="{escape(photo_rel)}" alt="cover"></div>'
            f'<figcaption class="gz-figure__cap gz-t-caption">'
            f'<span class="gz-figure__idx">FIG.01</span><span>{escape(subtitle[:34])}</span>'
            f'</figcaption></figure>'
        )
    else:
        lead_rows = highlights[:3] or [subtitle or title]
        rows_html = ''.join(
            f'<li class="gz-ledger__row" style="padding:18px 0;">'
            f'<span class="gz-ledger__nb gz-t-label">{i:02d}</span>'
            f'<div><div class="gz-ledger__title gz-t-heading" style="font-size:28px;">{escape(pt[:28])}</div></div>'
            f'<span class="gz-ledger__value gz-t-meta">重点</span>'
            f'</li>'
            for i, pt in enumerate(lead_rows, start=1)
        )
        middle_html = (
            f'<div style="padding:28px 32px;background:var(--accent);color:var(--accent-on);margin-top:8px;">'
            f'<div class="gz-t-label" style="color:var(--accent-on);opacity:.85;margin-bottom:10px;">CORE LEAD · 核心导读</div>'
            f'<p style="margin:0;font-size:32px;line-height:1.45;font-weight:500;color:var(--accent-on);">{escape(subtitle or title)}</p>'
            f'</div>'
            f'<ol class="gz-ledger" style="margin-top:8px;">{rows_html}</ol>'
            if family == 'swiss' else
            f'<p class="gz-cover__sub gz-t-lead" style="max-width:100%;font-size:30px;line-height:1.55;">{escape(subtitle or title)}</p>'
            f'<ol class="gz-ledger" style="margin-top:12px;">{rows_html}</ol>'
        )

    cover_block = (
        f'<div class="stack gap-5">'
        f'<p class="t-cat" style="color:var(--accent-ink);margin:0;">{escape(kicker)}</p>'
        f'<h1 class="h-statement" style="font-size:96px;line-height:1.15;margin:0;font-weight:300;">{title_html}</h1>'
        f'</div><hr class="hr-accent">'
        if family == 'swiss' else
        f'<div class="gz-cover" style="gap:20px;">'
        f'<div class="gz-cover__kicker gz-t-label">{escape(kicker)}</div>'
        f'<div class="gz-cover__body"><h1 class="gz-cover__title gz-t-display-zh" style="--chars:{chars_val};font-size:88px;line-height:1.22;">{title_html}</h1></div>'
        f'<div class="gz-cover__rule"></div>'
        f'</div>'
    )

    return (
        f'<section class="poster {board_cls}" id="{escape(poster_id)}">'
        f'{_bg_layers(family, ".48")}'
        f'<div class="content" style="display:flex;flex-direction:column;gap:26px;height:100%;box-sizing:border-box;">'
        f'{_chrome_top(family, f"VOL.01 · {date_str}", f"{page_tag} / {total_pages:02d}")}'
        f'{cover_block}'
        f'{middle_html}'
        f'{_chrome_foot(family, theme_name, "GUIZANG SOCIAL CARD")}'
        f'</div></section>'
    )


def _render_poster_page_html(
    *,
    poster_id: str,
    family: str,
    theme_name: str,
    page_spec: dict[str, Any],
    page_idx: int,
    total_pages: int,
    photo_rel: str | None = None,
) -> str:
    ptype = page_spec.get('type') or 'ledger'
    recipe = page_spec.get('recipe') or ('S02' if family == 'swiss' else 'M05')
    heading = str(page_spec.get('heading') or '核心要点拆解')
    heading_html = _break_cjk_title(heading, max_per_line=9, max_lines=2)

    title_node = (
        f'<h2 class="h-xl" style="font-size:74px;line-height:1.18;margin:0;font-weight:300;">{heading_html}</h2>'
        if family == 'swiss' else
        f'<h2 class="h-xl" style="font-size:72px;line-height:1.22;margin:0;font-weight:500;">{heading_html}</h2>'
    )

    body_html = ''
    sparse_attr = ''

    if ptype == 'stats':
        stats = page_spec.get('stats') or []
        cnt = max(1, min(3, len(stats)))
        stat_cards = ''.join(
            f'<div class="gz-stat{" is-accent" if s.get("accent") else ""}" style="padding:24px;background:var(--paper-2);border-top:3px solid {"var(--accent)" if s.get("accent") else "var(--line-strong)"};">'
            f'<div class="gz-stat__label gz-t-label">{escape(str(s.get("label", "")))}</div>'
            f'<div class="gz-stat__value gz-t-num-l" style="margin:12px 0 8px;color:{"var(--accent-display)" if s.get("accent") else "var(--ink)"};">'
            f'<span class="gz-stat__num" style="font-size:76px;font-weight:300;">{escape(str(s.get("value", "")))}</span>'
            f'<span class="gz-stat__unit" style="font-size:30px;">{escape(str(s.get("unit", "")))}</span>'
            f'</div>'
            f'<p class="gz-stat__note gz-t-small" style="font-size:22px;">{escape(str(s.get("note", "")))}</p>'
            f'</div>'
            for s in stats[:3]
        )
        rows = page_spec.get('rows') or []
        rows_html = ''.join(
            f'<li class="gz-ledger__row" style="padding:22px 0;">'
            f'<span class="gz-ledger__nb gz-t-label">{i:02d}</span>'
            f'<div><div class="gz-ledger__title gz-t-heading" style="font-size:30px;">{escape(str(r.get("title", "")))}</div>'
            f'<p class="gz-ledger__note gz-t-small" style="font-size:24px;">{escape(str(r.get("note", "")))}</p></div>'
            f'<span class="gz-ledger__value gz-t-meta" style="color:var(--accent-ink);font-size:24px;">{escape(str(r.get("value", "")))}</span>'
            f'</li>'
            for i, r in enumerate(rows[:3], start=1)
        )
        lead_txt = str(page_spec.get('lead') or '')
        body_html = (
            (f'<p class="lead" style="margin:0;font-size:28px;color:var(--text-secondary);">{escape(lead_txt)}</p>' if lead_txt else '')
            + f'<div class="gz-stats" data-count="{cnt}" style="gap:20px;">{stat_cards}</div>'
            + (f'<ol class="gz-ledger" style="margin-top:8px;">{rows_html}</ol>' if rows_html else '')
        )

    elif ptype == 'compare':
        b = page_spec.get('before') or {}
        a = page_spec.get('after') or {}
        b_list = ''.join(f'<li style="font-size:26px;line-height:1.55;">{escape(str(x))}</li>' for x in (b.get('list') or [])[:4])
        a_list = ''.join(f'<li style="font-size:26px;line-height:1.55;">{escape(str(x))}</li>' for x in (a.get('list') or [])[:4])
        after_style = 'background:var(--accent);color:var(--accent-on);padding:28px;' if family == 'swiss' else 'background:var(--paper-2);border-top:4px solid var(--accent);padding:28px;'
        after_txt_c = 'var(--accent-on)' if family == 'swiss' else 'var(--ink)'
        body_html = (
            f'<div class="gz-compare" style="gap:0 28px;flex:1;align-items:stretch;">'
            f'<section class="gz-compare__side" data-side="before" style="padding:28px;background:var(--paper-2);border-top:4px solid var(--line-strong);">'
            f'<div class="gz-compare__tag gz-t-label" style="font-size:22px;">{escape(str(b.get("tag", "对比项 A")))}</div>'
            f'<h3 class="gz-compare__title gz-t-heading" style="font-size:36px;">{escape(str(b.get("title", "")))}</h3>'
            f'<ul class="gz-compare__list" style="gap:18px;margin-top:12px;">{b_list}</ul>'
            f'</section>'
            f'<div class="gz-compare__rule"></div>'
            f'<section class="gz-compare__side" data-side="after" style="{after_style}">'
            f'<div class="gz-compare__tag gz-t-label" style="font-size:22px;color:{after_txt_c};">{escape(str(a.get("tag", "对比项 B")))}</div>'
            f'<h3 class="gz-compare__title gz-t-heading" style="font-size:36px;color:{after_txt_c};">{escape(str(a.get("title", "")))}</h3>'
            f'<ul class="gz-compare__list" style="gap:18px;margin-top:12px;color:{after_txt_c};">{a_list}</ul>'
            f'</section>'
            f'</div>'
        )

    elif ptype == 'process':
        steps = page_spec.get('steps') or []
        steps_html = ''.join(
            f'<li style="display:grid;grid-template-columns:76px minmax(0,1fr);gap:20px;padding:26px 0;border-top:2px solid {"var(--accent)" if i == 1 else "var(--line)"};">'
            f'<span class="gz-t-label" style="font-size:34px;color:var(--accent-ink);font-weight:600;">{i:02d}</span>'
            f'<div><h3 class="gz-t-heading" style="margin:0 0 8px;font-size:32px;">{escape(str(st.get("title", "")))}</h3>'
            f'<p class="body" style="margin:0;font-size:26px;line-height:1.5;color:var(--text-secondary);">{escape(str(st.get("desc", "")))}</p></div>'
            f'</li>'
            for i, st in enumerate(steps[:4], start=1)
        )
        body_html = f'<ol style="list-style:none;margin:0;padding:0;display:flex;flex-direction:column;flex:1;justify-content:space-between;">{steps_html}</ol>'

    elif ptype == 'quote':
        sparse_attr = ' data-sparse-allowed="1"'
        qtext = str(page_spec.get('text') or heading)
        src = str(page_spec.get('source') or theme_name)
        body_html = (
            f'<div style="flex:1;display:flex;flex-direction:column;justify-content:center;gap:36px;">'
            f'<div style="width:120px;border-top:4px solid var(--accent);"></div>'
            f'<figure class="gz-quote" style="gap:32px;">'
            f'<blockquote class="gz-quote__text gz-t-quote" style="font-size:56px;line-height:1.42;"><p>「{escape(qtext)}」</p></blockquote>'
            f'<figcaption class="gz-quote__source gz-t-meta" style="font-size:24px;padding-top:20px;border-top:1px solid var(--line);">{escape(src)}</figcaption>'
            f'</figure>'
            f'</div>'
        )

    elif ptype == 'closing':
        rows = page_spec.get('rows') or []
        qtext = str(page_spec.get('quote') or '')
        src = str(page_spec.get('source') or '')
        rows_html = ''.join(
            f'<li class="gz-ledger__row" style="padding:20px 0;">'
            f'<span class="gz-ledger__nb gz-t-label">{i:02d}</span>'
            f'<div><div class="gz-ledger__title gz-t-heading" style="font-size:28px;">{escape(str(r.get("title", "")))}</div>'
            f'<p class="gz-ledger__note gz-t-small" style="font-size:24px;">{escape(str(r.get("note", "")))}</p></div>'
            f'<span class="gz-ledger__value gz-t-meta">{escape(str(r.get("value", "")))}</span>'
            f'</li>'
            for i, r in enumerate(rows[:4], start=1)
        )
        quote_box = (
            f'<div style="padding:24px 28px;background:var(--accent);color:var(--accent-on);margin-top:auto;">'
            f'<p style="margin:0;font-size:28px;line-height:1.48;color:var(--accent-on);">{escape(qtext)}</p>'
            f'</div>'
            if family == 'swiss' else
            f'<div style="padding:24px 28px;background:var(--paper-2);border-left:5px solid var(--accent);margin-top:auto;">'
            f'<p style="margin:0;font-size:28px;line-height:1.5;color:var(--ink);">「{escape(qtext)}」</p>'
            f'</div>'
        )
        body_html = (
            f'<ol class="gz-ledger">{rows_html}</ol>'
            + (quote_box if qtext else '')
            + (f'<p class="gz-t-meta" style="margin:0;font-size:20px;color:var(--text-helper);">{escape(src)}</p>' if src else '')
        )

    else:
        # Default M05 / M08 / S02 Tall Ledger
        rows = page_spec.get('rows') or []
        photo_html = (
            f'<figure class="gz-figure" data-kind="photo" data-ratio="16x9"><div class="gz-figure__well" style="max-height:360px;"><img src="{escape(photo_rel)}" alt="evidence"></div></figure>'
            if photo_rel else ''
        )
        rows_html = ''.join(
            f'<li class="gz-ledger__row" style="padding:24px 0;">'
            f'<span class="gz-ledger__nb gz-t-label" style="font-size:26px;">{i:02d}</span>'
            f'<div><div class="gz-ledger__title gz-t-heading" style="font-size:32px;">{escape(str(r.get("title", "")))}</div>'
            f'<p class="gz-ledger__note gz-t-small" style="font-size:25px;line-height:1.5;">{escape(str(r.get("note", "")))}</p></div>'
            f'<span class="gz-ledger__value gz-t-meta" style="font-size:22px;color:var(--accent-ink);">{escape(str(r.get("value", "")))}</span>'
            f'</li>'
            for i, r in enumerate(rows[:5], start=1)
        )
        body_html = f'{photo_html}<ol class="gz-ledger" style="flex:1;display:flex;flex-direction:column;justify-content:space-between;">{rows_html}</ol>'

    return (
        f'<section class="poster xhs" id="{escape(poster_id)}"{sparse_attr}>'
        f'{_bg_layers(family, ".28")}'
        f'<div class="content" style="display:flex;flex-direction:column;gap:24px;height:100%;box-sizing:border-box;">'
        f'{_chrome_top(family, f"RECIPE · {recipe}", f"{page_idx:02d} / {total_pages:02d}")}'
        f'{title_node}'
        f'{body_html}'
        f'{_chrome_foot(family, theme_name, f"PAGE {page_idx:02d}/{total_pages:02d}")}'
        f'</div></section>'
    )


def _render_wechat_pair_html(
    *,
    family: str,
    theme_name: str,
    kicker: str,
    title: str,
    short_title: str,
    subtitle: str,
    photo_rel: str | None,
    info_pages: list[dict[str, Any]],
) -> tuple[str, list[dict[str, Any]]]:
    wide_title = _break_cjk_title(title, max_per_line=13, max_lines=2)
    sq_title = _break_cjk_title(short_title, max_per_line=5, max_lines=2)
    recipe_w = 'W02' if family == 'swiss' else 'W01'

    right_col = (
        f'<figure class="gz-figure" data-kind="photo" data-ratio="4x3" style="width:680px;flex:none;">'
        f'<div class="gz-figure__well" style="height:560px;"><img src="{escape(photo_rel)}" alt="wechat cover"></div>'
        f'</figure>'
        if photo_rel else
        f'<div style="width:360px;flex:none;padding:40px;background:{"var(--accent)" if family == "swiss" else "var(--paper-2)"};color:{"var(--accent-on)" if family == "swiss" else "var(--ink)"};display:flex;flex-direction:column;justify-content:space-between;border-left:4px solid var(--accent);">'
        f'<div class="gz-t-label" style="color:{"var(--accent-on)" if family == "swiss" else "var(--accent-ink)"};">{escape(recipe_w)} · FEATURE</div>'
        f'<div style="font-size:74px;line-height:1.15;font-weight:300;">深度<br>拆解</div>'
        f'<div class="gz-t-meta" style="color:{"var(--accent-on)" if family == "swiss" else "var(--text-secondary)"};">一图看清关键条款</div>'
        f'</div>'
    )

    wide_section = (
        f'<section class="poster wide" id="gz-wechat-21x9">'
        f'{_bg_layers(family, ".40")}'
        f'<div class="content" style="display:flex;flex-direction:column;gap:24px;height:100%;box-sizing:border-box;">'
        f'{_chrome_top(family, f"{recipe_w} · {kicker}", "21:9 WECHAT COVER")}'
        f'<div style="display:flex;gap:56px;align-items:stretch;flex:1;">'
        f'<div style="flex:1;display:flex;flex-direction:column;justify-content:center;gap:24px;">'
        f'<h1 class="h-xl" style="font-size:94px;line-height:1.18;margin:0;font-weight:{"300" if family == "swiss" else "500"};">{wide_title}</h1>'
        f'<div style="width:120px;border-top:4px solid var(--accent);"></div>'
        f'<p class="lead" style="margin:0;font-size:32px;line-height:1.5;color:var(--text-secondary);">{escape(subtitle)}</p>'
        f'</div>'
        f'{right_col}'
        f'</div>'
        f'{_chrome_foot(family, theme_name, "2100×900")}'
        f'</div></section>'
    )

    sq_section = (
        f'<section class="poster square" id="gz-wechat-1x1">'
        f'{_bg_layers(family, ".46")}'
        f'<div class="content" style="display:flex;flex-direction:column;justify-content:space-between;align-items:center;text-align:center;height:100%;box-sizing:border-box;">'
        f'<div style="width:100%;">{_chrome_top(family, theme_name, "1:1 SQUARE")}</div>'
        f'<div style="display:flex;flex-direction:column;align-items:center;gap:28px;padding:0 32px;">'
        f'<div style="width:120px;border-top:5px solid var(--accent);"></div>'
        f'<h1 class="h-display" style="font-size:112px;line-height:1.18;margin:0;font-weight:{"300" if family == "swiss" else "500"};">{sq_title}</h1>'
        f'<div style="padding:10px 28px;background:var(--accent);color:var(--accent-on);font-size:26px;font-weight:500;">点击阅读深度全文</div>'
        f'</div>'
        f'<div style="width:100%;">{_chrome_foot(family, kicker, "1080×1080")}</div>'
        f'</div></section>'
    )

    pair_preview = (
        f'<section class="pair-preview" style="display:flex;gap:32px;align-items:flex-start;padding:32px;background:#e5e7eb;">'
        f'<div style="transform:scale(0.5);transform-origin:top left;width:1050px;height:450px;">{wide_section}</div>'
        f'<div style="transform:scale(0.4166);transform-origin:top left;width:450px;height:450px;">{sq_section}</div>'
        f'</section>'
    )

    cards_meta = [
        {'id': 'gz-wechat-21x9', 'role': 'cover', 'ratio': '21:9', 'dimensions': [2100, 900], 'label': '归藏公众号头条封面（21:9 · 2100×900）', 'recipe': recipe_w, 'structure_type': '封面对', 'media_channel': 'wechat'},
        {'id': 'gz-wechat-1x1', 'role': 'cover2', 'ratio': '1:1', 'dimensions': [1080, 1080], 'label': '归藏公众号分享方图（1:1 · 1080×1080）', 'recipe': f'{recipe_w}-SQ', 'structure_type': '封面对', 'media_channel': 'wechat'},
    ]

    info_sections: list[str] = []
    for idx, pg in enumerate(info_pages, start=1):
        pid = f'gz-wechat-info-{idx:02d}'
        h_text = str(pg.get('heading') or f'核心要点 0{idx}')
        rows = pg.get('rows') or [{'title': s.get('title', ''), 'note': s.get('desc', '')} for s in (pg.get('steps') or [])]
        if not rows and pg.get('stats'):
            rows = [{'title': f"{s['label']} {s['value']}{s['unit']}", 'note': s.get('note', '')} for s in pg['stats']]
        if not rows and pg.get('before'):
            rows = [{'title': pg['before'].get('title', '对比 A'), 'note': '；'.join(pg['before'].get('list', [])[:2])},
                    {'title': pg['after'].get('title', '对比 B'), 'note': '；'.join(pg['after'].get('list', [])[:2])}]
        if not rows:
            rows = [{'title': h_text, 'note': subtitle}]
        cards_grid = ''.join(
            f'<div style="padding:26px;background:var(--paper-2);border-top:4px solid {"var(--accent)" if i == 1 else "var(--line-strong)"};">'
            f'<div class="gz-t-label" style="color:var(--accent-ink);margin-bottom:8px;">POINT {i:02d}</div>'
            f'<div class="gz-t-heading" style="font-size:30px;margin-bottom:8px;">{escape(str(r.get("title", "")))}</div>'
            f'<p class="body" style="margin:0;font-size:24px;line-height:1.48;color:var(--text-secondary);">{escape(str(r.get("note", "")))}</p>'
            f'</div>'
            for i, r in enumerate(rows[:4], start=1)
        )
        info_sections.append(
            f'<section class="poster info" id="{pid}">'
            f'{_bg_layers(family, ".28")}'
            f'<div class="content" style="display:flex;flex-direction:column;gap:24px;height:100%;box-sizing:border-box;padding:64px 80px;">'
            f'{_chrome_top(family, f"W03 · 正文信息卡 0{idx}", "16:9 · 1600×900")}'
            f'<h2 class="h-xl" style="font-size:62px;line-height:1.2;margin:0;font-weight:{"300" if family == "swiss" else "500"};">{escape(h_text)}</h2>'
            f'<div style="display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:22px;flex:1;align-content:center;">{cards_grid}</div>'
            f'{_chrome_foot(family, theme_name, f"INFO CARD {idx:02d}")}'
            f'</div></section>'
        )
        cards_meta.append({
            'id': pid, 'role': 'image', 'ratio': '16:9', 'dimensions': [1600, 900],
            'label': f'归藏正文信息卡 #{idx}（16:9 · 1600×900）', 'recipe': 'W03',
            'structure_type': '正文信息卡', 'media_channel': 'wechat',
        })

    return '\n'.join([wide_section, sq_section, *info_sections, pair_preview]), cards_meta


def _render_video_covers_html(
    *,
    family: str,
    theme_name: str,
    kicker: str,
    title: str,
    subtitle: str,
    highlights: list[str],
    photo_rel: str | None,
) -> tuple[str, list[dict[str, Any]]]:
    p_html = _render_poster_cover_html(
        poster_id='gz-video-cover-3x4',
        board_cls='cover3x4',
        family=family,
        theme_name=theme_name,
        kicker=kicker,
        title=title,
        subtitle=subtitle,
        highlights=highlights,
        photo_rel=photo_rel,
        page_tag='01',
        total_pages=2,
    )
    l_title = _break_cjk_title(title, max_per_line=11, max_lines=2)
    l_html = (
        f'<section class="poster cover4x3" id="gz-video-cover-4x3">'
        f'{_bg_layers(family, ".40")}'
        f'<div class="content" style="display:flex;flex-direction:column;gap:24px;height:100%;box-sizing:border-box;padding:68px 72px;">'
        f'{_chrome_top(family, f"4:3 VIDEO COVER · {kicker}", "1200×900")}'
        f'<div style="display:flex;gap:36px;flex:1;align-items:center;">'
        f'<div style="flex:1;display:flex;flex-direction:column;gap:22px;">'
        f'<h1 class="h-xl" style="font-size:74px;line-height:1.2;margin:0;font-weight:{"300" if family == "swiss" else "500"};">{l_title}</h1>'
        f'<div style="width:100px;border-top:4px solid var(--accent);"></div>'
        f'<p class="lead" style="margin:0;font-size:28px;line-height:1.5;color:var(--text-secondary);">{escape(subtitle)}</p>'
        f'</div>'
        + (f'<figure class="gz-figure" data-kind="photo" data-ratio="3x4" style="width:360px;flex:none;"><div class="gz-figure__well" style="height:480px;"><img src="{escape(photo_rel)}" alt="cover"></div></figure>' if photo_rel else '')
        + f'</div>'
        f'{_chrome_foot(family, theme_name, "4:3 COVER")}'
        f'</div></section>'
    )
    meta = [
        {'id': 'gz-video-cover-3x4', 'role': 'cover', 'ratio': '3:4', 'dimensions': [900, 1200], 'label': '归藏短视频竖版封面（3:4 · 900×1200）', 'recipe': 'S01' if family == 'swiss' else 'M01', 'structure_type': '封面主图', 'media_channel': 'video'},
        {'id': 'gz-video-cover-4x3', 'role': 'cover2', 'ratio': '4:3', 'dimensions': [1200, 900], 'label': '归藏短视频横版封面（4:3 · 1200×900）', 'recipe': 'S02' if family == 'swiss' else 'M10', 'structure_type': '封面主图', 'media_channel': 'video'},
    ]
    return p_html + '\n' + l_html, meta


def compose_official_guizang_html(
    *,
    plan: dict[str, Any],
    theme: dict[str, Any],
    media_type: str,
    recipe_id: str = '',
    info_count: int = 2,
    photo_rel: str | None = None,
    data_dir: Path | None = None,
    compact: bool = False,
) -> tuple[str, list[dict[str, Any]]]:
    """Inject composed posters directly into the official Editorial or Swiss Guizang HTML template."""
    family = 'swiss' if theme.get('family') == 'swiss' else 'magazine'
    tpl_path = TEMPLATE_SWISS if family == 'swiss' else TEMPLATE_EDITORIAL
    tpl = tpl_path.read_text(encoding='utf-8')

    theme_id = str(theme.get('id') or ('ikb' if family == 'swiss' else 'indigo-porcelain'))
    theme_name = str(theme.get('name') or theme_id)

    # Set theme attributes on <html>
    tpl = re.sub(r'data-theme="[^"]*"', f'data-theme="{escape(theme_id)}"', tpl, count=1)
    tpl = re.sub(r'data-accent="[^"]*"', f'data-accent="{escape(theme_id)}"', tpl, count=1)
    tpl = re.sub(r'<title>.*?</title>', f'<title>{escape(plan["cover_title"])} · Guizang Social Card</title>', tpl, count=1, flags=re.S)

    extra_css_parts = [
        _build_local_font_css(data_dir),
        theme.get('css') or '',
        '.poster.info { width: 1600px; height: 900px; }',
        '.poster.cover3x4 { width: 900px; height: 1200px; }',
        '.poster.cover3x4 .content { padding: 68px 60px; }',
        '.poster.cover4x3 { width: 1200px; height: 900px; }',
    ]
    if compact:
        extra_css_parts.append(
            '.poster .content { padding: 64px 68px !important; gap: 16px !important; }'
            '.poster .gz-ledger__row { padding: 14px 0 !important; }'
            '.poster .h-xl { font-size: 60px !important; }'
            '.poster .h-display, .poster .h-statement { font-size: 76px !important; }'
        )
    extra_css = '\n'.join(p for p in extra_css_parts if p)
    tpl = tpl.replace('</style>', f'\n/* System runtime extensions */\n{extra_css}\n</style>', 1)

    cards_meta: list[dict[str, Any]] = []
    posters_chunks: list[str] = []

    if media_type == 'wechat' or recipe_id.startswith('wechat_'):
        n_info = max(0, min(3, int(info_count)))
        html_chunk, cards_meta = _render_wechat_pair_html(
            family=family,
            theme_name=theme_name,
            kicker=plan['kicker'],
            title=plan['cover_title'],
            short_title=plan['short_title'],
            subtitle=plan['cover_sub'],
            photo_rel=photo_rel,
            info_pages=(plan.get('pages') or [])[:n_info],
        )
        posters_chunks.append(html_chunk)
    elif media_type == 'video' or recipe_id.startswith('video_'):
        highlights = [str(p.get('heading') or '') for p in (plan.get('pages') or []) if p.get('heading')]
        html_chunk, cards_meta = _render_video_covers_html(
            family=family,
            theme_name=theme_name,
            kicker=plan['kicker'],
            title=plan['cover_title'],
            subtitle=plan['cover_sub'],
            highlights=highlights,
            photo_rel=photo_rel,
        )
        posters_chunks.append(html_chunk)
    elif recipe_id == 'moments_quote_single':
        pg = (plan.get('pages') or [{'type': 'quote', 'recipe': 'M04', 'heading': plan['cover_title'], 'text': plan['cover_sub']}])[0]
        posters_chunks.append(_render_poster_page_html(
            poster_id='gz-moments-quote-01',
            family=family,
            theme_name=theme_name,
            page_spec={**pg, 'type': 'quote'},
            page_idx=1,
            total_pages=1,
        ))
        cards_meta = [{
            'id': 'gz-moments-quote-01', 'role': 'image', 'ratio': '3:4', 'dimensions': [1080, 1440],
            'label': '归藏金句单卡（M04 · 3:4）', 'recipe': 'M04',
            'structure_type': '金句观点卡', 'media_channel': 'moments',
        }]
    else:
        pages = plan.get('pages') or []
        total_pages = 1 + len(pages)
        channel = 'moments' if media_type == 'moments' else 'xhs'
        cover_code = 'S01' if family == 'swiss' else 'M01'
        highlights = [str(pg['heading']) for pg in pages if pg.get('heading')]
        if len(highlights) < 3:
            for pg in pages:
                for r in (pg.get('rows') or [])[:1]:
                    if r.get('title') and str(r['title']) not in highlights:
                        highlights.append(str(r['title']))
        posters_chunks.append(_render_poster_cover_html(
            poster_id='gz-card-01-cover',
            board_cls='xhs',
            family=family,
            theme_name=theme_name,
            kicker=plan['kicker'],
            title=plan['cover_title'],
            subtitle=plan['cover_sub'],
            highlights=highlights[:4],
            photo_rel=photo_rel,
            page_tag='01',
            total_pages=total_pages,
        ))
        cards_meta.append({
            'id': 'gz-card-01-cover', 'role': 'image', 'ratio': '3:4', 'dimensions': [1080, 1440],
            'label': f'第 1 张 · 封面卡（{cover_code} · 3:4）', 'recipe': cover_code,
            'structure_type': '干货组图', 'media_channel': channel,
        })
        for idx, pg in enumerate(pages, start=2):
            rec_code = str(pg.get('recipe') or ('S02' if family == 'swiss' else 'M05'))
            pid = f'gz-card-{idx:02d}-{rec_code.lower()}'
            posters_chunks.append(_render_poster_page_html(
                poster_id=pid,
                family=family,
                theme_name=theme_name,
                page_spec=pg,
                page_idx=idx,
                total_pages=total_pages,
                photo_rel=photo_rel if idx == 3 else None,
            ))
            ptype_label = {
                'stats': '数据拆解卡',
                'compare': '对比拆解卡',
                'process': '步骤流程卡',
                'quote': '核心金句卡',
                'closing': '结语总结卡',
            }.get(pg.get('type', ''), '要点台账卡')
            struct = '对比清单卡' if pg.get('type') in ('compare', 'ledger') else ('金句观点卡' if pg.get('type') == 'quote' else '干货组图')
            cards_meta.append({
                'id': pid, 'role': 'image', 'ratio': '3:4', 'dimensions': [1080, 1440],
                'label': f'第 {idx} 张 · {ptype_label}（{rec_code} · 3:4）', 'recipe': rec_code,
                'structure_type': struct, 'media_channel': channel,
            })

    posters_html = '\n\n'.join(posters_chunks)
    # Replace placeholder poster region inside <main class="sheet">...</main> (never matching comments inside <style>)
    replaced = re.sub(
        r'<main class="sheet">[\s\S]*?</main>',
        f'<main class="sheet">\n    <!-- POSTERS_HERE -->\n{posters_html}\n  </main>',
        tpl,
        count=1,
    )
    return replaced, cards_meta
