#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v3 节目壳三件套 4 联图板：resource_bar / concept_card / next_episode_card
python3 v3_program_shell_sheet.py <outdir>
"""
import os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
import film_kit as FK
import scene_kit as SK
from PIL import Image, ImageDraw

outdir = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "out")
os.makedirs(outdir, exist_ok=True)
FK.init_shell()


def tile1():
    img, d = SK.trading_bg(2.0)
    FK.P(d, (72, 52), "资源条：三格逐格点亮（利润 / 价格 / 年数）", 12, "#b9ad92", anchor="la")
    FK.resource_bar(d, 68, 72, [("利润", "100"), ("价格", "10000"), ("年数", "?")],
                    lit=[True, True, False], title="你的账本", cell_w=108, u=1.0)
    return img, "resource_bar · 顶部三格资源条"


def tile2():
    img, d = SK.desk_bg(2.0)
    FK.concept_card(d, 240, 136, "估值", u=1.0, tone="dark")
    return img, "concept_card · 概念金句收藏卡（dark）"


def tile3():
    img, d = SK.paper_bg(2.0, "cool")
    FK.P(d, (32, 52), "下局预告卡（paper）", 12, "#4a5b64", anchor="la")
    FK.next_episode_card(d, 250, 112, "利息一降，为什么什么都涨价？", u=1.0, tone="paper")
    FK.P(d, (32, 168), "下局预告卡（dark）", 12, "#4a5b64", anchor="la")
    FK.panel(d, 18, 168, 462, 228, fill="#0e1a24", border="#b08a3a", hi="#fff0c0")
    FK.next_episode_card(d, 246, 198, "AI 这么火，钱最后流到了谁手里？", u=1.0, tone="dark")
    return img, "next_episode_card · 下局预告卡（paper / dark）"


def tile4():
    img, d = SK.city_bg(2.0)
    FK.concept_card(d, 240, 96, "估值", w=236, h=86, u=1.0, tone="dark")
    FK.next_episode_card(d, 240, 164, "利息一降，为什么什么都涨价？", w=310, h=40, u=1.0, tone="dark")
    FK.P(d, (240, 206), "我是林见鹿，我们下期再见。", 12, "#f6f1e6", anchor="mm")
    return img, "片尾收束组合：概念卡 → 下局预告 → 固定落版"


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
out = os.path.join(outdir, "图板_节目壳三件套.png")
sheet.save(out)
print("saved", out)