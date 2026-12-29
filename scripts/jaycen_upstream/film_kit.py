#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
film_kit.py — 王嘉恒 Jaycen 风格 · 纯代码像素科普片底座
（v1，自 ep01《保险公司拿你的钱去干什么了？》的 film.py + wjh_sample/sample.py 抽出；v2 2026-12-22 拆完王嘉恒四条后加知识装置/大字标注/cut/dissolve）

它管「所有跟这一集讲什么无关的东西」：
  画布 480×270 逻辑像素 + NEAREST ×4 → 1920×1080（叠加层大字标注/字幕/章节条/名片在 1080p 直画）
  调色板 / 缓动 / 逻辑画布原语（面板、吊牌、金币流、管道、飘尘、迷你图标…）
  图标库（银行/债券/股票/基金/房子/保险柜/齿轮/法条书/门店/信封/喇叭/单据…）
  夜市 A 壳（街景、灯笼、绿罩吊灯、主角侧脸、黑团、翻牌棚、保费箱、保单卷轴、金条摞）
  v2 知识装置（弹窗卡 popup_card / A-B 选项 choice_ab / 解锁匾额 layer_plaque / 锁卡保险柜 lock_vault /
    隐藏规则翻牌 rule_reveal / 快进 chip fast_forward_chip / 日历 timeline_calendar / 三问卡 question_cards /
    清单 hud_checklist / 红章 stamp / 群演 draw_crowd）+ 1080p 大字标注 draw_big_label / draw_labels
  转场五式（横推 push / 上下推 vpush / 棋盘格 checker / 硬切 cut / 叠化 dissolve）
  cue 读取（C(i)/CUE_END/CUES/章节切换时刻）、Episode 渲染与 CLI（still / preview / render / contact）

每一集只写自己的 film.py：
  script_data.py          口播分句 LINES / CHAPS
  film.py                 本集的所有 stage_xxx(t) + 切点 + 接线（见模板）
  out/cues_times.json     align_cues.py 输出的每句起止

硬规则（鹿哥口径，别在片子里违反）：
  · 左上角名片常驻本名「林文韬 · 保险经纪」+ 执业证号（合规展示，不改林见鹿）；
    口播自我介绍 / 片尾落版用「林见鹿」。右上角不画栏目角标（draw_logo 保留但默认不调用）。
  · 镜头固定死：不做整屏位移 / 呼吸漂移，只做物件动作；常驻微动靠 dust / 火焰 / 滚数等附着物。
  · 1080p 直画（字幕 / 章节条 / 名片在 1080p 画布上画，逻辑画布只画场景）。
  · 禁 alive.sweep 柔光扫框。

依赖：Python3 + Pillow + numpy + ffmpeg；字体 Zpix.ttf 放 film_kit.py 同级 fonts/（或设环境变量 FILM_KIT_FONT）。
"""
import os
import sys
import math
import random
import json
import subprocess
from dataclasses import dataclass
from types import SimpleNamespace

from PIL import Image, ImageDraw, ImageFont
import numpy as np

# =====================================================================
#  0. 画布 / 字体
# =====================================================================
LW, LH, SCALE = 480, 270, 4
W, H = LW * SCALE, LH * SCALE
FPS = 30
ZM = 4  # 逻辑 → 1080p 倍率


def _find_font():
    env = os.environ.get("FILM_KIT_FONT")
    cands = [env] if env else []
    cands += [
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts", "Zpix.ttf"),
        os.path.join(os.getcwd(), "fonts", "Zpix.ttf"),
    ]
    for c in cands:
        if c and os.path.exists(c):
            return c
    raise FileNotFoundError("Zpix.ttf 没找到：放到 film_kit.py 同级 fonts/ 下，或设 FILM_KIT_FONT 指向它")


FONT = _find_font()
_fonts = {}


def F(sz):
    if sz not in _fonts:
        _fonts[sz] = ImageFont.truetype(FONT, sz)
    return _fonts[sz]


def tw(d, text, size=12):
    return d.textlength(text, font=F(size))


# ---------- 调色板 ----------
INK = "#0b0e14"
GOLD = "#ffd23e"
GOLD_D = "#b08a3a"
GOLD_L = "#fff3b0"
CREAM = "#f6f1e6"
CREAM_D = "#cfc6b2"
RED = "#d4553e"
RED_D = "#8f2c1e"
TEAL = "#59c2d6"
WOOD_D = "#3a2616"
WOOD = "#6b4526"
WOOD_L = "#9a6a3c"


# =====================================================================
#  1. 缓动 / 颜色 / 小工具（逻辑画布 480×270）
# =====================================================================
def clamp(x, a=0.0, b=1.0):
    return a if x < a else (b if x > b else x)


def eout(u):
    u = clamp(u)
    return 1 - (1 - u) ** 3


def eio(u):
    u = clamp(u)
    return u * u * (3 - 2 * u)


def lerp(a, b, u):
    return a + (b - a) * u


def _rgb(c):
    if isinstance(c, str):
        c = c.lstrip("#")
        return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16))
    return tuple(c)


def mix(c1, c2, u):
    """两个 #rrggbb / tuple 颜色按 u 混合"""
    a = _rgb(c1)
    b = _rgb(c2)
    return tuple(int(round(a[k] + (b[k] - a[k]) * u)) for k in range(3))


def pop(t, t0, dur=0.22):
    """弹出进度 0..1（带一点回弹）"""
    if t < t0:
        return 0.0
    u = clamp((t - t0) / dur)
    return 1 - (1 - u) ** 3


def flash(t, t0, dur=0.16):
    return 0 <= (t - t0) < dur


def roll_value(u, target, fmt="{:.1f}"):
    """滚动数字：u 0..1 → 0..target"""
    v = target * eout(u)
    return fmt.format(v)


# =====================================================================
#  2. 逻辑画布绘制原语
# =====================================================================
def P(d, xy, text, size=12, fill="#ffffff", anchor="la", stroke=0, stroke_fill=None):
    """逻辑画布像素字（size 取 12/24/36 最脆）"""
    d.text(xy, text, font=F(size), fill=fill, anchor=anchor,
           stroke_width=stroke, stroke_fill=stroke_fill)


def panel(d, x0, y0, x1, y1, fill="#101722", border="#f0c25c", hi="#fff0c0", cut=2):
    """切角面板：深色底 + 1px 金边 + 顶部高光"""
    d.rectangle([x0 + cut, y0, x1 - cut, y1], fill=border)
    d.rectangle([x0, y0 + cut, x1, y1 - cut], fill=border)
    d.rectangle([x0 + cut, y0 + 1, x1 - cut, y1 - 1], fill=fill)
    d.rectangle([x0 + 1, y0 + cut, x1 - 1, y1 - cut], fill=fill)
    if hi:
        d.line([(x0 + cut + 1, y0 + 1), (x1 - cut - 1, y0 + 1)], fill=hi)


def tag_plate(d, cx, cy, text, size=12, fill="#e2c98e", ink="#241a0e", pad=7, h=16, border="#1a140c"):
    """实心小吊牌（按文字宽度自适应），返回牌宽"""
    w = int(tw(d, text, size)) + pad * 2
    d.rectangle([cx - w // 2 - 1, cy - h // 2 - 1, cx + w // 2 + 1, cy + h // 2 + 1], fill=border)
    d.rectangle([cx - w // 2, cy - h // 2, cx + w // 2, cy + h // 2], fill=fill)
    d.line([(cx - w // 2 + 1, cy - h // 2 + 1), (cx + w // 2 - 1, cy - h // 2 + 1)], fill="#fff0c8")
    P(d, (cx, cy - 1), text, size, ink, anchor="mm")
    return w


def coin(d, cx, cy, r=3, c1=GOLD, c2=GOLD_D, c3=GOLD_L):
    cx, cy, r = int(round(cx)), int(round(cy)), int(r)
    if r <= 0:
        return
    d.ellipse([cx - r - 1, cy - r, cx + r + 1, cy + r], fill=c2)
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=c1)
    if r >= 2:
        d.point((cx - r + 1, cy - r + 1), fill=c3)
        d.point((cx - r + 1, cy - r + 2), fill=c3)
        if r >= 3:
            d.point((cx, cy), fill=c2)


def polyline_len(pts):
    return sum(math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]) for i in range(len(pts) - 1))


def along(pts, u):
    """折线上按弧长比例 u(0..1) 取点"""
    tot = polyline_len(pts)
    if tot <= 0:
        return pts[0]
    want = clamp(u) * tot
    acc = 0.0
    for i in range(len(pts) - 1):
        x0, y0 = pts[i]
        x1, y1 = pts[i + 1]
        seg = math.hypot(x1 - x0, y1 - y0)
        if acc + seg >= want:
            k = (want - acc) / seg if seg > 0 else 0
            return (x0 + (x1 - x0) * k, y0 + (y1 - y0) * k)
        acc += seg
    return pts[-1]


def flow_coins(d, pts, t, t0, t1, n=5, speed=95, r=3, gap=0.13):
    """在折线上流动的金币（t0..t1 之间，fade in/out 0.12s）"""
    if t < t0 - 0.05 or t > t1 + 0.05:
        return
    tot = polyline_len(pts)
    k = clamp((t - t0) / 0.14) * clamp((t1 - t) / 0.14)
    if k <= 0:
        return
    for i in range(n):
        u = ((t - t0) * speed / tot + i * gap * 6.5) % 1.0
        x, y = along(pts, u)
        if k > 0.5:
            coin(d, x, y, r)
        elif k > 0.2:
            coin(d, x, y, r - 1)


def pipe(d, pts, outer="#170f0a", mid="#5c7c94", hi="#8fb3c9", w=3):
    """带厚度的折线管道（外描边 + 中芯 + 高光）"""
    d.line(pts, fill=outer, width=w + 2, joint="curve")
    d.line(pts, fill=mid, width=w, joint="curve")
    d.line([(p[0] - 1, p[1] - 1) for p in pts], fill=hi, width=1)


def big_num(d, cx, cy, text, size=24, fill=GOLD, ink="#1a1206", stroke=1):
    """逻辑画布大数字（带 1px 深色描边，保证暗底可读）"""
    if stroke:
        for ox, oy in ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (1, 1), (1, -1), (-1, 1)):
            P(d, (cx + ox, cy + oy), text, size, ink, anchor="mm")
    P(d, (cx, cy), text, size, fill, anchor="mm")


def chk_mark(d, cx, cy, col="#7fe08a"):
    """绿色对勾 ✓（“各就各位”）"""
    d.line([(cx - 5, cy), (cx - 1, cy + 4)], fill=col, width=2)
    d.line([(cx - 1, cy + 4), (cx + 6, cy - 4)], fill=col, width=2)


def dust(d, t, n=28, seed=5, area=(10, 10, 470, 230), col="#ffe6a8", vmax=18, size=2):
    """常驻飘尘：附着在场景光里的微粒，缓慢漂移（只动尘点，不动镜头）"""
    rng = np.random.default_rng(seed)
    W_, H_ = area[2] - area[0], area[3] - area[1]
    x0 = rng.uniform(0, W_, n)
    y0 = rng.uniform(0, H_, n)
    vx = rng.uniform(-vmax, vmax, n)
    vy = rng.uniform(-vmax * 0.7, vmax * 0.7, n)
    ph = rng.uniform(0, 6.28, n)
    sz = rng.integers(1, size + 1, n)
    for i in range(n):
        x = area[0] + (x0[i] + vx[i] * t) % W_
        y = area[1] + (y0[i] + vy[i] * t) % H_
        b = 0.35 + 0.65 * (0.5 + 0.5 * math.sin(t * 2.1 + ph[i]))
        c = mix("#232830", col, b)
        d.rectangle([int(x), int(y), int(x) + int(sz[i]) - 1, int(y) + int(sz[i]) - 1], fill=c)


def mini_icon(d, cx, cy, fn, size=13, dim=False, bg=(12, 18, 28)):
    """把大图标画在 44×44 再 NEAREST 缩成 13px 小图标贴到 (cx,cy)（列表行用）"""
    tmp = Image.new("RGB", (44, 44), bg)
    td = ImageDraw.Draw(tmp)
    fn(td, 22, 22)
    small = tmp.resize((size, size), Image.NEAREST)
    if dim:
        a = np.asarray(small).astype(np.float32) * 0.42 + np.array([10, 14, 20], dtype=np.float32) * 0.58
        small = Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))
    d._image.paste(small, (int(cx - size // 2), int(cy - size // 2)))


# =====================================================================
#  3. 背景工具（暗角 / 冷光光柱）
# =====================================================================
def vignette(arr, k=0.42, floor=0.55):
    """四周压暗的浮点数组处理（arr 为 H×W×3 float32）"""
    yy, xx = np.mgrid[0:LH, 0:LW]
    d2 = ((xx - LW / 2) / (LW * 0.62)) ** 2 + ((yy - LH / 2) / (LH * 0.72)) ** 2
    v = np.clip(1.08 - k * d2, floor, 1.0)
    return arr * v[..., None]


def light_cone(arr, cx=266, slope=0.78, half0=66.0, y_max=222, fall_h=240.0,
               rgb=(110.0, 175.0, 220.0), strength=0.30):
    """从顶部落下的梯形冷光柱（石厅/监管室背景共用）"""
    yy, xx = np.mgrid[0:LH, 0:LW].astype(np.float32)
    half = half0 + yy * slope
    cone = (np.abs(xx - cx) < half) & (yy < y_max)
    fall = np.clip(1.0 - yy / fall_h, 0.0, 1.0)
    add = np.stack([rgb[0] * fall, rgb[1] * fall, rgb[2] * fall], axis=-1) * strength
    return np.where(cone[..., None], arr + add, arr)


# =====================================================================
#  4. 图标库（逻辑画布 12px 单位，中心在 (cx,cy)）
# =====================================================================
def icon_bank(d, cx, cy, col=TEAL, hi="#d8f4fb"):
    d.polygon([(cx - 15, cy - 7), (cx, cy - 17), (cx + 15, cy - 7)], fill=col)
    d.line([(cx - 16, cy - 6), (cx + 16, cy - 6)], fill=hi, width=2)
    for dx in (-10, -3, 4, 11):
        d.rectangle([cx + dx - 2, cy - 3, cx + dx + 2, cy + 6], fill=col)
    d.rectangle([cx - 15, cy + 7, cx + 15, cy + 11], fill=col)
    d.line([(cx - 14, cy + 11), (cx + 14, cy + 11)], fill=hi, width=1)


def icon_bond(d, cx, cy, col="#e2c98e"):
    d.rectangle([cx - 11, cy - 12, cx + 11, cy + 12], fill=col)
    d.rectangle([cx - 12, cy - 14, cx + 12, cy - 11], fill="#fff0c8")
    d.rectangle([cx - 12, cy + 11, cx + 12, cy + 14], fill="#c8a96a")
    for yy in (-5, 0, 5):
        d.line([(cx - 7, cy + yy), (cx + 7, cy + yy)], fill="#7a5c2a", width=1)


def icon_stock(d, cx, cy):
    for i, (dx, y0, y1, c) in enumerate([(-9, -2, 9, RED), (0, -9, 5, "#5fbf7a"), (9, -4, 11, RED)]):
        d.line([(cx + dx, cy + y0 - 3), (cx + dx, cy + y1 + 3)], fill="#c9d2dc", width=1)
        d.rectangle([cx + dx - 3, cy + y0, cx + dx + 3, cy + y1], fill=c)


def icon_fund(d, cx, cy):
    d.polygon([(cx - 12, cy - 2), (cx + 12, cy - 2), (cx + 8, cy + 11), (cx - 8, cy + 11)], fill="#e08a3c")
    d.arc([cx - 8, cy - 12, cx + 8, cy + 2], 180, 360, fill="#f3b46a", width=2)
    for dx in (-4, 2, 6):
        coin(d, cx + dx, cy + 3, 2, "#ffd76a", "#a8742a", "#fff1b8")


def icon_house(d, cx, cy):
    d.polygon([(cx - 15, cy - 2), (cx, cy - 15), (cx + 15, cy - 2)], fill="#5fbf7a")
    d.rectangle([cx - 11, cy - 2, cx + 11, cy + 12], fill="#4a8f66")
    d.rectangle([cx - 3, cy + 3, cx + 3, cy + 12], fill="#2a1c12")
    d.rectangle([cx + 5, cy + 1, cx + 9, cy + 5], fill="#ffe98a")
    d.line([(cx - 13, cy - 2), (cx + 13, cy - 2)], fill="#9fe0ae", width=1)


def icon_scroll_gear(d, cx, cy):
    d.rectangle([cx - 12, cy - 9, cx + 12, cy + 10], fill="#8d6cc0")
    d.rectangle([cx - 13, cy - 11, cx + 13, cy - 8], fill="#c8b3ea")
    d.rectangle([cx - 13, cy + 9, cx + 13, cy + 12], fill="#644a94")
    for yy in (-3, 2):
        d.line([(cx - 6, cy + yy), (cx + 6, cy + yy)], fill="#e7dcf7", width=1)
    # 齿轮
    d.ellipse([cx + 3, cy - 6, cx + 15, cy + 6], fill="#e2c98e")
    d.ellipse([cx + 7, cy - 2, cx + 11, cy + 2], fill="#3a2a48")


def icon_lawbook(d, cx, cy, col="#8f2c2c"):
    d.rectangle([cx - 12, cy - 13, cx + 12, cy + 13], fill=col)
    d.rectangle([cx - 14, cy - 14, cx - 9, cy + 14], fill="#b8463c")
    d.rectangle([cx - 7, cy - 10, cx + 10, cy - 6], fill="#e2c98e")
    P(d, (cx + 2, cy + 3), "法", 12, "#ffd98a", anchor="mm")
    d.line([(cx + 10, cy - 13), (cx + 10, cy + 13)], fill="#e2c98e", width=1)


def icon_shop(d, cx, cy):
    d.polygon([(cx - 11, cy - 11), (cx + 11, cy - 11), (cx + 13, cy - 5), (cx - 13, cy - 5)], fill=RED)
    d.rectangle([cx - 10, cy - 4, cx + 10, cy + 10], fill="#6b4526")
    d.rectangle([cx - 4, cy + 1, cx + 4, cy + 10], fill="#2a1c12")
    d.rectangle([cx - 9, cy - 3, cx - 2, cy - 1], fill="#ffe98a")
    d.rectangle([cx + 2, cy - 3, cx + 9, cy - 1], fill="#ffe98a")


def icon_envelope(d, cx, cy):
    d.rectangle([cx - 12, cy - 8, cx + 12, cy + 9], fill="#e2c98e")
    d.line([(cx - 12, cy - 8), (cx, cy + 1), (cx + 12, cy - 8)], fill="#8a6a3a", width=1)
    coin(d, cx, cy + 3, 3)


def icon_megaphone(d, cx, cy):
    d.polygon([(cx - 12, cy - 4), (cx + 6, cy - 11), (cx + 6, cy + 8), (cx - 12, cy + 2)], fill="#e08a3c")
    d.rectangle([cx - 13, cy - 4, cx - 9, cy + 2], fill="#a85c22")
    d.line([(cx + 6, cy - 11), (cx + 6, cy + 8)], fill="#ffd9a0", width=1)
    for dx, dy in ((11, -6), (13, 0), (11, 6)):
        d.point((cx + dx, cy + dy), fill="#ffd9a0")
        d.point((cx + dx + 1, cy + dy), fill="#ffd9a0")


def icon_receipt(d, cx, cy):
    d.rectangle([cx - 8, cy - 12, cx + 8, cy + 12], fill="#d9d0b8")
    for yy in (-6, -1, 4):
        d.line([(cx - 5, cy + yy), (cx + 5, cy + yy)], fill="#5a5245", width=1)
    d.rectangle([cx + 1, cy + 5, cx + 6, cy + 10], fill=RED)


def icon_gear(d, cx, cy, r=14, ang=0.0, col="#c9a24a", hub="#3a2a14"):
    pts = []
    for i in range(16):
        a = ang + i * math.pi / 8
        rr = r if i % 2 == 0 else r * 0.74
        pts.append((cx + math.cos(a) * rr, cy + math.sin(a) * rr))
    d.polygon(pts, fill=col)
    d.ellipse([cx - r * 0.38, cy - r * 0.38, cx + r * 0.38, cy + r * 0.38], fill=hub)


def icon_safe_mini(d, cx, cy, s=1.0):
    w = int(26 * s)
    h = int(28 * s)
    d.rectangle([cx - w // 2, cy - h // 2, cx + w // 2, cy + h // 2], fill="#2c3a4e")
    d.rectangle([cx - w // 2 + 2, cy - h // 2 + 2, cx + w // 2 - 2, cy + h // 2 - 2], outline="#7ea2c4")
    d.ellipse([cx - 4, cy - 4, cx + 4, cy + 4], outline="#ffd23e")


# =====================================================================
#  5. A 壳 · 夜市街景（逐像素复刻参考片 29s 定帧，480×270 全幅背景）
# =====================================================================
S2_BASE = None      # 静态底图（float32 H×W×3）
S2_GLOW = None      # 灯光图（float32 H×W，0..~1）
WARM = np.array([255, 226, 190], np.float32)

# 三盏绿罩吊灯：(中心x, 灯罩顶y, 亮条y)
LAMPS = [(108, 30, 43), (238, 30, 43), (368, 32, 45)]
# 灯笼串：(x, 顶y, 0=黄 1=橙红)
LANTERNS = [(3, 19, 0), (42, 22, 1), (81, 24, 0), (158, 27, 0), (197, 28, 1),
            (274, 28, 0), (313, 28, 0), (428, 22, 1), (467, 20, 0)]
# 星星（避开顶部章节条与灯笼）
STARS = [(51, 29), (78, 15), (120, 17), (141, 20), (172, 16), (258, 24),
         (330, 18), (402, 26), (414, 16), (20, 44), (70, 36), (264, 20),
         (378, 16), (458, 34), (90, 14), (200, 20)]


def wire_y(x):
    return 18.5 + 11.5 * math.sin(math.pi * clamp(x / LW))


def _add_gauss(g, cx, cy, rx, ry, amp):
    yy, xx = np.mgrid[0:LH, 0:LW].astype(np.float32)
    g += amp * np.exp(-(((xx - cx) / rx) ** 2 + ((yy - cy) / ry) ** 2))


def _scallops(d, x0, x1, y0, y1, w, c_light, c_dark, first_light=True):
    """竖条纹遮阳篷 + 半圆波浪垂边"""
    x = x0
    i = 0
    r = w // 2
    while x <= x1:
        c = c_light if ((i % 2 == 0) == first_light) else c_dark
        xa = x
        xb = min(x + w - 1, x1)
        d.rectangle([xa, y0, xb, y1], fill=c)
        d.pieslice([xa, y1 - r + 1, xb, y1 + r + 1], 0, 180, fill=c)
        x += w
        i += 1


def _fish_icon(d, x, y, col, bg):
    d.rectangle([x, y + 1, x + 5, y + 2], fill=col)
    d.rectangle([x + 1, y, x + 4, y], fill=col)
    d.rectangle([x + 1, y + 3, x + 4, y + 3], fill=col)
    d.rectangle([x + 6, y, x + 6, y + 3], fill=col)
    d.point((x + 1, y + 1), fill=bg)


def _hang_fish(d, x, y, col):
    d.line([(x + 2, y), (x + 2, y + 2)], fill=col)
    d.rectangle([x + 1, y + 2, x + 3, y + 9], fill=col)
    d.rectangle([x + 2, y + 10, x + 2, y + 12], fill=col)
    d.point((x, y + 4), fill=col)
    d.point((x + 4, y + 4), fill=col)


def _win(d, x0, y0, x1, y1, lit):
    d.rectangle([x0 - 1, y0 - 1, x1 + 1, y1 + 1], fill="#3a3430")
    if lit:
        d.rectangle([x0, y0, x1, y1], fill="#bd9f58")
        d.rectangle([x0, y0, x1, y0 + 1], fill="#c9aa60")
        d.line([((x0 + x1) // 2, y0), ((x0 + x1) // 2, y1)], fill="#6a4e1e")
        d.line([(x0, (y0 + y1) // 2), (x1, (y0 + y1) // 2)], fill="#6a4e1e")
        d.rectangle([x0, y0, x1, y0], fill="#c9aa60")
    else:
        d.rectangle([x0, y0, x1, y1], fill="#15141a")
        d.rectangle([x0, y0, x1, y0], fill="#241f26")


def draw_lantern(d, cx, top, kind, flick=1.0, small=False):
    """灯笼：kind 0 黄 / 1 橙红；flick 抖动亮度"""
    if small:
        w, h = 4, 4
    else:
        w, h = 6, 5
    x0 = cx - w // 2
    edge, body, core, tassel = (("#a8823c", "#f2c050", "#fff0b0", "#a88850") if kind == 0
                                else ("#a8583a", "#e87840", "#ffc080", "#9a6c48"))
    if flick < 0.5:
        body, core = ("#d0a050", "#f0d080") if kind == 0 else ("#c07a50", "#e09a68")
    d.rectangle([cx - 1, top - 1, cx, top - 1], fill=edge)
    d.rectangle([x0, top, x0 + w - 1, top + h - 1], fill=edge)
    d.rectangle([x0 + 1, top + 1, x0 + w - 2, top + h - 2], fill=body)
    d.rectangle([cx - 1, top + 1, cx, top + 2], fill=core)
    d.rectangle([cx - 1, top + h, cx, top + h + 1], fill=tassel)
    d.point((cx - 1, top + h + 2), fill=tassel)


def _draw_lamp(d, lxc, ltop, lbar, flick=1.0):
    """绿罩吊灯：吊杆 + 台阶钟形灯罩 + 灯下亮条（按参考片 29s 逐行量过）"""
    k = 1.0 if flick > 0.5 else 0.9

    def C(r, g, b):
        return (int(r * k), int(g * k), int(b * k))

    d.line([(lxc, int(wire_y(lxc))), (lxc, ltop - 1)], fill=C(44, 44, 56))
    d.point((lxc - 1, ltop - 1), fill=C(70, 70, 80))
    tiers = [(0, 1, C(128, 126, 104)),
             (1, 2, C(142, 146, 110)),
             (2, 3, C(156, 160, 116)),
             (3, 4, C(172, 174, 122)),
             (4, 6, C(190, 190, 140)),
             (6, 8, C(150, 150, 112))]
    for (r0, r1, col) in tiers:
        for y in range(ltop + r0, ltop + r1):
            t = (y - ltop)
            hw = 1 + t * 2 if t < 4 else (9 + (t - 4) * 2 if t < 6 else 10)
            if t == 0:
                hw = 1
            d.line([(lxc - hw, y), (lxc + hw + 1, y)], fill=col)
    d.rectangle([lxc - 4, lbar, lxc + 4, lbar + 1], fill=C(196, 186, 168))
    d.rectangle([lxc - 3, lbar, lxc + 3, lbar + 1], fill=C(255, 248, 238))
    d.point((lxc, lbar + 1), fill=C(238, 228, 212))


def _draw_fish_shop(d):
    """鱼铺（最左，x 0..76）"""
    d.rectangle([0, 53, 58, 68], fill="#1a191d")
    d.rectangle([58, 57, 76, 68], fill="#1a191d")
    d.line([(0, 53), (58, 53)], fill="#25242b")
    d.line([(58, 57), (76, 57)], fill="#25242b")
    d.rectangle([0, 66, 76, 68], fill="#111013")
    d.rectangle([18, 59, 40, 70], fill="#12141a")
    d.rectangle([19, 60, 39, 69], fill="#1c1e26")
    d.line([(19, 60), (39, 60)], fill="#282c38")
    _fish_icon(d, 24, 63, "#3e465c", "#1c1e26")
    _scallops(d, 0, 76, 70, 77, 7, "#212126", "#0d141d", True)
    d.rectangle([0, 78, 72, 124], fill="#16151b")
    d.rounded_rectangle([22, 83, 62, 106], radius=4, fill="#1c181c")
    for fx in (2, 10, 18):
        _hang_fish(d, fx, 81, "#212734")
    d.rounded_rectangle([26, 87, 59, 106], radius=5, fill="#241c1d")
    d.rounded_rectangle([30, 87, 55, 89], radius=2, fill="#2e2225")
    d.rectangle([53, 92, 59, 106], fill="#1c1517")
    d.rectangle([34, 98, 36, 102], fill="#0c0a0c")
    d.rectangle([44, 98, 46, 102], fill="#0c0a0c")
    d.rectangle([26, 104, 59, 106], fill="#191315")
    for bx in (10, 21, 46, 54):
        d.ellipse([bx, 102, bx + 6, 106], fill="#2e3442")
        d.line([(bx + 1, 102), (bx + 5, 102)], fill="#3c4454")
    d.rectangle([9, 106, 72, 110], fill="#1c1e24")
    d.rectangle([9, 111, 72, 117], fill="#141213")
    d.rectangle([0, 118, 72, 124], fill="#0d0e13")
    d.rectangle([72, 78, 76, 124], fill="#1a1415")
    d.line([(72, 78), (72, 124)], fill="#241c1c")
    draw_lantern(d, 76, 73, 1, 1.0, small=True)


def _draw_bakery(d):
    """面包房（x 92..196）"""
    d.rectangle([166, 40, 178, 56], fill="#161117")
    d.rectangle([165, 40, 179, 43], fill="#1e181f")
    d.rectangle([165, 43, 179, 44], fill="#0e0b10")
    d.polygon([(107, 52), (166, 52), (196, 67), (92, 67)], fill="#221a1b")
    d.polygon([(107, 52), (140, 52), (140, 67), (92, 67)], fill="#261d1e")
    d.polygon([(107, 52), (122, 52), (104, 67), (92, 67)], fill="#2a2021")
    d.line([(107, 52), (166, 52)], fill="#3a2c2a")
    d.rectangle([92, 67, 196, 70], fill="#19161a")
    d.line([(92, 67), (196, 67)], fill="#372d29")
    d.rectangle([133, 59, 159, 71], fill="#0f0e13")
    d.rectangle([134, 60, 158, 70], fill="#1c1a22")
    d.ellipse([140, 63, 152, 68], outline="#4a4654")
    d.point((144, 65), fill="#4a4654")
    d.point((148, 65), fill="#4a4654")
    _scallops(d, 91, 196, 70, 77, 7, "#322e2f", "#3a2020", True)
    d.rectangle([94, 78, 193, 125], fill="#1f1d20")
    d.rectangle([94, 78, 193, 82], fill="#262327")
    d.rectangle([94, 100, 193, 125], fill="#1b181c")
    d.rectangle([97, 78, 101, 125], fill="#231c19")
    d.line([(97, 78), (97, 125)], fill="#2e2420")
    d.rectangle([190, 78, 194, 121], fill="#231c19")
    d.rectangle([103, 80, 128, 124], fill="#1c1a1c")
    for sy in (84, 96, 108):
        d.rectangle([103, sy, 128, sy + 1], fill="#2a201c")
    d.rectangle([103, 80, 105, 124], fill="#2a201c")
    d.rectangle([126, 80, 128, 124], fill="#2a201c")
    for sy in (86, 98):
        for bx in (106, 112, 118, 123):
            d.rounded_rectangle([bx, sy + 1, bx + 4, sy + 5], radius=2, fill="#33281f")
            d.point((bx + 1, sy + 1), fill="#40332a")
    for jx in (106, 117):
        d.ellipse([jx, 115, jx + 7, 123], outline="#3a2e2a")
        d.rectangle([jx + 2, 112, jx + 4, 116], outline="#3a2e2a")
    d.line([(144, 78), (144, 84)], fill="#0c0c10")
    d.polygon([(139, 85), (148, 85), (153, 91), (156, 104), (156, 124), (130, 124), (130, 104), (134, 91)],
              fill="#33161b")
    d.ellipse([136, 84, 151, 95], fill="#3f1d23")
    d.rectangle([130, 104, 134, 124], fill="#2a1416")
    d.rectangle([126, 112, 158, 125], fill="#2e211a")
    d.line([(126, 112), (158, 112)], fill="#3c2c22")
    d.rectangle([127, 109, 146, 112], fill="#2c2019")
    d.rounded_rectangle([128, 104, 135, 109], radius=2, fill="#3a2c20")
    d.rounded_rectangle([137, 104, 144, 109], radius=2, fill="#3a2c20")
    d.point((130, 104), fill="#4a3828")
    d.point((139, 104), fill="#4a3828")
    d.rectangle([166, 78, 175, 95], fill="#1f191c")
    d.ellipse([158, 92, 182, 114], fill="#2c2226")
    d.rectangle([158, 103, 182, 112], fill="#2c2226")
    d.pieslice([165, 100, 177, 112], 180, 360, fill="#8a4a1e")
    d.rectangle([165, 104, 177, 110], fill="#8a4a1e")
    d.pieslice([166, 101, 176, 111], 180, 360, fill="#b0702e")
    d.rectangle([166, 105, 176, 109], fill="#b0702e")
    d.rectangle([168, 104, 174, 108], fill="#c88a40")
    d.rectangle([169, 108, 173, 109], fill="#e0a858")
    d.rectangle([160, 112, 180, 124], fill="#1f181b")
    d.line([(160, 112), (180, 112)], fill="#33282a")
    draw_lantern(d, 191, 74, 1, 1.0, small=True)


def _draw_2f(d):
    """两层小楼（x 207..273）"""
    d.rectangle([207, 60, 273, 64], fill="#2e2a27")
    d.line([(207, 60), (273, 60)], fill="#3a3531")
    d.rectangle([207, 64, 273, 65], fill="#141211")
    d.rectangle([213, 65, 268, 125], fill="#211e21")
    d.rectangle([213, 65, 268, 78], fill="#262224")
    d.rectangle([213, 65, 214, 125], fill="#151315")
    d.rectangle([267, 65, 268, 125], fill="#151315")
    d.line([(213, 90), (268, 90)], fill="#1a1719")
    d.line([(213, 110), (268, 110)], fill="#1a1719")
    for (x0, x1, y0, y1, lit) in [(222, 233, 76, 87, 0), (235, 246, 76, 87, 0), (251, 260, 76, 87, 1),
                                  (222, 232, 97, 107, 0), (237, 246, 97, 107, 1), (250, 260, 97, 107, 0)]:
        _win(d, x0, y0, x1, y1, lit)
    d.rectangle([235, 112, 246, 125], fill="#1a181a")
    d.line([(235, 112), (246, 112)], fill="#2c2826")
    d.point((243, 118), fill="#6a5a3a")


def _draw_smith_shop(d):
    """铁匠烤炉铺（x 284..388）"""
    d.polygon([(284, 70), (297, 55), (352, 55), (388, 69)], fill="#0d1017")
    d.line([(297, 55), (352, 55)], fill="#1a2030")
    d.rectangle([284, 69, 388, 72], fill="#0b0d14")
    d.line([(284, 69), (388, 69)], fill="#1c2233")
    d.rectangle([325, 59, 349, 71], fill="#0b0d13")
    d.rectangle([326, 60, 348, 70], fill="#151a24")
    d.rectangle([330, 64, 343, 65], fill="#3a4152")
    d.rectangle([338, 62, 343, 67], fill="#3a4152")
    d.rectangle([292, 72, 383, 125], fill="#141722")
    d.rectangle([288, 72, 292, 125], fill="#1d1917")
    d.rectangle([383, 72, 388, 125], fill="#1d1917")
    d.rectangle([295, 76, 329, 78], fill="#1c1f29")
    for hx in range(297, 329, 4):
        d.rectangle([hx, 79, hx + 1, 83], fill="#2a2f3c")
        d.rectangle([hx - 1, 84, hx + 2, 85], fill="#2a2f3c")
    d.rectangle([295, 86, 327, 86], fill="#181b24")
    d.rounded_rectangle([298, 87, 327, 106], radius=5, fill="#2b2c35")
    d.line([(301, 88), (322, 88)], fill="#3a3b46")
    d.rounded_rectangle([301, 100, 324, 106], radius=3, fill="#24252d")
    d.ellipse([309, 96, 322, 106], fill="#3a2326")
    d.rounded_rectangle([299, 104, 330, 124], radius=3, fill="#34201f")
    d.rectangle([318, 103, 337, 107], fill="#2d1c1c")
    d.rectangle([336, 106, 349, 107], fill="#1a1a20")
    d.rectangle([346, 102, 351, 111], fill="#26262e")
    d.rectangle([326, 104, 350, 107], fill="#282830")
    d.rectangle([350, 104, 353, 105], fill="#282830")
    d.rectangle([336, 108, 343, 113], fill="#222228")
    d.rectangle([329, 114, 350, 122], fill="#222228")
    d.rectangle([364, 72, 373, 82], fill="#1c1c22")
    d.polygon([(350, 80), (382, 80), (374, 97), (358, 97)], fill="#201f24")
    d.rectangle([356, 97, 376, 104], fill="#1c1c22")
    d.line([(358, 97), (374, 97)], fill="#14161c")
    d.rectangle([351, 105, 379, 111], fill="#141318")
    d.rectangle([352, 106, 378, 110], fill="#a23c18")
    d.rectangle([354, 108, 376, 109], fill="#c85a1e")
    for fx, fw, fh in ((358, 4, 2), (365, 5, 3), (372, 4, 2)):
        d.rectangle([fx, 106 - fh, fx + fw - 1, 106], fill="#ff8a30")
        d.rectangle([fx + 1, 106 - fh, fx + fw - 2, 106 - fh], fill="#ffb050")
    d.pieslice([356, 111, 373, 127], 180, 360, fill="#8a4a20")
    d.rectangle([356, 119, 373, 124], fill="#8a4a20")
    d.pieslice([358, 113, 371, 126], 180, 360, fill="#b87830")
    d.rectangle([358, 118, 371, 122], fill="#b87830")
    d.rectangle([360, 116, 369, 121], fill="#c88838")
    d.rectangle([361, 121, 368, 123], fill="#d8a048")
    draw_lantern(d, 385, 73, 0, 1.0, small=True)
    d.point((392, 121), fill="#c89a48")


def _draw_stall(d):
    """九十八收一百出摊（x 404..480）"""
    _scallops(d, 404, 480, 59, 67, 6, "#1f1f23", "#0d161c", True)
    d.line([(404, 59), (480, 59)], fill="#1a2228")
    d.rectangle([407, 68, 411, 125], fill="#1b1614")
    d.line([(407, 68), (407, 125)], fill="#28201c")
    d.rectangle([411, 72, 480, 102], fill="#131a26")
    d.rectangle([408, 78, 440, 87], fill="#0c1011")
    d.rectangle([409, 79, 439, 86], fill="#151a16")
    P(d, (411, 79), "九十八收", 8, "#586253")
    d.rectangle([465, 78, 480, 87], fill="#0c1011")
    d.rectangle([466, 79, 480, 86], fill="#151a16")
    P(d, (467, 79), "一百", 8, "#586253")
    d.ellipse([433, 80, 473, 95], fill="#1a181a")
    d.ellipse([440, 68, 467, 88], fill="#151317")
    d.line([(442, 85), (465, 85)], fill="#221f25")
    d.rounded_rectangle([446, 90, 464, 104], radius=5, fill="#40332b")
    d.rectangle([449, 95, 461, 96], fill="#1c1411")
    d.rectangle([452, 100, 458, 101], fill="#2a1a14")
    d.point((447, 98), fill="#5a4838")
    d.point((463, 98), fill="#5a4838")
    d.rectangle([411, 101, 480, 121], fill="#161314")
    d.line([(411, 101), (480, 101)], fill="#28201a")
    d.rectangle([411, 121, 480, 125], fill="#0d0c0e")


def _draw_skyline(d):
    d.rectangle([0, 99, LW, 100], fill=(52, 62, 98))
    d.rectangle([0, 101, LW, 104], fill=(30, 44, 73))
    for (x0, y0, x1, y1, c) in [
        (77, 86, 92, 99, "#131a2a"), (80, 82, 86, 99, "#18223a"), (86, 88, 94, 99, "#111827"),
        (194, 90, 206, 99, "#131a2a"), (197, 86, 202, 99, "#18223a"),
        (269, 92, 283, 99, "#131a2a"), (274, 88, 278, 99, "#151d2e"),
        (389, 90, 405, 99, "#131a2a"), (392, 85, 398, 99, "#18223a"), (399, 88, 404, 99, "#111827"),
        (473, 90, 480, 99, "#131a2a"),
    ]:
        d.rectangle([x0, y0, x1, y1], fill=c)


def build_scene2_bg():
    """画夜市底图 + 灯光图（S2_GLOW）"""
    global S2_GLOW
    stops = [(0, (5, 8, 16)), (14, (9, 13, 26)), (30, (12, 17, 34)), (58, (12, 19, 37)),
             (86, (25, 32, 53)), (99, (31, 39, 60)), (104, (21, 25, 38))]
    arr = np.zeros((LH, LW, 3), np.float32)
    for y in range(LH):
        for i in range(len(stops) - 1):
            y0, c0 = stops[i]
            y1, c1 = stops[i + 1]
            if y0 <= y <= y1:
                u = (y - y0) / max(y1 - y0, 1)
                arr[y] = [c0[k] + (c1[k] - c0[k]) * u for k in range(3)]
                break
    img = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))
    d = ImageDraw.Draw(img)

    _draw_skyline(d)
    _draw_fish_shop(d)
    _draw_bakery(d)
    _draw_2f(d)
    _draw_smith_shop(d)
    _draw_stall(d)

    pts = [(x, wire_y(x)) for x in range(0, LW + 1, 4)]
    d.line(pts, fill="#1c2030", width=1)

    # 砖地（y>=125：10×5 砖块，错缝）
    d.rectangle([0, 125, LW, LH], fill=(23, 23, 27))
    rng2 = random.Random(7)
    yy2 = 125
    r = 0
    while yy2 < LH:
        x = -(5 if r % 2 else 0)
        while x < LW:
            sh = rng2.choice([-2, 0, 0, 0, 0, 2, 3, -3])
            d.rectangle([x, yy2, x + 9, yy2 + 3], fill=(28 + sh, 28 + sh, 32 + sh))
            d.line([(x, yy2), (x + 9, yy2)], fill=(37 + sh, 36 + sh, 40 + sh))
            d.line([(x, yy2 + 4), (x + 9, yy2 + 4)], fill=(16, 15, 18))
            x += 10
        yy2 += 5
        r += 1

    # 长桌（桌面 137..343，高 176..208）
    for lx in (145, 209, 263, 327):
        d.rectangle([lx - 1, 191, lx + 9, 208], fill="#1c130b")
        d.rectangle([lx, 192, lx + 8, 207], fill="#8f6234")
        d.line([(lx, 192), (lx, 207)], fill="#c39258")
    d.rectangle([141, 184, 338, 192], fill="#1c130b")
    d.rectangle([142, 184, 337, 191], fill="#9a6b3a")
    d.rectangle([142, 184, 337, 185], fill="#b98550")
    d.rectangle([136, 175, 344, 185], fill="#1c130b")
    d.rectangle([137, 176, 343, 184], fill="#c79a5e")
    d.rectangle([137, 176, 343, 177], fill="#e6bd82")
    d.rectangle([137, 183, 343, 184], fill="#946836")

    # 左右两把木椅（座板 84..135 / 345..396）
    d.rectangle([81, 133, 90, 137], fill="#1c130b")
    d.rectangle([82, 134, 89, 136], fill="#c79a5e")
    d.rectangle([82, 137, 89, 180], fill="#1c130b")
    d.rectangle([83, 137, 88, 180], fill="#9a6b3a")
    d.line([(83, 137), (83, 180)], fill="#bd8b54")
    d.rectangle([83, 184, 90, 208], fill="#1c130b")
    d.rectangle([84, 185, 89, 207], fill="#8f6234")
    d.rectangle([128, 184, 135, 208], fill="#1c130b")
    d.rectangle([129, 185, 134, 207], fill="#8f6234")
    d.rectangle([83, 180, 135, 185], fill="#1c130b")
    d.rectangle([84, 180, 134, 184], fill="#c79a5e")
    d.line([(84, 180), (134, 180)], fill="#e6bd82")
    d.line([(84, 184), (134, 184)], fill="#946836")
    d.rectangle([388, 130, 398, 134], fill="#1c130b")
    d.rectangle([389, 131, 397, 133], fill="#c79a5e")
    d.rectangle([389, 134, 397, 181], fill="#1c130b")
    d.rectangle([390, 134, 396, 181], fill="#9a6b3a")
    d.line([(390, 134), (390, 181)], fill="#bd8b54")
    d.rectangle([345, 186, 352, 206], fill="#1c130b")
    d.rectangle([346, 187, 351, 205], fill="#8f6234")
    d.rectangle([388, 186, 396, 206], fill="#1c130b")
    d.rectangle([389, 187, 395, 205], fill="#8f6234")
    d.rectangle([344, 180, 396, 185], fill="#1c130b")
    d.rectangle([345, 180, 395, 184], fill="#c79a5e")
    d.line([(345, 180), (395, 180)], fill="#e6bd82")
    d.line([(345, 184), (395, 184)], fill="#946836")

    # 灯光图
    g = np.zeros((LH, LW), np.float32)
    yy, xx = np.mgrid[0:LH, 0:LW].astype(np.float32)
    for (lxc, ltop, lbar) in LAMPS:
        _add_gauss(g, lxc, lbar + 2, 18, 18, 0.86)
        _add_gauss(g, lxc, 174, 50, 42, 0.60)
        cone = np.clip(1 - np.abs(xx - lxc) / np.maximum(4 + (yy - lbar) * 0.24, 1), 0, 1)
        cone *= ((yy > lbar) & (yy < 236)).astype(np.float32)
        g += cone * 0.075
    for (lx, ly, kind) in LANTERNS:
        _add_gauss(g, lx, ly + 2, 9, 9, 0.42)
    _add_gauss(g, 171, 105, 10, 8, 0.16)
    _add_gauss(g, 365, 107, 10, 9, 0.20)
    _add_gauss(g, 255, 81, 7, 7, 0.05)
    _add_gauss(g, 241, 102, 7, 7, 0.05)
    S2_GLOW = g
    return img


def init_shell():
    """初始化夜市 A 壳（幂等，可重复调用）"""
    global S2_BASE
    if S2_BASE is None:
        S2_BASE = np.asarray(build_scene2_bg()).astype(np.float32)


def street_bg(t):
    """返回 (img, d)：带灯光闪烁 / 灯笼轻摆 / 星星的夜市街景底图（无人物）"""
    if S2_BASE is None:
        init_shell()
    flick = 0.86 + 0.14 * (0.5 + 0.25 * math.sin(t * 6.3) + 0.25 * math.sin(t * 2.1 + 1.0))
    arr = S2_BASE + S2_GLOW[..., None] * WARM * (flick * 0.68)
    img = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))
    d = ImageDraw.Draw(img)
    for i, (sx, sy) in enumerate(STARS):
        ph = i * 1.31
        v = math.sin(t * 2.2 + ph)
        if v > 0.25:
            d.point((sx, sy), fill=(200, 210, 235))
            if v > 0.8:
                d.point((sx - 1, sy), fill=(120, 135, 175))
                d.point((sx + 1, sy), fill=(120, 135, 175))
    for i, (lx, ly, kind) in enumerate(LANTERNS):
        sway = int(round(math.sin(t * 1.7 + i * 0.9) * 1.0))
        draw_lantern(d, lx + sway, ly, kind, 1.0 if flick > 0.5 else 0.0)
    for (lxc, ltop, lbar) in LAMPS:
        _draw_lamp(d, lxc, ltop, lbar, flick)
    return img, d


# =====================================================================
#  6. A 壳 · 主角 / 黑团 / 桌上道具
# =====================================================================
H_OUT = "#150e0b"
H_HAIR = "#4e4747"        # 头发主体（灰）
H_HAIR_HI = "#524b4b"     # 头发受光面
H_HAIR_DK = "#423a43"     # 发梢锯齿缝 / 发底暗层
H_FACE = "#ad7c53"        # 脸主色（受光面）
H_FACE_DK = "#985b3e"     # 额头 / 暗面
H_CHEEK = "#9b5d42"       # 右脸颊 / 下颌暗面
H_FACE_DARK = "#202524"   # 竖缝眼 + 下巴下的阴影块
H_SCARF_G = "#5c824e"
H_SCARF_Y = "#b49f28"

# 表演用别名（和上面同色）
HERO_OUT = H_OUT
HERO_SKIN = H_FACE
HERO_SKIN_D = H_FACE_DK
HERO_SL = H_SCARF_G
HERO_SL_D = "#3e5a36"
HERO_CUFF = H_SCARF_Y


def _rects(d, shapes, color, grow=0):
    for (x0, y0, x1, y1) in shapes:
        d.rectangle([x0 - grow, y0 - grow, x1 + grow, y1 + grow], fill=color)


# 头发：逐行对齐参考（顶块右上带缺口 / 右上一撮翘发）
_HAIR_TOP = [
    (94, 136, 129, 137),
    (95, 138, 123, 140), (127, 138, 129, 140),
    (94, 141, 126, 141),
    (91, 142, 126, 144),
    (90, 145, 126, 145),
    (90, 146, 130, 148),
]
# 发梢锯齿的浅色齿
_HAIR_TEETH = [
    (91, 149, 94, 152), (99, 149, 101, 152), (106, 149, 109, 152),
    (117, 149, 119, 152), (124, 149, 130, 152),
]
# 侧脸阶梯块（自上而下）：额 → 颊 → 下巴
_FACE_STEPS = [
    (113, 156, 126, 160),
    (109, 160, 126, 163),
    (106, 163, 130, 166),
    (99, 167, 130, 170),
    (95, 171, 126, 173),
    (99, 174, 126, 177),
]


def draw_hero_left(d, reveal=1.0):
    """左椅主角：侧坐的阶梯侧脸小人（参考片 29s 定帧同款，别简化）"""
    _rects(d, _HAIR_TOP, H_OUT, grow=1)
    _rects(d, _HAIR_TOP, H_HAIR)
    d.rectangle([96, 142, 119, 148], fill=H_HAIR_HI)
    d.rectangle([108, 143, 119, 147], fill="#575050")
    d.rectangle([124, 136, 129, 140], fill=H_HAIR_HI)
    d.rectangle([90, 149, 130, 152], fill=H_HAIR_DK)
    d.rectangle([90, 149, 130, 149], fill=H_OUT)
    _rects(d, _HAIR_TEETH, H_HAIR)
    d.rectangle([90, 153, 126, 155], fill=H_HAIR_DK)
    d.rectangle([127, 153, 130, 155], fill=H_HAIR)
    d.rectangle([90, 156, 112, 159], fill=H_HAIR_DK)
    d.rectangle([90, 160, 108, 162], fill=H_HAIR_DK)
    d.rectangle([90, 163, 105, 166], fill=H_HAIR_DK)
    d.rectangle([90, 167, 98, 170], fill=H_HAIR_DK)
    d.rectangle([90, 171, 94, 173], fill=H_OUT)

    _rects(d, _FACE_STEPS, H_OUT, grow=1)
    for b in _FACE_STEPS:
        d.rectangle(list(b), fill=H_FACE)
    d.rectangle([113, 156, 126, 159], fill=H_FACE_DK)
    d.rectangle([124, 167, 130, 170], fill=H_CHEEK)
    d.rectangle([95, 171, 98, 173], fill=H_CHEEK)
    d.rectangle([99, 174, 112, 177], fill=H_CHEEK)
    d.rectangle([113, 174, 126, 177], fill=H_FACE_DARK)
    d.rectangle([117, 160, 119, 166], fill=H_FACE_DARK)

    for i, c in enumerate((H_SCARF_G, H_SCARF_Y, H_SCARF_G, H_SCARF_Y)):
        x0 = 95 + i * 7
        d.rectangle([x0, 178, min(x0 + 6, 123), 179], fill=c)
    d.rectangle([94, 178, 94, 179], fill=H_OUT)
    d.rectangle([124, 178, 126, 179], fill=H_OUT)
    d.rectangle([94, 180, 126, 180], fill=H_OUT)


# ---------------------------------------------------------------- 主角表演（眨眼 / 手臂）
def hero_blink(d, t):
    """3.1s 一个周期，眨 0.13s"""
    if (t % 3.1) < 0.13:
        d.rectangle([116, 159, 120, 167], fill=HERO_SKIN)
        d.line([(116, 163), (120, 163)], fill=HERO_SKIN_D)


def hero_arm(d, t, kind):
    """主角手臂：kind = "point"（伸出指向右边）/ "raise"（举手挥动）"""
    if kind == "point":
        y = 171
        d.rectangle([124, y - 6, 151, y + 3], fill=HERO_OUT)
        d.rectangle([125, y - 5, 150, y + 2], fill=HERO_SL)
        d.rectangle([138, y - 5, 150, y + 2], fill=HERO_SL_D)
        d.rectangle([148, y - 5, 153, y + 2], fill=HERO_CUFF)
        d.rectangle([152, y - 5, 163, y - 4], fill=HERO_OUT)
        d.rectangle([152, y + 1, 163, y + 2], fill=HERO_OUT)
        d.rectangle([152, y - 4, 162, y + 1], fill=HERO_SKIN)
        d.rectangle([162, y - 3, 164, y - 2], fill=HERO_SKIN)
        d.line([(154, y - 1), (160, y - 1)], fill=HERO_SKIN_D)
    elif kind == "raise":
        wv = int(round(math.sin(t * 7.5) * 2))
        ex, ey = 143, 163
        hx, hy = 139 + wv, 148
        d.line([(127, 175), (ex, ey)], fill=HERO_OUT, width=11)
        d.line([(ex, ey), (hx, hy)], fill=HERO_OUT, width=10)
        d.line([(127, 175), (ex, ey)], fill=HERO_SL, width=7)
        d.line([(ex, ey), (hx, hy)], fill=HERO_SL, width=6)
        d.rectangle([hx - 4, hy + 5, hx + 4, hy + 9], fill=HERO_CUFF)
        d.ellipse([hx - 6, hy - 9, hx + 5, hy + 2], fill=HERO_OUT)
        d.ellipse([hx - 5, hy - 8, hx + 4, hy + 1], fill=HERO_SKIN)
        d.line([(hx - 2, hy - 4), (hx - 2, hy + 0)], fill=HERO_SKIN_D)
        d.line([(hx + 1, hy - 4), (hx + 1, hy + 0)], fill=HERO_SKIN_D)


def hero_perform(d, t, acts):
    """主角一整套表演：眨眼常驻 + 按 [(t0, t1, "point"/"raise"), ...] 出手"""
    hero_blink(d, t)
    cur = None
    for (t0, t1, kind) in acts:
        if t0 <= t < t1:
            cur = kind
    if cur:
        hero_arm(d, t, cur)


# ---------------------------------------------------------------- 右椅黑团
BLOB_HEAD = "#1a2a3a"
BLOB_BODY = "#0b1220"
BLOB_RIM = "#f0dcae"
BLOB_EYE = "#3f7388"
BLOB_EYE_HI = "#a9d9e8"


def draw_blob2(d, t, pop=1.0, squash=0.0, eyes="open"):
    """右椅黑团（可压扁 / 换眼神）：squash 0..1 向下压扁，eyes: open/squint/closed"""
    u = eout(clamp(pop))
    dy = (1 - u) * 16
    cx = 368
    base_y = 182.0
    ky = 1.0 - 0.46 * squash
    kx = 1.0 + 0.20 * squash

    def Tx(x):
        return cx + (x - cx) * kx

    def Ty(y):
        return base_y - (base_y - (y + dy)) * ky

    body = [(350, 156), (386, 156), (397, 163), (404, 170), (409, 180),
            (333, 180), (336, 170), (341, 163)]
    d.polygon([(Tx(x), Ty(y)) for (x, y) in body], fill=BLOB_BODY, outline=BLOB_RIM, width=1)
    d.ellipse([Tx(cx - 24), Ty(125), Tx(cx + 24), Ty(165)], fill=BLOB_RIM)
    d.ellipse([Tx(cx - 23), Ty(126), Tx(cx + 23), Ty(164)], fill=BLOB_HEAD)
    if eyes != "closed":
        h = 5 if eyes == "open" else (2 if eyes == "squint" else 7)
        ey = 138 + (1 if eyes == "squint" else (0 if eyes == "open" else -1))
        for ex0 in (355, 376):
            d.rectangle([Tx(ex0), Ty(ey), Tx(ex0 + 10), Ty(ey + h - 1)], fill=BLOB_EYE)
            for k in range(0, 11, 2):
                for j in range(0, h, 2):
                    d.point((Tx(ex0 + k), Ty(ey + j)), fill=BLOB_EYE_HI)
    else:
        for ex0 in (355, 376):
            d.line([(Tx(ex0), Ty(140)), (Tx(ex0 + 10), Ty(140))], fill=BLOB_EYE, width=2)


def draw_coin_stack(d, x0, x1, y_bottom, n, slab=5, gap=1):
    """金条摞（每层一块金砖，亮顶暗底）"""
    for i in range(n):
        yb = y_bottom - i * (slab + gap)
        yt = yb - slab + 1
        d.rectangle([x0 - 1, yt - 1, x1 + 1, yb + 1], fill="#241708")
        d.rectangle([x0, yt, x1, yb], fill="#b08a3a")
        d.rectangle([x0, yt, x1, yt + 1], fill="#dbb866")
        d.rectangle([x0, yb - 1, x1, yb], fill="#6e5220")
        d.rectangle([x0 + 1, yt + 2, x0 + 7, yb - 2], fill="#c29a48")


# ---------------------------------------------------------------- 夜市桌上道具
def hanging_board(d, x0, y0, x1, y1, t):
    """从灯线垂下来的木框翻牌屏（两条链子 + 木框 + 深蓝屏面 + 扫描线）"""
    cx = (x0 + x1) // 2
    for hx in (x0 + 26, x1 - 26):
        d.line([(hx, 2), (hx, y0)], fill="#2a2018", width=1)
        d.point((hx, 3 + int(t * 30) % max(1, (y0 - 3)) if False else 3), fill="#5a4632")
    d.rectangle([x0 - 2, y0 - 2, x1 + 2, y1 + 2], fill="#1a120a")
    d.rectangle([x0, y0, x1, y1], fill="#6b4526")
    d.rectangle([x0, y0, x1, y0 + 2], fill="#9a6a3c")
    d.rectangle([x0 + 4, y0 + 4, x1 - 4, y1 - 4], fill="#0f1a26")
    d.rectangle([x0 + 4, y0 + 4, x1 - 4, y1 - 4], outline="#2c4a62")
    for yy in range(y0 + 8, y1 - 4, 4):
        d.line([(x0 + 5, yy), (x1 - 5, yy)], fill="#132030")


def premium_box(d, cx, y_bottom, lid_open=0.0, t=0.0):
    """桌上的保费木箱（带投币口；lid_open 0..1 开盖）"""
    w, h = 74, 38
    x0, x1 = cx - w // 2, cx + w // 2
    y0, y1 = y_bottom - h, y_bottom
    d.rectangle([x0 - 1, y0 - 1, x1 + 1, y1 + 1], fill="#1a1008")
    d.rectangle([x0, y0, x1, y1], fill="#7a4a24")
    for yy in range(y0 + 6, y1, 7):
        d.line([(x0 + 2, yy), (x1 - 2, yy)], fill="#5a3418")
    d.rectangle([x0 + 4, y0 + 4, x1 - 4, y0 + 14], fill="#0f1a26")
    P(d, (cx, y0 + 9), "保费箱", 12, GOLD, anchor="mm")
    d.rectangle([cx - 12, y0 - 3 - int(lid_open * 5), cx + 12, y0 - 1 - int(lid_open * 5)], fill="#1a1008")
    d.rectangle([x0 - 2, y0 - 4 - int(lid_open * 5), x1 + 2, y0 - 1 - int(lid_open * 5)], fill="#9a6a3c")
    for xx in (x0 + 4, x1 - 4):
        d.point((xx, y1 - 4), fill="#d9b06a")


def draw_policy(d, cx, y_bot, t, glow=0.0, seal=False, seal_u=0.0):
    """桌上的保单卷轴（glow 金边发光 / seal 落红印「守」）"""
    w, h = 56, 60
    x0, x1 = cx - w // 2, cx + w // 2
    y0, y1 = y_bot - h, y_bot
    d.rectangle([x0 - 5, y0 - 4, x1 + 5, y0 + 3], fill="#c9a24a")
    d.rectangle([x0 - 5, y1 - 3, x1 + 5, y1 + 4], fill="#c9a24a")
    d.line([(x0 - 4, y0 - 3), (x1 + 4, y0 - 3)], fill="#fff0c0")
    d.line([(x0 - 4, y1 + 3), (x1 + 4, y1 + 3)], fill="#8a6a2a")
    d.rectangle([x0 - 1, y0 + 3, x1 + 1, y1 - 3], fill="#f3ead2")
    d.rectangle([x0 - 1, y0 + 3, x1 + 1, y1 - 3], outline="#8a6a3a")
    for i, yy in enumerate(range(y0 + 12, y1 - 12, 7)):
        ln = 34 if i % 3 else 24
        d.line([(x0 + 6, yy), (x0 + 6 + ln, yy)], fill="#8a7a5a")
    P(d, (cx, y0 + 11), "保单", 12, "#6b4a1a", anchor="mm")
    if glow > 0:
        c = mix("#c9a24a", "#fff3b0", 0.5 + 0.5 * math.sin(t * 8))
        d.rectangle([x0 - 4, y0 - 4, x1 + 4, y1 + 4], outline=c, width=2)
        for k in range(10):
            a = k * math.pi / 5 + t * 0.4
            r0, r1 = 44, 52 + (2 if k % 2 else 0)
            d.line([(cx + math.cos(a) * r0, (y0 + y1) // 2 + math.sin(a) * (r0 * 0.72)),
                    (cx + math.cos(a) * r1, (y0 + y1) // 2 + math.sin(a) * (r1 * 0.72))],
                   fill=mix("#c9a24a", GOLD_L, glow))
    if seal:
        u = clamp(seal_u)
        if u > 0:
            sz = int(16 + (1 - eout(u)) * 14)
            scx, scy = x1 - 14, y1 - 16
            d.rectangle([scx - sz // 2, scy - sz // 2, scx + sz // 2, scy + sz // 2], fill="#b03024")
            d.rectangle([scx - sz // 2 + 2, scy - sz // 2 + 2, scx + sz // 2 - 2, scy + sz // 2 - 2],
                        outline="#ffd0b8")
            P(d, (scx, scy), "守", 12, "#fff0e0", anchor="mm")


# =====================================================================
#  7. 时间线 / 转场三式
# =====================================================================
# =====================================================================
#  7.5 知识装置组件（v2，2026-12-22 王嘉恒四片拆解后新增；全部 opt-in，ep01 不调用）
#     逻辑画布 480×270 坐标；每个组件都接受 u=弹出进度（0..1，一般传 pop(t,t0)）
#     注意：左上角 0..135 × 0..50 逻辑像素留给 1080p 名片，弹窗/面板别压上去。
# =====================================================================
UI_BLUE = "#0f2440"
UI_BLUE_HEAD = "#17375f"
UI_STEEL = "#5c7c94"
ORANGE = "#f08a2c"


def _char(s, n):
    return s[n - 1] if 1 <= n <= len(s) else str(n)


def popup_card(d, cx, cy, w=156, h=72, date="", body="", title="系统提示", tag="! 弹窗", kind="info", u=1.0):
    """弹窗卡：蓝底金边 + 左上「! 弹窗」小牌 + 标题条 + 大日期(24px) + 副行(12px)。
    kind: info / notice（蓝底金边）/ warn（暗橙底，黄灯警告）。u=pop(t,t0)。"""
    if u <= 0:
        return None
    styles = {
        "info":   (UI_BLUE, UI_BLUE_HEAD, "#f0c25c", "#fff0c0", "#f0c25c", "#141414"),
        "notice": (UI_BLUE, "#1c4474", "#f0c25c", "#fff0c0", "#f0c25c", "#141414"),
        "warn":   ("#33200c", "#4a2c0c", "#f08a2c", "#ffe0a0", "#f08a2c", "#1a1206"),
    }
    fill, head, border, hi, accent, accent_ink = styles.get(kind, styles["info"])
    dy = int((1 - eout(clamp(u))) * 6)
    x0, y0, x1, y1 = int(cx - w // 2), int(cy - h // 2 + dy), int(cx + w // 2), int(cy + h // 2 + dy)
    panel(d, x0, y0, x1, y1, fill=fill, border=border, hi=hi, cut=3)
    # 左上「! 弹窗」小牌（压在卡片左上角外沿）
    tw_tag = int(tw(d, tag, 12)) + 10 if tag else 0
    if tag:
        d.rectangle([x0 - 4, y0 - 12, x0 + tw_tag + 6, y0 + 4], fill=accent)
        d.rectangle([x0 - 3, y0 - 11, x0 + tw_tag + 5, y0 + 3], fill=accent_ink)
        P(d, (x0 + 3, y0 - 11), tag, 12, accent)
    # 标题条（给左上小牌让位）
    d.rectangle([x0 + 4, y0 + 5, x1 - 4, y0 + 18], fill=head)
    P(d, (x0 + (tw_tag + 8 if tag else 9), y0 + 5), title, 12, hi)
    # 大日期 + 副行
    if date and body:
        P(d, (cx, y0 + 34), date, 24, hi, anchor="mm")
        P(d, (cx, y1 - 12), body, 12, CREAM, anchor="mm")
    elif date:
        P(d, (cx, (y0 + 19 + y1) // 2 + 1), date, 24, hi, anchor="mm")
    elif body:
        P(d, (cx, (y0 + 19 + y1) // 2 + 1), body, 12, CREAM, anchor="mm")
    return (x0, y0, x1, y1)


_HAND_BITS = [
    "....XX...",
    "...XXXX..",
    "...XXXX..",
    "...XXXX..",
    ".XXXXXXXX",
    "XXXXXXXXX",
    "XXXXXXXXX",
    ".XXXXXXX.",
    "..XXXXX..",
]


def _pixel_hand(d, x, y, col=GOLD_L, ink="#141414"):
    """像素手型光标（9×9，左上角在 x,y）"""
    for j, row in enumerate(_HAND_BITS):
        for i, c in enumerate(row):
            if c == "X":
                d.point((x + i + 1, y + j + 1), fill=ink)
                d.point((x + i - 1, y + j), fill=ink)
                d.point((x + i, y + j + 1), fill=ink)
    for j, row in enumerate(_HAND_BITS):
        for i, c in enumerate(row):
            if c == "X":
                d.point((x + i, y + j), fill=col)


def choice_ab(d, cx, cy, left, right, picked=None, cursor=None, wrong=None, u=1.0,
              w=88, h=54, gap=12, tag="选项"):
    """A/B 选项卡：金框 + 「选项」小牌 + 两块深青蓝面板 + A/B 徽章 + 像素手型 + 红 X。
    left/right: 文案（可含 \\n 两行）；picked: "A"/"B" 选中（金徽章）；cursor: "A"/"B" 手型；wrong: "A"/"B" 打红叉。"""
    if u <= 0:
        return None
    dy = int((1 - eout(clamp(u))) * 8)
    tot = w * 2 + gap
    xa = int(cx - tot // 2)
    panels = [("A", xa), ("B", xa + w + gap)]
    cols = {"A": "A", "B": "B"}
    for key, x0 in panels:
        y0, x1, y1 = int(cy - h // 2 + dy), x0 + w, int(cy + h // 2 + dy)
        on = (picked == key)
        fill = "#12324e" if on else "#0d2436"
        border = GOLD if on else "#b9933f"
        panel(d, x0, y0, x1, y1, fill=fill, border=border, hi="#fff0c0" if on else "#8fa6bd", cut=3)
        # A/B 徽章
        bx, by = x0 + 13, y0 + 13
        d.rectangle([bx - 9, by - 9, bx + 9, by + 9], fill="#1a1206" if on else "#0a111a")
        d.rectangle([bx - 8, by - 8, bx + 8, by + 8], fill=GOLD if on else "#3c5a72")
        P(d, (bx, by - 1), key, 12, "#1a1206" if on else "#d7e6f2", anchor="mm")
        # 文案（居中，最多两行）
        lines = str(left if key == "A" else right).split("\n")
        ty = y0 + h // 2 + 1 - (len(lines) - 1) * 7 + 2
        for k, ln in enumerate(lines):
            P(d, (x0 + w // 2 + 5, ty + k * 14), ln, 12, "#f6f1e6" if on else "#cfe0ee", anchor="mm")
        if key == "A" and tag:
            tw_ = int(tw(d, tag, 12)) + 10
            d.rectangle([x0 - 4, y0 - 12, x0 + tw_ + 4, y0 + 2], fill=GOLD)
            P(d, (x0 + 1, y0 - 12), tag, 12, "#1a1206")
        if wrong == key:
            d.line([(x0 + 10, y0 + 8), (x1 - 10, y1 - 8)], fill=RED, width=3)
            d.line([(x1 - 10, y0 + 8), (x0 + 10, y1 - 8)], fill=RED, width=3)
        if cursor == key:
            _pixel_hand(d, x1 - 16, y1 - 12)
    return (xa, int(cy - h // 2 + dy), xa + tot, int(cy + h // 2 + dy))


def layer_plaque(d, cx, y, n, name="", u=1.0, locked=False):
    """解锁层匾额：木梁 + 黄牌「第N层 · 名字」。u=pop(t,t0) 从上方落下。"""
    if u <= 0:
        return None
    dy = int((1 - eout(clamp(u))) * -10)
    cy = int(y + dy)
    label = f"第{_char('一二三四五六七八九', n)}层" + (f" · {name}" if name else "")
    bw = 152
    # 吊绳
    d.line([(cx - 46, cy - 14), (cx - 46, cy - 3)], fill="#c9b089", width=1)
    d.line([(cx + 46, cy - 14), (cx + 46, cy - 3)], fill="#c9b089", width=1)
    # 木梁
    d.rectangle([cx - bw // 2 - 1, cy - 11, cx + bw // 2 + 1, cy + 11], fill="#2a1a0e")
    d.rectangle([cx - bw // 2, cy - 10, cx + bw // 2, cy + 10], fill=WOOD)
    d.line([(cx - bw // 2 + 1, cy - 9), (cx + bw // 2 - 1, cy - 9)], fill="#b98450")
    # 黄牌
    pw = int(tw(d, label, 12)) + 16
    d.rectangle([cx - pw // 2 - 1, cy - 9, cx + pw // 2 + 1, cy + 9], fill="#20160a")
    d.rectangle([cx - pw // 2, cy - 8, cx + pw // 2, cy + 8], fill="#f2c84b")
    P(d, (cx, cy - 1), label, 12, "#20160a", anchor="mm")
    if locked:
        # 小锁（右下）
        lx, ly = cx + pw // 2 + 1, cy + 2
        d.arc([lx - 4, ly - 8, lx + 4, ly + 1], 180, 360, fill=GOLD_D, width=2)
        d.rectangle([lx - 5, ly - 3, lx + 5, ly + 6], fill=GOLD)
        d.point((lx, ly + 1), fill="#3a2a14")
    return (cx - bw // 2, cy - 11, cx + bw // 2, cy + 11)


def lock_vault(d, cx, cy, locked=True, label="", u=1.0):
    """锁卡保险柜：locked=True 关着上金锁；False 柜门打开透金光 + 绿勾。u=pop(t,t0)。"""
    if u <= 0:
        return None
    dy = int((1 - eout(clamp(u))) * 6)
    x0, y0, x1, y1 = int(cx - 23), int(cy - 21 + dy), int(cx + 23), int(cy + 21 + dy)
    d.rectangle([x0 - 2, y0 - 2, x1 + 2, y1 + 2], fill="#11161f")
    d.rectangle([x0, y0, x1, y1], fill="#4a5a6e")
    d.rectangle([x0 + 2, y0 + 2, x1 - 2, y1 - 2], fill="#33445a")
    d.line([(x0 + 2, y0 + 2), (x1 - 2, y0 + 2)], fill="#8fa6bd")
    d.rectangle([x0 + 6, y0 + 6, x1 - 6, y1 - 6], fill="#172231")
    if locked:
        # 金挂锁
        d.arc([cx - 6, cy - 12, cx + 6, cy + 1], 180, 360, fill=GOLD_D, width=2)
        d.rectangle([cx - 4, cy - 13, cx - 1, cy - 5], fill=GOLD_D)
        d.rectangle([cx + 1, cy - 13, cx + 4, cy - 5], fill=GOLD_D)
        d.rectangle([cx - 9, cy - 6, cx + 9, cy + 8], fill=GOLD)
        d.rectangle([cx - 9, cy - 6, cx + 9, cy - 5], fill=GOLD_L)
        d.rectangle([cx - 1, cy - 1, cx + 1, cy + 4], fill="#3a2a14")
    else:
        # 开柜：内里金光 + 金币 + 绿勾
        d.rectangle([x0 + 8, y0 + 8, x1 - 8, y1 - 8], fill=GOLD)
        d.rectangle([x0 + 10, y0 + 10, x1 - 10, y1 - 14], fill=GOLD_L)
        coin(d, cx - 6, cy + 1, 4)
        coin(d, cx + 3, cy - 3, 3)
        coin(d, cx + 6, cy + 4, 3)
        chk_mark(d, cx + 12, cy - 12, "#7fe08a")
        d.line([(x1 - 3, y0 + 3), (x1 + 4, y0 - 3)], fill="#8fa6bd", width=2)
    if label:
        tag_plate(d, cx, y1 + 10, label, 12)
    return (x0, y0, x1, y1)


def rule_reveal(d, cx, cy, w, text, u=1.0, h=24):
    """隐藏规则翻牌长条：金框深底，u=0..1 从左向右翻开（裁切），前沿一条亮线。"""
    if u <= 0 or w <= 2:
        return None
    w, h = int(w), int(h)
    ww = max(2, int(w * eio(clamp(u))))
    tmp = Image.new("RGB", (w, h), "#101722")
    td = ImageDraw.Draw(tmp)
    panel(td, 0, 0, w - 1, h - 1, fill="#101722", border="#f0c25c", hi="#fff0c0", cut=3)
    P(td, (w // 2, h // 2 - 1), text, 12, "#ffe9a8", anchor="mm")
    x0 = int(cx - w // 2)
    y0 = int(cy - h // 2)
    d._image.paste(tmp.crop((0, 0, ww, h)), (x0, y0))
    if u < 1:
        d.rectangle([x0 + ww - 1, y0, x0 + ww + 1, y0 + h], fill=GOLD_L)
    return (x0, y0, x0 + w, y0 + h)


def _tri_r(d, x, y, s=4, col="#bff5d0"):
    d.polygon([(x, y - s), (x, y + s), (x + s + 1, y)], fill=col)


def fast_forward_chip(d, cx, cy, year="2025.10", u=1.0, label="快进", tag="▶▶"):
    """快进 chip：绿底双三角 + 「快进」 + 右侧金色年份（24px 带描边）。返回总宽。"""
    if u <= 0:
        return 0
    dy = int((1 - eout(clamp(u))) * 5)
    cy = int(cy + dy)
    # 注意 Zpix 不一定有 ▶ 字形，统一画三角
    lw = int(tw(d, label, 12))
    chip_w = 8 + 7 + 3 + 7 + 6 + lw + 8
    yw = int(tw(d, year, 24)) if year else 0
    tot = chip_w + (8 + yw if year else 0)
    x = int(cx - tot // 2)
    y0, y1 = cy - 11, cy + 11
    d.rectangle([x - 1, y0 - 1, x + chip_w + 1, y1 + 1], fill="#0a1f18")
    d.rectangle([x, y0, x + chip_w, y1], fill="#17422f")
    d.line([(x + 1, y0 + 1), (x + chip_w - 1, y0 + 1)], fill="#8ff0bd")
    _tri_r(d, x + 8, cy, 4)
    _tri_r(d, x + 17, cy, 4)
    P(d, (x + 27, cy - 1), label, 12, "#bff5d0", anchor="lm")
    if year:
        bx = x + chip_w + 8
        P(d, (bx + 1, cy + 1), year, 24, "#1a1206", anchor="lm")
        P(d, (bx, cy), year, 24, GOLD, anchor="lm")
    return tot


def timeline_calendar(d, cx, cy, days=30, hi=0, label="每天 2 小时", u=1.0, cols=6, cell=11, gap=2):
    """时间账日历卡：6 列小方格逐格点亮，hi=前 N 格高亮金色；顶部 label。返回卡片矩形。"""
    if u <= 0:
        return None
    rows = (days + cols - 1) // cols
    gw = cols * (cell + gap) - gap
    gh = rows * (cell + gap) - gap
    header = 16 if label else 0
    card_w = max(gw + 16, int(tw(d, label, 12)) + 18) if label else gw + 16
    card_h = gh + 16 + header
    x0, y0 = int(cx - card_w // 2), int(cy - card_h // 2)
    x1, y1 = x0 + card_w, y0 + card_h
    panel(d, x0, y0, x1, y1, fill="#0f1b2a", border="#f0c25c", hi="#fff0c0", cut=3)
    if label:
        P(d, (cx, y0 + 8 + 6), label, 12, "#fff0c0", anchor="mm")
    gy = y0 + 8 + header
    gx = x0 + 8
    frac = eout(clamp(u))
    shown = int(round(days * frac))
    for i in range(min(shown, days)):
        r, c = divmod(i, cols)
        xx, yy = gx + c * (cell + gap), gy + r * (cell + gap)
        on = i < hi
        d.rectangle([xx - 1, yy - 1, xx + cell + 1, yy + cell + 1], fill="#20160a")
        d.rectangle([xx, yy, xx + cell, yy + cell], fill=GOLD if on else "#f6f1e6")
        if on:
            d.point((xx + 1, yy + 1), fill=GOLD_L)
    return (x0, y0, x1, y1)


def question_cards(d, cx, cy, items, lit=0, u=1.0, w=116, h=46, gap=8):
    """三问卡：一排任务卡（默认 3×116 宽），左上「?」徽章 + 最多两行文案；lit=前 N 张点亮金框。"""
    if u <= 0 or not items:
        return None
    items = list(items)[:3]
    n = len(items)
    tot = n * w + (n - 1) * gap
    x = int(cx - tot // 2)
    if isinstance(lit, int):
        lit_set = set(range(lit))
    else:
        lit_set = set(lit)
    for i, it in enumerate(items):
        dy = int((1 - eout(clamp((u - i * 0.12) / 0.5))) * 6) if u < 1 else 0
        x0, y0, x1, y1 = x + i * (w + gap), int(cy - h // 2 + dy), x + i * (w + gap) + w, int(cy + h // 2 + dy)
        on = i in lit_set
        panel(d, x0, y0, x1, y1, fill="#12324e" if on else "#0d1c2e", border=GOLD if on else "#5c6a7a",
              hi="#fff0c0" if on else "#8fa6bd", cut=3)
        bx, by = x0 + 12, y0 + 12
        d.rectangle([bx - 8, by - 8, bx + 8, by + 8], fill=GOLD if on else "#3c5a72")
        P(d, (bx, by - 1), "?", 12, "#1a1206" if on else "#d7e6f2", anchor="mm")
        lines = str(it).split("\n")
        ty = y0 + h // 2 + 2 - (len(lines) - 1) * 7
        tx = x0 + 24 + (w - 26) // 2
        for k, ln in enumerate(lines):
            P(d, (tx, ty + k * 14), ln, 12, "#f6f1e6" if on else "#cfe0ee", anchor="mm")
    return (x, int(cy - h // 2), x + tot, int(cy + h // 2))


def hud_checklist(d, x, y, title="", items=(), checked=None, w=132, u=1.0,
                  fill="#0f1b2a", border="#5c7c94", accent=GOLD):
    """清单 HUD：标题 + 若干 [ ]/[✓] 条目（公司片「雇还是包」「找谁/谈价/盯人」）。x,y=左上角。返回 (w,h)。"""
    if u <= 0:
        return (w, 0)
    items = list(items)
    checked = set(checked or [])
    pad = 5
    th = 16 if title else 0
    h = pad * 2 + th + len(items) * 14
    tmp = Image.new("RGB", (int(w), h), fill)
    td = ImageDraw.Draw(tmp)
    panel(td, 0, 0, w - 1, h - 1, fill=fill, border=border, hi="#a9c6dd", cut=3)
    yy = pad
    if title:
        P(td, (pad + 1, yy), title, 12, accent)
        yy += th
    for i, it in enumerate(items):
        cy = yy + i * 14 + 5
        td.rectangle([pad + 1, cy - 4, pad + 9, cy + 4], fill="#0a121c")
        td.rectangle([pad + 2, cy - 3, pad + 8, cy + 3], fill="#22344a")
        if i in checked:
            td.rectangle([pad + 2, cy - 3, pad + 8, cy + 3], fill=accent)
            td.line([(pad + 3, cy), (pad + 5, cy + 2)], fill="#1a1206", width=1)
            td.line([(pad + 5, cy + 2), (pad + 8, cy - 2)], fill="#1a1206", width=1)
        P(td, (pad + 14, cy - 6), str(it), 12, "#f6f1e6")
    # 从下往上展开（裁切）
    hh = max(3, int(round(h * eout(clamp(u)))))
    d._image.paste(tmp.crop((0, 0, int(w), hh)), (int(x), int(y)))
    return (w, h)


def stamp(d, cx, cy, text="停工", color=RED, size=22, angle=-10, u=1.0):
    """红章：双线方框 + 文字，RGBA 旋转后按 u 淡入盖下（「套牢」「停工」）。"""
    if u <= 0:
        return None
    font = F(size)
    tw_ = int(d.textlength(text, font=font))
    pad = 7
    w, h = tw_ + pad * 2, size + pad * 2
    tmp = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    td = ImageDraw.Draw(tmp)
    rgb = _rgb(color) + (255,)
    td.rectangle([1, 1, w - 2, h - 2], outline=rgb, width=3)
    td.rectangle([5, 5, w - 6, h - 6], outline=rgb, width=1)
    td.text((w / 2, h / 2), text, font=font, fill=rgb, anchor="mm")
    tmp = tmp.rotate(angle, expand=True, resample=Image.NEAREST)
    a = tmp.getchannel("A").point(lambda v: int(v * clamp(u)))
    tmp.putalpha(a)
    d._image.paste(tmp, (int(cx - tmp.width / 2), int(cy - tmp.height / 2)), tmp)
    return (int(cx - tmp.width / 2), int(cy - tmp.height / 2), int(cx + tmp.width / 2), int(cy + tmp.height / 2))


def draw_crowd(d, x0, x1, y, n, seed=0, kind="heads", palette=None, t=None):
    """群演：kind="heads" 底部一排观众脑壳（后脑勺）；kind="stand" 站立小人（集市/队列）。
    x0..x1 横向范围，y 为基线（heads：头底边；stand：脚底）；确定性随机（seed）。"""
    rng = random.Random(seed)
    hairs = palette or ["#2b2320", "#4a3a2e", "#1f1f24", "#6b4a2f", "#3c3f4a", "#8a6a45", "#b03a2e", "#3a5a40"]
    cloth = ["#7a4a2e", "#3f5e7a", "#6b3a4a", "#466b4a", "#7a6a3a", "#4a4a6a", "#8a4a3a", "#2f5a5f"]
    skin = "#d8a878"
    for i in range(n):
        cx = int(x0 + (x1 - x0) * (i + 0.5) / n + rng.uniform(-2, 2))
        if kind == "heads":
            hw = rng.choice([5, 6, 6, 7])
            top = y - rng.choice([10, 11, 12])
            c = rng.choice(hairs)
            d.rectangle([cx - hw - 2, y - 2, cx + hw + 2, y + 2], fill=rng.choice(cloth))  # 肩膀
            d.ellipse([cx - hw - 1, top - 1, cx + hw + 1, y + 1], fill="#120d0a")
            d.ellipse([cx - hw, top, cx + hw, y], fill=c)
            hi = mix(c, "#ffffff", 0.22)
            d.arc([cx - hw + 1, top + 1, cx + hw - 1, y - 2], 200, 320, fill=hi)
            style = rng.randint(0, 3)
            if style == 1:  # 平顶
                d.rectangle([cx - hw + 1, top - 2, cx + hw - 1, top + 1], fill=c)
            elif style == 2:  # 发髻
                d.ellipse([cx - 2, top - 4, cx + 3, top + 1], fill=c)
            elif style == 3:  # 小帽
                d.rectangle([cx - hw, top - 1, cx + hw, top + 2], fill=rng.choice(cloth))
        else:
            hh = rng.choice([15, 16, 17, 18])
            c_top, c_body = rng.choice(hairs), rng.choice(cloth)
            ty = y - hh
            # 腿
            d.rectangle([cx - 3, y - 5, cx - 1, y], fill="#2a2a33")
            d.rectangle([cx + 1, y - 5, cx + 3, y], fill="#2a2a33")
            # 身体
            d.rectangle([cx - 4, ty + 6, cx + 4, y - 5], fill=c_body)
            d.line([(cx - 4, ty + 6), (cx + 4, ty + 6)], fill=mix(c_body, "#ffffff", 0.25))
            # 头
            d.rectangle([cx - 3, ty + 1, cx + 3, ty + 6], fill=skin)
            d.rectangle([cx - 3, ty, cx + 3, ty + 2], fill=c_top)
            d.point((cx - 1, ty + 4), fill="#1a1206")
            d.point((cx + 1, ty + 4), fill="#1a1206")


def resource_bar(d, x, y, items, lit=None, title=None, cell_w=112, h=28, gap=4, u=1.0):
    """v3 节目壳 · 顶部资源条（三格：利润 100｜价格 10000｜年数 ?）。
    items=[(标签, 值), ...]；lit=None 全亮，或传每个格子的 bool/0..1 亮灯状态；title 可省。
    u=0..1 入场（自上轻滑 4px）。返回 (x1, y1)。"""
    items = list(items)
    n = len(items)
    if not n:
        return x, y
    e = eout(clamp(u))
    yy = int(round(y - (1 - e) * 4))
    cap = 64 if title else 0
    x0 = int(x)
    total_w = cap + n * cell_w + max(0, n - 1) * gap + 8
    x1, y1 = x0 + total_w, yy + h + 8
    panel(d, x0, yy, x1, y1, fill="#0d1722", border=GOLD_D, hi="#fff0c0", cut=2)
    if title:
        P(d, (x0 + 8, yy + (h + 8) // 2), title, 12, CREAM, anchor="lm")
        d.line([(x0 + cap, yy + 5), (x0 + cap, y1 - 5)], fill="#3a4654")
    if lit is None:
        lits = [1.0] * n
    else:
        lits = []
        for v in list(lit)[:n]:
            if isinstance(v, bool):
                lits.append(1.0 if v else 0.0)
            else:
                lits.append(clamp(float(v)))
        lits = (lits + [0.0] * n)[:n]
    for i, (lab, val) in enumerate(items):
        cx0 = x0 + cap + 2 + i * (cell_w + gap)
        cx1 = cx0 + cell_w
        on = clamp(lits[i]) * e
        if on > 0.01:
            d.rectangle([cx0, yy + 4, cx1, y1 - 4], fill=mix("#12202c", "#263d2c", on), outline=mix("#3a4654", GOLD, on))
            d.line([(cx0 + 1, yy + 5), (cx1 - 1, yy + 5)], fill=mix("#3a4654", GOLD_L, on))
        else:
            d.rectangle([cx0, yy + 4, cx1, y1 - 4], fill="#101a24", outline="#313c48")
        lc = mix("#5a6776", CREAM_D, on)
        vc = mix("#5a6776", GOLD_L, on)
        P(d, (cx0 + 6, yy + 16), str(lab), 12, lc, anchor="lm")
        P(d, (cx1 - 6, yy + 16), str(val), 12, vc, anchor="rm")
    return x1, y1


def concept_card(d, cx, cy, concept, kicker="今天，你的金融世界观又亮了一块",
                 w=232, h=96, u=1.0, tone="dark"):
    """v3 节目壳 · 概念金句收藏卡（今天，你的金融世界观又亮了一块——【概念】）。
    tone="dark" 深底 / "paper" 浅纸；u=0..1 上滑 8px。返回 (x0,y0,x1,y1)。"""
    e = eout(clamp(u))
    if e <= 0.001:
        return None
    x0 = int(round(cx - w / 2))
    y0 = int(round(cy - h / 2 + (1 - e) * 8))
    x1, y1 = x0 + w, y0 + h
    if tone == "paper":
        fill, border, hi = "#efe4c8", "#9a7a3a", "#fff8e6"
        sub, main, accent, chip = "#6a5b42", "#2b2418", "#c25a18", "#e6d6b2"
    else:
        fill, border, hi = "#101a24", GOLD, "#fff0c0"
        sub, main, accent, chip = "#b9ad92", "#f6f1e6", GOLD, "#1a2834"
    panel(d, x0, y0, x1, y1, fill=fill, border=border, hi=hi, cut=3)
    # 装饰星点
    for (sx, sy, sc) in [(x0 + 10, y0 + 10, GOLD_L), (x1 - 10, y0 + 12, GOLD),
                         (x0 + 14, y1 - 10, GOLD), (x1 - 14, y1 - 9, GOLD_L)]:
        d.point((sx, sy), fill=sc)
        d.point((sx - 1, sy), fill=sc); d.point((sx + 1, sy), fill=sc)
        d.point((sx, sy - 1), fill=sc); d.point((sx, sy + 1), fill=sc)
    P(d, (cx, y0 + 15), kicker, 12, sub, anchor="mm")
    d.line([(x0 + 18, y0 + 28), (x1 - 18, y0 + 28)], fill=mix(border, fill, 0.45))
    # 概念字（太大时缩一档 24→12 之前先按 24 画，16 不是安全字号）
    P(d, (cx, y0 + 52), concept, 24, accent, anchor="mm")
    # 底部收集标
    by = y1 - 14
    d.rectangle([cx - 30, by - 6, cx + 30, by + 6], fill=chip, outline=mix(border, fill, 0.3))
    P(d, (cx, by), "已点亮", 12, main, anchor="mm")
    return x0, y0, x1, y1


def next_episode_card(d, cx, cy, next_text, kicker="下一局", w=300, h=44, u=1.0, tone="dark"):
    """v3 节目壳 · 下局预告卡：[下一局] → 文案。tone="dark"/"paper"；u=0..1 右滑入 12px。"""
    e = eout(clamp(u))
    if e <= 0.001:
        return None
    dx = int(round((1 - e) * 12))
    x0 = int(round(cx - w / 2 + dx))
    y0 = int(round(cy - h / 2))
    x1, y1 = x0 + w, y0 + h
    if tone == "paper":
        fill, border, hi = "#efe4c8", "#9a7a3a", "#fff8e6"
        txt, chip_ink = "#2b2418", "#241a0e"
    else:
        fill, border, hi = "#101a24", GOLD, "#fff0c0"
        txt, chip_ink = "#f6f1e6", "#241a0e"
    panel(d, x0, y0, x1, y1, fill=fill, border=border, hi=hi, cut=2)
    tag_plate(d, x0 + 34, cy, kicker, 12, fill=GOLD, ink=chip_ink, pad=7, h=18)
    # 像素箭头
    ax = x0 + 68
    d.line([(ax, cy), (ax + 10, cy)], fill=GOLD, width=2)
    d.polygon([(ax + 14, cy), (ax + 8, cy - 4), (ax + 8, cy + 4)], fill=GOLD)
    tx = ax + 22
    # 文本过长时逐级缩到 12（仍超就截断加省略号）
    s = str(next_text)
    if tw(d, s, 12) > x1 - tx - 8:
        while len(s) > 4 and tw(d, s + "…", 12) > x1 - tx - 8:
            s = s[:-1]
        s = s + "…"
    P(d, (tx, cy), s, 12, txt, anchor="lm")
    return x0, y0, x1, y1


def load_cues(cues_json_path, lines):
    """读 align_cues.py 产出的 cues_times.json + script_data.LINES，返回：
       ns.C(i) 第 i 句开口时刻；ns.cue_end(i) 字幕停留终点；ns.cues=[(t0,t1,segs)]；
       ns.starts / ns.ends；ns.chap_t 每章切换时刻（每章第一句开口前 0.16s，第一章 0）
    """
    al = json.load(open(cues_json_path))
    cs, ce = al["starts"], al["ends"]

    def C(i):
        return cs[i]

    def cue_end(i):
        """字幕停留终点：到下一句开口前 0.06s，或本句说完后 0.32s 取小"""
        nxt = cs[i + 1] - 0.06 if i + 1 < len(cs) else ce[i] + 0.9
        return min(nxt, ce[i] + 0.32)

    cues = [(cs[i], cue_end(i), segs) for i, (_ch, segs) in enumerate(lines)]
    nchap = max(ch for ch, _ in lines) + 1
    chap_t = []
    for c in range(nchap):
        first = next(i for i, (ch, _) in enumerate(lines) if ch == c)
        chap_t.append(max(0.0, cs[first] - (0.16 if c else 0.0)))
    return SimpleNamespace(C=C, cue_end=cue_end, cues=cues, starts=cs, ends=ce, chap_t=chap_t)


def _wipe_checker(a, b, p):
    """棋盘格翻牌：15px 格子按伪随机顺序逐块换成新画面"""
    out = a.copy()
    cell = 15
    cols = (LW + cell - 1) // cell
    rows = (LH + cell - 1) // cell
    for r in range(rows):
        for c in range(cols):
            thr = (((c * 37 + r * 61) % 101) / 101.0) * 0.82
            if p >= thr:
                box = (c * cell, r * cell, min(LW, c * cell + cell), min(LH, r * cell + cell))
                out.paste(b.crop(box), box)
    return out


def build_logical(t, cuts, stage_fns, wipe_kind, wipe=0.42):
    """按切点 + 转场式求 t 时刻的 480×270 逻辑帧。
    转场式：push 横推 / vpush 纵推 / checker 棋盘格 / cut 硬切 / dissolve 叠化（后两种 v2 新增）"""
    for k, tb in enumerate(cuts):
        if tb - wipe / 2 <= t < tb + wipe / 2:
            p = eio((t - (tb - wipe / 2)) / wipe)
            kind = wipe_kind[k % len(wipe_kind)]
            if kind == "cut":  # 硬切：窗口内以切点为界直接换画面
                return stage_fns[k + 1](t) if t >= tb else stage_fns[k](t)
            a = stage_fns[k](t)
            b = stage_fns[k + 1](t)
            if kind == "dissolve":  # 叠化：两帧交叉溶解
                return Image.blend(a, b, p)
            if kind == "checker":
                return _wipe_checker(a, b, p)
            off = int(round(p * (LW if kind == "push" else LH)))
            out = Image.new("RGB", (LW, LH), (0, 0, 0))
            if kind == "push":
                if off < LW:
                    out.paste(a, (off - LW, 0))
                out.paste(b, (off, 0))
            else:
                if off < LH:
                    out.paste(a, (0, off - LH))
                out.paste(b, (0, off))
            return out
    idx = 0
    for k, tb in enumerate(cuts):
        if t >= tb:
            idx = k + 1
    return stage_fns[idx](t)


# =====================================================================
#  8. 1080p 叠加层（字幕 / 章节条 / 名片；栏目角标默认不画）
# =====================================================================
SUB_FONT_SIZE = 72
BAR_FONT_SIZE = 36
LOGO_FONT_SIZE = 36
SUB_Y_POS = 948
SUB_W = "#FBF7EE"
SUB_Y = "#F6B62C"

_SUB_OFFS = [(int(round(math.cos(a) * 4.6)), int(round(math.sin(a) * 4.6)))
             for a in [i * math.pi / 8 for i in range(16)]]


def draw_subtitle(img, segs, t, t0):
    """底部居中字幕：白字 #FBF7EE / 重点黄字 #F6B62C，16 向黑描边，入场 0.12s 上滑 10px"""
    d = ImageDraw.Draw(img)
    font = F(SUB_FONT_SIZE)
    widths = [d.textlength(s, font=font) for s, _ in segs]
    total = sum(widths)
    x = (W - total) / 2
    dy = int(10 * (1 - eout(clamp((t - t0) / 0.12))))
    y = SUB_Y_POS + dy
    cx = x
    for (s, _), wseg in zip(segs, widths):
        for ox, oy in _SUB_OFFS:
            d.text((cx + ox, y + oy), s, font=font, fill=(9, 10, 12))
        cx += wseg
    cx = x
    for (s, kind), wseg in zip(segs, widths):
        fill = SUB_W if kind == "w" else SUB_Y
        d.text((cx, y), s, font=font, fill=fill)
        cx += wseg


# ---------- v2：大字标注层（1080p 直画） ----------
BIG_FONT_SIZE = 92
BIG_STYLES = {
    # style: (fill, stroke_fill, stroke_w, accent)
    "ink":   ("#141414", "#FBF7EE", 4, "#F08A2C"),   # 浅底/亮底：黑字白粗描边 + 关键词橙
    "light": ("#FBF7EE", "#101216", 4, "#F6B62C"),   # 深底：白字黑粗描边 + 关键词黄
}
BIG_POS = {"low": (W // 2, 800), "mid": (W // 2, 480), "top": (W // 2, 150)}


def _big_segments(text, hl=None):
    """把 text 按 hl 关键词切成 [("白/黑字","w"), ("关键词","y")]；也可直接传 [(字, "w"/"y"), ...]"""
    if isinstance(text, (list, tuple)) and text and isinstance(text[0], (list, tuple)):
        return list(text)
    text = str(text)
    if not hl:
        return [(text, "w")]
    if isinstance(hl, str):
        hl = [hl]
    hl = [h for h in hl if h]
    out, rest = [], text
    while rest:
        pos, hit = -1, None
        for h in hl:
            k = rest.find(h)
            if k >= 0 and (pos < 0 or k < pos or (k == pos and len(h) > len(hit))):
                pos, hit = k, h
        if pos < 0:
            out.append((rest, "w"))
            break
        if pos > 0:
            out.append((rest[:pos], "w"))
        out.append((hit, "y"))
        rest = rest[pos + len(hit):]
    return out


def draw_big_label(img, text, xy=None, pos="low", size=BIG_FONT_SIZE, style="ink", hl=None,
                   accent=None, t=None, t0=None, t1=None):
    """大字标注层（1080p 直画）：一句一条，字高 88–100px，粗描边 + 关键词高亮。
      style="ink"   黑字白描边 + 关键词橙（浅底用）；style="light" 白字黑描边 + 关键词黄（深底用）
      pos="low" 画面下 1/3（y≈800，字幕上方）/ "mid" / "top"（top 注意避开左上名片，宽句请用 xy 偏右）
      text 可以带 hl=["关键词", ...]，或直接传 [(字,"w"), (关键词,"y")]
      传 t,t0,(t1) 时自带 0.14s 上滑入场与到点消失（t1 不含）。"""
    if t is not None and t0 is not None:
        if t < t0 or (t1 is not None and t >= t1):
            return 0
        dy = int(12 * (1 - eout(clamp((t - t0) / 0.14))))
    else:
        dy = 0
    fill, stroke_fill, sw, acc = BIG_STYLES.get(style, BIG_STYLES["ink"])
    acc = accent or acc
    segs = _big_segments(text, hl)
    d = ImageDraw.Draw(img)
    if xy is not None:
        cx, cy = xy
    else:
        cx, cy = BIG_POS.get(pos, BIG_POS["low"])
    cy = int(cy + dy)
    fsize = size
    while True:
        font = F(fsize)
        ws = [d.textlength(s, font=font) for s, _ in segs]
        total = sum(ws)
        if total <= W - 120 or fsize <= 64:
            break
        fsize -= 4
    x = cx - total / 2
    # 先整句描边，再逐段上色
    xx = x
    for (s, _), wsx in zip(segs, ws):
        d.text((xx, cy), s, font=font, fill=stroke_fill, anchor="lm",
               stroke_width=sw, stroke_fill=stroke_fill)
        xx += wsx
    xx = x
    for (s, kind), wsx in zip(segs, ws):
        d.text((xx, cy), s, font=font, fill=(acc if kind == "y" else fill), anchor="lm")
        xx += wsx
    return total


def draw_labels(img, t, labels):
    """按时间表画大字标注。labels 元素两种写法：
      {"t0": 12.0, "t1": 15.0, "text": "利润涨了4.5倍", "hl": ["4.5倍"], "style": "ink", "pos": "low"}
      (t0, t1, text, {"style": "light", "pos": "mid", "hl": [...]})"""
    if not labels:
        return
    for lab in labels:
        if isinstance(lab, dict):
            kw = {k: v for k, v in lab.items() if k not in ("t0", "t1", "text")}
            draw_big_label(img, lab["text"], t=t, t0=lab["t0"], t1=lab.get("t1"), **kw)
        else:
            t0, t1_, text = lab[0], lab[1], lab[2]
            kw = lab[3] if len(lab) > 3 and isinstance(lab[3], dict) else {}
            draw_big_label(img, text, t=t, t0=t0, t1=t1_, **kw)


def draw_chapter_bar(img, chaps, active=0):
    """顶部章节条：黑底 54px，当前章白字 + 黄下划线，已过章灰字。
    v2：支持 3–6 个 tab；章名过长（如「第一章·解锁年数」）自动逐级缩字号（36→22）防溢出。"""
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, W, 54], fill=(5, 7, 10))
    x0, x1 = 110, W - 110
    cw = (x1 - x0) / len(chaps)
    for i, name in enumerate(chaps):
        cx = x0 + cw * i + cw / 2
        fill = (250, 250, 248) if i == active else (138, 142, 150)
        fsz = BAR_FONT_SIZE
        while fsz > 22 and d.textlength(name, font=F(fsz)) > cw - 24:
            fsz -= 2
        d.text((cx, 25), name, font=F(fsz), fill=fill, anchor="mm")
        if i == active:
            d.rectangle([cx - cw / 2 + 26, 46, cx + cw / 2 - 26, 50], fill=(246, 182, 44))
        if i > 0:
            sx = x0 + cw * i
            d.rectangle([sx - 1, 16, sx + 1, 36], fill=(70, 74, 82))


def draw_logo(img, text="保险Online · 玩家图鉴"):
    """右上角栏目角标 —— 2026-12-22 鹿哥明确不要，默认不调用；留函数备用"""
    d = ImageDraw.Draw(img)
    d.text((W - 64, 68), text, font=F(LOGO_FONT_SIZE), fill=(132, 136, 144), anchor="ra")


def draw_avatar(img, x, y, size=96):
    """名片用像素头像：侧脸主角同款配色（灰发 + 肤色脸 + 绿黄围巾）"""
    d = ImageDraw.Draw(img)
    u = size / 96.0

    def R(x0, y0, x1, y1, c):
        d.rectangle([x + x0 * u, y + y0 * u, x + x1 * u, y + y1 * u], fill=c)

    R(0, 0, 96, 96, (22, 32, 44))
    R(2, 2, 94, 94, (30, 44, 60))
    R(14, 8, 82, 22, "#4e4747")
    R(10, 16, 86, 34, "#4e4747")
    R(16, 10, 60, 18, "#5c5454")
    R(18, 30, 78, 74, "#ad7c53")
    R(18, 30, 78, 40, "#985b3e")
    R(18, 60, 30, 74, "#9b5d42")
    R(54, 44, 76, 74, "#a06f4a")
    R(16, 26, 80, 36, "#423a43")
    R(24, 34, 34, 38, "#423a43")
    R(36, 46, 42, 58, "#202524")
    R(58, 46, 64, 58, "#202524")
    R(37, 47, 39, 49, "#e8d4b0")
    R(59, 47, 61, 49, "#e8d4b0")
    R(44, 64, 58, 67, "#6e3a28")
    for i, c in enumerate(("#5c824e", "#b49f28", "#5c824e", "#b49f28")):
        x0 = 12 + i * 18
        R(x0, 78, min(x0 + 18, 84), 92, c)


@dataclass
class Namecard:
    """左上角名片内容（按当前账号老板人设动态填充，默认留空不绘制第三方信息）"""
    name1: str = ""
    role1: str = ""
    org: str = ""
    lic: str = ""


DEFAULT_NAMECARD = Namecard()


def draw_namecard(img, t, nc=None):
    """左上角三行名片：头像 + 姓名·角色 / 机构全称 / 执业证号（0.35s 滑入，常驻）"""
    nc = nc or DEFAULT_NAMECARD
    if not (nc.name1 or nc.org or nc.lic):
        return
    slide = eout(clamp((t - 0.35) / 0.35))
    if slide <= 0:
        return
    ox = int(-(1 - slide) * 520)
    d = ImageDraw.Draw(img)
    x0, y0, x1, y1 = 36 + ox, 66, 36 + ox + 484, 66 + 122
    d.rectangle([x0 + 4, y0, x1 - 4, y1], fill=(240, 194, 92))
    d.rectangle([x0, y0 + 4, x1, y1 - 4], fill=(240, 194, 92))
    d.rectangle([x0 + 4, y0 + 3, x1 - 4, y1 - 3], fill=(12, 16, 24))
    d.rectangle([x0 + 3, y0 + 4, x1 - 3, y1 - 4], fill=(12, 16, 24))
    d.rectangle([x0 + 3, y0 + 4, x1 - 3, y0 + 5], fill=(255, 236, 180))
    ax, ay = x0 + 16, y0 + 22
    d.rectangle([ax - 3, ay - 3, ax + 75, ay + 75], fill=(240, 194, 92))
    draw_avatar(img, ax, ay, 72)
    tx = ax + 72 + 16
    d.text((tx, y0 + 16), nc.name1, font=F(32), fill=(255, 255, 255))
    d.text((tx + d.textlength(nc.name1, font=F(32)), y0 + 18), nc.role1, font=F(24), fill=(196, 202, 214))
    d.text((tx, y0 + 56), nc.org, font=F(22), fill=(176, 184, 200))
    d.text((tx, y0 + 86), nc.lic, font=F(20), fill=(142, 150, 168))


def overlay_1080(img, t, cues, chaps, chap_t, namecard=None, show_logo=False, logo_text=None, labels=None):
    """在 1080p 帧上叠 大字标注 → 字幕 → 章节条 → 名片（show_logo 默认 False：不画右上角角标）"""
    cues = cues or []
    chaps = chaps or []
    chap_t = chap_t or []
    if labels:
        draw_labels(img, t, labels)
    for (t0, t1, segs) in cues:
        if t0 <= t < t1:
            draw_subtitle(img, segs, t, t0)
            break
    active = 0
    for i, ct in enumerate(chap_t):
        if t >= ct:
            active = i
    if chaps:
        draw_chapter_bar(img, chaps, active)
    if show_logo:
        draw_logo(img, logo_text or "保险Online · 玩家图鉴")
    draw_namecard(img, t, namecard)
    return img


# =====================================================================
#  9. Episode：一集的接线对象 + CLI
# =====================================================================
class Episode:
    """把「本集的时间线/镜头/名片」交给底座，得到 build_logical / render_frame / render 等。

    参数（全部关键字）：
      here        本集工程目录（绝对路径）
      dur         成片秒数（如 191.9）
      cues        load_cues(...).cues → [(t0, t1, segs), ...]
      chaps       章节名列表（如 SD.CHAPS）
      chap_t      每章切换时刻（load_cues(...).chap_t）
      cuts        切点列表（比 stage_fns 少 1；转场窗口 = 切点 ± wipe/2）
      stage_fns   镜头函数列表（每个 fn(t) -> PIL.Image 480×270）
      wipe_kind   每个切点的转场式：["push","vpush","checker","cut","dissolve",...]（按索引轮换）
      namecard    名片内容 Namecard(...)；默认 DEFAULT_NAMECARD
      silent      无声母版输出相对路径（默认 out/silent.mp4）
      wipe        转场时长（默认 0.42s；cut 不占窗口，dissolve 用这个窗口）
      show_logo   是否画右上角角标（默认 False，鹿哥 2026-12-22 起不要）
      contact_out 接触表输出相对路径（默认 out/contact_sheet.jpg）
      labels      v2 大字标注时间表（见 draw_labels；默认 None 不画）
    """

    def __init__(self, *, here, dur, cues, chaps, chap_t, cuts, stage_fns, wipe_kind,
                 namecard=None, silent="out/silent.mp4", wipe=0.42,
                 show_logo=False, logo_text=None, contact_out="out/contact_sheet.jpg", labels=None):
        self.here = here
        self.dur = dur
        self.cues = cues
        self.chaps = chaps
        self.chap_t = chap_t
        self.cuts = list(cuts)
        self.stage_fns = list(stage_fns)
        self.wipe_kind = list(wipe_kind)
        self.namecard = namecard or DEFAULT_NAMECARD
        self.silent = silent
        self.wipe = wipe
        self.show_logo = show_logo
        self.logo_text = logo_text
        self.contact_out = contact_out
        self.labels = list(labels) if labels else None

    # ---------- 画面 ----------
    def build_logical(self, t):
        return build_logical(t, self.cuts, self.stage_fns, self.wipe_kind, self.wipe)

    def overlay_1080(self, img, t):
        return overlay_1080(img, t, self.cues, self.chaps, self.chap_t,
                            self.namecard, self.show_logo, self.logo_text, self.labels)

    def render_frame(self, t):
        return self.overlay_1080(self.build_logical(t).resize((W, H), Image.NEAREST), t)

    # ---------- 出图 ----------
    def still(self, tt, out):
        im = self.render_frame(tt)
        im.save(out)
        print("saved", out)

    def preview(self, times=None, out=None, cols=4, tw_=480, th_=270):
        """开发用拼图：4 列 × 若干行，480×270 小格，左上角标时间"""
        out = out or os.path.join(self.here, "out", "preview_sheet.jpg")
        times = times or default_preview_times(self.dur)
        rows = (len(times) + cols - 1) // cols
        sheet = Image.new("RGB", (tw_ * cols, th_ * rows), (0, 0, 0))
        dd = ImageDraw.Draw(sheet)
        for i, tt in enumerate(times):
            im = self.render_frame(tt).resize((tw_, th_))
            x, y = (i % cols) * tw_, (i // cols) * th_
            sheet.paste(im, (x, y))
            dd.rectangle([x, y, x + 68, y + 22], fill=(0, 0, 0))
            dd.text((x + 4, y + 4), f"{tt:.1f}s", fill=(255, 255, 0))
        sheet.save(out, quality=90)
        print("saved", out)

    def contact(self, times=None, out=None, cols=5, tw_=384, th_=216):
        """交付用接触表：默认 30 帧 5×6，384×216 小格 + 黑底时间签"""
        out = out or os.path.join(self.here, self.contact_out)
        times = times or default_contact_times(self.dur)
        rows = (len(times) + cols - 1) // cols
        sheet = Image.new("RGB", (cols * tw_, rows * th_), (10, 10, 10))
        d = ImageDraw.Draw(sheet)
        ft = F(22)
        for i, tt in enumerate(times):
            im = self.render_frame(tt).resize((tw_, th_), Image.LANCZOS)
            x, y = (i % cols) * tw_, (i // cols) * th_
            sheet.paste(im, (x, y))
            d.rectangle([x, y, x + 82, y + 26], fill=(0, 0, 0))
            d.text((x + 6, y + 2), f"{tt:.1f}s", font=ft, fill=(255, 220, 120))
        sheet.save(out, quality=90)
        print("saved", out)

    # ---------- 渲染 ----------
    def render(self, out=None):
        """逐帧 pipe 给 ffmpeg：libx264 slow / crf10 / tune animation / yuv420p"""
        out = out or os.path.join(self.here, self.silent)
        n = int(round(self.dur * FPS))
        cmd = ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
               "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
               "-c:v", "libx264", "-preset", "slow", "-crf", "10", "-tune", "animation",
               "-pix_fmt", "yuv420p", out]
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE)
        for i in range(n):
            tt = i / FPS
            im = self.render_frame(tt)
            p.stdin.write(im.tobytes())
            if i % 150 == 0:
                print(f"frame {i}/{n}", flush=True)
        p.stdin.close()
        p.wait()
        print("done", out)


def default_preview_times(dur):
    n = 16
    return [round(dur * (i + 0.5) / n, 1) for i in range(n)]


def default_contact_times(dur):
    n = 30
    a, b = 1.5, max(2.0, dur - 2.4)
    return [round(a + (b - a) * i / (n - 1), 1) for i in range(n)]


def cli(ep, argv=None):
    """统一命令行：
         python3 film.py still 10.5 out/a.png
         python3 film.py preview 5 12 18 ...
         python3 film.py render [out.mp4]
         python3 film.py contact [out.jpg] [t...]
    """
    argv = list(sys.argv[1:] if argv is None else argv)
    init_shell()
    cmd = argv[0] if argv else "preview"
    if cmd == "still":
        ep.still(float(argv[1]), argv[2])
    elif cmd == "preview":
        ep.preview([float(x) for x in argv[1:]] or None)
    elif cmd == "render":
        ep.render(argv[1] if len(argv) > 1 else None)
    elif cmd == "contact":
        if len(argv) > 2 and not _is_float(argv[1]):
            ep.contact([float(x) for x in argv[2:]], out=argv[1])
        else:
            ep.contact([float(x) for x in argv[1:]] or None)
    else:
        print(__doc__)
        print("usage: film.py [still t out | preview t... | render [out] | contact [out] [t...]]")


def _is_float(s):
    try:
        float(s)
        return True
    except ValueError:
        return False