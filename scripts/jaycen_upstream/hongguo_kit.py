# -*- coding: utf-8 -*-
"""hongguo_kit.py — 红果风·表演优先像素舞台底座（jaycen-pixel-finance v5）
纯代码（Pillow + numpy）。逻辑画布 480×270，文字在 1080p 直画层（T_ / draw_texts）。

设计口径（2026-12-28 鹿哥验收）：
  - 镜头固定死，不做慢推慢移 / 整屏漂移；
  - 字只落在实物上（木牌 / 匾 / 问卷 / 费用单 / 保单 / 罐 / 书页）；
  - 一句旁白 => 一个能演的动作（升牌、砸盒、翻牌、拉帘、投币、盖章、吐卡、开门、走去、弹单）；
  - 全片硬切、转场全静音（2026-12-28 第78集定稿）；章节条换章亮 1.6s 后收成当前章 chip。

用法：
    import hongguo_kit as HK
    img, d = HK.night_stage(t, spotlight_x=88)        # 夜城广场 + 聚光 + 路面
    HK.wood_board(d, 20, 120, 180, 160)
    texts.append(HK.T_(100, 140, "医保", 46, fill=HK.GOLD_L, stroke=3))
    ...
    big = img.resize((1920, 1080), Image.NEAREST); HK.draw_texts(big, texts)

文本元组 T_ 坐标用逻辑画布坐标（内部 ×4），字号按 1080p 像素写。
"""
import math
import random

import numpy as np
from PIL import Image, ImageDraw, ImageFont

LW, LH = 480, 270
W, H = 1920, 1080

# ---------------- 调色板 ----------------
SKY0 = (6, 11, 20)
SKY1 = (12, 24, 40)
HORIZON = (26, 46, 64)
STONE = (42, 56, 74)
STONE_D = (24, 34, 48)
STONE_L = (68, 88, 112)
MORTAR = (12, 19, 28)
GOLD = (226, 178, 76)
GOLD_L = (255, 217, 122)
GOLD_D = (132, 100, 40)
WARM = (255, 176, 87)
WARM_L = (255, 228, 162)
WARM_D = (196, 118, 50)
RED = (176, 56, 44)
RED_D = (118, 34, 26)
RED_L = (230, 116, 88)
TEAL = (72, 200, 214)
TEAL_D = (26, 108, 128)
NAVY = (10, 24, 36)
NAVY2 = (16, 40, 58)
WHITE = (251, 247, 238)
GREY = (170, 188, 204)
SKIN = (242, 201, 160)
SKIN_D = (196, 146, 110)
GREEN = (120, 232, 160)
GREEN_D = (16, 60, 46)
BLUE = (120, 200, 230)
PAPER = (245, 238, 218)
PAPER_D = (176, 152, 112)
INK = (46, 32, 20)

_FONT_PATH = None


def set_font(path):
    """设置 Zpix.ttf 路径（默认按调用方同目录 fonts/Zpix.ttf 找）。"""
    global _FONT_PATH
    _FONT_PATH = path


def _font(size):
    global _FONT_PATH
    if _FONT_PATH is None:
        import os
        here = os.path.dirname(os.path.abspath(__file__))
        for p in (os.path.join(here, "fonts", "Zpix.ttf"),
                  os.path.join(os.getcwd(), "fonts", "Zpix.ttf")):
            if os.path.exists(p):
                _FONT_PATH = p
                break
        else:
            raise FileNotFoundError("Zpix.ttf not found; call HK.set_font(path)")
    return ImageFont.truetype(_FONT_PATH, int(size))


# ---------------- 缓动 / 时间 ----------------
def clamp(x):
    return 0.0 if x < 0 else 1.0 if x > 1 else x


def ls(a, b, u):
    return a + (b - a) * u


def eout(u):
    u = clamp(u)
    return 1 - (1 - u) ** 3


def ein(u):
    u = clamp(u)
    return u ** 3


def eio(u):
    u = clamp(u)
    return u * u * (3 - 2 * u)


def back(u, s=1.7):
    u = clamp(u) - 1
    return 1 + (s + 1) * u ** 3 + s * u ** 2


def ramp(t, t0, dur):
    if dur <= 0:
        return 1.0 if t >= t0 else 0.0
    return clamp((t - t0) / dur)


def pop(t, t0, dur=0.18):
    return eout(ramp(t, t0, dur))


def drop_y(t, t0, dur, dist, bounce=3.0, freq=26.0, damp=9.0):
    """落地弹一下的纵向位移；t<t0 返回 None。"""
    if t < t0:
        return None
    k = (t - t0) / dur
    if k < 1:
        return -dist * (1 - ein(k))
    kb = t - t0 - dur
    return -bounce * abs(math.sin(kb * freq)) * math.exp(-kb * damp)


def shake_x(t, t0, dur, amp=4.0, freq=42.0):
    if t < t0 or t > t0 + dur:
        return 0.0
    k = (t - t0) / dur
    return math.sin(k * freq) * amp * (1 - k)


def lerp(a, b, u):
    return tuple(int(round(a[i] + (b[i] - a[i]) * u)) for i in range(3))


def rect(d, x0, y0, x1, y1, fill):
    d.rectangle([int(x0), int(y0), int(x1), int(y1)], fill=fill)


# ---------------- 文字层（1080p 直画） ----------------
def T_(lx, ly, s, size, fill=WHITE, stroke=0, anchor="mm", sf=NAVY):
    """逻辑坐标 + 1080p 字号文字元组（内部 ×4）。"""
    return (lx * 4, ly * 4, s, size, fill, stroke, anchor, sf)


def draw_texts(big, texts):
    d = ImageDraw.Draw(big)
    for (x, y, s, size, fill, stroke, anchor, sf) in texts:
        if not s:
            continue
        f = _font(size)
        if stroke:
            d.text((x, y), s, font=f, fill=fill, anchor=anchor,
                   stroke_width=int(stroke), stroke_fill=sf)
        else:
            d.text((x, y), s, font=f, fill=fill, anchor=anchor)


# ---------------- 夜城背景 ----------------
def sky(d, t, seed=1):
    for y in range(LH):
        if y < 100:
            c = lerp(SKY0, SKY1, y / 100.0)
        else:
            c = lerp(SKY1, HORIZON, min(1.0, (y - 100) / 110.0))
        d.line([(0, y), (LW, y)], fill=c)
    rng = random.Random(seed)
    for _ in range(70):
        x, y = rng.randint(0, LW), rng.randint(0, 120)
        tw = 0.5 + 0.5 * math.sin(t * 2.2 + x * 0.7 + y)
        c = lerp((60, 78, 100), (210, 225, 240), tw * rng.random())
        d.point((x, y), fill=c)


def skyline(d, t, seed=3, y_top=96, y_base=176, lit=0.35, col=(15, 26, 40), top=(26, 40, 56)):
    rng = random.Random(seed)
    x = -6
    while x < LW + 10:
        w = rng.randint(10, 26)
        h = rng.randint(14, 40)
        y0 = y_base - h
        d.rectangle([x, y0, x + w, y_base], fill=col)
        d.rectangle([x, y0, x + w, y0 + 2], fill=top)
        for wy in range(y0 + 5, y_base - 4, 6):
            for wx in range(x + 2, x + w - 2, 5):
                if rng.random() < lit:
                    fl = 0.75 + 0.25 * math.sin(t * 1.7 + wx + wy)
                    d.point((wx, wy), fill=lerp(WARM_D, WARM_L, fl))
                elif rng.random() < 0.5:
                    d.point((wx, wy), fill=(24, 38, 54))
        x += w + rng.randint(0, 3)


def brick(d, x0, y0, x1, y1, seed=1, base=STONE, dark=STONE_D, light=STONE_L, bw=18, bh=7):
    d.rectangle([x0, y0, x1, y1], fill=base)
    rng = random.Random(seed)
    row = 0
    y = y0
    while y < y1:
        off = (bw // 2) if row % 2 else 0
        x = x0 - off
        while x < x1:
            c = base
            r = rng.random()
            if r < 0.16:
                c = light
            elif r < 0.34:
                c = dark
            d.rectangle([max(x0, x) + 1, y + 1, min(x1, x + bw - 1), min(y1, y + bh - 1)], fill=c)
            d.line([(max(x0, x), y), (min(x1, x + bw), y)], fill=MORTAR)
            d.line([(max(x0, x), y), (max(x0, x), min(y1, y + bh))], fill=MORTAR)
            x += bw
        y += bh
        row += 1
    for _ in range(10):
        rx, ry = rng.randint(x0 + 4, max(x0 + 5, x1 - 6)), rng.randint(y0 + 4, max(y0 + 5, y1 - 6))
        d.rectangle([rx, ry, rx + 2, ry + 1], fill=dark)


def arch_window(d, x, y, w, h, lit=False, t=0.0, seed=0.0):
    d.rectangle([x - 2, y - 2, x + w + 2, y + h + 2], fill=(10, 16, 24))
    d.ellipse([x - 2, y - w // 2 - 2, x + w + 2, y + w // 2 + 2], fill=(10, 16, 24))
    if lit:
        fl = 0.86 + 0.14 * math.sin(t * 3.0 + seed)
        c0 = lerp((220, 138, 60), (255, 206, 128), fl)
        d.rectangle([x, y, x + w, y + h], fill=c0)
        d.ellipse([x, y - w // 2, x + w, y + w // 2], fill=c0)
        d.rectangle([x + 3, y + 4, x + w - 3, y + h - 3], fill=lerp(c0, (255, 244, 205), 0.55))
        d.ellipse([x + 4, y - w // 2 + 4, x + w - 4, y + w // 2 - 4], fill=lerp(c0, (255, 244, 205), 0.55))
    else:
        d.rectangle([x, y, x + w, y + h], fill=(14, 24, 36))
        d.ellipse([x, y - w // 2, x + w, y + w // 2], fill=(14, 24, 36))
        d.line([(x + 3, y + h - 6), (x + w - 4, y + 3)], fill=(38, 58, 78))
    d.line([(x + w // 2, y - w // 2 + 2), (x + w // 2, y + h)], fill=(10, 16, 24))
    d.line([(x, y + h // 3), (x + w, y + h // 3)], fill=(10, 16, 24))
    d.rectangle([x - 4, y + h + 2, x + w + 4, y + h + 4], fill=STONE_L)
    d.line([(x - 4, y + h + 5), (x + w + 4, y + h + 5)], fill=MORTAR)
    d.rectangle([x + w // 2 - 1, y - w // 2 - 4, x + w // 2 + 1, y - w // 2 - 1], fill=GOLD)


def torch(d, x, y, t, seed=0.0):
    fl = 0.5 + 0.5 * math.sin(t * 9.0 + seed) * math.sin(t * 5.3 + seed * 2)
    d.rectangle([x - 2, y, x + 2, y + 6], fill=(20, 26, 34))
    d.rectangle([x - 4, y, x + 4, y + 2], fill=(60, 46, 30))
    hgt = 7 + int(round(2 * fl))
    d.polygon([(x - 4, y - 2), (x, y - 2 - hgt), (x + 4, y - 2)], fill=(214, 96, 34))
    d.polygon([(x - 2, y - 2), (x, y - 1 - hgt + 2), (x + 2, y - 2)], fill=(255, 176, 64))
    d.rectangle([x - 1, y - 4, x, y - 1], fill=(255, 236, 170))


def soft_glow(img, cx, cy, r, color=(255, 176, 87), strength=70):
    arr = np.asarray(img, np.float64).copy()
    x0, x1 = max(0, int(cx - r)), min(LW, int(cx + r + 1))
    y0, y1 = max(0, int(cy - r)), min(LH, int(cy + r + 1))
    if x1 <= x0 or y1 <= y0:
        return img
    ys, xs = np.mgrid[y0:y1, x0:x1]
    dist = np.sqrt((xs - cx) ** 2 + (ys - cy) ** 2) / float(r)
    w = np.clip(1.0 - dist, 0, 1) ** 2 * (strength / 255.0)
    for k in range(3):
        arr[y0:y1, x0:x1, k] += w * color[k]
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), "RGB")


def dust_motes(d, t, n=36, seed=5, area=(0, 0, LW, 230), col=WARM_L):
    rng = random.Random(seed)
    for i in range(n):
        bx, by = rng.uniform(area[0], area[2]), rng.uniform(area[1], area[3])
        sp = rng.uniform(4, 12)
        ph = rng.uniform(0, 6.28)
        x = area[0] + (bx - area[0] + t * sp * 0.35) % (area[2] - area[0])
        y = by + 4 * math.sin(t * 0.8 + ph)
        if y > area[3]:
            continue
        a = 0.35 + 0.55 * abs(math.sin(t * 1.6 + ph))
        c = lerp((40, 52, 66), col, a)
        d.point((int(x), int(y)), fill=c)
        if i % 5 == 0:
            d.point((int(x) + 1, int(y)), fill=c)


def pavement(d, t, y_top=214, base=(16, 22, 32), line=(36, 52, 70), seam=(24, 32, 44)):
    d.rectangle([0, y_top, LW, LH], fill=base)
    d.line([(0, y_top), (LW, y_top)], fill=line)
    for k, y in enumerate(range(y_top + 8, LH, 11)):
        d.line([(0, y), (LW, y)], fill=seam)
        for x in range((k % 2) * 12, LW, 26):
            d.line([(x, y - 8), (x + 3, y)], fill=seam)


def night_stage(t, seed_sky=11, seed_city=7, y_top=108, y_base=214, lit=0.12,
                spot_x=None, ground_y=214):
    """夜城广场底景：天空 + 剪影 + 路面；spot_x 给定时加一束聚光锥 + 地面光斑。"""
    img = Image.new("RGB", (LW, LH), SKY0)
    d = ImageDraw.Draw(img)
    sky(d, t, seed_sky)
    skyline(d, t, seed_city, y_top=y_top, y_base=y_base, lit=lit)
    pavement(d, t, y_top=ground_y)
    if spot_x is not None:
        bx = spot_x
        ov = Image.new("RGBA", (LW, LH), (0, 0, 0, 0))
        od = ImageDraw.Draw(ov)
        od.polygon([(bx - 20, -6), (bx + 28, -6), (bx + 92, 214), (bx - 46, 214)], fill=(150, 190, 220, 32))
        od.polygon([(bx - 10, -6), (bx + 18, -6), (bx + 68, 214), (bx - 28, 214)], fill=(190, 220, 240, 26))
        img = Image.alpha_composite(img.convert("RGBA"), ov).convert("RGB")
        d = ImageDraw.Draw(img)
        d.ellipse([bx - 68, 204, bx + 70, 222], fill=(36, 56, 80))
        d.ellipse([bx - 46, 208, bx + 50, 218], fill=(60, 90, 120))
    return img, d


def interior_bg(t, wall_seed=31, y_floor=196, wall=(22, 40, 56), dark=(14, 26, 38),
                light=(34, 58, 78), counter=True, counter_col=(150, 104, 62)):
    """室内砖墙 + 台面（药房 / 柜台 / 档案室通用），返回 img, d。"""
    img = Image.new("RGB", (LW, LH), wall)
    d = ImageDraw.Draw(img)
    brick(d, 0, 0, LW, y_floor, seed=wall_seed, base=wall, dark=dark, light=light, bw=24, bh=9)
    if counter:
        d.rectangle([0, y_floor, LW, y_floor + 16], fill=counter_col)
        d.line([(0, y_floor), (LW, y_floor)], fill=lerp(counter_col, (255, 255, 255), 0.35))
        d.rectangle([0, y_floor + 16, LW, LH], fill=lerp(counter_col, (0, 0, 0), 0.35))
        for px in range(0, LW, 46):
            d.line([(px, y_floor + 16), (px, LH)], fill=lerp(counter_col, (0, 0, 0), 0.5))
            d.line([(px + 1, y_floor + 16), (px + 1, LH)], fill=lerp(counter_col, (0, 0, 0), 0.2))
        d.line([(0, y_floor + 17), (LW, y_floor + 17)], fill=lerp(counter_col, (0, 0, 0), 0.6))
    return img, d


# ---------------- 木牌 / 铁牌 / 灯 / 钱 / 勾叉 ----------------
def wood_board(d, x0, y0, x1, y1, base=(112, 74, 42), edge=(62, 38, 20), hi=(168, 116, 66), nails=True):
    rect(d, x0, y0, x1, y1, base)
    d.rectangle([x0, y0, x1, y1], outline=edge)
    d.line([(x0 + 1, y0 + 1), (x1 - 1, y0 + 1)], fill=hi)
    d.line([(x0 + 1, y1 - 1), (x1 - 1, y1 - 1)], fill=edge)
    for yy in range(int(y0) + 5, int(y1) - 2, 7):
        d.line([(x0 + 3, yy), (x1 - 3, yy)], fill=tuple(max(0, c - 14) for c in base))
    if nails:
        for nx, ny in [(x0 + 3, y0 + 3), (x1 - 3, y0 + 3), (x0 + 3, y1 - 3), (x1 - 3, y1 - 3)]:
            rect(d, nx - 1, ny - 1, nx + 1, ny + 1, (214, 178, 96))


def iron_plate(d, x0, y0, x1, y1, fill=(14, 30, 44), edge=GOLD, rivet=True):
    rect(d, x0, y0, x1, y1, fill)
    d.rectangle([x0, y0, x1, y1], outline=edge)
    d.rectangle([x0 + 2, y0 + 2, x1 - 2, y1 - 2], outline=(40, 60, 78))
    if rivet:
        for nx, ny in [(x0 + 3, y0 + 3), (x1 - 3, y0 + 3), (x0 + 3, y1 - 3), (x1 - 3, y1 - 3)]:
            rect(d, nx - 1, ny - 1, nx + 1, ny + 1, GOLD)


def paper_card(d, x0, y0, x1, y1, paper=PAPER, edge=PAPER_D, lines=0, fold=None):
    """纸页/单据/保单。lines 画几条淡横线；fold='tl' 画折角。"""
    rect(d, x0 + 2, y0 + 2, x1 + 2, y1 + 2, (8, 14, 22))
    rect(d, x0, y0, x1, y1, paper)
    d.rectangle([x0, y0, x1, y1], outline=edge)
    d.line([(x0 + 1, y0 + 1), (x1 - 1, y0 + 1)], fill=lerp(paper, (255, 255, 255), 0.4))
    if lines:
        for i in range(lines):
            yy = y0 + 6 + i * 5
            if yy < y1 - 3:
                d.line([(x0 + 4, yy), (x1 - 4, yy)], fill=lerp(paper, (120, 100, 70), 0.35))
    if fold == "tl":
        rect(d, x1 - 8, y0, x1, y0 + 8, lerp(paper, (120, 100, 70), 0.25))
        d.line([(x1 - 8, y0), (x1, y0 + 8)], fill=edge)


def lamp(d, x, y, on, col=GOLD_L, r=3):
    rect(d, x - r - 1, y - r - 1, x + r + 1, y + r + 1, (18, 24, 34))
    if on:
        d.ellipse([x - r, y - r, x + r, y + r], fill=col)
        rect(d, x - 1, y - 1, x + 1, y + 1, (255, 250, 230))
    else:
        d.ellipse([x - r, y - r, x + r, y + r], fill=(70, 78, 88))


def coin(d, cx, cy, r=2, col=GOLD_L, edge=GOLD_D):
    d.ellipse([cx - r - 1, cy - r - 1, cx + r + 1, cy + r + 1], fill=edge)
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=col)


def big_coin(d, cx, cy, r=8, spin=0.0):
    """外圆内方大铜钱；spin 0..1 让方孔变窄一点。"""
    d.ellipse([cx - r - 1, cy - r - 1, cx + r + 1, cy + r + 1], fill=GOLD_D)
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(255, 206, 96))
    d.ellipse([cx - r + 2, cy - r + 2, cx + r - 2, cy + r - 2], outline=(214, 154, 60))
    hw = max(1, int(round((r - 2) * (1 - 0.6 * spin))))
    rect(d, cx - 2, cy - max(2, hw), cx + 2, cy + max(2, hw), (110, 78, 40))
    rect(d, cx - r + 2, cy - r + 2, cx - r + 4, cy - r + 4, (255, 240, 190))


def check(d, cx, cy, u=1.0, col=(255, 255, 255), sz=6, w=2):
    if u > 0.3:
        d.line([(cx - sz, cy - sz * 0.1), (cx - sz * 0.25, cy + sz * 0.65)], fill=col, width=w)
    if u > 0.65:
        d.line([(cx - sz * 0.25, cy + sz * 0.65), (cx + sz, cy - sz * 0.85)], fill=col, width=w)


def cross(d, cx, cy, r=6, col=(226, 80, 60), w=3):
    d.line([(cx - r, cy - r), (cx + r, cy + r)], fill=col, width=w)
    d.line([(cx - r, cy + r), (cx + r, cy - r)], fill=col, width=w)


def puff(d, cx, cy, k, col=(210, 190, 150), n=6, rad=10):
    if not (0 <= k < 1):
        return
    rng = random.Random(17)
    for i in range(n):
        a = rng.uniform(-math.pi, math.pi)
        r = rad * 0.4 + rad * 0.9 * eout(k)
        x = cx + math.cos(a) * r
        y = cy + math.sin(a) * r * 0.5
        c = lerp(col, (40, 54, 70), k)
        d.point((int(x), int(y)), fill=c)


def stamp_mark(d, cx, cy, u, text_col=(214, 66, 48), r=9, w=2):
    """盖章：圆环 + 中心点（u: 0..1 砸下后出现，<0.6 时可见印章下落）。"""
    if u <= 0:
        return
    k = eout(u)
    if u < 1.0:
        sy = -20 * (1 - k)
        rect(d, cx - 5, cy - 9 + sy, cx + 5, cy - 4 + sy, (120, 84, 50))
        rect(d, cx - 3, cy - 19 + sy, cx + 3, cy - 9 + sy, (150, 110, 66))
        rect(d, cx - 7, cy - 5 + sy, cx + 7, cy - 1 + sy, (196, 64, 48))
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=text_col, width=w)
    rect(d, cx - 2, cy - 2, cx + 2, cy + 2, text_col)


def arrow(d, x0, y0, x1, y1, col=GREEN, w=3, head=6, u=1.0):
    """从 (x0,y0) 到 (x1,y1) 画箭头，u 控制伸出的比例。"""
    u = clamp(u)
    if u <= 0:
        return
    xa, ya = ls(x0, x1, u), ls(y0, y1, u)
    d.line([(x0, y0), (xa, ya)], fill=col, width=w)
    ang = math.atan2(y1 - y0, x1 - x0)
    for s in (2.5, -2.5):
        d.line([(xa, ya), (xa - head * math.cos(ang + s * 0.25), ya - head * math.sin(ang + s * 0.25))],
               fill=col, width=w)


def signpost(d, px, y, w, h, rise_u=1.0, lean=0.0, base=(128, 78, 40), edge=(70, 40, 20),
             hi=(184, 124, 64), dim=0.0, lit=0.0, lamp_on=False, lamp_col=GOLD_L, ground=215):
    """立式木牌（带灯）。rise_u 0→1 从地下升上来；返回牌面 box (x0,y0,x1,y1)。"""
    if rise_u <= 0:
        return None
    dy = (1 - eout(rise_u)) * 64
    bx = px + lean
    yy = y + dy
    if dim > 0:
        base = lerp(base, (26, 32, 44), dim)
        hi = lerp(hi, (44, 52, 64), dim)
    if lit > 0:
        base = lerp(base, (196, 140, 66), lit * 0.5)
        hi = lerp(hi, (255, 220, 140), lit * 0.7)
    d.polygon([(px - 3, ground), (px + 3, ground), (bx + 3, yy + h), (bx - 3, yy + h)], fill=(66, 46, 28))
    d.line([(bx - 1, yy + h), (bx - 1, ground - 6)], fill=(104, 74, 44))
    rect(d, px - 9, ground - 4, px + 9, ground + 1, (58, 46, 36))
    x0, x1 = bx - w // 2, bx + w // 2
    wood_board(d, x0, yy, x1, yy + h, base=base, edge=edge, hi=hi)
    lamp(d, bx, yy - 5, lamp_on, col=lamp_col, r=4)
    return (x0, yy, x1, yy + h, bx)


def person_small(d, x, yb, t, seed=0.0, coat=(64, 96, 128), hair=(196, 186, 166), walk=True,
                 kind="parent", scale=1.0, hand=None):
    """站/走的小人，脚在 yb。hand='raise' 时可举牌/举手。"""
    step = 0
    if walk:
        step = int(round(math.sin(t * 5.6 + seed) * 1.2))
    bob = 1 if (walk and math.sin(t * 11.2 + seed) > 0.6) else 0
    x = int(x)
    yb = int(yb)
    h = 22
    y0 = yb - h - bob
    d.rectangle([x - 6, yb, x + 6, yb + 1], fill=(8, 14, 22))
    c_leg = (34, 42, 54)
    d.rectangle([x - 4 + step, y0 + 16, x - 2 + step, yb - 1], fill=c_leg)
    d.rectangle([x + 2 - step, y0 + 16, x + 4 - step, yb - 1], fill=c_leg)
    d.rectangle([x - 5 + step, yb - 2, x - 1 + step, yb], fill=(16, 20, 28))
    d.rectangle([x + 1 - step, yb - 2, x + 5 - step, yb], fill=(16, 20, 28))
    d.rectangle([x - 6, y0 + 8, x + 6, y0 + 17], fill=coat)
    d.rectangle([x - 5, y0 + 7, x + 5, y0 + 9], fill=lerp(coat, (255, 255, 255), 0.18))
    d.line([(x, y0 + 9), (x, y0 + 17)], fill=lerp(coat, (0, 0, 0), 0.3))
    sw = int(round(math.sin(t * 5.6 + seed) * 1.5)) if walk else 0
    d.rectangle([x - 8, y0 + 9, x - 6, y0 + 15 + sw], fill=lerp(coat, (0, 0, 0), 0.12))
    d.rectangle([x + 6, y0 + 9, x + 8, y0 + 15 - sw], fill=lerp(coat, (0, 0, 0), 0.12))
    if hand == "raise":
        d.line([(x + 6, y0 + 10), (x + 11, y0 + 2)], fill=lerp(coat, (0, 0, 0), 0.12), width=3)
        rect(d, x + 5, y0 + 14, x + 9, y0 + 18, SKIN)
    elif hand == "knock":
        d.line([(x - 6, y0 + 10), (x - 12, y0 + 3)], fill=lerp(coat, (0, 0, 0), 0.12), width=3)
        rect(d, x - 9, y0 + 15, x - 5, y0 + 19, SKIN)
    d.rectangle([x - 4, y0 + 1, x + 4, y0 + 7], fill=SKIN)
    d.rectangle([x - 5, y0 + 2, x - 4, y0 + 5], fill=SKIN_D)
    d.rectangle([x + 4, y0 + 2, x + 5, y0 + 5], fill=SKIN_D)
    d.rectangle([x - 5, y0, x + 5, y0 + 2], fill=hair)
    d.rectangle([x - 5, y0 + 1, x - 4, y0 + 5], fill=hair)
    d.rectangle([x + 4, y0 + 1, x + 5, y0 + 5], fill=hair)
    if kind == "mom":
        d.rectangle([x - 2, y0 - 2, x + 2, y0], fill=hair)
    if kind == "staff":
        d.rectangle([x - 5, y0 - 1, x + 5, y0 + 1], fill=(240, 240, 234))
        d.rectangle([x - 1, y0 - 2, x + 1, y0], fill=(240, 240, 234))
        d.rectangle([x - 6, y0 + 8, x + 6, y0 + 18], fill=(236, 236, 228))
        d.line([(x, y0 + 9), (x, y0 + 18)], fill=(180, 186, 190))
    d.point((x - 2, y0 + 4), fill=(28, 24, 24))
    d.point((x + 2, y0 + 4), fill=(28, 24, 24))
    if kind == "parent" and abs(seed) % 3 < 1:
        d.line([(x + 9, y0 + 10), (x + 10, yb)], fill=(120, 92, 60))


def bust_mom(d, ox, oy, t=0.0):
    """聚光灯下的妈妈半身像（红毛衣、白发髻、捧手机）。"""
    d.rectangle([ox - 34, oy + 58, ox + 34, oy + 96], fill=(186, 62, 48))
    d.rectangle([ox - 38, oy + 64, ox + 38, oy + 96], fill=(186, 62, 48))
    d.rectangle([ox - 30, oy + 52, ox + 30, oy + 60], fill=(206, 82, 62))
    d.rectangle([ox - 30, oy + 52, ox + 30, oy + 55], fill=(230, 110, 84))
    d.rectangle([ox - 38, oy + 86, ox + 38, oy + 96], fill=(138, 40, 30))
    d.polygon([(ox - 10, oy + 62), (ox, oy + 74), (ox + 10, oy + 62), (ox + 10, oy + 70), (ox, oy + 82),
               (ox - 10, oy + 70)], fill=(138, 40, 30))
    d.rectangle([ox - 9, oy + 42, ox + 9, oy + 56], fill=SKIN_D)
    d.rectangle([ox - 21, oy + 8, ox + 21, oy + 46], fill=SKIN)
    d.rectangle([ox - 24, oy + 20, ox - 21, oy + 38], fill=SKIN)
    d.rectangle([ox + 21, oy + 20, ox + 24, oy + 38], fill=SKIN_D)
    d.rectangle([ox - 18, oy + 8, ox + 18, oy + 13], fill=SKIN)
    HW, HD = (226, 212, 184), (176, 160, 132)
    d.rectangle([ox - 24, oy + 2, ox + 24, oy + 18], fill=HW)
    d.rectangle([ox - 26, oy + 8, ox - 20, oy + 40], fill=HW)
    d.rectangle([ox + 20, oy + 8, ox + 26, oy + 40], fill=HD)
    d.rectangle([ox - 24, oy + 2, ox + 24, oy + 5], fill=HD)
    d.rectangle([ox - 18, oy + 14, ox + 18, oy + 20], fill=HW)
    d.rectangle([ox - 18, oy + 20, ox - 10, oy + 24], fill=HW)
    d.rectangle([ox + 10, oy + 20, ox + 18, oy + 24], fill=HD)
    d.rectangle([ox - 3, oy + 18, ox + 3, oy + 22], fill=HD)
    d.ellipse([ox - 10, oy - 10, ox + 10, oy + 8], fill=HW)
    d.rectangle([ox - 8, oy - 8, ox + 6, oy - 4], fill=HD)
    d.rectangle([ox - 4, oy - 10, ox + 6, oy - 8], fill=HW)
    d.rectangle([ox - 16, oy + 27, ox - 6, oy + 28], fill=(150, 136, 112))
    d.rectangle([ox + 6, oy + 27, ox + 16, oy + 28], fill=(150, 136, 112))
    d.rectangle([ox - 14, oy + 30, ox - 8, oy + 35], fill=(30, 26, 26))
    d.rectangle([ox + 8, oy + 30, ox + 14, oy + 35], fill=(30, 26, 26))
    d.point((ox - 13, oy + 31), fill=WHITE)
    d.point((ox + 9, oy + 31), fill=WHITE)
    d.line([(ox - 14, oy + 37), (ox - 8, oy + 37)], fill=(214, 164, 130))
    d.line([(ox + 8, oy + 37), (ox + 14, oy + 37)], fill=(214, 164, 130))
    d.rectangle([ox - 20, oy + 36, ox - 15, oy + 39], fill=(232, 152, 132))
    d.rectangle([ox + 15, oy + 36, ox + 20, oy + 39], fill=(232, 152, 132))
    d.rectangle([ox - 1, oy + 36, ox + 1, oy + 40], fill=SKIN_D)
    d.line([(ox - 5, oy + 43), (ox + 5, oy + 43)], fill=(150, 84, 70))
    d.point((ox - 6, oy + 42), fill=(150, 84, 70))
    d.point((ox + 6, oy + 42), fill=(150, 84, 70))
    d.line([(ox - 26, oy + 10), (ox - 26, oy + 40)], fill=WARM_L)
    d.line([(ox - 38, oy + 64), (ox - 38, oy + 88)], fill=WARM_L)
    d.line([(ox - 24, oy + 2), (ox + 2, oy + 2)], fill=WARM_L)
    px, py = ox + 6, oy + 60
    d.rectangle([px - 2, py - 2, px + 18, py + 26], fill=(16, 22, 30))
    d.rectangle([px, py, px + 16, py + 22], fill=(255, 196, 112))
    d.rectangle([px, py, px + 16, py + 4], fill=(255, 226, 164))
    d.rectangle([px + 3, py + 6, px + 13, py + 15], fill=(192, 62, 48))
    d.rectangle([px + 2, py + 17, px + 14, py + 18], fill=(150, 96, 54))
    d.rectangle([px + 2, py + 20, px + 10, py + 21], fill=(150, 96, 54))
    d.rectangle([px - 4, py + 18, px + 4, py + 26], fill=SKIN)
    d.rectangle([px + 12, py + 18, px + 20, py + 26], fill=SKIN_D)


def tile_icon(d, cx, cy, kind):
    """落槽牌上的小图标：med（医保）/ shield（医疗险）/ band（意外险）。"""
    if kind == "med":
        d.ellipse([cx - 12, cy - 12, cx + 12, cy + 12], fill=(250, 244, 226))
        d.ellipse([cx - 12, cy - 12, cx + 12, cy + 12], outline=(150, 104, 40), width=2)
        rect(d, cx - 2, cy - 8, cx + 2, cy + 8, (206, 64, 48))
        rect(d, cx - 8, cy - 2, cx + 8, cy + 2, (206, 64, 48))
    elif kind == "shield":
        d.polygon([(cx - 11, cy - 10), (cx + 11, cy - 10), (cx + 11, cy + 2), (cx, cy + 13), (cx - 11, cy + 2)],
                  fill=(234, 248, 238))
        d.line([(cx - 11, cy - 10), (cx + 11, cy - 10), (cx + 11, cy + 2), (cx, cy + 13), (cx - 11, cy + 2),
                (cx - 11, cy - 10)], fill=(28, 88, 66), width=2)
        rect(d, cx - 2, cy - 7, cx + 2, cy + 6, (70, 150, 106))
        rect(d, cx - 6, cy - 3, cx + 6, cy + 1, (70, 150, 106))
    else:
        rect(d, cx - 12, cy - 4, cx + 12, cy + 4, (240, 226, 190))
        rect(d, cx - 4, cy - 12, cx + 4, cy + 12, (240, 226, 190))
        rect(d, cx - 4, cy - 4, cx + 4, cy + 4, (214, 192, 146))
        for k in (-8, 0, 8):
            rect(d, cx + k - 1, cy - 1, cx + k, cy, (176, 146, 100))
            rect(d, cx - 1, cy + k - 1, cx, cy + k, (176, 150, 104))


def mini_window(d, x, y, w, h, kind, open_u, t):
    """三扇小窗：clinic 门诊 / ward 住院 / pharm 药店购药，卷帘拉开露出内景。"""
    rect(d, x - 4, y - 6, x + w + 4, y + h + 4, (10, 16, 24))
    d.rectangle([x - 4, y - 6, x + w + 4, y + h + 4], outline=(62, 84, 106))
    cx = x + w // 2
    if kind == "clinic":
        rect(d, x, y, x + w, y + h, (244, 230, 196))
        rect(d, x, y + h - 11, x + w, y + h, (176, 150, 112))
        rect(d, x + 6, y + 12, x + 16, y + 15, (204, 64, 48))
        rect(d, x + 9, y + 9, x + 13, y + 18, (204, 64, 48))
        rect(d, cx - 6, y + 16, cx + 6, y + 21, (240, 242, 236))
        rect(d, cx - 5, y + 21, cx + 5, y + 31, SKIN)
        d.line([(cx, y + 31), (cx, y + 40)], fill=(70, 84, 96))
        rect(d, cx - 9, y + 31, cx + 9, y + h - 9, (238, 240, 234))
        rect(d, x + 3, y + h - 18, x + w - 3, y + h - 10, (150, 110, 66))
        rect(d, x + 7, y + h - 24, x + 15, y + h - 18, (246, 244, 236))
    elif kind == "ward":
        rect(d, x, y, x + w, y + h, (226, 234, 238))
        rect(d, x, y + h - 10, x + w, y + h, (150, 162, 174))
        rect(d, x + 4, y + h - 24, x + w - 6, y + h - 8, (140, 100, 60))
        rect(d, x + 6, y + h - 28, x + w - 8, y + h - 18, (246, 248, 250))
        rect(d, x + 7, y + h - 28, x + 16, y + h - 21, (255, 255, 255))
        rect(d, x + 17, y + h - 30, x + 25, y + h - 22, SKIN)
        rect(d, x + 17, y + h - 31, x + 25, y + h - 28, (232, 226, 214))
        rect(d, x + 25, y + h - 26, x + w - 10, y + h - 16, (70, 142, 152))
        d.line([(x + w - 6, y + 8), (x + w - 6, y + h - 12)], fill=(130, 144, 158))
        rect(d, x + w - 11, y + 10, x + w - 3, y + 20, (206, 226, 236))
        rect(d, x + w - 11, y + 15, x + w - 3, y + 20, (140, 196, 216))
    else:
        rect(d, x, y, x + w, y + h, (242, 228, 190))
        rect(d, x + w - 20, y + 12, x + w - 8, y + 15, (60, 170, 110))
        rect(d, x + w - 16, y + 8, x + w - 12, y + 19, (60, 170, 110))
        for sy in (y + 22, y + 34):
            rect(d, x + 3, sy, x + w - 22, sy + 8, (150, 100, 60))
            rng = [(206, 70, 56), (70, 150, 180), (220, 180, 80), (110, 170, 110), (238, 238, 228)]
            for j in range(5):
                gx = x + 5 + j * 3
                rect(d, gx, sy + 2, gx + 2, sy + 6, rng[j])
        rect(d, x + 2, y + h - 14, x + w - 2, y + h - 8, (150, 104, 64))
        rect(d, x + 2, y + h - 14, x + w - 2, y + h - 12, (196, 150, 98))
        rect(d, x + 8, y + h - 20, x + 16, y + h - 14, (240, 232, 214))
    closed = h * (1 - clamp(open_u))
    if closed > 0.5:
        rect(d, x, y, x + w, y + closed, (62, 46, 32))
        for yy in range(int(y + 1), max(int(y + 1), int(y + closed) - 1), 6):
            rect(d, x, yy, x + w, yy + 2, (86, 66, 46))
            d.line([(x, yy + 3), (x + w, yy + 3)], fill=(38, 26, 16))
        rect(d, x - 2, y + closed - 3, x + w + 2, y + closed + 2, (120, 90, 56))
        d.line([(x - 2, y + closed - 3), (x + w + 2, y + closed - 3)], fill=(176, 136, 84))
    rect(d, x - 5, y + h + 4, x + w + 5, y + h + 7, STONE_L)
    d.line([(x - 5, y + h + 8), (x + w + 5, y + h + 8)], fill=(12, 18, 26))


def storefront(d, t, x0, x1, yt, awning=RED, lit=True, goods="pills", yb=208):
    """临街亮灯小铺（招牌字由调用方写 T_ 到 (x0+x1)/2, yt-3）。"""
    brick(d, x0, yt, x1, yb, seed=x0)
    d.polygon([(x0 - 5, yt + 10), (x1 + 5, yt + 10), (x1 + 1, yt + 22), (x0 - 1, yt + 22)], fill=awning)
    for k in range(0, x1 - x0, 14):
        d.polygon([(x0 + k, yt + 10), (x0 + k + 6, yt + 10), (x0 + k + 5, yt + 22), (x0 + k + 1, yt + 22)],
                  fill=lerp(awning, WHITE, 0.45))
    d.line([(x0 - 5, yt + 10), (x1 + 5, yt + 10)], fill=GOLD)
    d.rectangle([x0 + 8, yt - 12, x1 - 8, yt + 6], fill=NAVY)
    d.rectangle([x0 + 8, yt - 12, x1 - 8, yt + 6], outline=GOLD, width=2)
    wx0, wx1 = x0 + 8, x1 - 8
    d.rectangle([wx0 - 2, yt + 28, wx1 + 2, yb + 2], fill=(12, 18, 26))
    if lit:
        c0 = lerp((224, 140, 60), (255, 206, 126), 0.5 + 0.5 * math.sin(t * 2.0 + x0))
        d.rectangle([wx0, yt + 30, wx1, yb], fill=c0)
        d.rectangle([wx0 + 4, yt + 36, wx1 - 4, yb - 4], fill=lerp(c0, (255, 246, 214), 0.5))
        for sy in (yb - 26, yb - 14):
            d.line([(wx0 + 4, sy), (wx1 - 4, sy)], fill=(150, 96, 54))
        rng = random.Random(x0)
        for k in range(5):
            gx = wx0 + 8 + k * max(1, ((wx1 - wx0 - 16) // 5))
            c = [(70, 150, 130), (190, 70, 60), (220, 180, 80), (80, 110, 160)][k % 4]
            d.rectangle([gx, yb - 32, gx + 5, yb - 26], fill=c)
            d.rectangle([gx + 1, yb - 20, gx + 6, yb - 14], fill=(c[0] // 2, c[1] // 2, c[2] // 2))
    else:
        d.rectangle([wx0, yt + 30, wx1, yb], fill=(16, 26, 38))
    dx = (x0 + x1) // 2
    d.rectangle([dx - 9, yt + 34, dx + 9, yb], fill=(12, 18, 26))
    d.rectangle([dx - 7, yt + 36, dx + 7, yb], fill=(255, 214, 140) if lit else (24, 34, 48))
    d.rectangle([dx + 2, yt + 60, dx + 4, yt + 64], fill=GOLD_D)
    return dx


# ---------------- 棋盘格擦除（1080p 层） ----------------
_WIPE_CACHE = {}


def make_checker_wipe(cell=24):
    """返回 checker_wipe(A, B, u)；A/B 为 1920×1080 PIL 图，u∈[0,1]。"""
    if cell in _WIPE_CACHE:
        return _WIPE_CACHE[cell]
    rows = np.arange(H) // cell
    cols = np.arange(W) // cell
    par = ((rows[:, None] + cols[None, :]) % 2).astype(np.float32)
    rowf = (rows[:, None] / (H // cell)).astype(np.float32)
    colf = (cols[None, :] / (W // cell)).astype(np.float32)
    th = (rowf * 0.55 + colf * 0.15 + par * 0.30).astype(np.float32)

    def wipe(A, B, u):
        a = np.asarray(A)
        b = np.asarray(B)
        m = (th < u)[:, :, None]
        return Image.fromarray(np.where(m, b, a), "RGB")

    _WIPE_CACHE[cell] = wipe
    return wipe


# =====================================================================
#  v5 增补：人物反应气泡 / 动作叠加 / 第二拍闪星 / 景别硬切特写
# =====================================================================
_GLYPH = {
    "!": ["00100", "00100", "00100", "00100", "00000", "00100"],
    "?": ["01110", "10001", "00010", "00100", "00000", "00100"],
    "x": ["10001", "01010", "00100", "01010", "10001"],
    "...": ["00000", "00000", "00000", "10101", "00000"],
}
_REACT_STYLE = {  # kind: (气泡底, 边, 字色)
    "!": ((255, 214, 110), (120, 76, 20), (60, 34, 10)),
    "?": ((120, 208, 240), (26, 70, 96), (12, 40, 60)),
    "x": ((238, 96, 78), (96, 24, 16), (255, 244, 236)),
    "...": ((206, 214, 226), (64, 76, 92), (34, 44, 58)),
}


def react_icon(d, cx, cy, u, kind="!", flip=False):
    """人物头顶反应气泡：u 0→1（弹出→停留→缩回）。cx,cy 为气泡中心（逻辑像素）。
    flip=True 时小尾巴朝右（人物在气泡右侧时用）。kind: "!" / "?" / "x" / "..."。"""
    u = clamp(u)
    if u <= 0.0 or u >= 1.0:
        return
    if u < 0.18:
        k = back(u / 0.18)
    elif u > 0.82:
        k = 1.0 - eout((u - 0.82) / 0.18)
    else:
        k = 1.0
    k = max(0.0, k)
    if k < 0.15:
        return
    w, h = 20, 20
    x0 = int(round(cx - w / 2))
    y0 = int(round(cy - h / 2 - (1 - k) * 6))
    bg, edge, fg = _REACT_STYLE.get(kind, _REACT_STYLE["!"])
    rect(d, x0 + 1, y0 + 1, x0 + w - 1, y0 + h - 1, edge)
    rect(d, x0 + 2, y0 + 2, x0 + w - 2, y0 + h - 2, bg)
    d.line([(x0 + 3, y0 + 3), (x0 + w - 4, y0 + 3)], fill=lerp(bg, (255, 255, 255), 0.45))
    tx = x0 + w - 6 if flip else x0 + 2
    if flip:
        d.polygon([(tx, y0 + h - 2), (tx + 4, y0 + h - 2), (tx + 5, y0 + h + 4)], fill=bg)
        d.line([(tx, y0 + h - 1), (tx + 5, y0 + h + 4)], fill=edge)
    else:
        d.polygon([(tx, y0 + h - 2), (tx + 4, y0 + h - 2), (tx - 1, y0 + h + 4)], fill=bg)
        d.line([(tx + 4, y0 + h - 1), (tx - 1, y0 + h + 4)], fill=edge)
    pat = _GLYPH.get(kind, _GLYPH["!"])
    cell = 2
    gw = len(pat[0]) * cell
    gh = len(pat) * cell
    gx = x0 + (w - gw) // 2
    gy = y0 + (h - gh) // 2
    for r, row in enumerate(pat):
        for c, ch in enumerate(row):
            if ch == "1":
                d.rectangle([gx + c * cell, gy + r * cell, gx + c * cell + cell - 1, gy + r * cell + cell - 1], fill=fg)


def person_react(d, x, yb, t, seed=0.0, coat=(92, 104, 128), hair=(214, 208, 190), walk=False,
                 kind="parent", t0=None, act="nod", dur=0.7):
    """带反应动作的小人（脚在 yb，比例同 person_small）：
    act: nod 点头 / shake 摇头 / jump 惊一下 / stepback 后退半步 / wave 抬手挥 /
         wallet 捂钱包 / point 抬手往右指 / brow 不动只留气泡
    返回 (x, y0_head_top) 便于在外面继续挂 react_icon 气泡。"""
    dx = dy = 0
    if t0 is not None:
        u = (t - t0) / dur
        if 0.0 <= u <= 1.0:
            if act == "nod":
                dy = int(round(2 * abs(math.sin(u * math.pi * 2))))
            elif act == "shake":
                dx = int(round(2.4 * math.sin(u * math.pi * 4)))
            elif act == "jump":
                dy = -int(round(8 * math.sin(u * math.pi)))
            elif act == "stepback":
                dx = -int(round(14 * eout(u)))
            elif act == "wave":
                dx = int(round(1.5 * math.sin(u * math.pi * 6)))
            elif act == "wallet":
                dy = int(round(abs(math.sin(u * math.pi * 2))))
            elif act == "point":
                dx = int(round(2 * math.sin(u * math.pi)))
        elif u > 1.0 and act == "stepback":
            dx = -14
    xi = int(round(x + dx))
    ybi = int(round(yb + dy))
    person_small(d, xi, ybi, t, seed=seed, coat=coat, hair=hair, walk=walk, kind=kind)
    y0 = ybi - 22
    if t0 is not None:
        u2 = (t - t0) / dur
        if 0.0 <= u2 <= 1.5:
            if act == "wave":
                sw = int(round(3 * math.sin((t - t0) * math.pi * 4)))
                a = eout(clamp((t - t0) / 0.12))
                if a > 0.2:
                    d.rectangle([xi + 8, y0 - 5, xi + 10, y0 + 7], fill=lerp(coat, (0, 0, 0), 0.12))
                    d.rectangle([xi + 8 + sw, y0 - 9, xi + 10 + sw, y0 - 5], fill=SKIN)
            elif act == "wallet":
                wx, wy = xi - 6, y0 + 10
                d.rectangle([wx, wy, wx + 12, wy + 8], fill=(126, 84, 46))
                d.rectangle([wx, wy, wx + 12, wy + 8], outline=(246, 198, 110))
                d.rectangle([wx + 5, wy + 3, wx + 7, wy + 5], fill=(255, 226, 150))
                d.rectangle([wx - 4, wy + 2, wx - 1, wy + 5], fill=SKIN)
                d.rectangle([wx + 13, wy + 2, wx + 16, wy + 5], fill=SKIN)
            elif act == "point":
                d.rectangle([xi + 7, y0 + 9, xi + 16, y0 + 11], fill=lerp(coat, (0, 0, 0), 0.12))
                d.rectangle([xi + 16, y0 + 9, xi + 18, y0 + 11], fill=SKIN)
    return xi, y0


def callout(d, x, y, u, text_col=(255, 244, 214)):
    """第二拍小闪星（落在道具上，不是字）：u 0→1 一次向外扩散的十字星。"""
    u = clamp(u)
    if u <= 0 or u >= 1:
        return
    r = int(round(3 + 9 * eout(u)))
    a = 1.0 - u
    col = lerp(text_col, (120, 110, 90), 1 - a)
    d.line([(x - r, y), (x - r // 3, y)], fill=col)
    d.line([(x + r // 3, y), (x + r, y)], fill=col)
    d.line([(x, y - r), (x, y - r // 3)], fill=col)
    d.line([(x, y + r // 3), (x, y + r)], fill=col)
    rect(d, x - 1, y - 1, x + 1, y + 1, col)


def punch_crop(img, texts, rect):
    """景别硬切：把 480×270 逻辑帧按 rect=(x0,y0,w,h) 裁出并放大回 480×270（2× 特写），
    文字元组（T_ 的 ×4 坐标/字号）同步换算放大；中心落出画外的字自动丢弃。
    一般在每帧 stage 输出后调用：无特写时传 rect=None 原样返回。
    注意：rect 用 240×135（=2× 放大）；切回全景 = 传 None。"""
    if rect is None:
        return img, texts
    x0, y0, w, h = rect
    out = img.crop((x0, y0, x0 + w, y0 + h)).resize((LW, LH), Image.NEAREST)
    kx = LW / float(w)
    ky = LH / float(h)
    nt = []
    for (x, y, s, size, fill, stroke, anchor, sf) in texts:
        if not s:
            continue
        lx = x / 4.0
        ly = y / 4.0
        nx = (lx - x0) * kx
        ny = (ly - y0) * ky
        if nx < 4 or nx > LW - 4 or ny < 4 or ny > LH - 4:
            continue
        nsize = int(round(size * kx / 2.0) * 2)
        nstroke = int(round(stroke * kx)) if stroke else 0
        nt.append((nx * 4, ny * 4, s, nsize, fill, nstroke, anchor, sf))
    return out, nt
