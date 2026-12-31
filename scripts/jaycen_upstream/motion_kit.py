#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""motion_kit.py — v3 动画预设层（逻辑画布 480×270；镜头仍固定死，只动物件）

用法：import motion_kit as MK
  缓动：ease_out_back / ease_out_bounce / ease_out_elastic / ease_in_cubic / ease_out_expo / smoothstep
  时间：seg / pulse / stagger / shake / bob
  画笔：text_typewriter / draw_line_reveal / draw_arrow / draw_underline / draw_focus_box /
        draw_burst / draw_sparkle / draw_progress / draw_ring_tap
  精灵贴图：blit_tile / blit_pop / blit_drop / blit_slide（任意局部小画合成回逻辑帧，带缩放/旋转/透明）

规则：所有 u 参数都是 0..1 的进度（传 seg(t, t0, dur) 或 eout(seg(...))）；
      不提供整屏位移/缩放（镜头固定死）。
"""
import math
from PIL import Image, ImageDraw
import numpy as np

import film_kit as FK
from film_kit import LW, LH, GOLD, GOLD_L, CREAM, RED, clamp, eout, mix, P, tw


# =====================================================================
#  1. 缓动
# =====================================================================
def _cl(u):
    return max(0.0, min(1.0, float(u)))


def ease_out_back(u, s=1.70158):
    """回弹缓出：0 → 过冲 → 1（弹入用）"""
    u = _cl(u) - 1.0
    return 1.0 + (s + 1.0) * u * u * u + s * u * u


def ease_out_bounce(u):
    """落地回弹：0 → 1 带 3 次衰减弹跳（掉落用）"""
    u = _cl(u)
    n1, d1 = 7.5625, 2.75
    if u < 1 / d1:
        return n1 * u * u
    if u < 2 / d1:
        u -= 1.5 / d1
        return n1 * u * u + 0.75
    if u < 2.5 / d1:
        u -= 2.25 / d1
        return n1 * u * u + 0.9375
    u -= 2.625 / d1
    return n1 * u * u + 0.984375


def ease_out_elastic(u, period=0.35):
    """弹性缓出：末端轻微回震（强调弹出）"""
    u = _cl(u)
    if u in (0.0, 1.0):
        return u
    s = period / 4.0
    return math.pow(2, -10 * u) * math.sin((u - s) * (2 * math.pi) / period) + 1.0


def ease_in_cubic(u):
    u = _cl(u)
    return u * u * u


def ease_out_expo(u):
    u = _cl(u)
    return 1.0 if u >= 1.0 else 1.0 - math.pow(2, -10 * u)


def smoothstep(u):
    u = _cl(u)
    return u * u * (3 - 2 * u)


# =====================================================================
#  2. 时间 / 状态
# =====================================================================
def seg(t, t0, dur=0.24):
    """t 在 [t0, t0+dur] 的进度 0..1"""
    if dur <= 0:
        return 1.0 if t >= t0 else 0.0
    return clamp((t - t0) / dur)


def pulse(t, t0, dur=0.28):
    """三角脉冲：0 → 1 → 0"""
    u = seg(t, t0, dur)
    if u <= 0 or u >= 1:
        return 0.0
    return 1.0 - abs(2 * u - 1)


def stagger(t, t0, i, gap=0.08, dur=0.24):
    """第 i 个元素的错峰进度（逐个弹出/逐条高亮）"""
    return seg(t, t0 + i * gap, dur)


def shake(t, t0, dur=0.28, amp=2.0, hz=16.0):
    """短促震动偏移 (dx, dy)，过了时间回 (0, 0)：盖章/撞击/打叉时物件抖一下"""
    if t < t0 or t >= t0 + dur:
        return 0, 0
    k = 1.0 - (t - t0) / dur
    ph = (t - t0) * hz * 2 * math.pi
    dx = int(round(math.sin(ph) * amp * k))
    dy = int(round(math.cos(ph * 1.37) * amp * 0.6 * k))
    return dx, dy


def bob(t, amp=1.5, hz=0.5, phase=0.0):
    """上下轻浮动（气泡/悬浮物），返回 dy（像素整数）"""
    return int(round(math.sin(t * hz * 2 * math.pi + phase) * amp))


# =====================================================================
#  3. 画笔预设（逻辑画布，全部接受 u 进度）
# =====================================================================
def text_typewriter(d, xy, text, u, size=12, fill="#ffffff", anchor="la", cursor=True, cursor_col=GOLD):
    """打字机逐字显示；anchor 只支持 l/m 开头（la/ma/ra/mm）"""
    n = len(text)
    k = int(round(n * _cl(u)))
    shown = text[:k]
    P(d, xy, shown, size, fill, anchor=anchor)
    if cursor and u < 1.0 and shown:
        w = int(tw(d, shown, size))
        x, y = xy
        if anchor[0] == "m":
            x = x - w // 2
        elif anchor[0] == "r":
            x = x - w
        if anchor[1] == "m":
            y = y - size // 2
        d.rectangle([x + w + 2, y - 1, x + w + 3, y + size - 2], fill=cursor_col)
    return k


def draw_line_reveal(d, p0, p1, u, fill=GOLD, width=2):
    """从 p0 向 p1 画一条渐显线"""
    u = _cl(u)
    if u <= 0:
        return
    x = p0[0] + (p1[0] - p0[0]) * u
    y = p0[1] + (p1[1] - p0[1]) * u
    d.line([(int(round(p0[0])), int(round(p0[1]))), (int(round(x)), int(round(y)))], fill=fill, width=width)


def draw_arrow(d, pts, u, fill=GOLD, width=2, head=5):
    """沿折线逐段画出箭头（pts 至少 2 点；末端箭头头部跟着长出来）"""
    u = _cl(u)
    if u <= 0 or len(pts) < 2:
        return
    segs = []
    total = 0.0
    for a, b in zip(pts[:-1], pts[1:]):
        ln = math.hypot(b[0] - a[0], b[1] - a[1])
        segs.append((a, b, ln))
        total += ln
    remain = total * u
    cur = pts[0]
    prev = pts[0]
    for a, b, ln in segs:
        if remain <= 0:
            break
        f = min(1.0, remain / max(1e-6, ln))
        prev = cur
        cur = (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f)
        d.line([(int(round(a[0])), int(round(a[1]))), (int(round(cur[0])), int(round(cur[1])))], fill=fill, width=width)
        remain -= ln
    # 箭头头部（沿最后一段方向）
    if head and cur != prev:
        ang = math.atan2(cur[1] - prev[1], cur[0] - prev[0])
        for s in (+2.55, -2.55):
            hx = cur[0] + math.cos(ang + s) * head
            hy = cur[1] + math.sin(ang + s) * head
            d.line([(int(round(cur[0])), int(round(cur[1]))), (int(round(hx)), int(round(hy)))], fill=fill, width=width)


def draw_underline(d, x0, x1, y, u, fill=GOLD, h=3):
    """荧光笔式横线：从左向右刷出"""
    u = _cl(u)
    if u <= 0:
        return
    xe = x0 + (x1 - x0) * u
    d.rectangle([int(round(x0)), int(y), int(round(xe)), int(y) + h - 1], fill=fill)


def draw_focus_box(d, x0, y0, x1, y1, u, fill=GOLD, w=1, corner=7):
    """四角括号聚焦框：四角从外向内收拢出现（指重点/框数字）"""
    u = ease_out_back(_cl(u))
    if u <= 0:
        return
    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    half_w = max(1.0, (x1 - x0) / 2.0 * (0.55 + 0.45 * u))
    half_h = max(1.0, (y1 - y0) / 2.0 * (0.55 + 0.45 * u))
    ax0, ay0, ax1, ay1 = cx - half_w, cy - half_h, cx + half_w, cy + half_h
    c = corner
    for (px, py, sx, sy) in ((ax0, ay0, 1, 1), (ax1, ay0, -1, 1), (ax0, ay1, 1, -1), (ax1, ay1, -1, -1)):
        d.line([(px, py), (px + sx * c, py)], fill=fill, width=w)
        d.line([(px, py), (px, py + sy * c)], fill=fill, width=w)


def draw_burst(d, cx, cy, u, n=10, r0=6, r1=20, col=GOLD, width=1):
    """放射强调线：从 r0 向外射到 r1（揭晓/叮一下）"""
    u = ease_out_expo(_cl(u))
    if u <= 0:
        return
    r = r0 + (r1 - r0) * u
    for i in range(n):
        ang = i * 2 * math.pi / n + 0.15
        x0 = cx + math.cos(ang) * r0
        y0 = cy + math.sin(ang) * r0
        x1 = cx + math.cos(ang) * r
        y1 = cy + math.sin(ang) * r
        d.line([(int(round(x0)), int(round(y0))), (int(round(x1)), int(round(y1)))], fill=col, width=width)


def draw_sparkle(d, cx, cy, u, col=GOLD_L, size=4):
    """四角星闪光（0..1 缩放淡出）"""
    k = math.sin(_cl(u) * math.pi)
    if k <= 0.05:
        return
    r = max(1, int(round(size * k)))
    cx, cy = int(round(cx)), int(round(cy))
    d.line([(cx - r, cy), (cx + r, cy)], fill=col, width=1)
    d.line([(cx, cy - r), (cx, cy + r)], fill=col, width=1)
    if r >= 3:
        d.point((cx - 1, cy - 1), fill=col)
        d.point((cx + 1, cy + 1), fill=col)


def draw_progress(d, x0, y0, x1, y1, u, fill=GOLD, back="#1a2632", border="#0b0e14"):
    """进度条（矩形描边 + 内部从 0 填到 u）"""
    u = _cl(u)
    d.rectangle([x0 - 1, y0 - 1, x1 + 1, y1 + 1], fill=border)
    d.rectangle([x0, y0, x1, y1], fill=back)
    w = max(0, int(round((x1 - x0) * u)))
    if w > 0:
        d.rectangle([x0, y0, x0 + w, y1], fill=fill)
        d.line([(x0, y0), (x0 + w, y0)], fill=mix(fill, "#ffffff", 0.35))


def draw_ring_tap(d, cx, cy, u, col=GOLD_L, r0=5, r1=14):
    """点击/落点波纹圈（手型指针旁或数字落点）"""
    u = _cl(u)
    if u <= 0 or u >= 1:
        return
    r = int(round(r0 + (r1 - r0) * eout(u)))
    a = int(round((1 - u) * 255))
    # 用混色模拟淡出（RGB 画布）
    c = mix("#0b0e14", col, 0.35 + 0.65 * (1 - u))
    d.ellipse([int(cx - r), int(cy - r), int(cx + r), int(cy + r)], outline=c, width=1)


# =====================================================================
#  4. 精灵贴图（任意局部小画 → 缩放/旋转/透明合成回逻辑帧）
# =====================================================================
def blit_tile(img, tile_fn, cx, cy, scale=1.0, angle=0.0, alpha=1.0, size=(48, 48), anchor="center"):
    """把 tile_fn(td, w, h) 画的一张 RGBA 小画贴到逻辑帧 img 上。
      cx,cy 为目标中心（逻辑坐标）；scale 支持过冲>1；angle 度；alpha 0..1。
      注意：tile_fn 里的坐标是局部坐标 0..w/0..h，不是全画布坐标。"""
    w, h = size
    if scale <= 0.01 or alpha <= 0.01:
        return
    tile = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    td = ImageDraw.Draw(tile)
    tile_fn(td, w, h)
    nw = max(1, int(round(w * scale)))
    nh = max(1, int(round(h * scale)))
    tile = tile.resize((nw, nh), Image.NEAREST)
    if abs(angle) > 0.01:
        tile = tile.rotate(angle, resample=Image.NEAREST, expand=True)
    if alpha < 0.999:
        a = tile.getchannel("A").point(lambda v: int(v * alpha))
        tile.putalpha(a)
    if anchor == "center":
        x = int(round(cx - tile.width / 2.0))
        y = int(round(cy - tile.height / 2.0))
    elif anchor == "bottom":   # 底部中心落在 (cx, cy)（落地弹跳用）
        x = int(round(cx - tile.width / 2.0))
        y = int(round(cy - tile.height))
    else:
        x = int(round(cx - tile.width / 2.0))
        y = int(round(cy - tile.height / 2.0))
    img.paste(tile, (x, y), tile)


def blit_pop(img, tile_fn, cx, cy, t, t0, dur=0.28, size=(48, 48), rise=6, overshoot=1.7,
             angle=0.0, anchor="center"):
    """弹入：缩放 0.35 → 过冲 1.05 → 1，同时上滑 rise 像素。返回是否正在显示。"""
    if t < t0:
        return False
    u = seg(t, t0, dur)
    e = clamp(ease_out_back(u, overshoot))
    sc = 0.35 + 0.65 * e
    dy = rise * (1 - eout(u))
    blit_tile(img, tile_fn, cx, cy + dy, scale=max(0.05, sc), alpha=min(1.0, 0.35 + 0.65 * u),
              size=size, angle=angle, anchor=anchor)
    return True


def blit_drop(img, tile_fn, cx, cy, t, t0, dur=0.34, size=(48, 48), drop=22, anchor="bottom"):
    """掉落弹跳：从上方 drop 像素掉下，ease_out_bounce 落地。"""
    if t < t0:
        return False
    u = seg(t, t0, dur)
    dy = -drop * (1 - ease_out_bounce(u))
    blit_tile(img, tile_fn, cx, cy + dy, scale=1.0, alpha=min(1.0, u * 4), size=size, anchor=anchor)
    return True


def blit_slide(img, tile_fn, cx, cy, t, t0, dur=0.26, size=(48, 48), dx=0, dy=0, alpha=True):
    """滑入：从 (cx+dx, cy+dy) 滑到 (cx, cy) 带 eout；dx/dy 是起点偏移。"""
    if t < t0:
        return False
    u = seg(t, t0, dur)
    e = eout(u)
    blit_tile(img, tile_fn, cx + dx * (1 - e), cy + dy * (1 - e), scale=1.0,
              alpha=(min(1.0, 0.25 + 0.75 * u) if alpha else 1.0), size=size)
    return True