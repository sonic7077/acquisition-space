#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v3 动画预设 4 联图板：python3 v3_motion_sheet.py <outdir>"""
import os, sys, math
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
import film_kit as FK
import scene_kit as SK
import motion_kit as MK
from PIL import Image, ImageDraw

outdir = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "out")
os.makedirs(outdir, exist_ok=True)
FK.init_shell()


def tile1():
    img, d = SK.paper_bg(2.0, "cream")
    # 打字机（停在 80%）
    MK.text_typewriter(d, (34, 52), "利润涨了 4.5 倍", 0.8, size=24, fill="#2b2418", anchor="la")
    MK.draw_underline(d, 36, 256, 86, 1.0, fill="#e08a1e", h=4)
    # 聚焦框 + 闪光
    MK.draw_focus_box(d, 270, 44, 392, 92, 1.0, fill="#d97a1e", w=2, corner=10)
    MK.draw_sparkle(d, 402, 46, 0.5, col="#e08a1e", size=5)
    MK.draw_sparkle(d, 264, 92, 0.62, col="#e08a1e", size=4)
    FK.P(d, (36, 128), "text_typewriter + draw_underline", 12, "#6a5b42", anchor="la")
    FK.P(d, (36, 148), "draw_focus_box + draw_sparkle", 12, "#6a5b42", anchor="la")
    return img, "逐字 / 划线 / 聚焦框 / 闪光（light）"


def tile2():
    img, d = SK.trading_bg(2.0)
    panel_c(d, 18, 150, 462, 246)
    MK.draw_arrow(d, [(36, 78), (104, 118), (162, 88), (236, 112)], 0.72, fill="#f6b62c", width=2, head=6)
    MK.draw_arrow(d, [(444, 78), (386, 116), (330, 90), (266, 110)], 0.56, fill="#59c2d6", width=2, head=6)
    MK.draw_ring_tap(d, 236, 112, 0.45, col="#ffe6a0", r0=5, r1=16)
    MK.draw_burst(d, 250, 110, 0.85, n=12, r0=8, r1=24, col="#f6b62c")
    MK.draw_progress(d, 34, 204, 446, 218, 0.68, fill="#f6b62c", back="#1a2834")
    FK.P(d, (34, 168), "draw_arrow / draw_burst / ring_tap / progress", 12, "#f5ebd0", anchor="la")
    return img, "画箭头 / 爆点 / 落点圈 / 进度条（dark）"


def panel_c(d, x0, y0, x1, y1):
    d.rectangle([x0, y0, x1, y1], fill="#101a24", outline="#b08a3a")
    d.line([(x0 + 2, y0 + 1), (x1 - 2, y0 + 1)], fill="#fff0c0")


def _badge_tile(txt, col="#f6b62c", ink="#141414"):
    def fn(td, w, h):
        td.rectangle([1, 1, w - 2, h - 2], fill="#1a140c")
        td.rectangle([2, 2, w - 3, h - 3], fill=col)
        td.line([(4, 3), (w - 4, 3)], fill="#fff3c8")
        FK.P(td, (w // 2, h // 2 - 1), txt, 12, ink, anchor="mm")
    return fn


def tile3():
    img, d = SK.desk_bg(2.0)
    panel_c(d, 18, 126, 462, 228)
    FK.P(d, (30, 134), "blit_pop / blit_drop / blit_slide（精灵贴图）", 12, "#f5ebd0", anchor="la")
    # 三个入场预设，各在进度中段/完成态
    MK.blit_pop(img, _badge_tile("弹入"), 104, 186, t=0.17, t0=0.0, dur=0.30, size=(74, 30), rise=7)
    MK.blit_drop(img, _badge_tile("落地", "#59c2d6"), 240, 202, t=0.19, t0=0.0, dur=0.36, size=(74, 30), drop=26)
    MK.blit_slide(img, _badge_tile("滑入", "#5fcf8f"), 376, 186, t=0.15, t0=0.0, dur=0.26, size=(74, 30), dx=26, dy=0)
    d2 = ImageDraw.Draw(img)
    # 落点阴影/提示
    MK.draw_sparkle(d2, 138, 178, 0.5, col="#ffe6a0", size=5)
    return img, "弹入 / 落地 / 滑入（任意局部小画）"


def tile4():
    img, d = SK.paper_bg(2.0, "cool")
    FK.P(d, (30, 26), "stagger 错峰点亮 + pulse", 12, "#2b3a42", anchor="la")
    # 4 个节拍卡片，t 固定，展示错峰进度
    t = 0.46
    for i in range(4):
        x = 34 + i * 106
        pu = MK.stagger(t, 0.0, i, gap=0.12, dur=0.26)
        e = MK.ease_out_back(pu)
        col = "#2f6f8f" if pu >= 0.99 else "#cfd9df"
        w = int(72 * (0.4 + 0.6 * min(1.2, e)))
        h = int(44 * (0.4 + 0.6 * min(1.2, e)))
        cx, cy = x + 40, 104
        if pu > 0.01:
            d.rectangle([cx - w // 2, cy - h // 2, cx + w // 2, cy + h // 2], fill=col, outline="#2b3a42")
            if pu >= 0.99:
                FK.P(d, (cx, cy), f"第{i+1}拍", 12, "#f2eee2", anchor="mm")
        else:
            d.rectangle([cx - 14, cy - 8, cx + 14, cy + 8], outline="#9fb0b8")
    # 呼吸圆点
    r = 5 + int(2 * MK.pulse(t, 0.15, 0.5))
    d.rectangle([398, 92, 398 + 2 * r, 92 + 2 * r], fill="#d97a1e")
    MK.draw_progress(d, 34, 170, 446, 186, 0.46, fill="#2f6f8f", back="#d5dfe4", border="#2b3a42")
    FK.P(d, (34, 206), "stagger(t, t0, i) / pulse(t, t0, dur)", 12, "#4a5b64", anchor="la")
    return img, "错峰点亮 / 呼吸脉冲 / 进度"


items = [tile1, tile2, tile3, tile4]
tw, th = 960, 540
sheet = Image.new("RGB", (tw * 2, th * 2), (8, 8, 8))
dd = ImageDraw.Draw(sheet)
ft = FK.F(34)
for i, fn in enumerate(items):
    img, cap = fn()
    big = img.resize((tw, th), Image.NEAREST)
    x, y = (i % 2) * tw, (i // 2) * th
    sheet.paste(big, (x, y))
    dd.rectangle([x, y + th - 44, x + tw, y + th], fill=(8, 8, 8))
    dd.text((x + 14, y + th - 40), cap, font=ft, fill=(255, 226, 150))
sheet.save(os.path.join(outdir, "图板_动画预设.png"))
print("saved", os.path.join(outdir, "图板_动画预设.png"))