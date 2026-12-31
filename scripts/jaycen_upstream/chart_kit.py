#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""chart_kit.py — v3 数据图表面板（逻辑画布 480×270，像素风；全部带 u 进度动画）

主题：theme="dark"（深底场景）或 "light"（纸面/浅底）或自传 dict（见 THEMES）。
组件：
  hbar(d, x0, y0, x1, items, u, ...)          横向条（items=[(标签, 值, 颜色?)...]）
  vbar(d, x0, y_bot, x1, y_top, items, u, ...) 竖向柱（items=[(标签, 值)...]）
  line_chart(d, x0,y0,x1,y1, values, u, ...)   折线图（逐段画出+终点强调）
  stack_bar(d, x0,x1,y,h, parts, u, ...)       堆叠条 + 图例
  donut(d, cx, cy, r_out, parts, u, ...)       环形图（中空）
  gauge(d, cx, cy, r, frac, u, ...)            半圆仪表盘
  formula_strip(d, cx, cy, w, tokens, u, ...)  公式/等式条（逐段出现）
  delta_badge(d, cx, cy, text, u, ...)         涨跌/变化小标（▲/▼ + 文案）

约定：数值动画中 u=0 不画、u=1 画完；颜色可用主题 key 或 #hex。
"""
import math
from PIL import Image, ImageDraw
import numpy as np

import film_kit as FK
from film_kit import clamp, eout, eio, mix, P, tw, big_num, GOLD, RED, TEAL, CREAM

THEMES = {
    "dark": {
        "text": "#F5EBD0", "sub": "#b9ad92", "axis": "#6a5d46", "grid": "#24323e",
        "back": "#1a2834", "border": "#b08a3a", "gold": "#f6b62c", "green": "#5fcf8f",
        "red": "#e05a46", "blue": "#59c2d6", "purple": "#b18bd8", "hole": "#121e2a",
    },
    "light": {
        "text": "#2b2418", "sub": "#6a5b42", "axis": "#9a8a6a", "grid": "#d8c9a8",
        "back": "#e3d6ba", "border": "#9a7a3a", "gold": "#d97a1e", "green": "#2f8a5a",
        "red": "#c04836", "blue": "#2f6f8f", "purple": "#7a5aa8", "hole": "#efe6cf",
    },
}

PALETTE_KEYS = ["gold", "blue", "green", "red", "purple"]


def _th(theme):
    if isinstance(theme, dict):
        t = dict(THEMES["dark"])
        t.update(theme)
        return t
    return THEMES.get(theme, THEMES["dark"])


def _col(th, c, i=0):
    if c is None:
        c = PALETTE_KEYS[i % len(PALETTE_KEYS)]
    return th.get(c, c)


def _ease(u):
    return eout(clamp(u))


def _stagger(u, i, n, gap=0.10):
    """第 i/n 项的错峰进度"""
    u = clamp(u)
    start = i * gap
    dur = max(0.15, 1.0 - (n - 1) * gap)
    return _ease(clamp((u - start) / dur))


# =====================================================================
#  1. 横向条
# =====================================================================
def hbar(d, x0, y0, x1, items, u=1.0, row_h=22, label_w=82, val_w=54,
         theme="dark", unit="%", fmt="{:.1f}", hl=None, max_v=None, bar_h=11):
    """横向条列表。items=[(标签, 数值, 颜色名或None)]；hl 高亮行索引集合/None。
    返回总高度。"""
    th = _th(theme)
    n = len(items)
    if not n:
        return 0
    mx = max(abs(v) for _, v, *_ in items + [(0, 0)]) if max_v is None else max_v
    if mx <= 0:
        mx = 1.0
    for i, it in enumerate(items):
        label, val = it[0], it[1]
        ckey = it[2] if len(it) > 2 and it[2] else (PALETTE_KEYS[i % len(PALETTE_KEYS)] if hl is None or i not in hl else "gold")
        if hl is not None and i in hl:
            ckey = "gold"
        col = _col(th, ckey)
        y = y0 + i * row_h
        cy = y + row_h // 2 - 1
        pu = _stagger(u, i, n, gap=min(0.12, 0.36 / max(1, n)))
        P(d, (x0, cy), str(label), 12, th["text"], anchor="lm")
        bx0 = x0 + label_w
        bx1 = x1 - val_w
        if bx1 - bx0 < 16:
            bx1 = bx0 + 16
        d.rectangle([bx0, y + (row_h - bar_h) // 2, bx1, y + (row_h - bar_h) // 2 + bar_h - 1], fill=th["back"])
        frac = clamp(abs(val) / mx)
        w = int(round((bx1 - bx0) * frac * pu))
        by = y + (row_h - bar_h) // 2
        if w > 0:
            d.rectangle([bx0, by, bx0 + w, by + bar_h - 1], fill=col)
            d.line([(bx0, by), (bx0 + w, by)], fill=mix(col, "#ffffff", 0.35))
        shown = val * pu
        txt = (fmt.format(shown) + unit) if fmt else str(val)
        P(d, (x1, cy), txt, 12, th["text"], anchor="rm")
    return n * row_h


# =====================================================================
#  2. 竖向柱
# =====================================================================
def vbar(d, x0, y_bot, x1, y_top, items, u=1.0, theme="dark", fmt="{:.0f}", max_v=None,
         gap=8, hl=None, val_size=12, label_size=12, color="gold"):
    """竖向柱状图。items=[(底标签, 数值, 颜色?)]；柱子自下而上长出。返回柱区域高度。"""
    th = _th(theme)
    n = len(items)
    if not n:
        return 0
    mx = max(abs(v) for _, v, *_ in items + [(0, 0)]) if max_v is None else max_v
    if mx <= 0:
        mx = 1.0
    total_w = x1 - x0
    bw = (total_w - gap * (n - 1)) / n
    # 基线
    d.line([(x0, y_bot), (x1, y_bot)], fill=th["axis"], width=1)
    for i, it in enumerate(items):
        label, val = it[0], it[1]
        ckey = it[2] if len(it) > 2 and it[2] else color
        if hl is not None and i in hl:
            ckey = "gold"
        col = _col(th, ckey)
        pu = _stagger(u, i, n, gap=min(0.10, 0.30 / max(1, n)))
        bx0 = int(round(x0 + i * (bw + gap)))
        bx1 = int(round(x0 + i * (bw + gap) + bw))
        h = int(round((y_bot - y_top) * (abs(val) / mx) * pu))
        if h > 0:
            d.rectangle([bx0, y_bot - h, bx1, y_bot - 1], fill=col)
            d.line([(bx0, y_bot - h), (bx1, y_bot - h)], fill=mix(col, "#ffffff", 0.4))
            d.line([(bx0, y_bot - h), (bx0, y_bot - 1)], fill=mix(col, "#ffffff", 0.18))
        if pu > 0.05:
            P(d, ((bx0 + bx1) // 2, y_bot - h - 9), fmt.format(val * pu), val_size, th["text"], anchor="mm")
        P(d, ((bx0 + bx1) // 2, y_bot + 10), str(label), label_size, th["sub"], anchor="mm")
    return y_bot - y_top


# =====================================================================
#  3. 折线图
# =====================================================================
def line_chart(d, x0, y0, x1, y1, values, u=1.0, theme="dark", color="gold", grid=True,
               dot=True, marker=True, vmin=None, vmax=None, fmt="{:.0f}", pad=6):
    """折线图：从 x0,y0（左上）到 x1,y1（右下）的区域，折线逐段画出，终点闪一下。"""
    th = _th(theme)
    if len(values) < 2:
        return
    col = _col(th, color)
    lo = min(values) if vmin is None else vmin
    hi = max(values) if vmax is None else vmax
    if hi - lo < 1e-9:
        hi = lo + 1
    span = hi - lo
    lo = lo - span * 0.08
    hi = hi + span * 0.12
    px0, px1 = x0 + 18, x1 - 6
    py0, py1 = y0 + 4, y1 - 14
    if grid:
        for k in range(1, 4):
            gy = int(round(py0 + (py1 - py0) * k / 4))
            d.line([(px0, gy), (px1, gy)], fill=th["grid"])
        d.line([(px0, py1), (px1, py1)], fill=th["axis"])
        d.line([(px0, py0), (px0, py1)], fill=th["axis"])
    pts = []
    n = len(values)
    for i, v in enumerate(values):
        fx = px0 + (px1 - px0) * i / (n - 1)
        fy = py1 - (py1 - py0) * (v - lo) / (hi - lo)
        pts.append((fx, fy))
    e = _ease(u)
    # 折线按总长度逐段画
    segs = []
    total = 0.0
    for a, b in zip(pts[:-1], pts[1:]):
        ln = math.hypot(b[0] - a[0], b[1] - a[1])
        segs.append((a, b, ln))
        total += ln
    remain = total * e
    cur = pts[0]
    for a, b, ln in segs:
        if remain <= 0:
            break
        f = min(1.0, remain / max(1e-6, ln))
        cur = (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f)
        d.line([(int(round(a[0])), int(round(a[1]))), (int(round(cur[0])), int(round(cur[1])))], fill=col, width=2)
        remain -= ln
    # 顶点小点（已经画到的）
    if dot:
        for i, (px, py) in enumerate(pts):
            frac = i / (n - 1)
            if e + 1e-6 >= frac:
                d.rectangle([int(px) - 1, int(py) - 1, int(px) + 1, int(py) + 1], fill=mix(col, "#ffffff", 0.45))
    # 终点放大标记
    if marker and e > 0.02:
        lx, ly = cur
        lx, ly = int(round(lx)), int(round(ly))
        d.rectangle([lx - 3, ly - 3, lx + 3, ly + 3], fill=mix(col, "#ffffff", 0.15))
        d.rectangle([lx - 2, ly - 2, lx + 2, ly + 2], fill=th["gold"] if color != "gold" else mix(col, "#ffffff", 0.5))
        if e >= 0.99:
            k = 0.5 + 0.5 * math.sin((u - 1) * 40.0) if u > 1 else 1.0
            r = 5 + int(2 * k)
            d.rectangle([lx - r, ly - r, lx + r, ly + r], outline=col)
    # 数值轴标签（末点数值）
    if fmt and e >= 0.99:
        P(d, (min(px1, int(cur[0]) + 4), max(py0 + 6, int(cur[1]) - 9)), fmt.format(values[-1]), 12, th["text"], anchor="rm")


# =====================================================================
#  4. 堆叠条
# =====================================================================
def stack_bar(d, x0, x1, y, h, parts, u=1.0, theme="dark", legend=True, legend_y=None,
              border=True):
    """横向堆叠条。parts=[(标签, 占比0..1, 颜色名?)]；逐段长出，下方图例。"""
    th = _th(theme)
    total = sum(p[1] for p in parts) or 1.0
    total_w = x1 - x0
    cur_x = float(x0)
    drawn = 0.0
    for i, p in enumerate(parts):
        label, frac = p[0], p[1] / total
        col = _col(th, p[2] if len(p) > 2 else None, i)
        w = total_w * frac
        pu = _stagger(u, i, len(parts), gap=0.14)
        seg_w = int(round(w * pu))
        if seg_w > 0:
            d.rectangle([int(cur_x), y, int(cur_x) + seg_w - 1, y + h - 1], fill=col)
            d.line([(int(cur_x), y), (int(cur_x) + seg_w - 1, y)], fill=mix(col, "#ffffff", 0.3))
            if label and seg_w > tw(d, str(label), 12) + 8:
                P(d, (int(cur_x) + seg_w // 2, y + h // 2), str(label), 12, "#141414" if theme == "light" else "#10161c", anchor="mm")
        cur_x += w
    if border:
        d.rectangle([x0 - 1, y - 1, x1 + 1, y + h], outline=th["border"])
    if legend:
        lx = x0
        ly = legend_y if legend_y is not None else y + h + 13
        for i, p in enumerate(parts):
            label = p[0]
            col = _col(th, p[2] if len(p) > 2 else None, i)
            if lx + 12 + tw(d, str(label), 12) > x1:
                break
            d.rectangle([lx, ly - 4, lx + 7, ly + 3], fill=col)
            P(d, (lx + 11, ly), str(label), 12, th["text"], anchor="lm")
            lx += 11 + int(tw(d, str(label), 12)) + 12
    return h


# =====================================================================
#  5. 环形图
# =====================================================================
def donut(d, cx, cy, r_out, parts, u=1.0, theme="dark", r_in=None, bg=None,
          center_text=None, center_size=24):
    """环形图：parts=[(标签, 占比, 颜色?)]，扇形按顺序扫出。bg 缺省用主题 hole 色填中空。"""
    th = _th(theme)
    r_in = r_in if r_in is not None else int(r_out * 0.56)
    bg = bg or th["hole"]
    total = sum(p[1] for p in parts) or 1.0
    e = _ease(u)
    ang = -90.0
    max_ang = 360.0 * e
    for i, p in enumerate(parts):
        frac = p[1] / total
        span = 360.0 * frac
        if max_ang <= 0:
            break
        take = min(span, max_ang)
        if take > 0.5:
            col = _col(th, p[2] if len(p) > 2 else None, i)
            d.pieslice([cx - r_out, cy - r_out, cx + r_out, cy + r_out],
                       start=ang, end=ang + take, fill=col)
            d.arc([cx - r_out, cy - r_out, cx + r_out, cy + r_out],
                  start=int(ang), end=int(ang + take), fill=mix(col, "#ffffff", 0.3), width=1)
        ang += span
        max_ang -= take
    # 中空 + 内圈描边
    d.ellipse([cx - r_in, cy - r_in, cx + r_in, cy + r_in], fill=bg)
    d.arc([cx - r_in, cy - r_in, cx + r_in, cy + r_in], start=0, end=360, fill=th["grid"])
    if center_text and e > 0.55:
        P(d, (cx, cy), str(center_text), center_size, th["text"], anchor="mm")


# =====================================================================
#  6. 半圆仪表盘
# =====================================================================
def gauge(d, cx, cy, r, frac, u=1.0, theme="dark", color="gold", label="",
          value_text="", width=5):
    """半圆仪表盘（180° 上半圆）：fr=0..1，指针与进度弧扫到 frac。"""
    th = _th(theme)
    col = _col(th, color)
    frac = clamp(frac)
    e = _ease(u)
    bbox = [cx - r, cy - r, cx + r, cy + r]
    # 底盘弧 + 刻度
    d.arc(bbox, start=180, end=360, fill=th["back"], width=width)
    for k in range(6):
        ang = math.radians(180 + 36 * k)
        x0 = cx + math.cos(ang) * (r - width - 3)
        y0 = cy + math.sin(ang) * (r - width - 3)
        x1 = cx + math.cos(ang) * (r - width - 7)
        y1 = cy + math.sin(ang) * (r - width - 7)
        d.line([(x0, y0), (x1, y1)], fill=th["axis"])
    end_ang = 180 + 180 * frac * e
    if end_ang > 180.5:
        d.arc(bbox, start=180, end=int(round(end_ang)), fill=col, width=width)
    # 指针
    ang = math.radians(end_ang)
    nx = cx + math.cos(ang) * (r - width - 5)
    ny = cy + math.sin(ang) * (r - width - 5)
    d.line([(cx, cy), (int(round(nx)), int(round(ny)))], fill=th["text"], width=2)
    d.rectangle([cx - 2, cy - 2, cx + 2, cy + 2], fill=col)
    if value_text and e > 0.15:
        P(d, (cx, cy + 12), value_text, 12, th["text"], anchor="mm")
    if label:
        P(d, (cx, cy + 24), label, 12, th["sub"], anchor="mm")


# =====================================================================
#  7. 公式 / 等式条
# =====================================================================
def formula_strip(d, cx, cy, w, tokens, u=1.0, theme="dark", h=28, gap=4,
                  size=12, hl=None):
    """公式条：tokens 可为字符串列表，或 [(文本, 颜色key/hex)]；逐段弹出。
    hl 为需要高亮的索引集合（覆盖颜色为 gold）。"""
    th = _th(theme)
    n = len(tokens)
    if not n:
        return
    x0, x1 = cx - w // 2, cx + w // 2
    y0, y1 = cy - h // 2, cy + h // 2
    d.rectangle([x0, y0, x1, y1], fill=th["back"], outline=th["border"])
    d.line([(x0 + 2, y0 + 1), (x1 - 2, y0 + 1)], fill=mix(th["back"], th["text"], 0.25))
    ws = []
    for tk in tokens:
        txt = tk[0] if isinstance(tk, (tuple, list)) else tk
        ws.append(int(tw(d, txt, size)))
    total = sum(ws) + gap * (n - 1)
    x = cx - total // 2
    for i, tk in enumerate(tokens):
        if isinstance(tk, (tuple, list)):
            txt = tk[0]
            ckey = tk[1] if len(tk) > 1 else "text"
        else:
            txt, ckey = tk, "text"
        if hl is not None and i in hl:
            ckey = "gold"
        col = th.get(ckey, ckey)
        pu = _stagger(u, i, n, gap=min(0.10, 0.32 / max(1, n)))
        if pu > 0.05:
            if pu < 0.99:
                # 未完全出现：底色小块闪一下
                d.rectangle([x - 2, y0 + 4, x + ws[i] + 2, y1 - 4], fill=mix(th["back"], col, pu * 0.45))
            P(d, (x, cy), txt, size, col if pu > 0.6 else mix(th["back"], col, pu), anchor="lm")
        x += ws[i] + gap


# =====================================================================
#  8. 涨跌 / 变化小标
# =====================================================================
def delta_badge(d, cx, cy, text, u=1.0, theme="dark", color="red", up=False, size=12, pad=6):
    """变化小标：▼/▲ + 文案，例如「▼ 少了三分之一」。u 0..1 弹入。"""
    th = _th(theme)
    col = _col(th, color)
    e = clamp(u)
    if e <= 0.02:
        return
    txt = ("▲ " if up else "▼ ") + str(text)
    w = int(tw(d, txt, size)) + pad * 2
    h = size + 8
    x0, y0 = int(cx - w // 2), int(cy - h // 2)
    d.rectangle([x0, y0, x0 + w, y0 + h], fill=th["back"], outline=col)
    if e > 0.5:
        P(d, (cx, cy), txt, size, col, anchor="mm")