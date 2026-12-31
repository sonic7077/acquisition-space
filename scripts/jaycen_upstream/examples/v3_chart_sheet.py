#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v3 数据图表面板 6 联图板：python3 v3_chart_sheet.py <outdir>"""
import os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
import film_kit as FK
import scene_kit as SK
import chart_kit as CK
import motion_kit as MK
from PIL import Image, ImageDraw

outdir = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "out")
os.makedirs(outdir, exist_ok=True)
FK.init_shell()
W, H = 480, 270


def tile1():
    img, d = SK.paper_bg(2.0, "cream")
    FK.P(d, (28, 22), "资金去向（示例）", 12, "#2b2418", anchor="la")
    CK.hbar(d, 28, 47, 452, [("债券", 53.2), ("银行存款", 25.1), ("股票基金", 14.3), ("其他", 7.4)],
            u=1.0, theme="light", hl={0}, row_h=26)
    return img, "hbar · 横向条（light）"


def tile2():
    img, d = SK.trading_bg(2.0)
    # 覆盖一个不透明面板让折线更清楚（保留屏幕质感：直接用屏区）
    CK.line_chart(d, 100, 30, 442, 140, [12, 15, 14, 19, 24, 23, 31, 38, 45], u=1.0,
                  theme="dark", color="gold", fmt="{:.0f}")
    CK.delta_badge(d, 182, 58, "涨了 4.5 倍", u=1.0, theme="dark", color="green", up=True)
    return img, "line_chart + delta_badge（dark）"


def tile3():
    img, d = SK.paper_bg(2.0, "cream")
    FK.P(d, (28, 22), "每年成本（示例）", 12, "#2b2418", anchor="la")
    CK.vbar(d, 36, 204, 444, 60, [("第一年", 12), ("第二年", 19), ("第三年", 28), ("第四年", 37), ("第五年", 45)],
            u=1.0, theme="light", fmt="{:.0f}", hl={4})
    return img, "vbar · 竖向柱（light）"


def tile4():
    img, d = SK.desk_bg(2.0)
    FK.panel(d, 20, 128, 460, 214, fill="#101a16", border="#b08a3a", hi="#fff0c0")
    FK.P(d, (34, 138), "一百块保费怎么分（示例）", 12, "#f5ebd0", anchor="la")
    CK.stack_bar(d, 34, 446, 160, 22,
                 [("赔付", 0.42), ("渠道", 0.24), ("管理", 0.18), ("利润", 0.16)],
                 u=1.0, theme="dark", legend_y=198)
    return img, "stack_bar · 堆叠条（dark）"


def tile5():
    img, d = SK.paper_bg(2.0, "cream")
    CK.donut(d, 150, 132, 78, [("A", 0.53), ("B", 0.25), ("C", 0.14), ("D", 0.08)],
             u=1.0, theme="light", center_text="53%", center_size=24)
    ly = 74
    for name, frac, ck in [("债券", "53%", "gold"), ("银行存款", "25%", "blue"), ("股票基金", "14%", "green"), ("其他", "8%", "red")]:
        d.rectangle([266, ly - 5, 276, ly + 5], fill=CK.THEMES["light"][ck])
        FK.P(d, (284, ly), name, 12, "#2b2418", anchor="lm")
        FK.P(d, (452, ly), frac, 12, "#6a5b42", anchor="rm")
        ly += 32
    return img, "donut · 环形图（light）"


def tile6():
    img, d = SK.boardroom_bg(2.0)
    FK.panel(d, 18, 150, 462, 236, fill="#0e191d", border="#b08a3a", hi="#fff0c0")
    CK.gauge(d, 112, 202, 42, 0.72, u=1.0, theme="dark", color="gold", value_text="72%", label="充足率")
    CK.formula_strip(d, 312, 190, 240, ["利润", "=", ("收入", "green"), "−", ("赔付", "red"), "−", ("费用", "blue")],
                     u=1.0, theme="dark", h=28, hl={0})
    return img, "gauge + formula_strip（dark）"


items = [tile1, tile2, tile3, tile4, tile5, tile6]
tw, th = 960, 540
sheet = Image.new("RGB", (tw * 2, th * 3), (8, 8, 8))
dd = ImageDraw.Draw(sheet)
ft = FK.F(34)
for i, fn in enumerate(items):
    img, cap = fn()
    # 叠 1080p 章节条/名片以模拟成片
    big = img.resize((FK.W, FK.H), Image.NEAREST)
    FK.overlay_1080(big, 2.0, [], [], [], labels=None)
    big = big.resize((tw, th), Image.LANCZOS)
    # 注意：缩回 960 时 2x 逻辑放大正好；用 NEAREST 保持像素
    big = img.resize((FK.W, FK.H), Image.NEAREST).resize((tw, th), Image.NEAREST)
    x, y = (i % 2) * tw, (i // 2) * th
    sheet.paste(big, (x, y))
    dd.rectangle([x, y + th - 44, x + tw, y + th], fill=(8, 8, 8))
    dd.text((x + 14, y + th - 40), cap, font=ft, fill=(255, 226, 150))
sheet.save(os.path.join(outdir, "图板_数据图表.png"))
print("saved", os.path.join(outdir, "图板_数据图表.png"))