"""Clean-room pure-Python Pillow social card & WeChat cover-pair typography engine.

Generates zero-cost, razor-sharp Chinese PNG cards on both macOS and headless
Linux servers without browser/Chromium dependencies:
  - 3:4 carousel decks (1080x1440) for 图文贴 / 小红书 / 朋友圈
  - WeChat Official Account cover pairs: 2.35:1 main (1800x766) + 1:1 square (1080x1080)
  - WeChat Official Account structured infographic cards (16:9 1600x900 / 4:3 1200x900)
  - Single quote / checklist cards for 朋友圈 (1080x1440 or 1080x1080)
"""
from __future__ import annotations

from io import BytesIO
import re
from typing import Any

from PIL import Image, ImageDraw, ImageOps

if __package__:
    from .pyav_media import load_font
else:
    from pyav_media import load_font


STYLES = {
    'editorial': {
        'id': 'editorial',
        'name': '杂志留白风',
        'description': '克制留白、纤细分割线与社论级字距，适合观点、故事与专业顾问内容',
    },
    'grid': {
        'id': 'grid',
        'name': '商务网格风',
        'description': '结构网格、强对比大字与清晰模块卡，适合干货拆解、对比清单与方法论',
    },
}

PALETTES: dict[str, dict[str, Any]] = {
    'bone_vermilion': {
        'id': 'bone_vermilion',
        'name': '暖白朱红',
        'style_hint': 'editorial',
        'bg': (246, 242, 234),
        'surface': (255, 253, 248),
        'ink': (24, 22, 19),
        'muted': (102, 95, 86),
        'line': (218, 211, 199),
        'accent': (200, 68, 44),
        'accent_soft': (249, 233, 228),
        'ok': (36, 108, 76),
        'ok_soft': (232, 244, 238),
        'warn': (184, 72, 42),
        'warn_soft': (252, 237, 231),
        'swatch': ['#F6F2EA', '#C8442C', '#181613'],
    },
    'slate_indigo': {
        'id': 'slate_indigo',
        'name': '云灰靛蓝',
        'style_hint': 'editorial',
        'bg': (240, 244, 249),
        'surface': (255, 255, 255),
        'ink': (20, 33, 54),
        'muted': (92, 106, 128),
        'line': (212, 222, 236),
        'accent': (34, 80, 158),
        'accent_soft': (232, 240, 253),
        'ok': (27, 112, 84),
        'ok_soft': (230, 245, 239),
        'warn': (194, 78, 48),
        'warn_soft': (253, 237, 232),
        'swatch': ['#F0F4F9', '#22509E', '#142136'],
    },
    'sage_forest': {
        'id': 'sage_forest',
        'name': '素纸森绿',
        'style_hint': 'editorial',
        'bg': (241, 245, 240),
        'surface': (253, 254, 252),
        'ink': (22, 36, 29),
        'muted': (88, 105, 95),
        'line': (210, 222, 212),
        'accent': (34, 100, 72),
        'accent_soft': (229, 243, 235),
        'ok': (34, 100, 72),
        'ok_soft': (229, 243, 235),
        'warn': (178, 86, 40),
        'warn_soft': (251, 238, 229),
        'swatch': ['#F1F5F0', '#226448', '#16241D'],
    },
    'cobalt_clean': {
        'id': 'cobalt_clean',
        'name': '克莱因蓝',
        'style_hint': 'grid',
        'bg': (248, 250, 253),
        'surface': (255, 255, 255),
        'ink': (16, 23, 36),
        'muted': (86, 98, 118),
        'line': (216, 224, 238),
        'accent': (29, 78, 216),
        'accent_soft': (234, 241, 255),
        'ok': (18, 128, 92),
        'ok_soft': (228, 247, 240),
        'warn': (214, 66, 52),
        'warn_soft': (254, 236, 234),
        'swatch': ['#F8FAFD', '#1D4ED8', '#101724'],
    },
    'midnight_gold': {
        'id': 'midnight_gold',
        'name': '暗夜鎏金',
        'style_hint': 'grid',
        'bg': (17, 22, 34),
        'surface': (26, 33, 50),
        'ink': (244, 242, 236),
        'muted': (162, 172, 192),
        'line': (46, 57, 82),
        'accent': (234, 179, 8),
        'accent_soft': (52, 46, 28),
        'ok': (52, 211, 153),
        'ok_soft': (24, 54, 48),
        'warn': (248, 113, 113),
        'warn_soft': (62, 32, 38),
        'swatch': ['#111622', '#EAB308', '#F4F2EC'],
    },
    'terracotta_ink': {
        'id': 'terracotta_ink',
        'name': '炭黑暖橘',
        'style_hint': 'grid',
        'bg': (250, 247, 242),
        'surface': (255, 255, 255),
        'ink': (26, 23, 21),
        'muted': (104, 94, 86),
        'line': (228, 218, 206),
        'accent': (217, 83, 47),
        'accent_soft': (253, 237, 231),
        'ok': (34, 118, 84),
        'ok_soft': (231, 245, 238),
        'warn': (204, 64, 44),
        'warn_soft': (253, 235, 232),
        'swatch': ['#FAF7F2', '#D9532F', '#1A1715'],
    },
}

_CONTRAST_RE = re.compile(r'误区|常见|相反|区别|不要只|而是|传统|很多人|容易漏|别只|vs|VS')
_NUMBER_RE = re.compile(r'[0-9]+(?:[.,][0-9]+)?\s*(?:%|％|万元|万|元|倍|年|天|步|项|条|大|个)')
_STEP_PREFIX_RE = re.compile(r'^(?:[0-9]+[、.．):：]|[一二三四五六七八九十]+[、.．:：]|第[一二三四五六七八九十0-9]+[步项点条张页]|[•·\-*])\s*')
_NO_LINE_START = set('，。、；：！？》」』）】…%％.,;:!?)]}')
_END_PUNCT = '，。、；：！？,.;:!? '


def _trim_sentence(text: str, max_chars: int) -> str:
    """Truncate text cleanly at a sentence/clause boundary without leaving orphan half-words."""
    s = _clean_text(text).replace('\n', ' ')
    if len(s) <= max_chars:
        return s.rstrip('：:')
    window = s[:max_chars + 1]
    for sep in ('。', '！', '？', '!', '?', '；', ';'):
        pos = window.rfind(sep)
        if pos >= max(8, max_chars // 2):
            return window[:pos + 1].strip()
    for sep in ('，', ',', '、'):
        pos = window.rfind(sep)
        if pos >= max(10, int(max_chars * 0.58)):
            return window[:pos].strip() + '…'
    return s[:max_chars - 1].rstrip(_END_PUNCT) + '…'


def _draw_bold_text(draw: ImageDraw.ImageDraw, xy: tuple[int, int], text: str, font, fill, anchor: str = 'lt', stroke: int = 1):
    draw.text(xy, text, font=font, fill=fill, anchor=anchor, stroke_width=stroke, stroke_fill=fill)


def preset_catalog() -> dict[str, Any]:
    return {
        'styles': list(STYLES.values()),
        'palettes': [
            {k: v for k, v in p.items() if k in ('id', 'name', 'style_hint', 'swatch')}
            for p in PALETTES.values()
        ],
    }


def _luminance(rgb: tuple[int, int, int]) -> float:
    return (0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]) / 255.0


def _contrast_fg(bg_rgb: tuple[int, int, int]) -> tuple[int, int, int]:
    return (20, 20, 20) if _luminance(bg_rgb) > 0.58 else (255, 255, 255)


def _clean_text(text: str) -> str:
    text = re.sub(r'#\S+', '', text or '')
    text = re.sub(r'[ \t]+', ' ', text)
    return text.strip()


def _wrap_text(text: str, font, max_width: int, max_lines: int | None = None) -> list[str]:
    lines: list[str] = []
    for para in (text or '').splitlines():
        para = para.strip()
        if not para:
            continue
        cur = ''
        for ch in para:
            if cur and font.getlength(cur + ch) > max_width:
                if ch in _NO_LINE_START:
                    # Kinsoku shori: avoid starting a new line with closing punctuation
                    if len(cur) >= 2 and font.getlength(cur + ch) <= max_width + font.getlength(ch) * 0.55:
                        lines.append(cur + ch)
                        cur = ''
                        continue
                    if len(cur) >= 2:
                        lines.append(cur[:-1])
                        cur = cur[-1] + ch
                        continue
                lines.append(cur)
                cur = ch
            else:
                cur += ch
        if cur:
            lines.append(cur)
    if max_lines is not None and len(lines) > max_lines:
        lines = lines[:max_lines]
        while lines[-1] and font.getlength(lines[-1] + '…') > max_width:
            lines[-1] = lines[-1][:-1]
        lines[-1] = lines[-1].rstrip(_END_PUNCT) + '…'
    return lines or ['']


def _fit_wrapped(text: str, max_width: int, start_size: int, min_size: int, max_lines: int, *, avoid_orphan: bool = False):
    size = start_size
    while size >= min_size:
        f = load_font(size, allow_download=True)
        raw_lines = _wrap_text(text, f, max_width)
        if len(raw_lines) <= max_lines:
            # Avoid ugly 1-2 character orphan tail line on headlines
            if avoid_orphan and len(raw_lines) >= 2 and len(raw_lines[-1].rstrip(_END_PUNCT)) <= 2 and size - 4 >= min_size:
                # Try breaking cleanly at a comma/colon into balanced lines first
                m = re.search(r'[，,：:！？!?]', text)
                if m and 3 <= m.start() <= len(text) - 4:
                    p1 = text[:m.end()].strip()
                    p2 = text[m.end():].strip()
                    if f.getlength(p1) <= max_width and f.getlength(p2) <= max_width and max_lines >= 2:
                        return f, size, [p1, p2]
                size -= 4
                continue
            return f, size, raw_lines
        size -= 4
    f = load_font(min_size, allow_download=True)
    return f, min_size, _wrap_text(text, f, max_width, max_lines=max_lines)


def shorten_title_for_square(title: str) -> str:
    """Condense a long article headline into a punchy 4-12 char title for 1:1 WeChat cards."""
    cleaned = _clean_text(title)
    cleaned = re.sub(r'^[【\[「『（(][^】\]」』）)]{1,10}[】\]」』）)]\s*', '', cleaned)
    cleaned = re.sub(r'^(?:为什么|如何|怎么|深度解析|干货|建议收藏|必看|揭秘|分享)[：:，,\s]*', '', cleaned)
    parts = [p.strip() for p in re.split(r'[，,：:！？!?|｜—–\-\s]+', cleaned) if p.strip()]
    if not parts:
        return (cleaned or '精选内容')[:10]
    if len(parts[0]) <= 12 and len(parts[0]) >= 4:
        if len(parts) >= 2 and len(parts[0]) + len(parts[1]) <= 12:
            return f'{parts[0]}\n{parts[1]}'
        return parts[0]
    best = parts[0]
    if len(best) > 12:
        # Take the sharpest second clause if shorter and meaningful
        alt = next((p for p in parts[1:] if 4 <= len(p) <= 11), '')
        best = alt or best[:10]
    return best


def _extract_paragraphs(body: str) -> list[str]:
    blocks = [b.strip() for b in re.split(r'\n\s*\n+', body or '') if b.strip()]
    if len(blocks) >= 3:
        return [_clean_text(b) for b in blocks if _clean_text(b)]
    lines = [_clean_text(ln) for ln in (body or '').splitlines() if _clean_text(ln)]
    if len(lines) >= 3:
        return lines
    sentences = [s.strip() for s in re.split(r'(?<=[。！？!?])', _clean_text(body)) if len(s.strip()) >= 8]
    if not sentences:
        return [_clean_text(body)] if _clean_text(body) else []
    grouped: list[str] = []
    buf = ''
    for s in sentences:
        if buf and len(buf) + len(s) > 75:
            grouped.append(buf)
            buf = s
        else:
            buf += s
    if buf:
        grouped.append(buf)
    return grouped


def _extract_bullets(text: str, limit: int = 4) -> list[str]:
    raw_lines = [_clean_text(ln) for ln in (text or '').splitlines() if _clean_text(ln)]
    merged: list[str] = []
    i = 0
    while i < len(raw_lines):
        ln = raw_lines[i]
        # Skip bare section headers like "实操步骤：" or merge with following line
        if ln.endswith(('：', ':')) and len(ln) <= 12:
            i += 1
            continue
        cleaned = _STEP_PREFIX_RE.sub('', ln).strip().rstrip('；;')
        if len(cleaned) >= 4:
            merged.append(cleaned)
        i += 1
    if len(merged) >= 2:
        return merged[:limit]
    clauses = [
        _STEP_PREFIX_RE.sub('', c.strip())
        for c in re.split(r'[。！？!?；;]+', _clean_text(text))
        if len(c.strip()) >= 6 and not c.strip().endswith(('：', ':'))
    ]
    return clauses[:limit] if clauses else ([_clean_text(text)] if _clean_text(text) else [])


def _split_heading_and_body(block: str, fallback_heading: str) -> tuple[str, str]:
    lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
    if len(lines) >= 2 and len(lines[0]) <= 26:
        return _STEP_PREFIX_RE.sub('', lines[0]).rstrip('：:'), '\n'.join(lines[1:])
    first_cut = re.split(r'[：:。！？!?]', block, maxsplit=1)
    if len(first_cut) == 2 and 4 <= len(first_cut[0].strip()) <= 24 and len(first_cut[1].strip()) >= 8:
        return _STEP_PREFIX_RE.sub('', first_cut[0].strip()), first_cut[1].strip()
    return fallback_heading, block


def plan_carousel_pages(title: str, body: str, *, page_count: int = 5, cover_title: str = '') -> list[dict[str, Any]]:
    page_count = max(2, min(8, int(page_count)))
    headline = _clean_text(cover_title) or _clean_text(title) or '实用干货卡片'
    paras = _extract_paragraphs(body)
    key_points: list[str] = []
    for p in paras[:4]:
        h, d = _split_heading_and_body(p, '')
        if h and len(h) >= 8:
            pt = _trim_sentence(h, 24)
        elif h and d:
            pt = _trim_sentence(f'{h}：{d}', 26)
        else:
            pt = _trim_sentence(p, 24)
        if pt and pt not in key_points:
            key_points.append(pt)
    if not key_points:
        key_points = [_trim_sentence(headline, 24)]

    pages: list[dict[str, Any]] = [{
        'kind': 'cover',
        'tag': '封面卡',
        'heading': headline,
        'subtitle': _trim_sentence(paras[0], 46) if paras else '',
        'bullets': key_points[:3],
    }]

    middle_slots = max(0, page_count - 2) if page_count >= 3 else max(0, page_count - 1)
    if middle_slots > 0 and paras:
        buckets: list[str] = []
        if len(paras) <= middle_slots:
            buckets = paras[:middle_slots]
        else:
            step = len(paras) / middle_slots
            for idx in range(middle_slots):
                s_i = int(round(idx * step))
                e_i = int(round((idx + 1) * step))
                chunk = '\n'.join(paras[s_i:max(s_i + 1, e_i)])
                buckets.append(chunk)

        used_compare = 0
        used_highlight = 0
        prev_kind = 'cover'
        for idx, chunk in enumerate(buckets):
            heading, detail = _split_heading_and_body(chunk, f'核心要点 0{idx + 1}')
            bullets = _extract_bullets(detail, limit=4)
            num_match = _NUMBER_RE.search(chunk)
            if num_match and used_highlight < 1 and len(chunk) <= 220 and prev_kind != 'highlight':
                used_highlight += 1
                prev_kind = 'highlight'
                pages.append({
                    'kind': 'highlight',
                    'tag': '关键数据',
                    'metric': num_match.group(0).strip(),
                    'heading': _trim_sentence(heading, 24),
                    'body': _trim_sentence(detail, 130),
                    'bullets': bullets[:3],
                })
            elif _CONTRAST_RE.search(chunk) and len(bullets) >= 2 and prev_kind != 'compare' and used_compare < 2:
                used_compare += 1
                prev_kind = 'compare'
                pages.append({
                    'kind': 'compare',
                    'tag': '误区对比',
                    'heading': _trim_sentence(heading, 24),
                    'left_label': '常见误区',
                    'left_text': _trim_sentence(bullets[0], 82),
                    'right_label': '更有效做法',
                    'right_text': _trim_sentence('；'.join(bullets[1:3]), 105),
                    'note': _trim_sentence(bullets[3], 52) if len(bullets) >= 4 else '',
                })
            else:
                prev_kind = 'steps'
                pages.append({
                    'kind': 'steps',
                    'tag': '要点拆解',
                    'heading': _trim_sentence(heading, 24),
                    'body': _trim_sentence(detail, 110),
                    'bullets': [_trim_sentence(b, 56) for b in (bullets[:4] or [detail])],
                })

    if page_count >= 3:
        summary_items: list[str] = []
        for p in paras:
            h, d = _split_heading_and_body(p, '')
            raw_line = d if (h and len(h) <= 6 and d) else (h if len(h) >= 8 else p)
            # Take first concrete bullet if raw_line has multiple lines
            first_bullet = (_extract_bullets(raw_line, limit=1) or [raw_line])[0]
            line = _trim_sentence(first_bullet, 36)
            if line and line not in summary_items:
                summary_items.append(line)
            if len(summary_items) >= 4:
                break
        if not summary_items:
            summary_items = [_trim_sentence(headline, 32)]
        pages.append({
            'kind': 'summary',
            'tag': '一页总结',
            'heading': '行动自查清单',
            'bullets': summary_items,
            'cta': '建议先收藏，发内容或沟通客户前逐条对照。',
        })
    return pages[:page_count]


def _draw_canvas_bg(img: Image.Image, draw: ImageDraw.ImageDraw, style: str, pal: dict[str, Any]):
    w, h = img.size
    if style == 'grid':
        step = max(36, w // 18)
        grid_c = pal['line']
        for x in range(step, w, step):
            draw.line((x, 0, x, h), fill=grid_c, width=1)
        for y in range(step, h, step):
            draw.line((0, y, w, y), fill=grid_c, width=1)
        # Top architectural accent stripe
        draw.rectangle((0, 0, w, 14), fill=pal['accent'])
    else:
        # Subtle editorial frame rule
        m = max(28, int(min(w, h) * 0.035))
        draw.rectangle((m, m, w - m, h - m), outline=pal['line'], width=2)


def _draw_rounded_photo(canvas: Image.Image, photo_bytes: bytes, box: tuple[int, int, int, int], radius: int = 24, border_color=None):
    x0, y0, x1, y1 = box
    bw, bh = max(16, x1 - x0), max(16, y1 - y0)
    with Image.open(BytesIO(photo_bytes)) as src:
        fitted = ImageOps.fit(src.convert('RGB'), (bw, bh), Image.Resampling.LANCZOS, centering=(0.5, 0.42))
    mask = Image.new('L', (bw, bh), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, bw - 1, bh - 1), radius=radius, fill=255)
    canvas.paste(fitted, (x0, y0), mask)
    if border_color:
        ImageDraw.Draw(canvas).rounded_rectangle(box, radius=radius, outline=border_color, width=3)


def _draw_pill(draw: ImageDraw.ImageDraw, x: int, y: int, text: str, font, bg, fg, pad_x: int = 22, height: int = 44, radius: int = 12) -> int:
    tw = int(font.getlength(text))
    w = tw + pad_x * 2
    draw.rounded_rectangle((x, y, x + w, y + height), radius=radius, fill=bg)
    draw.text((x + w // 2, y + height // 2), text, font=font, fill=fg, anchor='mm')
    return w


def _render_portrait_card(
    page: dict[str, Any],
    index: int,
    total: int,
    *,
    style: str,
    pal: dict[str, Any],
    cover_photo: bytes | None = None,
) -> bytes:
    W, H = 1080, 1440
    img = Image.new('RGB', (W, H), pal['bg'])
    draw = ImageDraw.Draw(img)
    _draw_canvas_bg(img, draw, style, pal)

    M = 84
    ink, muted, accent, line, surf = pal['ink'], pal['muted'], pal['accent'], pal['line'], pal['surface']
    accent_fg = _contrast_fg(accent)

    f_tag = load_font(26, allow_download=True)
    f_meta = load_font(26, allow_download=True)
    f_body = load_font(34, allow_download=True)
    f_small = load_font(28, allow_download=True)

    # Header band
    top_y = 76
    pill_w = _draw_pill(draw, M, top_y, page.get('tag') or '内容卡', f_tag, accent, accent_fg, pad_x=24, height=48, radius=10 if style == 'grid' else 24)
    page_num = f'{index + 1:02d} / {total:02d}'
    draw.text((W - M, top_y + 24), page_num, font=f_meta, fill=muted, anchor='rm')
    if style == 'editorial':
        draw.line((M, top_y + 70, W - M, top_y + 70), fill=line, width=2)
    else:
        draw.line((M + pill_w + 20, top_y + 24, W - M - 120, top_y + 24), fill=line, width=2)

    kind = page.get('kind', 'steps')
    content_top = 186

    if kind == 'cover':
        # Big hero headline
        y = content_top + 16
        if style == 'editorial':
            tx = M + 36
            hf, h_size, h_lines = _fit_wrapped(page['heading'], W - 2 * M - 36, start_size=80, min_size=50, max_lines=3, avoid_orphan=True)
            bar_h = len(h_lines) * int(h_size * 1.26)
            draw.rectangle((M, y + 6, M + 12, y + max(48, bar_h - 8)), fill=accent)
        else:
            tx = M
            hf, h_size, h_lines = _fit_wrapped(page['heading'], W - 2 * M, start_size=84, min_size=52, max_lines=3, avoid_orphan=True)
        for ln in h_lines:
            _draw_bold_text(draw, (tx, y), ln, hf, ink, anchor='lt', stroke=2)
            y += int(h_size * 1.26)

        y += 28
        if cover_photo:
            photo_box = (M, y, W - M, min(H - 250, y + 580))
            _draw_rounded_photo(img, cover_photo, photo_box, radius=20 if style == 'editorial' else 10, border_color=line)
            y = photo_box[3] + 34
        else:
            # Visual editorial summary block
            if page.get('subtitle'):
                sub_lines = _wrap_text(page['subtitle'], f_body, W - 2 * M, max_lines=2)
                for sl in sub_lines:
                    draw.text((M, y), sl, font=f_body, fill=muted, anchor='lt')
                    y += 50
                y += 26
            card_top = max(y, 560)
            card_bot = H - 190
            draw.rounded_rectangle((M, card_top, W - M, card_bot), radius=22 if style == 'editorial' else 12, fill=surf, outline=line, width=2)
            draw.text((M + 44, card_top + 38), '本组要点预览', font=f_meta, fill=accent, anchor='lt')
            draw.line((M + 44, card_top + 82, W - M - 44, card_top + 82), fill=line, width=2)
            cover_bullets = (page.get('bullets') or [])[:3]
            by = card_top + 114
            avail_bh = max(120, card_bot - by - 24)
            row_step = avail_bh // max(1, len(cover_bullets))
            for b_idx, bullet in enumerate(cover_bullets):
                ry = by + b_idx * row_step
                _draw_pill(draw, M + 44, ry + max(0, (row_step - 44) // 2 - 6), f'0{b_idx + 1}', f_tag, pal['accent_soft'], accent, pad_x=16, height=44, radius=10)
                bf, bs, b_lines = _fit_wrapped(bullet, W - 2 * M - 196, start_size=36, min_size=28, max_lines=2)
                text_h = len(b_lines) * int(bs * 1.32)
                ty = ry + max(0, (row_step - text_h) // 2 - 4)
                for li, bl in enumerate(b_lines):
                    draw.text((M + 136, ty + li * int(bs * 1.32)), bl, font=bf, fill=ink, anchor='lt')
            y = card_bot + 26

        if cover_photo and page.get('bullets'):
            strip = '  ·  '.join(b[:12] for b in page['bullets'][:3])
            draw.text((M, min(H - 180, y)), strip, font=f_small, fill=muted, anchor='lt')

    elif kind == 'compare':
        hf, h_size, h_lines = _fit_wrapped(page['heading'], W - 2 * M, start_size=62, min_size=44, max_lines=2, avoid_orphan=True)
        y = content_top
        for ln in h_lines:
            _draw_bold_text(draw, (M, y), ln, hf, ink, anchor='lt', stroke=1)
            y += int(h_size * 1.28)
        y += 36

        box_h = 370
        # Top card: Misconception
        top_box = (M, y, W - M, y + box_h)
        draw.rounded_rectangle(top_box, radius=20 if style == 'editorial' else 12, fill=pal['warn_soft'], outline=pal['warn'], width=3)
        _draw_pill(draw, M + 36, y + 34, page.get('left_label') or '常见误区', f_tag, pal['warn'], _contrast_fg(pal['warn']), height=46)
        lf, ls, l_lines = _fit_wrapped(page.get('left_text') or '', W - 2 * M - 72, start_size=40, min_size=30, max_lines=4)
        ly = y + 112
        for ln in l_lines:
            draw.text((M + 36, ly), ln, font=lf, fill=ink, anchor='lt')
            ly += int(ls * 1.42)

        y = top_box[3] + 44
        # Bottom card: Right practice
        bot_box = (M, y, W - M, y + box_h + 30)
        draw.rounded_rectangle(bot_box, radius=20 if style == 'editorial' else 12, fill=pal['ok_soft'], outline=pal['ok'], width=3)
        _draw_pill(draw, M + 36, y + 34, page.get('right_label') or '更有效做法', f_tag, pal['ok'], _contrast_fg(pal['ok']), height=46)
        rf, rs, r_lines = _fit_wrapped(page.get('right_text') or '', W - 2 * M - 72, start_size=40, min_size=30, max_lines=4)
        ry = y + 112
        for ln in r_lines:
            draw.text((M + 36, ry), ln, font=rf, fill=ink, anchor='lt')
            ry += int(rs * 1.42)
        if page.get('note'):
            draw.text((M, bot_box[3] + 34), f'提示：{page["note"]}', font=f_small, fill=muted, anchor='lt')

    elif kind == 'highlight':
        y = content_top + 10
        card = (M, y, W - M, H - 190)
        draw.rounded_rectangle(card, radius=24 if style == 'editorial' else 12, fill=surf, outline=accent, width=3)
        metric = str(page.get('metric') or '核心')
        mf, _, _ = _fit_wrapped(metric, W - 2 * M - 80, start_size=148, min_size=82, max_lines=1)
        _draw_bold_text(draw, (W // 2, y + 170), metric, mf, accent, anchor='mm', stroke=2)
        draw.line((M + 80, y + 286, W - M - 80, y + 286), fill=line, width=2)
        hf, h_size, h_lines = _fit_wrapped(page['heading'], W - 2 * M - 96, start_size=54, min_size=40, max_lines=2, avoid_orphan=True)
        ty = y + 332
        for ln in h_lines:
            _draw_bold_text(draw, (M + 48, ty), ln, hf, ink, anchor='lt', stroke=1)
            ty += int(h_size * 1.3)
        ty += 24
        bf, b_size, b_lines = _fit_wrapped(page.get('body') or '', W - 2 * M - 96, start_size=36, min_size=28, max_lines=7)
        for ln in b_lines:
            draw.text((M + 48, ty), ln, font=bf, fill=muted, anchor='lt')
            ty += int(b_size * 1.48)

    else:
        # steps or summary checklist
        hf, h_size, h_lines = _fit_wrapped(page['heading'], W - 2 * M, start_size=62, min_size=44, max_lines=2, avoid_orphan=True)
        y = content_top
        for ln in h_lines:
            _draw_bold_text(draw, (M, y), ln, hf, ink, anchor='lt', stroke=1)
            y += int(h_size * 1.28)
        y += 30
        bullets = (page.get('bullets') or [page.get('body') or ''])[:4]
        avail_h = (H - 220) - y
        card_gap = 24
        each_h = min(230, max(145, (avail_h - card_gap * (len(bullets) - 1)) // max(1, len(bullets))))
        for idx, b_text in enumerate(bullets):
            cy0 = y + idx * (each_h + card_gap)
            cy1 = cy0 + each_h
            draw.rounded_rectangle((M, cy0, W - M, cy1), radius=18 if style == 'editorial' else 10, fill=surf, outline=accent if idx == 0 and kind == 'summary' else line, width=2)
            num_bg = accent if (kind == 'summary' or idx == 0) else pal['accent_soft']
            num_fg = accent_fg if (kind == 'summary' or idx == 0) else accent
            _draw_pill(draw, M + 32, cy0 + (each_h - 52) // 2, f'0{idx + 1}', f_tag, num_bg, num_fg, pad_x=16, height=52, radius=12)
            bf, bs, b_lines = _fit_wrapped(b_text, W - 2 * M - 166, start_size=36, min_size=26, max_lines=3)
            total_th = len(b_lines) * int(bs * 1.38)
            ty = cy0 + max(20, (each_h - total_th) // 2)
            for ln in b_lines:
                draw.text((M + 132, ty), ln, font=bf, fill=ink, anchor='lt')
                ty += int(bs * 1.38)
        if page.get('cta'):
            draw.text((M, H - 178), page['cta'], font=f_small, fill=accent, anchor='lt')

    # Footer bar
    draw.line((M, H - 118, W - M, H - 118), fill=line, width=2)
    if total <= 1:
        footer_left = '实用要点 · 欢迎收藏转发'
    else:
        footer_left = '向右滑动看下一页 →' if index < total - 1 else '已看完 · 欢迎收藏转发'
    draw.text((M, H - 82), footer_left, font=f_small, fill=muted, anchor='lm')
    draw.text((W - M, H - 82), '专题干货卡', font=f_small, fill=muted, anchor='rm')

    out = BytesIO()
    img.save(out, format='PNG', optimize=True)
    return out.getvalue()


def render_wechat_cover_pair(
    title: str,
    body: str,
    *,
    style: str = 'editorial',
    palette_id: str = 'bone_vermilion',
    cover_title: str = '',
    short_title: str = '',
    cover_photo: bytes | None = None,
) -> list[dict[str, Any]]:
    pal = PALETTES.get(palette_id, PALETTES['bone_vermilion'])
    style = style if style in STYLES else 'editorial'
    headline = _clean_text(cover_title) or _clean_text(title) or '深度好文'
    sq_title = _clean_text(short_title) or shorten_title_for_square(headline)
    paras = _extract_paragraphs(body)
    subtitle = _trim_sentence(paras[0], 38) if paras else ''
    ink, muted, accent, line, surf = pal['ink'], pal['muted'], pal['accent'], pal['line'], pal['surface']
    accent_fg = _contrast_fg(accent)

    # 1. WeChat 2.35:1 Main Cover (1800x766 high-DPI exact 2.35:1 ratio)
    W1, H1 = 1800, 766
    img1 = Image.new('RGB', (W1, H1), pal['bg'])
    d1 = ImageDraw.Draw(img1)
    _draw_canvas_bg(img1, d1, style, pal)

    f_tag = load_font(28, allow_download=True)
    f_sub = load_font(34, allow_download=True)
    pad_x = 104
    if cover_photo:
        # Left text + Right framed photo (leaving center visual balance)
        text_right = 1060
        _draw_pill(d1, pad_x, 96, '深度专栏', f_tag, accent, accent_fg, height=50)
        hf, hs, h_lines = _fit_wrapped(headline, text_right - pad_x - 36, start_size=74, min_size=48, max_lines=3, avoid_orphan=True)
        ty = 188
        for ln in h_lines:
            _draw_bold_text(d1, (pad_x, ty), ln, hf, ink, anchor='lt', stroke=2)
            ty += int(hs * 1.28)
        if subtitle:
            for sl in _wrap_text(subtitle, f_sub, text_right - pad_x - 36, max_lines=2):
                d1.text((pad_x, ty + 20), sl, font=f_sub, fill=muted, anchor='lt')
                ty += 48
        _draw_rounded_photo(img1, cover_photo, (1090, 88, W1 - 88, H1 - 88), radius=22, border_color=line)
    else:
        # Center-balanced 2.35:1 layout with inner 1:1 safe zone visually anchored
        card_box = (110, 86, W1 - 110, H1 - 86)
        d1.rounded_rectangle(card_box, radius=24 if style == 'editorial' else 12, fill=surf, outline=line, width=2)
        _draw_pill(d1, card_box[0] + 68, card_box[1] + 54, '深度阅读 · 公众号专栏', f_tag, pal['accent_soft'], accent, height=48, radius=24 if style == 'editorial' else 10)
        hf, hs, h_lines = _fit_wrapped(headline, card_box[2] - card_box[0] - 180, start_size=82, min_size=50, max_lines=2, avoid_orphan=True)
        ty_start = card_box[1] + 150
        ty = ty_start
        d1.rounded_rectangle((card_box[0] + 68, ty_start + 8, card_box[0] + 82, ty_start + len(h_lines) * int(hs * 1.32) - 18), radius=6, fill=accent)
        for ln in h_lines:
            _draw_bold_text(d1, (card_box[0] + 106, ty), ln, hf, ink, anchor='lt', stroke=2)
            ty += int(hs * 1.32)
        if subtitle:
            d1.line((card_box[0] + 68, H1 - 196, card_box[2] - 68, H1 - 196), fill=line, width=2)
            d1.text((card_box[0] + 68, H1 - 148), subtitle, font=f_sub, fill=muted, anchor='lm')

    b1 = BytesIO()
    img1.save(b1, format='PNG', optimize=True)

    # 2. WeChat 1:1 Square Share Cover (1080x1080, punchy short title centered)
    W2, H2 = 1080, 1080
    img2 = Image.new('RGB', (W2, H2), pal['bg'])
    d2 = ImageDraw.Draw(img2)
    _draw_canvas_bg(img2, d2, style, pal)
    inner = (84, 84, W2 - 84, H2 - 84)
    d2.rounded_rectangle(inner, radius=28 if style == 'editorial' else 12, fill=surf, outline=accent, width=3)
    sq_pill_font = load_font(30, allow_download=True)
    sq_pill_text = '精选解读'
    sq_pill_w = int(sq_pill_font.getlength(sq_pill_text)) + 36 * 2
    _draw_pill(d2, (W2 - sq_pill_w) // 2, 156, sq_pill_text, sq_pill_font, accent, accent_fg, pad_x=36, height=56, radius=28 if style == 'editorial' else 10)
    sf, ss, s_lines = _fit_wrapped(sq_title, W2 - 260, start_size=122, min_size=68, max_lines=3, avoid_orphan=True)
    line_step = int(ss * 1.32)
    total_h = len(s_lines) * line_step
    sy = (H2 - total_h) // 2 + 24
    for ln in s_lines:
        _draw_bold_text(d2, (W2 // 2, sy), ln, sf, ink, anchor='mt', stroke=2)
        sy += line_step
    d2.line((W2 // 2 - 80, H2 - 178, W2 // 2 + 80, H2 - 178), fill=accent, width=6)
    d2.text((W2 // 2, H2 - 132), '点击阅读全文', font=load_font(28, allow_download=True), fill=muted, anchor='mm')

    b2 = BytesIO()
    img2.save(b2, format='PNG', optimize=True)

    return [
        {
            'filename': 'wechat-cover-2.35x1.png',
            'role': 'cover',
            'ratio': '2.35:1',
            'dimensions': [W1, H1],
            'label': '公众号头条主封面（2.35:1）',
            'bytes': b1.getvalue(),
        },
        {
            'filename': 'wechat-cover-1x1.png',
            'role': 'cover2',
            'ratio': '1:1',
            'dimensions': [W2, H2],
            'label': '公众号次条/分享方图（1:1）',
            'bytes': b2.getvalue(),
        },
    ]


def render_wechat_info_cards(
    title: str,
    body: str,
    *,
    style: str = 'editorial',
    palette_id: str = 'bone_vermilion',
    count: int = 2,
    ratio: str = '16:9',
) -> list[dict[str, Any]]:
    pal = PALETTES.get(palette_id, PALETTES['bone_vermilion'])
    style = style if style in STYLES else 'editorial'
    W, H = (1600, 900) if ratio == '16:9' else (1200, 900)
    count = max(1, min(3, int(count)))
    paras = _extract_paragraphs(body)
    ink, muted, accent, line, surf = pal['ink'], pal['muted'], pal['accent'], pal['line'], pal['surface']
    accent_fg = _contrast_fg(accent)

    sections = paras[:count] if len(paras) >= count else (paras or [_clean_text(title) or '核心要点'])
    results: list[dict[str, Any]] = []
    for idx, chunk in enumerate(sections[:count]):
        img = Image.new('RGB', (W, H), pal['bg'])
        d = ImageDraw.Draw(img)
        _draw_canvas_bg(img, d, style, pal)
        M = 74
        f_tag = load_font(26, allow_download=True)
        heading, detail = _split_heading_and_body(chunk, f'核心要点 0{idx + 1}')
        bullets = _extract_bullets(detail, limit=3)

        _draw_pill(d, M, 64, f'正文信息图 · 0{idx + 1}', f_tag, accent, accent_fg, height=46)
        d.text((W - M, 87), _clean_text(title)[:22], font=load_font(26, allow_download=True), fill=muted, anchor='rm')

        hf, hs, h_lines = _fit_wrapped(heading, W - 2 * M, start_size=56, min_size=38, max_lines=2, avoid_orphan=True)
        y = 144
        for ln in h_lines:
            _draw_bold_text(d, (M, y), ln, hf, ink, anchor='lt', stroke=1)
            y += int(hs * 1.28)
        y += 24

        if _CONTRAST_RE.search(chunk) and len(bullets) >= 2:
            gap = 32
            col_w = (W - 2 * M - gap) // 2
            bot = H - 72
            d.rounded_rectangle((M, y, M + col_w, bot), radius=18, fill=pal['warn_soft'], outline=pal['warn'], width=3)
            _draw_pill(d, M + 32, y + 32, '常见误区', f_tag, pal['warn'], _contrast_fg(pal['warn']), height=44)
            lf, ls, l_lines = _fit_wrapped(bullets[0], col_w - 64, start_size=34, min_size=26, max_lines=5)
            ly = y + 104
            for ln in l_lines:
                d.text((M + 32, ly), ln, font=lf, fill=ink, anchor='lt')
                ly += int(ls * 1.4)

            rx = M + col_w + gap
            d.rounded_rectangle((rx, y, rx + col_w, bot), radius=18, fill=pal['ok_soft'], outline=pal['ok'], width=3)
            _draw_pill(d, rx + 32, y + 32, '正确做法', f_tag, pal['ok'], _contrast_fg(pal['ok']), height=44)
            rf, rs, r_lines = _fit_wrapped('；'.join(bullets[1:3]), col_w - 64, start_size=34, min_size=26, max_lines=5)
            ry = y + 104
            for ln in r_lines:
                d.text((rx + 32, ry), ln, font=rf, fill=ink, anchor='lt')
                ry += int(rs * 1.4)
        else:
            bot = H - 72
            d.rounded_rectangle((M, y, W - M, bot), radius=20, fill=surf, outline=line, width=2)
            items = bullets or [detail[:100]]
            row_h = (bot - y - 48) // max(1, len(items))
            for bi, b_txt in enumerate(items):
                ry = y + 24 + bi * row_h
                _draw_pill(d, M + 36, ry + (row_h - 46) // 2, f'0{bi + 1}', f_tag, pal['accent_soft'], accent, pad_x=16, height=46)
                bf, bs, b_lines = _fit_wrapped(b_txt, W - 2 * M - 166, start_size=34, min_size=26, max_lines=2)
                th = len(b_lines) * int(bs * 1.35)
                ty = ry + max(8, (row_h - th) // 2)
                for ln in b_lines:
                    d.text((M + 128, ty), ln, font=bf, fill=ink, anchor='lt')
                    ty += int(bs * 1.35)

        out = BytesIO()
        img.save(out, format='PNG', optimize=True)
        results.append({
            'filename': f'wechat-info-{idx + 1}.png',
            'role': 'image',
            'ratio': ratio,
            'dimensions': [W, H],
            'label': f'正文信息卡 #{idx + 1}（{ratio}）',
            'bytes': out.getvalue(),
        })
    return results


def generate_social_cards(
    *,
    mode: str,
    title: str,
    body: str,
    style: str = 'editorial',
    palette_id: str = 'bone_vermilion',
    page_count: int = 5,
    info_count: int = 2,
    info_ratio: str = '16:9',
    cover_title: str = '',
    short_title: str = '',
    cover_photo: bytes | None = None,
    on_progress=None,
) -> list[dict[str, Any]]:
    pal = PALETTES.get(palette_id, PALETTES['bone_vermilion'])
    style = style if style in STYLES else 'editorial'

    if mode == 'wechat_pair':
        if on_progress:
            on_progress(30, '正在排版公众号 2.35:1 头条主封面与 1:1 短标题方图')
        items = render_wechat_cover_pair(
            title, body, style=style, palette_id=palette_id,
            cover_title=cover_title, short_title=short_title, cover_photo=cover_photo,
        )
        if on_progress:
            on_progress(95, '公众号封面对排版完成')
        return items

    if mode == 'wechat_full':
        if on_progress:
            on_progress(25, '正在排版公众号 2.35:1 主封面与 1:1 方图')
        items = render_wechat_cover_pair(
            title, body, style=style, palette_id=palette_id,
            cover_title=cover_title, short_title=short_title, cover_photo=cover_photo,
        )
        if on_progress:
            on_progress(62, f'正在排版 {info_count} 张正文结构化信息卡（{info_ratio}）')
        if info_count > 0:
            items.extend(render_wechat_info_cards(
                title, body, style=style, palette_id=palette_id,
                count=info_count, ratio=info_ratio,
            ))
        if on_progress:
            on_progress(95, '公众号封面与正文信息卡排版完成')
        return items

    if mode == 'wechat_info':
        if on_progress:
            on_progress(35, f'正在排版 {info_count} 张正文结构化信息卡（{info_ratio}）')
        items = render_wechat_info_cards(
            title, body, style=style, palette_id=palette_id,
            count=info_count, ratio=info_ratio,
        )
        if on_progress:
            on_progress(95, '正文信息卡排版完成')
        return items

    if mode == 'moments_card':
        if on_progress:
            on_progress(35, '正在排版朋友圈单张金句要点卡')
        headline = _clean_text(cover_title) or _clean_text(title) or '日常思考'
        paras = _extract_paragraphs(body)
        page = {
            'kind': 'cover' if cover_photo else ('summary' if len(paras) >= 2 else 'cover'),
            'tag': '朋友圈要点卡',
            'heading': headline[:28],
            'subtitle': paras[0][:48] if paras else '',
            'bullets': _extract_bullets(body, limit=4),
            'cta': '日常记录 · 欢迎留言交流',
        }
        raw = _render_portrait_card(page, 0, 1, style=style, pal=pal, cover_photo=cover_photo)
        if on_progress:
            on_progress(95, '朋友圈卡片排版完成')
        return [{
            'filename': 'moments-card-01.png',
            'role': 'image',
            'ratio': '3:4',
            'dimensions': [1080, 1440],
            'label': '朋友圈要点卡（3:4）',
            'bytes': raw,
        }]

    # Default: 3:4 carousel deck
    pages = plan_carousel_pages(title, body, page_count=page_count, cover_title=cover_title)
    total = len(pages)
    results: list[dict[str, Any]] = []
    for idx, page in enumerate(pages):
        if on_progress:
            pct = 15 + int((idx * 80) / max(1, total))
            on_progress(pct, f'正在排版第 {idx + 1}/{total} 张卡片（{page.get("tag", "内容卡")}）')
        raw = _render_portrait_card(
            page, idx, total, style=style, pal=pal,
            cover_photo=cover_photo if idx == 0 else None,
        )
        results.append({
            'filename': f'card-{idx + 1:02d}-{page.get("kind", "page")}.png',
            'role': 'image',
            'ratio': '3:4',
            'dimensions': [1080, 1440],
            'label': f'第 {idx + 1} 张 · {page.get("tag", "内容卡")}',
            'bytes': raw,
        })
    if on_progress:
        on_progress(96, f'已完成 {len(results)} 张卡片排版')
    return results
