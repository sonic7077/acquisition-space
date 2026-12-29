#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""scene_kit.py — v3 场景皮肤库（逻辑画布 480×270；与 film_kit 的夜市 A 壳并列）

6 套可复用场景壳，统一返回 (img, d)，和 street_bg(t) 用法一致：
  paper_bg(t, tone="cream")   浅奶油方格纸（浅底，适合图表/清单/纸面装置；ink 大字标注配它）
  desk_bg(t)                  账房桌面（暖深底：木桌+书架+吊灯）
  trading_bg(t)               交易所大屏（深蓝科技底：大屏+扫描线+控制台 LED）
  city_bg(t)                  城市黄昏剪影（楼群亮窗+屋顶露台，宏观/公司题材）
  boardroom_bg(t)             会议室（白板+百叶窗+长会议桌）
  phone_bg(t)                 手机界面（桌面上一台竖屏手机，App 骨架屏空白）

规则：
  · 场景只画「地方」，不写本集台词；文字/装置/人物由本集 stage 叠上去。
  · 左上 0..135×0..50 是名片逻辑区，各壳把主体内容避开这一块；顶部 0..14 会被章节条压住。
  · 镜头固定死：这里只有附着在实物上的微动（尘、扫描线、LED、亮窗、屏保反射），不整屏位移。
  · 背景 numpy 只算一次并缓存，逐帧 BG.copy()。
"""
import math
import random
from PIL import Image, ImageDraw
import numpy as np

import film_kit as FK
from film_kit import LW, LH, P, panel, clamp, eout, eio, mix

_BG_CACHE = {}

# 浅底 / 深底统一用色
PAPER_TONES = {
    "cream": ("#efe6cf", "#ded1b4", "#d8c9a8"),
    "cool": ("#e6edf0", "#ccd9de", "#c4d2d8"),
    "kraft": ("#e5d4b5", "#cfb993", "#c8b089"),
}


def _arr(img):
    return np.asarray(img).astype(np.float32)


def _to_img(arr):
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))


def _cache(name):
    return _BG_CACHE.get(name)


def _put(name, img):
    _BG_CACHE[name] = img
    return img


# =====================================================================
#  1. 浅奶油方格纸 paper_bg（浅底）
# =====================================================================
def _build_paper(tone):
    key = "paper:" + tone
    bg = _cache(key)
    if bg is not None:
        return bg
    base, grid, edge = PAPER_TONES.get(tone, PAPER_TONES["cream"])
    img = Image.new("RGB", (LW, LH), base)
    d = ImageDraw.Draw(img)
    step = 16
    for x in range(0, LW + 1, step):
        d.line([(x, 0), (x, LH)], fill=grid, width=1)
    for y in range(0, LH + 1, step):
        d.line([(0, y), (LW, y)], fill=grid, width=1)
    # 细网格半格（更淡）
    grid2 = mix(base, grid, 0.45)
    for x in range(step // 2, LW, step):
        for y in range(0, LH, 2):
            d.point((x, y), fill=grid2)
    # 纸张颗粒（固定种子）
    rng = np.random.default_rng(7)
    arr = _arr(img)
    noise = rng.normal(0.0, 3.0, (LH, LW, 1)).astype(np.float32)
    arr = arr + noise
    arr = FK.vignette(arr, 0.14, 0.87)
    # 纸边略深
    arr[:4, :, :] *= 0.97
    arr[-4:, :, :] *= 0.965
    arr[:, :4, :] *= 0.97
    arr[:, -4:, :] *= 0.965
    bg = _put(key, _to_img(arr))
    return bg


def paper_bg(t, tone="cream"):
    """浅奶油方格网格纸（细格线+纸张颗粒+轻暗角）。tone: cream / cool / kraft"""
    bg = _build_paper(tone)
    img = bg.copy()
    d = ImageDraw.Draw(img)
    # 附着在纸面上的浮尘（浅底用灰褐）
    col = "#8d7c5e" if tone != "cool" else "#7d8f99"
    FK.dust(d, t, n=12, seed=11, area=(12, 16, 468, 256), col=col, vmax=7, size=1)
    return img, d


# =====================================================================
#  2. 账房桌面 desk_bg（暖深底）
# =====================================================================
def _build_desk():
    bg = _cache("desk")
    if bg is not None:
        return bg
    rng = random.Random(402)
    img = Image.new("RGB", (LW, LH), "#132420")
    d = ImageDraw.Draw(img)
    # 墙面
    for x in range(0, LW, 60):
        d.line([(x, 0), (x, 158)], fill="#0f1d19", width=1)
    d.rectangle([0, 0, LW, 10], fill="#0b1613")
    d.rectangle([0, 56, LW, 60], fill="#1c302a")
    d.rectangle([0, 61, LW, 62], fill="#0c1714")
    # 右书架 x 352..470 y 16..150
    d.rectangle([352, 16, 470, 150], fill="#24170f")
    d.rectangle([354, 18, 468, 148], fill="#161f1a")
    shelf_y = [48, 80, 112, 144]
    cols = ["#7a3b2e", "#3c5a6b", "#b08a3a", "#5c6f4a", "#8a6a3c", "#6b3f4e", "#c9b58a", "#4a5d7a"]
    for sy in shelf_y:
        d.rectangle([352, sy, 470, sy + 3], fill="#5a3a22")
        d.rectangle([352, sy + 4, 470, sy + 5], fill="#1b120b")
    for row, sy in enumerate(shelf_y):
        x = 358
        top = shelf_y[row - 1] + 6 if row else 20
        while x < 462:
            w = rng.randint(4, 8)
            h = rng.randint(13, sy - top - 4)
            if x + w > 466:
                break
            c = rng.choice(cols)
            d.rectangle([x, sy - h, x + w, sy - 1], fill=c)
            d.line([(x + 1, sy - h + 2), (x + 1, sy - 4)], fill=mix(c, "#ffffff", 0.25))
            if rng.random() < 0.4:
                d.line([(x, sy - h + 4), (x + w, sy - h + 4)], fill=mix(c, "#000000", 0.35))
            x += w + rng.randint(1, 3)
    # 左侧墙上一幅小匾（空框）
    d.rectangle([38, 62, 100, 108], fill="#3d2a16")
    d.rectangle([40, 64, 98, 106], fill="#1a2620")
    d.rectangle([42, 66, 96, 104], outline="#5f4a2c")
    # 吊灯（右）: 线 + 木杆 + 暖罩
    d.line([(404, 0), (404, 22)], fill="#0b0f0e", width=1)
    d.polygon([(392, 34), (416, 34), (410, 22), (398, 22)], fill="#3c2a15")
    d.rectangle([390, 34, 418, 37], fill="#2a1c0e")
    d.rectangle([398, 38, 410, 42], fill="#ffe7aa")
    # 桌面：远边高光 + 面板 + 木纹
    d.rectangle([0, 160, LW, 270], fill="#6b4526")
    d.rectangle([0, 158, LW, 165], fill="#9a6a3c")
    d.rectangle([0, 166, LW, 168], fill="#523118")
    for i in range(11):
        y = 174 + i * 9 + rng.randint(-1, 1)
        x0 = rng.randint(0, 260)
        x1 = x0 + rng.randint(60, 200)
        d.line([(x0, y), (min(LW, x1), y)], fill="#5d3a1f")
    for _ in range(28):
        x = rng.randint(4, 474)
        y = rng.randint(172, 266)
        d.line([(x, y), (x + rng.randint(4, 14), y)], fill="#7a5230")
    # 桌沿
    d.rectangle([0, 265, LW, 270], fill="#3a2616")
    # 暖灯光锥
    arr = _arr(img)
    arr = FK.light_cone(arr, cx=404, slope=0.95, half0=26, y_max=235, fall_h=260,
                        rgb=(255, 214, 140), strength=0.16)
    arr = FK.vignette(arr, 0.26, 0.72)
    bg = _put("desk", _to_img(arr))
    return bg


def desk_bg(t):
    """账房桌面（暖深底）：墙面+书架+吊灯+木桌，中央留给账本/装置"""
    bg = _build_desk()
    img = bg.copy()
    d = ImageDraw.Draw(img)
    # 灯泡轻微呼吸（附着在灯罩下）
    f = 0.5 + 0.5 * math.sin(t * 2.3)
    if f > 0.55:
        d.rectangle([398, 38, 410, 42], fill=mix("#ffe7aa", "#fff6d8", (f - 0.55) / 0.45))
    FK.dust(d, t, n=16, seed=23, area=(300, 40, 460, 200), col="#ffe0a0", vmax=10, size=2)
    return img, d


# =====================================================================
#  3. 交易所大屏 trading_bg（深蓝科技底）
# =====================================================================
def _build_trading():
    bg = _cache("trading")
    if bg is not None:
        return bg
    img = Image.new("RGB", (LW, LH), "#07131d")
    d = ImageDraw.Draw(img)
    # 房间竖墙板
    for x in range(0, LW, 48):
        d.line([(x, 0), (x, 196)], fill="#0a1a26", width=1)
    d.rectangle([0, 0, LW, 24], fill="#050d14")
    d.rectangle([0, 24, LW, 26], fill="#102434")
    # 大屏 96..444 × 24..152
    x0, y0, x1, y1 = 96, 24, 444, 152
    d.rectangle([x0 - 4, y0 - 4, x1 + 4, y1 + 4], fill="#1a2b38")
    d.rectangle([x0 - 2, y0 - 2, x1 + 2, y1 + 2], fill="#2e4a5c")
    d.rectangle([x0, y0, x1, y1], fill="#071824")
    # 屏幕网格
    for gy in range(y0 + 24, y1, 26):
        d.line([(x0, gy), (x1, gy)], fill="#102b3a")
    for gx in range(x0 + 36, x1, 42):
        d.line([(gx, y0), (gx, y1)], fill="#0d2432")
    # 屏内静态折线（暗）+ 柱
    pts = []
    rng = random.Random(8)
    v = 0.5
    for i in range(13):
        v = min(0.9, max(0.15, v + rng.uniform(-0.16, 0.19)))
        pts.append((x0 + 14 + i * 26, int(y1 - 18 - v * 78)))
    d.line(pts, fill="#17475a", width=1)
    for i, (px, py) in enumerate(pts):
        c = "#1d5a6c" if i % 3 else "#235f58"
        d.rectangle([px - 2, py + 4, px + 2, y1 - 18], fill=c)
    d.line([(x0, y1 - 16), (x1, y1 - 16)], fill="#143444")
    # 控制台
    d.rectangle([0, 196, LW, 270], fill="#0b1823")
    d.rectangle([0, 194, LW, 200], fill="#2a4557")
    d.rectangle([0, 201, LW, 204], fill="#132a3a")
    # 台下散热格栅
    for gx in range(24, LW, 22):
        d.line([(gx, 244), (gx + 8, 244)], fill="#1a3444")
    # 左右两侧机柜灯条
    for side_x in (14, 454):
        d.rectangle([side_x, 66, side_x + 12, 150], fill="#0c1d29")
        d.rectangle([side_x + 3, 72, side_x + 9, 144], fill="#102d3c")
    # 前景桌面
    d.rectangle([0, 222, LW, 270], fill="#0d1e2a")
    d.rectangle([0, 220, LW, 224], fill="#234050")
    arr = FK.vignette(_arr(img), 0.28, 0.7)
    bg = _put("trading", _to_img(arr))
    return bg


def trading_bg(t):
    """交易所大屏：屏内扫描线 + 滚动行情块 + 控制台 LED"""
    bg = _build_trading()
    img = bg.copy()
    d = ImageDraw.Draw(img)
    x0, y0, x1, y1 = 96, 24, 444, 152
    # 扫描线（附着在屏上）：y 在屏内循环 4.2s
    span = y1 - y0 - 12
    sy = y0 + 6 + int((t * 22) % span)
    d.line([(x0 + 2, sy), (x1 - 2, sy)], fill="#2e6e86")
    d.line([(x0 + 2, sy - 1), (x1 - 2, sy - 1)], fill="#173b4d")
    # 屏底滚动行情块（无字色块）
    off = int((t * 18) % 34)
    base_y = y1 - 12
    for i in range(14):
        bx = x0 + ((i * 34 - off) % (x1 - x0 + 20)) - 10
        if bx < x0 or bx + 12 > x1:
            continue
        c = "#3a8f6b" if (i + int(t * 0.7)) % 3 else "#a84a3e"
        d.rectangle([bx, base_y, bx + 12, base_y + 5], fill=c)
        d.point((bx + 1, base_y + 1), fill=mix(c, "#ffffff", 0.45))
    # 控制台 LED 呼吸
    for i, lx in enumerate([38, 58, 78, 398, 418, 438]):
        on = (math.sin(t * (2.0 + i * 0.37) + i * 1.3) > 0.1)
        c = ("#6de0a0" if i % 3 else "#ffb54a") if on else "#133140"
        d.rectangle([lx, 210, lx + 5, 214], fill=c)
        if on:
            d.point((lx + 1, 211), fill="#e9fff3")
    # 微尘
    FK.dust(d, t, n=10, seed=31, area=(80, 40, 460, 200), col="#9fd8ef", vmax=7, size=1)
    return img, d


# =====================================================================
#  4. 城市黄昏剪影 city_bg
# =====================================================================
_CITY_WINDOWS = []
_CITY_BEACONS = []


def _build_city():
    bg = _cache("city")
    if bg is not None:
        return bg
    global _CITY_WINDOWS, _CITY_BEACONS
    rng = random.Random(2025)
    # 天空渐变：顶部深蓝 → 紫 → 地平线暖橙（暖带压在楼群上方可见）
    yy = np.linspace(0, 1, LH, dtype=np.float32)[:, None]
    stops = [
        (0.00, (16, 26, 48)),
        (0.18, (40, 42, 72)),
        (0.32, (112, 70, 86)),
        (0.42, (216, 122, 80)),
        (0.52, (236, 156, 100)),
        (0.62, (120, 74, 82)),
        (0.78, (36, 36, 54)),
        (1.00, (14, 20, 30)),
    ]
    grad = np.zeros((LH, 3), np.float32)
    for i in range(len(stops) - 1):
        p0, c0 = stops[i]
        p1, c1 = stops[i + 1]
        m = (yy[:, 0] >= p0) & (yy[:, 0] <= p1)
        f = ((yy[m, 0] - p0) / max(1e-6, p1 - p0))[:, None]
        grad[m] = np.array(c0, np.float32) + (np.array(c1, np.float32) - np.array(c0, np.float32)) * f
    arr = np.broadcast_to(grad[:, None, :], (LH, LW, 3)).astype(np.float32).copy()
    # 太阳光晕（放在楼群上方天空里）
    sx, sy = 356.0, 108.0
    ygrid, xgrid = np.mgrid[0:LH, 0:LW].astype(np.float32)
    dist = np.sqrt((xgrid - sx) ** 2 + (ygrid - sy) ** 2)
    halo = np.clip(1.0 - dist / 78.0, 0, 1) ** 2
    arr += halo[..., None] * np.array([96, 54, 22], np.float32)
    img = _to_img(arr)
    d = ImageDraw.Draw(img)
    # 太阳
    d.ellipse([sx - 15, sy - 15, sx + 15, sy + 15], fill="#ffc88a")
    d.ellipse([sx - 11, sy - 11, sx + 11, sy + 11], fill="#ffe2b4")
    # 远楼群（蓝灰）
    x = -6
    while x < LW + 8:
        w = rng.randint(22, 46)
        h = rng.randint(26, 64)
        top_y = 158 - h
        d.rectangle([x, top_y, x + w, 230], fill="#2b3a4d")
        if rng.random() < 0.5:
            d.rectangle([x + 8, top_y - 8, x + 12, top_y], fill="#2b3a4d")
        x += w + rng.randint(0, 6)
    # 近楼群（深色）
    x = -10
    buildings = []
    while x < LW + 10:
        w = rng.randint(26, 52)
        h = rng.randint(36, 92)
        top_y = 178 - h
        c = rng.choice(["#121c29", "#0f1824", "#14202e"])
        d.rectangle([x, top_y, x + w, 238], fill=c)
        d.rectangle([x, top_y, x + w, top_y + 3], fill=mix(c, "#ffcf9a", 0.28))
        # 楼顶小水箱/天线
        if rng.random() < 0.55:
            d.rectangle([x + w // 2 - 3, top_y - 7, x + w // 2 + 3, top_y], fill=c)
        buildings.append((x, top_y, w))
        x += w + rng.randint(2, 8)
    # 窗格（记录坐标，逐帧闪烁）
    for (bx, by, bw) in buildings:
        cols_n = max(2, (bw - 8) // 7)
        rows_n = max(2, (238 - by - 10) // 9)
        for r in range(rows_n):
            for c in range(cols_n):
                if rng.random() < 0.48:
                    wx = bx + 5 + c * 7
                    wy = by + 8 + r * 9
                    col = rng.choice(["#ffd27a", "#ffb85c", "#f2e2b0", "#9fd8ef"])
                    ph = rng.uniform(0, 6.28)
                    sp = rng.uniform(0.3, 1.4)
                    _CITY_WINDOWS.append((wx, wy, col, ph, sp))
                    d.rectangle([wx, wy, wx + 3, wy + 4], fill=mix("#0d1620", col, 0.72))
    # 屋顶露台（前景，可放装置/人物）
    d.rectangle([0, 222, LW, LH], fill="#0a0f16")
    d.rectangle([0, 218, LW, 224], fill="#1d2a36")
    d.line([(0, 218), (LW, 218)], fill="#405463")
    # 女儿墙/栏杆
    for px in range(8, LW, 42):
        d.rectangle([px, 200, px + 4, 220], fill="#131c26")
    d.line([(0, 202), (LW, 202)], fill="#233341")
    d.line([(0, 212), (LW, 212)], fill="#182530")
    # 屋顶天线 + 航标灯
    d.line([(66, 222), (66, 176)], fill="#0a0f16", width=2)
    d.line([(58, 190), (74, 190)], fill="#0a0f16", width=1)
    _CITY_BEACONS.append((66, 174))
    arr2 = _arr(img)
    arr2 = FK.vignette(arr2, 0.22, 0.74)
    bg = _put("city", _to_img(arr2))
    return bg


def city_bg(t):
    """城市黄昏剪影：亮窗呼吸 + 航标灯闪 + 街灯雾光（前景屋顶 y≥200 可摆道具）"""
    bg = _build_city()
    img = bg.copy()
    d = ImageDraw.Draw(img)
    for (wx, wy, col, ph, sp) in _CITY_WINDOWS:
        b = 0.72 + 0.28 * (0.5 + 0.5 * math.sin(t * sp + ph))
        d.rectangle([wx, wy, wx + 3, wy + 4], fill=mix("#0d1620", col, b))
    for (bx, by) in _CITY_BEACONS:
        on = (t * 0.9) % 1.0 < 0.55
        c = "#ff5a46" if on else "#4a1d1a"
        d.rectangle([bx - 2, by - 2, bx + 2, by + 2], fill=c)
        if on:
            d.point((bx - 1, by - 1), fill="#ffd2c4")
    # 低空薄雾（缓慢横向漂移，附着在地平线）
    off = int((t * 3.0) % 60)
    for i in range(4):
        x = (i * 120 + off) % (LW + 80) - 40
        d.line([(x, 196 + i * 5), (min(LW, x + 70), 196 + i * 5)], fill="#3b3a4b")
    FK.dust(d, t, n=10, seed=41, area=(20, 120, 460, 220), col="#ffcf9a", vmax=6, size=1)
    return img, d


# =====================================================================
#  5. 会议室 boardroom_bg
# =====================================================================
def _build_boardroom():
    bg = _cache("boardroom")
    if bg is not None:
        return bg
    img = Image.new("RGB", (LW, LH), "#17262b")
    d = ImageDraw.Draw(img)
    # 墙与顶
    d.rectangle([0, 0, LW, 14], fill="#0d181c")
    d.rectangle([0, 14, LW, 15], fill="#2a3f44")
    for x in (70, 190, 310, 430):
        d.rectangle([x - 8, 4, x + 8, 8], fill="#ffe3a8")
    # 墙面竖缝
    for x in range(0, LW, 96):
        d.line([(x, 15), (x, 190)], fill="#132126", width=1)
    # 白板（左） x 40..176 y 66..140
    d.rectangle([38, 64, 178, 142], fill="#2a2f2d")
    d.rectangle([40, 66, 176, 140], fill="#e9e3d2")
    d.rectangle([42, 68, 174, 138], outline="#cdc5b0")
    for gy in range(78, 138, 20):
        d.line([(46, gy), (170, gy)], fill="#dcd4c0")
    for gx in range(64, 174, 22):
        d.line([(gx, 70), (gx, 136)], fill="#e2dbc8")
    d.rectangle([84, 143, 132, 147], fill="#5b4a34")   # 笔槽
    # 百叶窗（右） x 312..470 y 24..154
    d.rectangle([308, 20, 474, 158], fill="#263a40")
    d.rectangle([312, 24, 470, 154], fill="#d99b62")
    for i in range(9):
        yy = 26 + i * 15
        d.rectangle([314, yy, 468, yy + 7], fill="#3f5a61")
        d.line([(314, yy), (468, yy)], fill="#5d7b82")
    # 窗外城市楼群（底部）
    rng = random.Random(12)
    x = 314
    while x < 468:
        w = rng.randint(10, 22)
        h = rng.randint(8, 26)
        d.rectangle([x, 154 - h, x + w, 154], fill="#22303a")
        x += w + 1
    d.rectangle([308, 20, 474, 23], fill="#162428")
    d.rectangle([308, 155, 474, 158], fill="#162428")
    # 百叶窗斜光
    arr = _arr(img)
    yy, xx = np.mgrid[0:LH, 0:LW].astype(np.float32)
    beam = np.clip((yy - 40) * 0.5 - (xx - 320) * 0.28, 0, 1)
    beam = np.where((xx > 250) & (yy > 70), np.clip((xx - 250) / 90.0, 0, 1) * np.clip(1 - (yy - 70) / 150.0, 0, 1), 0)
    arr += beam[..., None] * np.array([48, 34, 16], np.float32)
    # 会议桌（透视梯形）
    d = ImageDraw.Draw(_to_img(arr))
    img2 = _to_img(arr)
    d = ImageDraw.Draw(img2)
    d.polygon([(128, 182), (352, 182), (478, 270), (2, 270)], fill="#3a2616")
    d.polygon([(128, 182), (352, 182), (360, 192), (120, 192)], fill="#7a5230")
    d.line([(128, 182), (352, 182)], fill="#a87848")
    for i in range(6):
        y = 200 + i * 11
        f = (y - 182) / 88.0
        xl = int(128 - f * 122)
        xr = int(352 + f * 122)
        d.line([(xl + 18, y), (xr - 18, y)], fill="#4a301c")
    # 椅上人形剪影（3 个后背）
    for cx in (168, 240, 312):
        d.rectangle([cx - 14, 166, cx + 14, 180], fill="#172125")
        d.ellipse([cx - 7, 154, cx + 7, 170], fill="#172125")
        d.rectangle([cx - 17, 178, cx + 17, 188], fill="#0f171a")
    # 近侧桌沿
    d.rectangle([0, 264, LW, LH], fill="#22160d")
    arr3 = _arr(img2)
    arr3 = FK.vignette(arr3, 0.26, 0.74)
    bg = _put("boardroom", _to_img(arr3))
    return bg


def boardroom_bg(t):
    """会议室：白板（左）+百叶窗（右）+长桌剪影，暖光里浮尘"""
    bg = _build_boardroom()
    img = bg.copy()
    d = ImageDraw.Draw(img)
    # 窗外天光随呼吸微微变化（附着在窗上）
    f = 0.5 + 0.5 * math.sin(t * 0.8)
    c = mix("#c98f5e", "#e3b079", f * 0.5)
    d.rectangle([314, 130, 468, 132], fill=c)
    FK.dust(d, t, n=16, seed=53, area=(250, 70, 470, 240), col="#ffe2ae", vmax=9, size=2)
    return img, d


# =====================================================================
#  6. 手机界面 phone_bg
# =====================================================================
def _build_phone():
    bg = _cache("phone")
    if bg is not None:
        return bg
    img = Image.new("RGB", (LW, LH), "#10262c")
    d = ImageDraw.Draw(img)
    # 背景斜向渐变 + 淡网格
    arr = _arr(img)
    yy, xx = np.mgrid[0:LH, 0:LW].astype(np.float32)
    arr += (np.clip(1 - (yy + xx * 0.4) / 340.0, 0, 1))[..., None] * np.array([12, 30, 34], np.float32)
    img = _to_img(arr)
    d = ImageDraw.Draw(img)
    for x in range(0, LW, 24):
        d.line([(x, 0), (x, 232)], fill="#15333a")
    for y in range(0, 232, 24):
        d.line([(0, y), (LW, y)], fill="#15333a")
    # 桌面
    d.rectangle([0, 228, LW, LH], fill="#0b1c21")
    d.rectangle([0, 226, LW, 230], fill="#2a4a53")
    # 手机阴影
    d.ellipse([150, 228, 330, 246], fill="#071216")
    # 手机外壳（切角矩形）
    px0, py0, px1, py1 = 172, 14, 308, 244
    d.rectangle([px0 + 4, py0, px1 - 4, py1], fill="#04090c")
    d.rectangle([px0, py0 + 4, px1, py1 - 4], fill="#04090c")
    d.rectangle([px0 + 2, py0 + 2, px1 - 2, py1 - 2], fill="#101a1f")
    d.rectangle([px0 + 4, py0 + 4, px1 - 4, py1 - 4], fill="#1a2a30")
    # 屏幕 184..296 × 26..232
    sx0, sy0, sx1, sy1 = 184, 26, 296, 232
    d.rectangle([sx0, sy0, sx1, sy1], fill="#f2eee2")
    # 状态栏
    d.rectangle([sx0, sy0, sx1, sy0 + 6], fill="#e2dccd")
    d.rectangle([sx0 + 4, sy0 + 2, sx0 + 10, sy0 + 4], fill="#5a5a52")
    d.rectangle([sx1 - 14, sy0 + 2, sx1 - 4, sy0 + 4], fill="#5a5a52")
    # App 顶栏（青绿）
    d.rectangle([sx0, sy0 + 8, sx1, sy0 + 34], fill="#1a6b7b")
    d.ellipse([sx0 + 8, sy0 + 13, sx0 + 24, sy0 + 29], fill="#f2eee2")
    d.rectangle([sx0 + 30, sy0 + 16, sx0 + 74, sy0 + 20], fill="#bfe6ec")
    d.rectangle([sx0 + 30, sy0 + 23, sx0 + 58, sy0 + 26], fill="#8fd0da")
    # 内容卡（骨架屏，不写字）
    for i, cy in enumerate((70, 108, 146)):
        d.rectangle([sx0 + 8, cy, sx1 - 8, cy + 30], fill="#e6e0d1")
        d.rectangle([sx0 + 12, cy + 5, sx0 + 28, cy + 21], fill="#1a6b7b" if i == 0 else "#7a9a9e")
        d.rectangle([sx0 + 34, cy + 8, sx1 - 16, cy + 11], fill="#8d887a")
        d.rectangle([sx0 + 34, cy + 16, sx1 - 34, cy + 19], fill="#b3ad9e")
    # 底部按钮
    d.rectangle([sx0 + 18, sy1 - 30, sx1 - 18, sy1 - 10], fill="#e0a12e")
    d.rectangle([sx0 + 44, sy1 - 23, sx1 - 44, sy1 - 17], fill="#fff3c8")
    # 底部横条
    d.rectangle([sx0 + 34, sy1 - 6, sx1 - 34, sy1 - 4], fill="#8d887a")
    # 顶部听筒
    d.rectangle([212, 19, 268, 22], fill="#2a3a40")
    arr3 = FK.vignette(_arr(img), 0.24, 0.72)
    bg = _put("phone", _to_img(arr3))
    return bg


def phone_bg(t):
    """手机 App 界面：提示红点呼吸 + 屏幕慢扫反光（都附着在手机屏幕上）"""
    bg = _build_phone()
    img = bg.copy()
    d = ImageDraw.Draw(img)
    # 通知红点（第一张卡右上角）
    b = 0.5 + 0.5 * math.sin(t * 3.0)
    r = 3 + (1 if b > 0.72 else 0)
    cx, cy = 288, 70
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill="#e04b3a")
    d.point((cx - 1, cy - 1), fill="#ffd0c8")
    # 屏幕反光细带缓慢下滑（8s 循环，细带不遮内容）
    sy = 30 + int((t * 26) % 196)
    if 28 < sy < 228:
        d.line([(185, sy), (295, sy - 26)], fill="#fbf8ef", width=1)
        d.line([(185, sy + 1), (295, sy - 25)], fill="#e9e4d6", width=1)
    # 屏幕外环境尘
    FK.dust(d, t, n=12, seed=67, area=(20, 20, 460, 230), col="#a8dce6", vmax=7, size=1)
    return img, d


SCENES = {
    "paper": paper_bg,
    "desk": desk_bg,
    "trading": trading_bg,
    "city": city_bg,
    "boardroom": boardroom_bg,
    "phone": phone_bg,
}