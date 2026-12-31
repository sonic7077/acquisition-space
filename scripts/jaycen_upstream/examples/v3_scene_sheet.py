#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v3 场景皮肤库 6 联图板：python3 v3_scene_sheet.py <outdir>"""
import os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
import film_kit as FK
import scene_kit as SK
from PIL import Image, ImageDraw

outdir = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "out")
os.makedirs(outdir, exist_ok=True)
FK.init_shell()

names = [
    ("paper_bg", "paper_bg · 浅奶油方格纸"),
    ("desk_bg", "desk_bg · 账房桌面"),
    ("trading_bg", "trading_bg · 交易所大屏"),
    ("city_bg", "city_bg · 城市黄昏剪影"),
    ("boardroom_bg", "boardroom_bg · 会议室"),
    ("phone_bg", "phone_bg · 手机界面"),
]
tw, th = 960, 540
sheet = Image.new("RGB", (tw * 2, th * 3), (8, 8, 8))
dd = ImageDraw.Draw(sheet)
ft = FK.F(34)
for i, (fn, cap) in enumerate(names):
    img, _ = getattr(SK, fn)(2.0)
    # 叠 1080p 名片+章节条，检查真实叠加效果
    big = img.resize((FK.W, FK.H), Image.NEAREST)
    FK.overlay_1080(big, 2.0, [], [], [], labels=None)
    big = big.resize((tw, th), Image.LANCZOS)
    x, y = (i % 2) * tw, (i // 2) * th
    sheet.paste(big, (x, y))
    dd.rectangle([x, y + th - 44, x + tw, y + th], fill=(8, 8, 8))
    dd.text((x + 14, y + th - 40), cap, font=ft, fill=(255, 226, 150))
sheet.save(os.path.join(outdir, "图板_场景皮肤.png"))
print("saved", os.path.join(outdir, "图板_场景皮肤.png"))