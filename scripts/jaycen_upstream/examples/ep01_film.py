#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
《保险公司拿你的钱去干什么了？》· 纯代码像素风科普片（王嘉恒 Jaycen A 壳复刻）
本文件只留「这一集讲什么」：镜头表 / stage_xxx(t) 分镜绘制 / 切点 / 名片 / 接线。
引擎、图标库、夜市 A 壳、转场三式、1080p 叠加层、渲染 CLI 都在 film_kit.py。

用法：
  python3 film.py still 10.5 out/a.png
  python3 film.py preview 5 12 18 ...
  python3 film.py render            → out/baoxian_money_silent.mp4
  python3 film.py contact           → out/contact_sheet.jpg（30 帧）
"""
import os, sys, math
from PIL import Image, ImageDraw
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import film_kit as FK
import script_data as SD
from film_kit import (
    LW, LH, W, H, FPS,
    INK, GOLD, GOLD_D, GOLD_L, CREAM, CREAM_D, RED, RED_D, TEAL, WOOD_D, WOOD, WOOD_L,
    clamp, eout, eio, lerp, mix, pop, flash, roll_value,
    P, panel, tag_plate, coin, flow_coins, along, pipe, big_num, dust, chk_mark, mini_icon,
    vignette,
    icon_bank, icon_bond, icon_stock, icon_fund, icon_house, icon_scroll_gear, icon_lawbook,
    icon_shop, icon_envelope, icon_megaphone, icon_receipt, icon_gear, icon_safe_mini,
    street_bg, hanging_board, premium_box, draw_hero_left, hero_perform, draw_blob2,
    draw_coin_stack, draw_policy,
)

DUR = 191.9

_CUES = FK.load_cues(os.path.join(HERE, "out", "cues_times.json"), SD.LINES)
C = _CUES.C                  # C(i)：第 i 句开口时刻
CUE_END = _CUES.cue_end      # CUE_END(i)：第 i 句字幕停留终点
CUES = _CUES.cues            # [(t0, t1, segs), ...] 交给底座叠字幕
CHAPS = SD.CHAPS
CHAP_T = _CUES.chap_t        # 五章切换时刻 = 每章第一句开口前 0.16s

# ---------- 场景切换（逻辑时钟，±WIPE/2 是转场窗口）----------
T_S0_END = 28.95      # 夜市交保费 → 账房（宽）
T_S1_END = 39.66      # 账房（宽）→ 准备金特写
T_S2_END = 52.88      # 准备金特写 → 账房（宽）
T_S3_END = 67.00      # 账房（宽）→ 准备金特写·打盹
T_S4_END = 76.72      # 打盹 → 翻法条书
T_S5_END = 80.00      # 翻法条书 → 法条碑
T_S6_END = 97.92      # 法条碑 → 分配盘
T_S7_END = 128.60     # 分配盘 → 监管室
T_S8_END = 155.68     # 监管室 → 回夜市
WIPE = 0.42


def stage_open(t):
    """0 – 28.95s：夜市街口 · 保费箱 + 翻牌屏"""
    img, d = street_bg(t)
    draw_hero_left(d)
    hero_perform(d, t, [(C(2), C(3) + 1.3, "point"),      # 先给你两个数 → 指牌
                        (C(5), C(6) - 0.1, "point"),       # 平均一天 → 指吊牌
                        (C(7), C(8) - 0.1, "raise"),       # 去哪了？→ 摊手
                        (C(8) - 0.05, 29.2, "raise")])     # 自我介绍 → 挥手

    # 黑团在自我介绍时（22.0s）冒出来
    if t >= C(8) - 0.05:
        u = eout(clamp((t - (C(8) - 0.05)) / 0.22))
        draw_blob2(d, t, u, eyes="squint" if t < C(8) + 0.6 else "open")
        if t < C(8) + 0.08:
            d.ellipse([344, 125, 392, 165], outline="#fff0c8", width=1)

    # ---- 保费箱（桌中央）----
    box_open = eout(clamp((t - C(2)) / 0.25)) if t >= C(2) else 0.0
    premium_box(d, 240, 186, box_open, t)

    # 金币从主角手边沿桌面推入箱子（沿 y≈168 滑行，0.42s 一枚）
    if t < C(7) + 0.2:
        period = 0.42
        k0 = int((t - 0.2) / period)
        for k in range(max(0, k0 - 1), k0 + 1):
            ts = 0.2 + k * period
            u = (t - ts) / 0.5
            if 0 <= u < 1:
                x = 132 + eio(u) * 68
                y = 168 + (1 if k % 2 else 0)
                coin(d, x, y, 3)
        # 箱口附近的小金光
        if 0.2 <= t < C(7):
            g = 0.5 + 0.5 * math.sin(t * 9)
            d.point((201, 164), fill=mix("#7a4a24", GOLD_L, g))
            d.point((201, 172), fill=mix("#7a4a24", GOLD, g))

    # ---- 悬挂翻牌屏 ----
    bx0, by0, bx1, by1 = 136, 64, 344, 140
    hanging_board(d, bx0, by0, bx1, by1, t)
    cx = 240

    if t < C(2):
        # 0 – 5.04：屏上只有一行小字
        P(d, (cx, by0 + 14), "夜 市 · 保 险 账 本", 12, "#5f88a3", anchor="mm")
        P(d, (cx, by0 + 40), "？ ？ ？", 24, "#2c4a62", anchor="mm")
    elif t < C(7) - 0.06:
        # 两个数：收 6.1万亿 / 赔 2.4万亿
        P(d, (bx0 + 10, by0 + 9), "2025年 · 全国保险业", 12, "#7fb2cc", anchor="la")
        # 行 1
        if t < C(3):
            P(d, (cx, by0 + 33), "— — —", 24, "#2c4a62", anchor="mm")
        else:
            v = roll_value((t - C(3)) / 1.3, 6.1, "{:.1f}")
            P(d, (bx0 + 12, by0 + 33), "收", 24, GOLD_L, anchor="lm")
            P(d, (cx + 2, by0 + 33), v + "万亿", 24, GOLD, anchor="mm")
        # 行 2
        if t >= C(4):
            u = eout(clamp((t - C(4)) / 0.25))
            if u > 0:
                yy = int(by0 + 59 + (1 - u) * 6)
                v2 = roll_value((t - C(4)) / 1.3, 2.4, "{:.1f}")
                P(d, (bx0 + 12, yy), "赔", 24, "#ff8a6a", anchor="lm")
                P(d, (cx + 2, yy), v2 + "万亿", 24, "#ff7a5c", anchor="mm")
            if flash(t, C(4), 0.14):
                d.rectangle([bx0 + 4, by0 + 43, bx1 - 4, by0 + 71], outline="#ffb08a")
        # 一天 66.9亿 吊牌（右侧垂下）
        if C(5) <= t < C(8) - 0.02:
            u = pop(t, C(5), 0.22)
            ty = int(150 + (1 - u) * 10)
            tw = 104
            panel(d, 302, ty, 302 + tw, ty + 20, fill="#1c2a1a", border="#f0c25c", hi="#fff0c0", cut=2)
            P(d, (302 + tw // 2, ty + 10), "≈ 一天 66.9亿", 12, "#ffe98a", anchor="mm")
            if flash(t, C(5), 0.14):
                d.rectangle([300, ty - 2, 302 + tw + 2, ty + 22], outline=GOLD_L)
        # 收六万一 赔两万四（16.75）
        if t >= C(6):
            P(d, (cx, by1 - 4), "", 12, CREAM, anchor="mm")
    else:
        # C(7)：差额 3.7万亿 去哪了
        P(d, (bx0 + 10, by0 + 9), "收 6.1万亿 － 赔 2.4万亿", 12, "#7fb2cc", anchor="la")
        u = pop(t, C(7), 0.22)
        yy = int(by0 + 42 + (1 - u) * 8)
        blink = 0.65 + 0.35 * math.sin(t * 7.0)
        P(d, (cx - 28, yy), "差 3.7万亿", 24, mix("#c98a1c", GOLD, blink), anchor="mm")
        P(d, (cx + 62, yy), "？", 24, "#fff3b0", anchor="mm")
        if flash(t, C(7), 0.12):
            d.rectangle([bx0 + 4, by0 + 4, bx1 - 4, by1 - 4], outline=GOLD_L)

    # ---- 22.0s 起：自我介绍（牌面切到名字 + 一行小字）----
    if t >= C(8) - 0.02:
        u = pop(t, C(8) - 0.02, 0.22)
        # 屏面切到名字
        d.rectangle([bx0 + 5, by0 + 5, bx1 - 5, by1 - 5], fill="#0f1a26")
        P(d, (bx0 + 18, by0 + 30), "林见鹿", 24, GOLD, anchor="lm")
        P(d, (bx0 + 102, by0 + 32), "保险经纪", 12, "#ffe1a0", anchor="lm")
        d.line([(bx0 + 18, by0 + 46), (bx1 - 18, by0 + 46)], fill="#2c4a62")
        P(d, (bx0 + 18, by0 + 52), "只算账 · 不推产品", 12, "#9fd8e6", anchor="la")
        if t >= C(9):
            P(d, (bx0 + 18, by0 + 66), "把这笔钱的去向，跟一遍", 12, "#7fb2cc", anchor="la")
        if flash(t, C(8) - 0.02, 0.14):
            d.rectangle([bx0 + 4, by0 + 4, bx1 - 4, by1 - 4], outline=GOLD_L)
    return img


# =====================================================================
#  镜头 1：账房 · 三只口袋（29 – 67s）
# =====================================================================
LEDGER_BG = None
LEDGER_PATHS = {
    "L": [(240, 72), (240, 92), (102, 92), (102, 132)],
    "C": [(240, 72), (240, 122)],
    "R": [(240, 72), (240, 92), (379, 92), (379, 132)],
}


def vignette(arr, k=0.42, floor=0.55):
    yy, xx = np.mgrid[0:LH, 0:LW]
    d2 = ((xx - LW / 2) / (LW * 0.62)) ** 2 + ((yy - LH / 2) / (LH * 0.72)) ** 2
    v = np.clip(1.08 - k * d2, floor, 1.0)
    return arr * v[..., None]


def build_ledger_bg():
    img = Image.new("RGB", (LW, LH), (20, 15, 11))
    d = ImageDraw.Draw(img)
    # 墙面竖木板
    for i, x in enumerate(range(0, LW, 24)):
        c = (38 + (i % 3) * 4, 27 + (i % 2) * 2, 17)
        d.rectangle([x, 0, x + 23, 196], fill=c)
        d.line([(x, 0), (x, 196)], fill=(18, 12, 8))
        d.line([(x + 2, 0), (x + 2, 196)], fill=(52, 38, 25))
    # 横梁
    d.rectangle([0, 44, LW, 50], fill=(52, 36, 22))
    d.line([(0, 50), (LW, 50)], fill=(16, 11, 7))
    # 踢脚线 + 地板
    d.rectangle([0, 196, LW, 203], fill=(64, 44, 26))
    d.line([(0, 196), (LW, 196)], fill=(96, 68, 40))
    for i, y in enumerate(range(203, LH, 14)):
        d.rectangle([0, y, LW, y + 13], fill=(34 - (i % 2) * 4, 23, 14))
        d.line([(0, y), (LW, y)], fill=(14, 9, 6))
        for x in range((i * 37) % 60, LW, 60):
            d.line([(x, y), (x, y + 13)], fill=(14, 9, 6))
    # 左侧墙架：账本
    for y in (86, 104):
        d.rectangle([4, y, 44, y + 3], fill=(96, 68, 40))
        d.line([(4, y + 3), (44, y + 3)], fill=(30, 20, 12))
    cols = ["#8f2c2c", "#3a6b8f", "#7a6a2c", "#5c824e", "#b08a3a", "#6a4a8f"]
    for i in range(6):
        x = 6 + i * 6
        d.rectangle([x, 72 - (i % 2) * 2, x + 5, 86], fill=cols[i])
        d.line([(x, 72 - (i % 2) * 2), (x, 86)], fill="#e2c98e")
    for i in range(5):
        x = 8 + i * 7
        d.rectangle([x, 92, x + 5, 104], fill=cols[(i + 2) % 6])
        d.line([(x, 92), (x, 104)], fill="#e2c98e")
    # 右侧墙上算盘
    bx, by = 436, 62
    d.rectangle([bx - 2, by - 2, bx + 38, by + 30], fill=(28, 18, 10))
    d.rectangle([bx, by, bx + 36, by + 28], fill=(122, 86, 50))
    d.rectangle([bx + 3, by + 3, bx + 33, by + 25], fill=(52, 34, 18))
    for r in range(4):
        yy = by + 7 + r * 5
        d.line([(bx + 3, yy), (bx + 33, yy)], fill="#c9a24a")
        for k in range(4):
            xx = bx + 8 + k * 7 + (r * 2) % 4
            d.rectangle([xx - 1, yy - 1, xx + 1, yy + 1], fill="#e2c98e")
    d.line([(bx + 6, by + 3), (bx + 6, by + 25)], fill="#c9a24a")
    # 前景左下：钱袋 + 散落金币
    d.ellipse([6, 214, 46, 256], fill=(58, 42, 24))
    d.ellipse([10, 214, 42, 246], fill=(88, 64, 38))
    d.rectangle([20, 210, 32, 218], fill=(122, 86, 50))
    d.line([(22, 220), (30, 240)], fill=(150, 110, 70))
    for (cxx, cyy) in ((50, 250), (56, 256), (4, 258)):
        coin(d, cxx, cyy, 3)
    # 前景右下：一摞账本
    for i, (dy, c) in enumerate(((0, "#8f2c2c"), (-8, "#3a6b8f"), (-16, "#7a6a2c"))):
        d.rectangle([430, 232 + dy, 476, 242 + dy], fill=c)
        d.rectangle([430, 232 + dy, 476, 234 + dy], fill=(226, 201, 142))
        d.rectangle([434, 244 + dy - 2, 440, 246 + dy - 2], fill=(226, 201, 142))
    arr = vignette(np.asarray(img).astype(np.float32))
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))


def init_ledger():
    global LEDGER_BG
    if LEDGER_BG is None:
        LEDGER_BG = build_ledger_bg()


def pocket_label(d, cx, cy, text, active=False, t=0.0):
    w = 66
    fill = "#f2d27a" if active else "#c9a86a"
    panel(d, cx - w // 2, cy - 8, cx + w // 2, cy + 8, fill="#231a10",
          border=GOLD if active else "#8a6a3a", hi="#fff0c0", cut=2)
    P(d, (cx, cy), text, 12, GOLD_L if active else "#c9b88a", anchor="mm")
    if active and int(t * 6) % 2 == 0:
        P(d, (cx - w // 2 - 8, cy), "▶", 12, GOLD, anchor="mm")


def draw_payout_box(d, t, active=False, num_u=0.0, chk=False):
    x0, x1, y0, y1 = 48, 156, 132, 204
    cx = (x0 + x1) // 2
    d.rectangle([x0 - 2, y0 - 2, x1 + 2, y1 + 2], fill="#170c08")
    d.rectangle([x0, y0, x1, y1], fill="#7a3020")
    for yy in range(y0 + 10, y1, 9):
        d.line([(x0 + 1, yy), (x1 - 1, yy)], fill="#5a2114")
    d.line([(x0 + 1, y0 + 1), (x1 - 1, y0 + 1)], fill="#b05a3c")
    d.rectangle([x0, y0, x1, y0 + 7], fill="#a04a30")
    d.rectangle([x0 + 14, y0 + 2, x1 - 14, y0 + 4], fill="#2a0f08")   # 投口
    # 十字徽
    d.rectangle([cx - 3, y0 + 14, cx + 3, y0 + 34], fill=CREAM)
    d.rectangle([cx - 10, y0 + 21, cx + 10, y0 + 27], fill=CREAM)
    # 金额
    if num_u > 0:
        v = roll_value(num_u, 2.4, "{:.1f}")
        P(d, (cx, y0 + 46), v + "万亿", 24, "#ffe9c8", anchor="mm")
    else:
        P(d, (cx, y0 + 46), "— —", 24, "#c97a62", anchor="mm")
    P(d, (cx, y0 + 66), "2025年 赔付", 12, "#f0b89a", anchor="mm")
    if active:
        d.rectangle([x0 - 3, y0 - 3, x1 + 3, y1 + 3], outline=GOLD)
def draw_safe(d, t, active=False, dial_fast=False, open_glow=0.0, show_timeline=True,
              name_flash=False, iou=False):
    x0, x1, y0, y1 = 190, 290, 122, 206
    cx = 240
    # 脚
    d.rectangle([x0 + 6, y1, x0 + 16, y1 + 4], fill="#151d28")
    d.rectangle([x1 - 16, y1, x1 - 6, y1 + 4], fill="#151d28")
    d.rectangle([x0 - 2, y0 - 2, x1 + 2, y1 + 2], fill="#0d131c")
    d.rectangle([x0, y0, x1, y1], fill="#33475e")
    d.rectangle([x0, y0, x1, y0 + 3], fill="#6f8fae")
    d.rectangle([x0, y0, x0 + 3, y1], fill="#54718e")
    d.rectangle([x1 - 3, y0, x1, y1], fill="#22303f")
    d.rectangle([x0 + 1, y1 - 2, x1 - 1, y1], fill="#22303f")
    # 门
    d.rectangle([x0 + 8, y0 + 8, x1 - 8, y1 - 8], fill="#2a3c52")
    d.rectangle([x0 + 8, y0 + 8, x1 - 8, y1 - 8], outline="#6f8fae")
    # 铰链
    for yy in (y0 + 18, y1 - 22):
        d.rectangle([x0 + 8, yy, x0 + 12, yy + 8], fill="#8fa8c0")
    # 转盘
    dxy = (cx - 4, y0 + 26)
    d.ellipse([dxy[0] - 13, dxy[1] - 13, dxy[0] + 13, dxy[1] + 13], fill="#141d28")
    d.ellipse([dxy[0] - 12, dxy[1] - 12, dxy[0] + 12, dxy[1] + 12], outline="#ffd23e")
    for k in range(8):
        a = k * math.pi / 4
        d.line([(dxy[0] + math.cos(a) * 8, dxy[1] + math.sin(a) * 8),
                (dxy[0] + math.cos(a) * 11, dxy[1] + math.sin(a) * 11)], fill="#8fa8c0")
    ang = (t * 9.0) if dial_fast else (t * 0.7)
    d.line([(dxy[0], dxy[1]), (dxy[0] + math.cos(ang) * 9, dxy[1] + math.sin(ang) * 9)], fill=GOLD, width=2)
    d.rectangle([dxy[0] - 1, dxy[1] - 1, dxy[0] + 1, dxy[1] + 1], fill="#fff3b0")
    # 把手
    d.rectangle([x1 - 24, dxy[1] - 8, x1 - 20, dxy[1] + 8], fill="#c9a24a")
    d.rectangle([x1 - 26, dxy[1] - 10, x1 - 18, dxy[1] - 7], fill="#e2c98e")
    # 时间轴
    if show_timeline:
        ly = y0 + 52
        d.line([(x0 + 18, ly), (x1 - 18, ly)], fill="#8fa8c0")
        d.rectangle([x0 + 16, ly - 2, x0 + 20, ly + 2], fill=GOLD)
        d.rectangle([x1 - 20, ly - 2, x1 - 16, ly + 2], fill="#8fa8c0")
        P(d, (x0 + 24, ly + 8), "今", 12, "#c9d8e8", anchor="lm")
        P(d, (x1 - 24, ly + 8), "30~50年", 12, "#c9d8e8", anchor="rm")
    # 名牌
    if not iou:
        panel(d, x0 + 16, y1 - 26, x1 - 16, y1 - 10, fill="#16222f",
              border=GOLD if name_flash else "#8a6a3a", hi="#fff0c0", cut=1)
        P(d, (cx, y1 - 18), "责任准备金", 12, GOLD if name_flash else "#e2c98e", anchor="mm")
    if active:
        d.rectangle([x0 - 3, y0 - 3, x1 + 3, y1 + 5], outline=GOLD)
    # 开门金光
    if open_glow > 0:
        g = open_glow
        for i in range(3):
            w = int((10 - i * 3) * g)
            d.line([(x1 - 10 + i * 4, y0 + 14), (x1 - 10 + i * 4 + 22 * g, y0 - 6)], fill=mix("#2a3c52", GOLD_L, g - i * 0.25))


def draw_expense_box(d, t, active=False, lit=(False, False, False, False), chk=False):
    x0, x1, y0, y1 = 326, 432, 132, 204
    cx = (x0 + x1) // 2
    d.rectangle([x0 - 2, y0 - 2, x1 + 2, y1 + 2], fill="#12160c")
    d.rectangle([x0, y0, x1, y1], fill="#4a3a22")
    for yy in range(y0 + 8, y1, 8):
        d.line([(x0 + 1, yy), (x1 - 1, yy)], fill="#33260f")
    d.line([(x0 + 1, y0 + 1), (x1 - 1, y0 + 1)], fill="#7a6038")
    d.rectangle([x0, y0, x1, y0 + 7], fill="#6b5630")
    d.rectangle([x0 + 16, y0 + 2, x1 - 16, y0 + 4], fill="#17120a")
    # 4 个占位 / 图标
    slots = [(355, 158, icon_shop), (402, 158, icon_envelope),
             (355, 184, icon_megaphone), (402, 184, icon_receipt)]
    for i, (sx, sy, fn) in enumerate(slots):
        if lit[i]:
            fn(d, sx, sy)
        else:
            d.rectangle([sx - 11, sy - 11, sx + 11, sy + 11], outline="#6b5630")
            P(d, (sx, sy), "?", 12, "#6b5630", anchor="mm")
    if active:
        d.rectangle([x0 - 3, y0 - 3, x1 + 3, y1 + 3], outline=GOLD)


def stage_ledger(t):
    init_ledger()
    img = LEDGER_BG.copy()
    d = ImageDraw.Draw(img)

    # 顶灯两盏（挂梁上）
    for (lx, ltop) in ((96, 50), (392, 50)):
        d.line([(lx, 50), (lx, ltop + 4)], fill="#2a2018")
        FK._draw_lamp(d, lx, ltop + 4, ltop + 16, 0.92 + 0.08 * math.sin(t * 5 + lx))

    # 顶部牌匾
    panel(d, 242, 30, 418, 48, fill="#1c140c", border=GOLD, hi="#fff0c0", cut=3)
    P(d, (330, 39), "保费进门 · 先分三只口袋", 12, "#ffe9b0", anchor="mm")

    # 漏斗 + 三条管道
    pipe(d, LEDGER_PATHS["L"])
    pipe(d, LEDGER_PATHS["C"])
    pipe(d, LEDGER_PATHS["R"])
    d.polygon([(210, 50), (270, 50), (254, 72), (226, 72)], fill="#2a3a4c")
    d.polygon([(212, 51), (268, 51), (254, 70), (226, 70)], fill="#7e93a8")
    d.line([(214, 52), (266, 52)], fill="#c4d6e6")
    d.rectangle([230, 70, 250, 80], fill="#c9a24a")   # 分流阀
    d.rectangle([233, 73, 247, 77], fill="#3a2a14")

    # ---------- 各段活动状态 ----------
    t_pay0, t_pay1 = C(11), C(14) - 0.12
    t_res0, t_res1 = C(14), C(19) - 0.12
    t_exp0, t_exp1 = C(19), C(22) - 0.12
    t_all0 = C(22)
    pay_active = t_pay0 <= t < t_pay1
    res_active = t_res0 <= t < t_res1
    exp_active = t_exp0 <= t < t_exp1
    all_active = t >= t_all0

    # 开头说“三只口袋”时，三边各流一点
    if C(10) - 0.05 <= t < t_pay0:
        for k in LEDGER_PATHS:
            flow_coins(d, LEDGER_PATHS[k], t, C(10) - 0.05, t_pay0 + 0.3, n=2, speed=60)
    if pay_active:
        flow_coins(d, LEDGER_PATHS["L"], t, t_pay0, t_pay1, n=5, speed=135, r=3)
    if res_active:
        flow_coins(d, LEDGER_PATHS["C"], t, t_res0, t_res1, n=4, speed=105, r=3)
    if exp_active:
        flow_coins(d, LEDGER_PATHS["R"], t, t_exp0, t_exp1, n=5, speed=135, r=3)
    if all_active:
        for k in LEDGER_PATHS:
            flow_coins(d, LEDGER_PATHS[k], t, t_all0, t_all0 + 4.6, n=3, speed=95, r=3)

    # 源头的金币（从顶梁往下掉）
    if t < t_all0:
        for k in range(3):
            u = ((t - 0.1) * 1.4 + k / 3.0) % 1.0
            coin(d, 240, 14 + u * 36, 3)
    else:
        # 1 万块的大金币从上面掉到分流阀，再变三枚
        u = clamp((t - t_all0) / 0.7)
        if u < 1:
            coin(d, 240, 14 + eout(u) * 52, 6)
            P(d, (252, 26 + eout(u) * 52), "1万", 12, GOLD, anchor="lm")
        else:
            for k in ("L", "C", "R"):
                x, y = along(LEDGER_PATHS[k], clamp((t - t_all0 - 0.7) / 1.1) * 0.35)
                coin(d, x, y, 4)

    # ---------- 三只口袋 ----------
    num_u = clamp((t - C(13)) / 1.6) if t >= C(13) else 0.0
    draw_payout_box(d, t, pay_active, num_u, chk=all_active and t > C(23))
    draw_safe(d, t, res_active, dial_fast=res_active, name_flash=res_active,
              show_timeline=False, iou=False)
    lit = (t >= C(20), t >= C(20) + 0.65, t >= C(20) + 1.35, t >= C(20) + 2.05)
    draw_expense_box(d, t, exp_active, lit, chk=all_active and t > C(23))

    # 标签
    pocket_label(d, 102, 116, "① 赔付", pay_active, t)
    pocket_label(d, 240, 102, "② 准备金", res_active, t)
    pocket_label(d, 379, 116, "③ 开销", exp_active, t)

    # 结尾的三个 ✓（各就各位）
    if t > C(23):
        for (cx, cy) in ((146, 124), (284, 116), (424, 124)):
            chk_mark(d, cx, cy)
    dust(d, t, n=34, seed=7, area=(52, 52, 470, 232), col="#ffd9a0", vmax=16)
    return img

# =====================================================================
#  镜头 2a：打盹的准备金（67.0 – 76.72s）
# =====================================================================
def draw_hourglass(d, cx, top, bot, sand_u=0.5, t=0.0):
    """沙漏：top..bot 为整体高度，sand_u 0..1 上瓶剩余比例"""
    w = 26
    # 木框
    d.rectangle([cx - w - 2, top - 4, cx + w + 2, top + 2], fill="#8a5a30")
    d.rectangle([cx - w - 2, bot - 2, cx + w + 2, bot + 4], fill="#8a5a30")
    d.line([(cx - w - 2, top - 3), (cx + w + 2, top - 3)], fill="#c99058")
    d.line([(cx - w - 2, bot + 3), (cx + w + 2, bot + 3)], fill="#5a3a1c")
    for xx in (cx - w - 1, cx + w + 1):
        d.line([(xx, top + 2), (xx, bot - 2)], fill="#6b4526", width=2)
    # 玻璃（两只锥形）
    mid = (top + bot) // 2
    gl = "#9fd8e6"
    d.polygon([(cx - w + 2, top + 2), (cx + w - 2, top + 2), (cx + 2, mid), (cx - 2, mid)], outline=gl)
    d.polygon([(cx - 2, mid), (cx + 2, mid), (cx + w - 2, bot - 2), (cx - w + 2, bot - 2)], outline=gl)
    # 上瓶沙
    h_top = bot - top - 8
    if sand_u > 0.02:
        # 梯形近似
        y_lvl = int(top + 4 + (1 - sand_u) * (mid - top - 6))
        hw = int((w - 4) * (y_lvl - top - 2) / max(1, (mid - top)))
        d.polygon([(cx - max(1, hw), y_lvl), (cx + max(1, hw), y_lvl), (cx + 1, mid), (cx - 1, mid)], fill="#ffd23e")
    # 下瓶沙堆
    pile = int((1 - sand_u) * (bot - mid - 4)) + 2
    d.polygon([(cx - w + 4, bot - 3), (cx + w - 4, bot - 3), (cx, bot - 3 - pile)], fill="#e2a83a")
    # 落沙
    if 0 < sand_u < 1 and int(t * 30) % 2 == 0:
        d.line([(cx, mid), (cx, mid + 6)], fill="#ffe98a")


SAFE_BG = None


def build_safe_close_bg():
    """准备金特写：木板墙 + 横梁 + 地板 + 左侧钉着的便签"""
    img = Image.new("RGB", (LW, LH), (22, 16, 11))
    d = ImageDraw.Draw(img)
    for i, x in enumerate(range(0, LW, 30)):
        c = (44 + (i % 3) * 5, 31 + (i % 2) * 3, 19)
        d.rectangle([x, 0, x + 29, 214], fill=c)
        d.line([(x, 0), (x, 214)], fill=(18, 12, 8))
        d.line([(x + 2, 0), (x + 2, 214)], fill=(60, 44, 28))
    d.rectangle([0, 46, LW, 54], fill=(58, 40, 24))
    d.line([(0, 54), (LW, 54)], fill=(16, 11, 7))
    d.rectangle([0, 208, LW, 216], fill=(70, 48, 28))
    d.line([(0, 208), (LW, 208)], fill=(104, 74, 44))
    for i, y in enumerate(range(216, LH, 14)):
        d.rectangle([0, y, LW, y + 13], fill=(36 - (i % 2) * 4, 24, 15))
        d.line([(0, y), (LW, y)], fill=(14, 9, 6))
        for x in range((i * 47) % 70, LW, 70):
            d.line([(x, y), (x, y + 13)], fill=(14, 9, 6))
    # 左侧墙上便签
    d.rectangle([16, 60, 56, 88], fill="#d9c9a0")
    d.rectangle([16, 60, 56, 64], fill="#b8a678")
    for yy in (72, 78, 84):
        d.line([(22, yy), (50, yy)], fill="#8a7a5a")
    d.rectangle([20, 64, 22, 66], fill="#d4553e")
    arr = vignette(np.asarray(img).astype(np.float32), 0.46, 0.55)
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))


def init_safe_close():
    global SAFE_BG
    if SAFE_BG is None:
        SAFE_BG = build_safe_close_bg()


def draw_big_safe(d, t, cx=240, cy=133, active=False, dial_fast=False, glow=0.0,
                  show_timeline=True, name_flash=False, iou=False, iou_u=1.0):
    """近景大保险柜：176×150（含铆钉/格栅/转盘/时间轴/名牌/借条）"""
    w, h = 176, 150
    x0, x1, y0, y1 = cx - w // 2, cx + w // 2, cy - h // 2, cy + h // 2
    # 地面阴影 + 脚
    d.ellipse([x0 - 6, y1 - 4, x1 + 6, y1 + 7], fill="#0e0a07")
    d.rectangle([x0 + 12, y1, x0 + 30, y1 + 6], fill="#151d28")
    d.rectangle([x1 - 30, y1, x1 - 12, y1 + 6], fill="#151d28")
    # 外框
    d.rectangle([x0 - 3, y0 - 3, x1 + 3, y1 + 3], fill="#0d131c")
    d.rectangle([x0, y0, x1, y1], fill="#35495f")
    # 受光 / 背光
    d.rectangle([x0, y0, x1, y0 + 4], fill="#7b9cbc")
    d.rectangle([x0, y0, x0 + 4, y1], fill="#587592")
    d.rectangle([x1 - 4, y0, x1, y1], fill="#22303f")
    d.rectangle([x0 + 1, y1 - 4, x1 - 1, y1], fill="#22303f")
    # 铆钉
    for rx in range(x0 + 9, x1 - 6, 22):
        for ry in (y0 + 7, y1 - 8):
            d.rectangle([rx, ry, rx + 2, ry + 2], fill="#9fb8d0")
            d.point((rx + 1, ry + 3), fill="#16222f")
    for ry in range(y0 + 20, y1 - 12, 26):
        for rx in (x0 + 7, x1 - 9):
            d.rectangle([rx, ry, rx + 2, ry + 2], fill="#9fb8d0")
    # 门
    dx0, dx1, dy0, dy1 = x0 + 14, x1 - 14, y0 + 14, y1 - 14
    d.rectangle([dx0, dy0, dx1, dy1], fill="#2a3c52")
    d.rectangle([dx0, dy0, dx1, dy1], outline="#7b9cbc", width=2)
    d.rectangle([dx0 + 4, dy0 + 4, dx1 - 4, dy1 - 4], outline="#1c2a3a")
    # 铰链
    for hy in (dy0 + 10, dy1 - 24):
        d.rectangle([dx0 - 4, hy, dx0 + 3, hy + 14], fill="#8fa8c0")
        d.line([(dx0 - 4, hy + 4), (dx0 + 3, hy + 4)], fill="#46607a")
        d.line([(dx0 - 4, hy + 10), (dx0 + 3, hy + 10)], fill="#46607a")
    # 转盘
    dxy = (cx - 16, y0 + 46)
    d.ellipse([dxy[0] - 23, dxy[1] - 23, dxy[0] + 23, dxy[1] + 23], fill="#101821")
    d.ellipse([dxy[0] - 22, dxy[1] - 22, dxy[0] + 22, dxy[1] + 22], outline="#c9a24a", width=2)
    d.ellipse([dxy[0] - 16, dxy[1] - 16, dxy[0] + 16, dxy[1] + 16], outline="#3a5470")
    for k in range(12):
        a = k * math.pi / 6
        r0 = 17 if k % 3 == 0 else 18
        d.line([(dxy[0] + math.cos(a) * r0, dxy[1] + math.sin(a) * r0),
                (dxy[0] + math.cos(a) * 21, dxy[1] + math.sin(a) * 21)],
               fill="#ffd23e" if k % 3 == 0 else "#8fa8c0")
    ang = (t * 9.0) if dial_fast else (t * 0.6)
    d.line([(dxy[0], dxy[1]), (dxy[0] + math.cos(ang) * 17, dxy[1] + math.sin(ang) * 17)], fill=GOLD, width=3)
    d.ellipse([dxy[0] - 4, dxy[1] - 4, dxy[0] + 4, dxy[1] + 4], fill="#ffd23e")
    d.point((dxy[0] - 1, dxy[1] - 1), fill="#fff3b0")
    # 把手
    hx = x1 - 30
    d.rectangle([hx - 4, y0 + 30, hx + 4, y0 + 62], fill="#c9a24a")
    d.rectangle([hx - 3, y0 + 31, hx - 1, y0 + 61], fill="#f2d98a")
    d.rectangle([hx - 7, y0 + 28, hx + 7, y0 + 34], fill="#e2c98e")
    d.rectangle([hx - 7, y0 + 58, hx + 7, y0 + 64], fill="#8a6a2a")
    # 通风格栅
    for k in range(3):
        yy = dy1 - 30 + k * 6
        d.rectangle([dx0 + 10, yy, dx0 + 34, yy + 2], fill="#141f2c")
        d.line([(dx0 + 10, yy + 3), (dx0 + 34, yy + 3)], fill="#3f5872")
    # 时间轴（今 ——●—— 30~50 年）
    if show_timeline:
        ly = y1 - 40
        tx0, tx1 = x0 + 32, x1 - 36
        d.line([(tx0, ly), (tx1, ly)], fill="#8fa8c0", width=2)
        for k in range(9):
            xx = tx0 + k * (tx1 - tx0) / 8
            d.line([(xx, ly - 3), (xx, ly + 3)], fill="#587592")
        d.rectangle([tx0 - 3, ly - 4, tx0 + 3, ly + 4], fill=GOLD)
        d.rectangle([tx1 - 3, ly - 4, tx1 + 3, ly + 4], fill="#8fa8c0")
        u = (t * 0.07) % 1.0
        ux = tx0 + u * (tx1 - tx0)
        d.ellipse([ux - 4, ly - 4, ux + 4, ly + 4], fill=GOLD)
        d.ellipse([ux - 2, ly - 2, ux + 2, ly + 2], fill="#fff3b0")
        P(d, (tx0, ly - 12), "今", 12, "#c9d8e8", anchor="mm")
        P(d, (tx1 + 4, ly - 12), "30~50年", 12, "#c9d8e8", anchor="rm")

    # 名牌
    if not iou:
        panel(d, cx - 56, y1 - 30, cx + 56, y1 - 10, fill="#16222f",
              border=GOLD if name_flash else "#8a6a3a", hi="#fff0c0", cut=2)
        P(d, (cx, y1 - 20), "责任准备金", 12, GOLD if name_flash else "#e2c98e", anchor="mm")
    # 借条：欠未来的账
    if iou:
        u = clamp(iou_u)
        dy = int((1 - eout(u)) * 10)
        px0, px1, py0, py1 = cx - 58, cx + 58, y0 + 58 + dy, y0 + 106 + dy
        d.rectangle([px0 + 2, py0 + 2, px1 + 2, py1 + 2], fill="#0d131c")
        d.rectangle([px0, py0, px1, py1], fill="#f3e4c8")
        d.rectangle([px0, py0, px1, py1], outline=RED_D, width=2)
        d.rectangle([cx - 3, py0 - 3, cx + 3, py0 + 2], fill="#8a2c22")   # 图钉
        P(d, (cx, py0 + 16), "欠未来的账", 12, RED_D, anchor="mm")
        d.line([(px0 + 12, py0 + 30), (px1 - 34, py0 + 30)], fill="#b09a78")
        d.line([(px0 + 12, py0 + 36), (px1 - 44, py0 + 36)], fill="#b09a78")
        # 小红章
        d.rectangle([px1 - 26, py1 - 22, px1 - 10, py1 - 8], outline=RED_D, width=2)
        P(d, (px1 - 18, py1 - 15), "欠", 12, RED_D, anchor="mm")

    if active:
        d.rectangle([x0 - 3, y0 - 3, x1 + 3, y1 + 5], outline=GOLD)
    # 开门金光
    if glow > 0:
        g = clamp(glow)
        for i in range(3):
            w = int((10 - i * 3) * g)
            d.line([(x1 - 12 + i * 4, y0 + 16), (x1 - 12 + i * 4 + 24 * g, y0 - 8)],
                   fill=mix("#2a3c52", GOLD_L, min(1.0, g - i * 0.2)))


def stage_safe_close(t):
    """39.66 – 52.88s：准备金近景（第二只口袋：存下来 → 三十年五十年 → 责任准备金 → 欠未来的账）"""
    init_safe_close()
    img = SAFE_BG.copy()
    d = ImageDraw.Draw(img)

    tag_plate(d, 240, 30, "第二只口袋 · 准备金", 12, fill="#e2c98e")

    # 金币从梁上落进保险柜顶
    if C(14) - 0.1 <= t < C(18) + 0.4:
        flow_coins(d, [(240, 48), (240, 60)], t, C(14) - 0.1, C(18) + 0.4, n=3, speed=72, r=3)

    name_flash = C(17) - 0.04 <= t < C(17) + 1.4
    iou_on = t >= C(18) - 0.05
    spin_on = C(17) - 0.04 <= t < C(18) - 0.05
    draw_big_safe(d, t, 240, 133, active=False, dial_fast=spin_on,
                  glow=(0.55 + 0.35 * math.sin(t * 6)) if C(17) - 0.04 <= t < C(18) - 0.05 else 0.0,
                  show_timeline=not iou_on, name_flash=name_flash, iou=iou_on,
                  iou_u=clamp((t - (C(18) - 0.05)) / 0.22))

    # 左：一张人寿保单
    draw_policy(d, 68, 188, t, glow=0.0, seal=False, seal_u=0.0)
    tag_plate(d, 68, 204, "人寿保单", 12, fill="#c9b88a")

    # 右：今年收的钱 → 20 年后才赔
    px0, py0, px1, py1 = 354, 80, 452, 198
    panel(d, px0, py0, px1, py1, fill="#141c26", border="#8a6a3a", hi="#fff0c0", cut=3)
    P(d, (403, py0 + 15), "今年收的钱", 12, "#cfe0ee", anchor="mm")
    coin(d, 403, py0 + 36, 8)
    for yy in range(py0 + 50, py1 - 44, 9):
        d.line([(403, yy), (403, yy + 3)], fill="#5a7c9a")
    d.rectangle([380, py0 + 68, 426, py0 + 84], fill="#141c26")
    P(d, (403, py0 + 76), "20年后", 12, GOLD, anchor="mm")
    d.line([(399, py1 - 50), (403, py1 - 44), (407, py1 - 50)], fill="#5a7c9a")
    coin(d, 403, py1 - 28, 4)
    P(d, (403, py1 - 12), "才赔出去", 12, "#ffb08a", anchor="mm")

    dust(d, t, n=38, seed=31, area=(10, 30, 470, 232), col="#ffd9a0", vmax=16)
    return img


def stage_nap(t):
    """67.0 – 76.72s：准备金近景 · 打盹 → 叫醒拿去投资 → 法律有规定"""
    init_safe_close()
    img = SAFE_BG.copy()
    d = ImageDraw.Draw(img)

    woke = t >= C(25) - 0.05

    # 左：缩水的金币（今天 → 几十年后）
    if t < C(25) + 0.9:
        k = clamp((t - 67.0) / 3.2)
        d.ellipse([64 - 12, 126 - 12, 64 + 12, 126 + 12], outline="#3a2a14")
        coin(d, 64, 126, 10)
        coin(d, 104, 166, max(3, int(10 - 6 * k)))
        d.line([(82, 136), (96, 158)], fill="#8a6a3a", width=1)
        d.line([(96, 158), (91, 155)], fill="#8a6a3a", width=1)
        d.line([(96, 158), (100, 153)], fill="#8a6a3a", width=1)
        P(d, (64, 150), "今天", 12, "#c9b88a", anchor="mm")
        P(d, (108, 186), "几十年后", 12, "#c9b88a", anchor="mm")
        if not woke:
            P(d, (92, 104), "躺着不动", 12, "#8fa3b8", anchor="mm")

    draw_big_safe(d, t, 240, 133, active=False, dial_fast=woke,
                  glow=(0.5 + 0.5 * math.sin(t * 7)) if woke else 0.0,
                  show_timeline=False, name_flash=woke)

    # Zzz
    if not woke:
        for k in range(3):
            ph = ((t - 67.0) * 0.55 + k / 3.0) % 1.0
            zx = int(282 + ph * 16)
            zy = int(54 - ph * 24)
            col = mix("#3a4a5e", "#c9d8e8", min(1.0, ph * 1.5))
            P(d, (zx, zy), "Z" if k % 2 else "z", 24 if k == 2 else 12, col, anchor="mm")

    # 右：沙漏
    sand_u = clamp(1.0 - (t - 67.0) / 3.4) if t < C(25) else 0.0
    draw_hourglass(d, 404, 98, 184, sand_u if not woke else 0.0, t)
    tag_plate(d, 404, 200, "30~50年", 12, fill="#e2c98e")

    # 醒了：拿去投资
    if woke:
        icon_gear(d, 206, 32, 15, ang=t * 2.4, col="#c9a24a", hub="#3a2a14")
        icon_gear(d, 228, 46, 9, ang=-t * 4.0, col="#8fa3b8", hub="#22303f")
        path = [(240, 58), (228, 46), (210, 34)]
        flow_coins(d, path, t, C(25) - 0.05, C(25) + 3.4, n=4, speed=110, r=3)
        tag_plate(d, 296, 30, "拿去投资", 12, fill="#f2d27a")
        if flash(t, C(25) - 0.05, 0.15):
            d.rectangle([258, 20, 334, 40], outline=GOLD_L)
    # 法律有明确规定
    if t >= C(26) - 0.05:
        u = pop(t, C(26) - 0.05, 0.24)
        yy = int(48 + (1 - u) * 14)
        icon_lawbook(d, 404, yy)
        tag_plate(d, 404, 76 + int((1 - u) * 4), "法律有规定", 12, fill="#f2d27a")
        if flash(t, C(26) - 0.05, 0.15):
            d.rectangle([378, yy - 16, 430, yy + 16], outline=GOLD_L)
    dust(d, t, n=36, seed=41, area=(10, 30, 470, 232), col="#ffd9a0", vmax=16)
    return img

# =====================================================================
#  镜头 2c：翻法条书（76.72 – 80.00s）
# =====================================================================
LAWBOOK_BG = None


def build_lawbook_bg():
    img = Image.new("RGB", (LW, LH), (20, 15, 11))
    d = ImageDraw.Draw(img)
    for i, y in enumerate(range(0, LH, 22)):
        c = (46 + (i % 2) * 6, 33 + (i % 2) * 4, 20)
        d.rectangle([0, y, LW, y + 21], fill=c)
        d.line([(0, y), (LW, y)], fill=(24, 16, 10))
        for x in range((i * 53) % 90, LW, 90):
            d.line([(x, y), (x, y + 21)], fill=(30, 20, 12))
    arr = vignette(np.asarray(img).astype(np.float32), 0.5, 0.5)
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))


def init_lawbook():
    global LAWBOOK_BG
    if LAWBOOK_BG is None:
        LAWBOOK_BG = build_lawbook_bg()


def stage_lawbook(t):
    """76.72 – 80.00s：翻法条书（《保险法》第一百零六条）+ 放大镜"""
    init_lawbook()
    img = LAWBOOK_BG.copy()
    d = ImageDraw.Draw(img)

    tag_plate(d, 240, 30, "翻法条 · 《保险法》", 12, fill="#e2c98e")

    # 书壳 + 纸页
    d.rectangle([94, 50, 386, 224], fill="#4a1f16")
    d.rectangle([94, 50, 386, 56], fill="#7a3a2a")
    d.rectangle([98, 54, 382, 220], fill="#2a130d")
    px0, px1, py0, py1 = 106, 374, 60, 214
    d.rectangle([px0, py0, px1, py1], fill="#e9dcc0")
    d.rectangle([px0, py0, px1, py0 + 3], fill="#fff6dc")
    # 页叠侧边
    for k in range(3):
        d.line([(px0 + 2, py1 + 2 + k), (px1 - 2, py1 + 2 + k)], fill=mix("#c9b98e", "#8a7a5a", k * 0.3))
    # 中缝阴影
    sx0, sx1 = 234, 246
    d.rectangle([sx0, py0, sx1, py1], fill="#cbbd9c")
    d.rectangle([sx0 + 3, py0, sx1 - 3, py1], fill="#a89a7c")
    d.line([(240, py0), (240, py1)], fill="#6a5a3e")
    lcx, rcx = (px0 + sx0) // 2, (sx1 + px1) // 2

    # 左页：《保险法》/ 第一百零六条 + 条文行
    P(d, (lcx, 86), "《保险法》", 24, "#2a2118", anchor="mm")
    P(d, (lcx, 112), "第一百零六条", 12, "#6a3a22", anchor="mm")
    d.line([(lcx - 36, 124), (lcx + 36, 124)], fill="#8a6a3a")
    for k in range(6):
        yy = 138 + k * 10
        ln = 86 if k % 3 else 62
        d.line([(px0 + 14, yy), (px0 + 14 + ln, yy)], fill="#b8a888")
    # 右页：条文
    for k in range(9):
        yy = 78 + k * 13
        ln = 108 if k % 4 != 3 else 74
        d.line([(sx1 + 12, yy), (sx1 + 12 + ln, yy)], fill="#b8a888")
    # 高亮行「保险资金运用必须稳健」
    hx0, hx1, hy0, hy1 = sx1 + 2, px1 - 6, 105, 123
    d.rectangle([hx0, hy0, hx1, hy1], fill="#f7df86")
    P(d, ((hx0 + hx1) // 2, (hy0 + hy1) // 2), "资金运用必须稳健", 12, "#3a2a10", anchor="mm")

    # 翻页动画（三次）
    for ft in (C(27) - 0.05, C(27) + 0.42, C(27) + 0.86):
        u = clamp((t - ft) / 0.30)
        if 0 < u < 1:
            if u < 0.5:
                xe = 374 - (374 - 240) * eio(u * 2)
            else:
                xe = 240 - (240 - 106) * eio((u - 0.5) * 2)
            lift = int(math.sin(math.pi * u) * 8)
            d.polygon([(240, py0 - lift + 2), (xe, py0 + 4), (xe, py1 - 2), (240, py1 + 2)],
                      fill="#ece1c4", outline="#b8a67e")
            d.line([(240, py0 - lift + 2), (xe, py0 + 4)], fill="#fff6dc")

    # 放大镜：从左上滑到高亮行
    mp = eio(clamp((t - (C(27) - 0.05)) / 0.55))
    mx = 178 + (rcx - 178) * mp
    my = 120 + ((hy0 + hy1) // 2 - 120) * mp
    # 镜柄
    d.line([(mx + 22, my + 22), (mx + 46, my + 46)], fill="#2a1408", width=9)
    d.line([(mx + 22, my + 22), (mx + 46, my + 46)], fill="#8a5a30", width=5)
    # 镜片（透明不遮字，只画圈 + 反光）
    d.ellipse([mx - 30, my - 30, mx + 30, my + 30], outline="#c9a24a", width=4)
    d.ellipse([mx - 31, my - 31, mx + 31, my + 31], outline="#5a4420")
    d.ellipse([mx - 27, my - 27, mx + 27, my + 27], outline="#dff3fb")
    d.arc([mx - 22, my - 22, mx + 22, my + 22], 200, 250, fill="#ffffff", width=3)
    d.arc([mx - 22, my - 22, mx + 22, my + 22], 100, 130, fill="#e8f6ff", width=2)

    # 亮点：条文上浮起的小光点（突出“写得明白”）
    for k in range(3):
        ph = ((t * 1.3) + k * 0.33) % 1.0
        fx = hx0 + 10 + k * 30
        fy = hy0 - 4 - ph * 14
        if ph < 0.9:
            d.point((fx, fy), fill=mix("#f7df86", "#fffbe0", 1 - ph))

    dust(d, t, n=30, seed=53, area=(10, 36, 470, 232), col="#ffe6b0", vmax=16)
    return img

STELE_BG = None


def build_stele_bg():
    img = Image.new("RGB", (LW, LH), (14, 18, 26))
    d = ImageDraw.Draw(img)
    # 石砖墙
    bh, bw = 13, 30
    for r, y in enumerate(range(0, 216, bh)):
        off = (r % 2) * (bw // 2)
        for x in range(-off, LW, bw):
            c = (26 + ((x // bw + r) % 3) * 3, 32 + ((x // bw + r) % 2) * 3, 44)
            d.rectangle([x + 1, y + 1, x + bw - 1, y + bh - 1], fill=c)
            d.line([(x, y), (x + bw, y)], fill=(11, 14, 21))
            d.line([(x, y), (x, y + bh)], fill=(11, 14, 21))
    # 地面
    d.rectangle([0, 216, LW, LH], fill=(15, 19, 27))
    for x in range(0, LW, 34):
        d.line([(x, 216), (x - 16, LH)], fill=(10, 13, 19))
    d.line([(0, 216), (LW, 216)], fill=(40, 48, 62))
    # 两侧石柱
    for (px0, px1) in ((0, 24), (456, 480)):
        d.rectangle([px0, 34, px1, 224], fill=(38, 44, 58))
        d.rectangle([px0 + 2, 34, px0 + 6, 224], fill=(58, 66, 84))
        d.rectangle([px0 - 2 if px0 == 0 else px0, 28, px1 + (2 if px1 == 480 else 0), 40], fill=(52, 60, 76))
        d.rectangle([px0 - 2 if px0 == 0 else px0, 216, px1 + (2 if px1 == 480 else 0), 228], fill=(52, 60, 76))
        for yy in range(52, 212, 22):
            d.line([(px0 + 8, yy), (px1 - 6, yy)], fill=(30, 36, 48))
    # 吊链
    for cx in (190, 290):
        d.line([(cx, 0), (cx, 46)], fill=(46, 54, 68))
        for yy in range(2, 46, 5):
            d.point((cx, yy), fill=(96, 106, 124))
    arr = np.asarray(img).astype(np.float32)
    arr = FK.light_cone(arr, cx=266)
    arr = vignette(arr, 0.36, 0.6)
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))


def init_stele():
    global STELE_BG
    if STELE_BG is None:
        STELE_BG = build_stele_bg()


CARD_X = [10, 126, 242, 358]
CARD_Y0, CARD_Y1 = 156, 246
CARD_COL = ["#59c2d6", "#ffd23e", "#5fbf7a", "#b08ae0"]


def draw_law_card(d, i, t, t_in):
    u = pop(t, t_in, 0.24)
    if u <= 0:
        return
    dy = int((1 - u) * 16)
    x0 = CARD_X[i]; x1 = x0 + 108; y0, y1 = CARD_Y0 + dy, CARD_Y1 + dy
    cx = (x0 + x1) // 2
    col = CARD_COL[i]
    panel(d, x0, y0, x1, y1, fill="#0e141e", border=col, hi="#ffffff", cut=3)
    # 顶部小序号
    P(d, (x0 + 8, y0 + 6), str(i + 1), 12, col, anchor="la")
    icy = y0 + 30
    if i == 0:
        icon_bank(d, cx, icy, col=col)
    elif i == 1:
        icon_bond(d, cx - 30, icy)
        icon_stock(d, cx, icy)
        icon_fund(d, cx + 30, icy)
    elif i == 2:
        icon_house(d, cx, icy)
    else:
        icon_scroll_gear(d, cx, icy)
    if i == 3:
        P(d, (cx, y0 + 58), "国家规定的", 12, CREAM, anchor="mm")
        P(d, (cx, y0 + 74), "其他形式", 12, CREAM, anchor="mm")
    else:
        lab = ["银行存款", "债券 股票 基金", "不动产"][i]
        P(d, (cx, y0 + 68), lab, 12, CREAM, anchor="mm")
    if flash(t, t_in, 0.16):
        d.rectangle([x0 - 2, y0 - 2, x1 + 2, y1 + 2], outline="#fff3c0", width=2)


def stage_stele(t):
    init_stele()
    img = STELE_BG.copy()
    d = ImageDraw.Draw(img)

    # ---------- 石碑 ----------
    sx0, sy0, sx1, sy1 = 172, 36, 360, 146
    d.rectangle([sx0 - 2, sy0 - 2, sx1 + 2, sy1 + 2], fill="#0b0e15")
    d.rectangle([sx0, sy0, sx1, sy1], fill="#5a6274")
    d.rectangle([sx0 + 3, sy0 + 3, sx1 - 3, sy1 - 3], fill="#757f94")
    d.line([(sx0 + 4, sy0 + 4), (sx1 - 4, sy0 + 4)], fill="#a8b2c6")
    d.line([(sx0 + 4, sy0 + 4), (sx0 + 4, sy1 - 4)], fill="#a8b2c6")
    d.line([(sx0 + 4, sy1 - 4), (sx1 - 4, sy1 - 4)], fill="#474f60")
    d.rectangle([sx0 + 9, sy0 + 9, sx1 - 9, sy1 - 9], outline="#4c5466")
    # 裂纹
    d.line([(sx0 + 16, sy0 + 84), (sx0 + 26, sy0 + 92), (sx0 + 22, sy0 + 98)], fill="#4c5466")
    d.line([(sx1 - 20, sy0 + 14), (sx1 - 24, sy0 + 22)], fill="#4c5466")

    cx = 266
    if t >= C(27) - 0.04:
        P(d, (cx, 56), "《保险法》", 24, "#ffe2a0", anchor="mm")
        P(d, (cx, 82), "第一百零六条", 24, "#f6e7c8", anchor="mm")
        d.line([(222, 97), (310, 97)], fill="#c9b88a")
        if t >= C(28) - 0.04:
            P(d, (cx, 110), "保险资金运用必须稳健", 12, "#ffe98a", anchor="mm")
            P(d, (cx, 126), "遵循安全性原则", 12, "#f2e6c8", anchor="mm")
        # 红印
        if t >= C(27) + 0.35:
            d.rectangle([324, 116, 348, 140], fill="#9a2c22")
            d.rectangle([326, 118, 346, 138], outline="#e2a08a")
            P(d, (336, 128), "法", 12, "#ffe2c8", anchor="mm")
        if flash(t, C(27) - 0.04, 0.16) or flash(t, C(28) - 0.04, 0.14):
            d.rectangle([sx0 - 2, sy0 - 2, sx1 + 2, sy1 + 2], outline=GOLD_L, width=2)
    else:
        P(d, (cx, 70), "？", 24, "#39414f", anchor="mm")
        P(d, (cx, 104), "？ ？ ？", 12, "#39414f", anchor="mm")

    # ---------- 四类投向卡 ----------
    t_in = [C(30), C(31), C(32), C(33)]
    for i in range(4):
        draw_law_card(d, i, t, t_in[i])
    # 34：“那实际投了多少？” —— 四张卡依次闪一下
    if t >= C(34):
        for i in range(4):
            if flash(t, C(34) + i * 0.18, 0.16):
                x0 = CARD_X[i]; x1 = x0 + 108
                d.rectangle([x0 - 2, CARD_Y0 - 2, x1 + 2, CARD_Y1 + 2], outline=GOLD_L, width=2)
    # 石厅飘尘 + 石柱火把微闪
    dust(d, t, n=42, seed=11, area=(8, 8, 472, 232), col="#cfe2f2", vmax=20)
    for k, fx in enumerate((18, 462)):
        fl = 0.6 + 0.4 * math.sin(t * (9.0 + k) + k * 2.1)
        d.rectangle([fx - 2, 92, fx + 2, 98], fill="#3a2a18")
        d.rectangle([fx - 2, 88 - int(2 * fl), fx + 2, 92], fill=mix("#c8571e", "#ffe08a", fl))
        d.rectangle([fx - 1, 86 - int(2 * fl), fx + 1, 89], fill="#fff0b0")
    return img

# =====================================================================
#  镜头 3：险资分配盘（97.92 – 128.60s）
# =====================================================================
ALLOC_BG = None
ALLOC_ROWS = [
    # (标签, 百分比, 颜色, 出现时刻)
    ("债券", 50.4, "#d9a23a", None),
    ("银行存款", 8.2, "#4fb3c9", None),
    ("股票", 10.1, "#d4553e", None),
    ("基金", 5.3, "#e08a3c", None),
    ("长期股权投资", 7.6, "#8d6cc0", None),
    ("其他·不动产", 18.4, "#5c8a72", None),
]


ROW_ICONS = [
    lambda dd, cx, cy: icon_bond(dd, cx, cy),
    lambda dd, cx, cy: icon_bank(dd, cx, cy),
    lambda dd, cx, cy: icon_stock(dd, cx, cy),
    lambda dd, cx, cy: icon_fund(dd, cx, cy),
    lambda dd, cx, cy: icon_shop(dd, cx, cy),
    lambda dd, cx, cy: icon_house(dd, cx, cy),
]


def build_alloc_bg():
    img = Image.new("RGB", (LW, LH), (12, 18, 28))
    d = ImageDraw.Draw(img)
    for x in range(0, LW, 24):
        d.line([(x, 0), (x, LH)], fill=(17, 25, 38))
    for y in range(0, LH, 24):
        d.line([(0, y), (LW, y)], fill=(17, 25, 38))
    # 台面木边（底部）
    d.rectangle([0, 236, LW, LH], fill=(30, 22, 14))
    d.line([(0, 236), (LW, 236)], fill=(96, 68, 40))
    for x in range(0, LW, 46):
        d.line([(x, 236), (x + 18, LH)], fill=(20, 14, 9))
    # 四角铆钉装饰
    for (x, y) in ((8, 60), (472, 60), (8, 230), (472, 230)):
        d.rectangle([x - 2, y - 2, x + 2, y + 2], fill=(60, 76, 96))
    arr = vignette(np.asarray(img).astype(np.float32), 0.34, 0.62)
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))


def init_alloc():
    global ALLOC_BG
    if ALLOC_BG is None:
        ALLOC_BG = build_alloc_bg()


def stage_alloc(t):
    init_alloc()
    img = ALLOC_BG.copy()
    d = ImageDraw.Draw(img)

    # 顶部两盏吊灯
    for lx in (54, 426):
        d.line([(lx, 0), (lx, 26)], fill="#2a2018")
        FK._draw_lamp(d, lx, 26, 38, 0.92 + 0.08 * math.sin(t * 5 + lx))

    # ---------- 抬头 ----------
    tag_plate(d, 246, 26, "2025年末 · 保险资金运用余额", 12, fill="#e2c98e")
    # 大数字：38.48万亿
    if t < C(35) - 0.05:
        big_num(d, 246, 58, "— — —", 24, "#3a4c60")
    else:
        if t < C(36):
            v = roll_value((t - C(35)) / 1.8, 38.48, "{:.2f}")
        else:
            v = "38.48"
        big_num(d, 246, 58, v + "万亿", 24, GOLD)
        if flash(t, C(36), 0.18):
            d.rectangle([182, 42, 310, 74], outline=GOLD_L)

    # ---------- 六行分配条 ----------
    row_t = [C(37), C(38), C(39), C(39) + 1.12, C(41), C(42)]
    hl = t >= C(43) - 0.02
    for i, (lab, pct, col, _) in enumerate(ALLOC_ROWS):
        y = 92 + i * 20
        t_in = row_t[i]
        if t < t_in:
            # 占位轨
            d.rectangle([130, y - 5, 300, y + 5], fill=(18, 26, 38), outline=(26, 36, 50))
            mini_icon(d, 119, y, ROW_ICONS[i], dim=True)
            P(d, (40, y), lab, 12, "#39485a", anchor="lm")
            continue
        u = eout(clamp((t - t_in) / 0.55))
        width = int(round(pct / 50.4 * 170 * u))
        c_bar = col
        c_txt = "#ffe9a8"
        if hl and i in (2, 3):
            c_bar = mix(col, "#1a2432", 0.62)
            c_txt = "#6f7a88"
        # 轨道
        d.rectangle([130, y - 5, 300, y + 5], fill=(18, 26, 38), outline=(26, 36, 50))
        # 行图标
        mini_icon(d, 119, y, ROW_ICONS[i], dim=(hl and i in (2, 3)))
        # 条
        if width > 0:
            d.rectangle([130, y - 5, 130 + width, y + 5], fill="#120d06")
            d.rectangle([130, y - 4, 130 + width, y + 4], fill=c_bar)
            d.line([(130, y - 4), (130 + width, y - 4)], fill=mix(c_bar, "#ffffff", 0.45))
            d.line([(130, y + 4), (130 + width, y + 4)], fill=mix(c_bar, "#000000", 0.45))
            # 金条分节纹
            for xx in range(140, 130 + width, 12):
                d.line([(xx, y - 3), (xx, y + 3)], fill=mix(c_bar, "#000000", 0.25))
        P(d, (40, y), lab, 12, CREAM if not (hl and i in (2, 3)) else "#6f7a88", anchor="lm")
        P(d, (308, y), f"{pct}%", 12, c_txt, anchor="lm")
        if flash(t, t_in, 0.18):
            d.rectangle([12, y - 10, 372, y + 10], outline=GOLD_L)

    # ---------- 股票 + 基金 合计 15.4% ----------
    if t >= C(40) - 0.04 and not hl:
        u = pop(t, C(40) - 0.04, 0.2)
        bx = 384
        d.line([(bx + 4, 124), (bx, 124), (bx, 160), (bx + 4, 160)], fill=GOLD, width=2)
        P(d, (bx + 8, 128), "两项", 12, "#c9b88a", anchor="lm")
        P(d, (bx + 8, 146), "15.4%", 12, GOLD, anchor="lm")
        if flash(t, C(40) - 0.04, 0.16):
            d.rectangle([6, 122, 376, 170], outline=GOLD_L)

    # ---------- 大头不在股市，在债券 ----------
    if hl:
        if int(t * 5) % 2 == 0:
            d.rectangle([6, 80, 372, 104], outline=GOLD, width=2)
        # “大头” 印章
        d.rectangle([388, 86, 436, 106], fill=RED_D)
        P(d, (412, 96), "大头", 12, "#ffe2c8", anchor="mm")
        # 小箭头指向债券条
        d.line([(376, 96), (386, 96)], fill=RED, width=2)
        d.line([(380, 92), (386, 96), (380, 100)], fill=RED, width=2)
        # 股票基金两行上的斜杠（不是主力）
        for i in (2, 3):
            y = 92 + i * 20
            d.line([(142, y - 5), (182, y + 5)], fill=(26, 36, 50), width=1)

    # ---------- 合同条 ----------
    if t >= C(44) - 0.04:
        u = pop(t, C(44) - 0.04, 0.22)
        dy = int((1 - u) * 8)
        py = 214 + dy
        # 小合同纸
        d.rectangle([160, py - 10, 178, py + 10], fill="#f3e4c8")
        d.rectangle([160, py - 10, 178, py + 10], outline="#8a6a3a")
        d.line([(163, py - 5), (175, py - 5)], fill="#8a6a3a")
        d.line([(163, py), (175, py)], fill="#8a6a3a")
        d.line([(163, py + 5), (171, py + 5)], fill="#8a6a3a")
        d.rectangle([170, py + 3, 176, py + 8], fill=RED)
        P(d, (186, py), "赔付时间，写在合同里", 12, "#ffe9b0", anchor="lm")
    # 常驻：飘尘 + 四角指示灯呼吸
    dust(d, t, n=36, seed=17, area=(10, 42, 470, 232), col="#9fc0e0", vmax=18)
    for k, (lx, ly) in enumerate(((8, 60), (472, 60), (8, 230), (472, 230))):
        b = 0.5 + 0.5 * math.sin(t * 2.6 + k * 1.7)
        d.rectangle([lx - 2, ly - 2, lx + 2, ly + 2],
                    fill=mix("#2a3446", "#ffd97a" if k % 2 == 0 else "#7fe0a8", b))
    return img

# =====================================================================
#  镜头 4：监管室 · 两个数（128.60 – 151.22s）
# =====================================================================
CTRL_BG = None


def build_ctrl_bg():
    img = Image.new("RGB", (LW, LH), (13, 19, 29))
    d = ImageDraw.Draw(img)
    # 钢板墙
    for x in range(0, LW, 80):
        d.line([(x, 0), (x, 232)], fill=(21, 29, 42))
        d.line([(x + 1, 0), (x + 1, 232)], fill=(16, 23, 34))
    for y in (70, 132, 194):
        d.line([(0, y), (LW, y)], fill=(21, 29, 42))
    for x in range(0, LW, 80):
        for y in (70, 132, 194):
            d.point((x + 4, y + 4), fill=(70, 92, 116))
            d.point((x - 3, y + 4), fill=(70, 92, 116))
    # 地面
    d.rectangle([0, 232, LW, LH], fill=(10, 14, 21))
    d.line([(0, 232), (LW, 232)], fill=(46, 62, 82))
    for x in range(0, LW, 40):
        d.line([(x, 232), (x - 20, LH)], fill=(7, 10, 16))
    arr = np.asarray(img).astype(np.float32)
    arr = FK.light_cone(arr, cx=266)
    arr = vignette(arr, 0.36, 0.6)
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))


def init_ctrl():
    global CTRL_BG
    if CTRL_BG is None:
        CTRL_BG = build_ctrl_bg()


def draw_eye(d, cx, cy, t, w=34, h=15):
    """顶上的监管之眼（会眨）"""
    blink = (int(t * 30) % 96) < 4
    if blink:
        d.line([(cx - w, cy), (cx + w, cy)], fill="#59c2d6", width=2)
        return
    pts_top = []
    pts_bot = []
    for k in range(0, 21):
        u = k / 20.0
        x = cx - w + 2 * w * u
        dy = math.sin(math.pi * u) * h
        pts_top.append((x, cy - dy))
        pts_bot.append((x, cy + dy))
    d.polygon(pts_top + pts_bot[::-1], fill="#0f1c2a", outline="#59c2d6")
    d.line(pts_top, fill="#8be7f2")
    # 眼球（左右轻微扫视）
    ex = cx + int(math.sin(t * 0.9) * 6)
    d.ellipse([ex - 8, cy - 8, ex + 8, cy + 8], fill=GOLD)
    d.ellipse([ex - 3, cy - 3, ex + 3, cy + 3], fill="#0d1420")
    d.point((ex - 4, cy - 4), fill="#fff3b0")


def stage_ctrl(t):
    init_ctrl()
    img = CTRL_BG.copy()
    d = ImageDraw.Draw(img)

    # ---------- 顶：监管之眼 ----------
    draw_eye(d, 240, 38, t)
    tag_plate(d, 240, 62, "监管", 12, fill="#9fd8e6", ink="#0f1c2a")

    # ---------- 左面板：偿付能力充足率 ----------
    x0, y0, x1, y1 = 14, 80, 236, 224
    left_on = C(45) - 0.05 <= t < C(51)
    panel(d, x0, y0, x1, y1, fill="#0b141f", border="#f0c25c" if left_on else "#456685",
          hi="#a8c8e0", cut=4)
    P(d, (125, 93), "偿付能力充足率", 12, "#e7f1fb", anchor="mm")
    P(d, (125, 107), "2025年末 · 全国平均", 12, "#7fa3c2", anchor="mm")
    ccx, ccy, R = 125, 170, 50
    # 半圆表盘
    d.arc([ccx - R, ccy - R, ccx + R, ccy + R], 180, 360, fill="#5a7c9a", width=2)
    for k in range(11):
        a = math.pi + k * math.pi / 10
        r0 = R - (6 if k % 5 == 0 else 3)
        d.line([(ccx + math.cos(a) * r0, ccy + math.sin(a) * r0),
                (ccx + math.cos(a) * R, ccy + math.sin(a) * R)], fill="#5a7c9a")
    # 红线 100%（正中）
    red_on = t >= C(49) - 0.04
    d.line([(ccx, ccy), (ccx, ccy - R)], fill="#ff5a4a" if red_on else "#a04036",
           width=3 if red_on else 2)
    if red_on:
        P(d, (150, 126), "红线 100%", 12, "#ff7a6a", anchor="lm")
        if flash(t, C(49) - 0.04, 0.2):
            d.rectangle([x0 + 2, y0 + 2, x1 - 2, y1 - 2], outline="#ff9a8a", width=2)
    # C(50)：指针到红线之间那段绿色弧 = 高出红线
    if t >= C(50) - 0.03:
        d.arc([ccx - (R - 9), ccy - (R - 9), ccx + (R - 9), ccy + (R - 9)], 272, 342,
              fill="#7fe0a8", width=6)
        tag_plate(d, 198, 186, "高出红线", 12, fill="#bfe8c8", ink="#0f2418")
        if flash(t, C(50) - 0.03, 0.22):
            d.rectangle([x0 + 2, y0 + 2, x1 - 2, y1 - 2], outline="#9ff0b8", width=2)
    # 指针
    if t >= C(48) - 0.04:
        val = 181.1 * eout(clamp((t - (C(48) - 0.04)) / 1.5))
    else:
        val = 0.0
    ang = math.pi + (val / 200.0) * math.pi
    d.line([(ccx, ccy), (ccx + math.cos(ang) * 41, ccy + math.sin(ang) * 41)], fill=GOLD, width=2)
    d.ellipse([ccx - 4, ccy - 4, ccx + 4, ccy + 4], fill="#1a1206")
    d.ellipse([ccx - 2, ccy - 2, ccx + 2, ccy + 2], fill=GOLD)
    # 大数字
    if t >= C(48) - 0.04:
        big_num(d, ccx, 200, roll_value(clamp((t - (C(48) - 0.04)) / 1.5), 181.1, "{:.1f}") + "%", 24, GOLD)
    else:
        big_num(d, ccx, 200, "— —", 24, "#3a4c60")

    # ---------- 右面板：投资收益率 ----------
    rx0, ry0, rx1, ry1 = 244, 80, 466, 224
    right_on = t >= C(51) - 0.05
    panel(d, rx0, ry0, rx1, ry1, fill="#0b141f", border="#f0c25c" if right_on else "#456685",
          hi="#a8c8e0", cut=4)
    P(d, (355, 93), "投资收益率", 12, "#e7f1fb", anchor="mm")
    P(d, (355, 107), "2025年 · 上市险企平均", 12, "#7fa3c2", anchor="mm")
    # 走势箭头（逐段画出）
    pts = [(280, 186), (306, 178), (330, 184), (354, 162), (380, 170), (408, 136), (430, 122)]
    if t >= C(52) - 0.04:
        p = clamp((t - (C(52) - 0.04)) / 1.9)
        # 画到第几段
        segs = len(pts) - 1
        k = p * segs
        full = int(k)
        poly = pts[:full + 1]
        if full < segs:
            x0_, y0_ = pts[full]; x1_, y1_ = pts[full + 1]
            frac = k - full
            poly = poly + [(x0_ + (x1_ - x0_) * frac, y0_ + (y1_ - y0_) * frac)]
        if len(poly) >= 2:
            d.line(poly, fill="#7fe0a8", width=3)
        # 箭头
        if p > 0.96:
            ax, ay = pts[-1]
            d.line([(ax - 8, ay + 2), (ax, ay), (ax - 4, ay + 9)], fill="#7fe0a8", width=3)
        # 轴
        d.line([(272, 190), (438, 190)], fill="#456685")
        for xx in (272, 438):
            d.line([(xx, 190), (xx, 186)], fill="#456685")
    if t >= C(53) - 0.04:
        big_num(d, 355, 142, roll_value(clamp((t - (C(53) - 0.04)) / 0.7), 5.4, "{:.1f}") + "%", 24, "#8ff0b8")
        if flash(t, C(53) - 0.04, 0.2):
            d.rectangle([rx0 + 2, ry0 + 2, rx1 - 2, ry1 - 2], outline="#a8f0c8", width=2)
    else:
        big_num(d, 355, 142, "— —", 24, "#3a4c60")

    # ---------- 赚的钱补回准备金 ----------
    if t >= C(54) - 0.04:
        u = pop(t, C(54) - 0.04, 0.22)
        dy = int((1 - u) * 6)
        icon_safe_mini(d, 292, 206 + dy, 0.9)
        ax = 310 + dy * 0
        d.line([(312, 206 + dy), (334, 206 + dy)], fill=GOLD, width=2)
        d.line([(328, 202 + dy), (334, 206 + dy), (328, 210 + dy)], fill=GOLD, width=2)
        P(d, (340, 206 + dy), "补回准备金", 12, "#ffe9a8", anchor="lm")
        if flash(t, C(54) - 0.04, 0.16):
            d.rectangle([270, 190, 460, 222], outline=GOLD_L)
    # 常驻：飘尘 + 仪表指示灯
    dust(d, t, n=36, seed=23, area=(10, 52, 470, 230), col="#9fd8e6", vmax=18)
    for k, (lx, ly, cc) in enumerate(((24, 112, "#7fe0a8"), (24, 116, "#ffb46a"),
                                      (456, 112, "#7fe0a8"), (456, 116, "#ffb46a"))):
        b = 0.5 + 0.5 * math.sin(t * (3.1 if k % 2 else 2.2) + k * 1.3)
        d.rectangle([lx - 1, ly - 1, lx + 1, ly + 1], fill=mix("#22303e", cc, b))
    return img

def stage_return(t):
    """151.22s – 结尾：夜市大桌子 · 保单 + 总结 + 结尾落版"""
    img, d = street_bg(t)
    draw_hero_left(d)
    hero_perform(d, t, [(C(56), C(60) - 0.05, "point"),   # 三格木架 + 最大一块 → 指向桌上
                        (C(61), C(62) - 0.05, "raise"),    # 别只看广告 → 摊手
                        (C(62) - 0.05, C(63) - 0.02, "point"),
                        (C(65), 999.0, "raise")])          # 守 / 片尾 → 挥手
    # 黑团：63 气泡时挤眼，64 金板拍下被压扁，65 弹回
    eyes = "open"
    sqv = 0.0
    if C(63) + 0.5 <= t < C(64) - 0.04:
        eyes = "squint"
    if C(64) - 0.04 <= t < C(65) - 0.05:
        sqv = eout(clamp((t - (C(64) - 0.04)) / 0.12))
        eyes = "closed"
    elif t >= C(65) - 0.05:
        v = clamp((t - (C(65) - 0.05)) / 0.55)
        sqv = max(0.0, (1 - eout(v)) * math.cos(v * 5.2))
        eyes = "open" if v > 0.3 else "closed"
    draw_blob2(d, t, 1.0, squash=sqv, eyes=eyes)

    # 桌上左右两摞金币（保持样片的收尾气氛）
    for (cx0, cx1, yb, nn) in ((168, 196, 182, 4), (286, 312, 182, 4)):
        draw_coin_stack(d, cx0, cx1, yb, nn)

    # ---------- 保单卷轴 ----------
    glow = 0.0
    if t >= C(65) - 0.05:
        glow = clamp((t - (C(65) - 0.05)) / 0.25)
    seal = t >= C(65) + 0.30
    draw_policy(d, 240, 186, t, glow=glow, seal=seal, seal_u=(t - (C(65) + 0.30)) / 0.22)

    # ---------- 上方三格木架 ----------
    rack_on = t < C(61) - 0.04
    rack_y0, rack_y1 = 60, 100
    if rack_on:
        d.rectangle([114, rack_y0 - 2, 366, rack_y1 + 2], fill="#1a120a")
        d.rectangle([116, rack_y0, 364, rack_y1], fill="#6b4526")
        d.line([(116, rack_y0 + 1), (364, rack_y0 + 1)], fill="#9a6a3c")
        cells = [(121, 197, "赔给别人", C(56)),
                 (203, 279, "准备金", C(57)),
                 (285, 361, "工资房租", C(58))]
        for i, (cx0, cx1, lab, t_in) in enumerate(cells):
            on = t >= t_in
            d.rectangle([cx0, rack_y0 + 6, cx1, rack_y1 - 6],
                        fill="#1b2a1c" if on else "#131a14",
                        outline=GOLD if on else "#3a4a38")
            P(d, ((cx0 + cx1) // 2, (rack_y0 + rack_y1) // 2), lab, 12,
              "#ffe98a" if on else "#56685a", anchor="mm")
            if on:
                u = pop(t, t_in, 0.2)
                tx = (cx0 + cx1) // 2
                # 保单飞出一枚金币
                if u < 1:
                    coin(d, 240 + (tx - 240) * eio(u), 128 + (78 - 128) * eio(u), 3)
                if flash(t, t_in, 0.16):
                    d.rectangle([cx0 - 2, rack_y0 + 4, cx1 + 2, rack_y1 - 4], outline=GOLD_L, width=2)

    # ---------- 58：最大的一块 ----------
    if C(59) - 0.04 <= t < C(60) - 0.02:
        u = pop(t, C(59) - 0.04, 0.22)
        dy = int((1 - u) * 10)
        d.rectangle([112, 102 + dy, 368, 124 + dy], fill="#1a1206")
        d.rectangle([114, 104 + dy, 366, 122 + dy], fill="#d9a23a")
        d.line([(115, 105 + dy), (365, 105 + dy)], fill="#ffe9a8")
        P(d, (240, 113 + dy), "最大一块：债券 · 存款 · 股票基金", 12, "#241708", anchor="mm")
        if flash(t, C(59) - 0.04, 0.16):
            d.rectangle([110, 100 + dy, 370, 126 + dy], outline="#fff3c0", width=2)

    # ---------- 60：别只看广告（一个“广告”牌被打叉）----------
    if C(61) - 0.04 <= t < C(62) - 0.02:
        panel(d, 168, 66, 312, 96, fill="#241a10", border="#8a6a3a", hi="#fff0c0", cut=2)
        P(d, (240, 81), "只看广告？", 12, "#c9b88a", anchor="mm")
        d.line([(196, 70), (284, 92)], fill=RED, width=2)
        d.line([(284, 70), (196, 92)], fill=RED, width=2)

    # ---------- 61：挑公司看三样 ----------
    if C(62) - 0.04 <= t < C(64) - 0.02:
        tags = [("偿付能力 181.1%", 96, C(62) - 0.04),
                ("投资收益率 5.4%", 240, C(62) + 1.15),
                ("钱放哪？", 400, C(62) + 2.35)]
        for (txt, tx, t_in) in tags:
            if t >= t_in:
                u = pop(t, t_in, 0.2)
                dy = int((1 - u) * 8)
                w = int(FK.tw(d, txt, 12)) + 14
                tag_plate(d, tx, 80 + dy, txt, 12, fill="#f2d27a")
                if flash(t, t_in, 0.14):
                    d.rectangle([tx - w // 2 - 2, 70 + dy, tx + w // 2 + 2, 90 + dy], outline=GOLD_L)

    # ---------- 62：黑团气泡“拿你的钱去炒股？” ----------
    if C(63) + 0.5 <= t < C(64) - 0.02:
        u = pop(t, C(63) + 0.5, 0.2)
        by = 98 + int((1 - u) * 6)
        panel(d, 374, by, 472, by + 34, fill="#10202c", border="#f0c25c", hi="#fff0c0", cut=3)
        P(d, (423, by + 11), "拿你的钱", 12, "#cfe0ee", anchor="mm")
        P(d, (423, by + 25), "去炒股？", 12, "#ff8a6a", anchor="mm")
        d.polygon([(392, by + 34), (406, by + 34), (388, by + 46)], fill="#f0c25c")
        d.polygon([(393, by + 34), (404, by + 34), (390, by + 43)], fill="#10202c")

    # ---------- 63：一半多买了债券（金条拍桌）----------
    if C(64) - 0.04 <= t < C(65) - 0.06:
        u = pop(t, C(64) - 0.04, 0.22)
        dy = int((1 - u) * 12)
        y0, y1 = 58 + dy, 108 + dy
        d.rectangle([112, y0 - 2, 368, y1 + 2], fill="#1a1206")
        d.rectangle([114, y0, 366, y1], fill="#d9a23a")
        d.line([(115, y0 + 1), (365, y0 + 1)], fill="#ffe9a8")
        d.line([(115, y1 - 1), (365, y1 - 1)], fill="#8a6a2a")
        d.rectangle([114, y0, 142, y1], fill="#c9922e")
        P(d, (240, y0 + 20), "债券 50.4%", 24, "#241708", anchor="mm")
        P(d, (240, y0 + 40), "一半多买了债券", 12, "#3a2610", anchor="mm")
        if flash(t, C(64) - 0.04, 0.16):
            d.rectangle([110, y0 - 4, 370, y1 + 4], outline="#fff3c0", width=2)

    # ---------- 64：池子里转（金币绕保单转圈）----------
    if C(60) - 0.02 <= t < C(64) - 0.04 or t >= C(65) - 0.05:
        ccx, ccy = 240, 156
        rx, ry = 62, 19
        # 椭圆池子轨迹
        if C(60) - 0.02 <= t < C(64) - 0.04:
            d.ellipse([ccx - rx, ccy - ry, ccx + rx, ccy + ry], outline="#2c4a62")
        if not (C(64) - 0.04 <= t < C(65) - 0.05):
            for k in range(12):
                a = t * 1.5 + k * math.pi / 6
                px = ccx + math.cos(a) * rx
                py = ccy + math.sin(a) * ry
                front = math.sin(a) > 0
                if front:
                    coin(d, px, py, 3)
            # 后半个轨迹上的金币先画（在保单后面）——简单起见只画前侧

    # ---------- 65：结尾落版 ----------
    if t >= C(66) - 0.06:
        u = pop(t, C(66) - 0.06, 0.24)
        dy = int((1 - u) * 10)
        panel(d, 98, 56 + dy, 382, 126 + dy, fill="#101b28", border=GOLD, hi="#fff0c0", cut=4)
        P(d, (240, 73 + dy), "林见鹿", 24, GOLD, anchor="mm")
        P(d, (240, 94 + dy), "保险经纪 · 我们下期再见", 12, "#cfe0ee", anchor="mm")
        d.line([(130, 104 + dy), (350, 104 + dy)], fill="#2a4358")
        P(d, (240, 115 + dy), "数据来源：国家金融监督管理总局 · 《保险法》", 12, "#9fb4c8", anchor="mm")
        if flash(t, C(66) - 0.06, 0.18):
            d.rectangle([96, 54 + dy, 384, 128 + dy], outline=GOLD_L, width=2)
    return img

# =====================================================================
#  接线：把本集的 10 个镜头 / 9 个切点 / 名片 交给 film_kit 底座
# =====================================================================
STAGE_CUTS = [T_S0_END, T_S1_END, T_S2_END, T_S3_END, T_S4_END, T_S5_END, T_S6_END, T_S7_END, T_S8_END]
STAGE_FNS = [stage_open, stage_ledger, stage_safe_close, stage_ledger, stage_nap,
             stage_lawbook, stage_stele, stage_alloc, stage_ctrl, stage_return]
WIPE_KIND = ["push", "vpush", "checker", "push", "vpush", "checker", "push", "vpush", "checker"]

# 左上角名片：本名 + 执业证号（合规展示，刻意保留；口播/片尾用「林见鹿」）
# 右上角栏目角标：鹿哥 2026-12-22 明确不要 → EP 的 show_logo 保持默认 False
NAMECARD = FK.Namecard(
    name1="林文韬",
    role1=" · 保险经纪",
    org="明亚保险经纪有限公司湖南分公司",
    lic="执业证号 26050043011180062023004176",
)

EP = FK.Episode(
    here=HERE, dur=DUR, cues=CUES, chaps=CHAPS, chap_t=CHAP_T,
    cuts=STAGE_CUTS, stage_fns=STAGE_FNS, wipe_kind=WIPE_KIND,
    namecard=NAMECARD, silent="out/baoxian_money_silent.mp4",
    contact_out="out/contact_sheet.jpg",
)


def build_logical(t):
    return EP.build_logical(t)


def overlay_1080(img, t):
    return EP.overlay_1080(img, t)


def render_frame(t):
    return EP.render_frame(t)


if __name__ == "__main__":
    FK.cli(EP)
