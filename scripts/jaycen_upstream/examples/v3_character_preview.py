#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v3 角色表演扩充预览图板（等鹿哥确认后并入正式 film_kit）：
python3 v3_character_preview.py <outdir>
"""
import os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
import film_kit as FK
import scene_kit as SK
import character_kit as CK
from PIL import Image, ImageDraw

outdir = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "out")
os.makedirs(outdir, exist_ok=True)
FK.init_shell()

CELL_W, CELL_H = 480, 360
LABEL_H = 36
GAP = 16
PAD = 24
TITLE_H = 56


def zoom_crop(img, box, scale=4):
    c = img.crop(box)
    return c.resize((c.width * scale, c.height * scale), Image.NEAREST)


def hero_variant(acts, moods):
    img, d = SK.desk_bg(1.0)
    FK.draw_hero_left(d)
    CK.hero_act(d, 1.0, [(0, 99, a) for a in acts], [(0, 99, m) for m in moods])
    return zoom_crop(img, (60, 118, 180, 208), 4)


def blob_variant(eyes):
    img, d = SK.trading_bg(1.0)
    CK.draw_blob3(d, 1.0, eyes=eyes)
    return zoom_crop(img, (308, 105, 428, 195), 4)


def char_variant(kind):
    if kind == "customer":
        img, d = SK.paper_bg(1.0, "cream")
        CK.draw_customer(d, 240, 218, 1.0)
    elif kind == "boss":
        img, d = SK.boardroom_bg(1.0)
        CK.draw_boss(d, 240, 214, 1.0)
    else:
        img, d = SK.desk_bg(1.0)
        CK.draw_staff(d, 240, 210, 1.0)
    return zoom_crop(img, (180, 148, 300, 238), 4)


rows = [
    ("主角 · 表情与手势（hero_face / hero_arm_extra）", [
        ("默认（现状）", hero_variant([], [])),
        ("惊讶 surprised + raise", hero_variant(["raise"], ["surprised"])),
        ("思考 think + 托腮", hero_variant(["think"], ["think"])),
        ("叫停 stop + 怀疑", hero_variant(["stop"], ["suspicious"])),
    ]),
    ("黑团 · 新眼神（draw_blob3）", [
        ("happy 笑眼", blob_variant("happy")),
        ("angry 压眉", blob_variant("angry")),
        ("dizzy 转晕", blob_variant("dizzy")),
        ("sweat 冒汗", blob_variant("sweat")),
    ]),
    ("配角 · 三类人物（脚底中心定位，眨眼常驻）", [
        ("客户 · 开衫 + 保单夹", char_variant("customer")),
        ("老板 · 西装 + 眼镜", char_variant("boss")),
        ("机构柜员 · 制服帽 + 工牌", char_variant("staff")),
    ]),
]

sheet_w = PAD * 2 + CELL_W * 4 + GAP * 3
sheet_h = PAD + TITLE_H + sum(CELL_H + LABEL_H + GAP for _ in rows) + 10
sheet = Image.new("RGB", (sheet_w, sheet_h), (14, 16, 22))
d = ImageDraw.Draw(sheet)
title_font = FK.F(30)
label_font = FK.F(22)
# 用 Zpix 渲染到 1920 画布需要 font 尺寸可读：FK.F 返回像素字体，上面用 30/22
d.text((PAD, PAD - 4), "v3 角色表演扩充 · 预览版（未并入正式底座，等确认）", font=title_font, fill=(255, 226, 150))
y = PAD + TITLE_H
for row_title, cells in rows:
    d.text((PAD, y - 4), row_title, font=label_font, fill=(180, 208, 224))
    y += 28
    x = PAD if len(cells) == 4 else (sheet_w - (CELL_W * 3 + GAP * 2)) // 2
    for cap, im in cells:
        sheet.paste(im, (x, y))
        d.rectangle([x, y + CELL_H, x + CELL_W, y + CELL_H + LABEL_H], fill=(8, 10, 14))
        d.text((x + 10, y + CELL_H + 5), cap, font=label_font, fill=(243, 236, 214))
        x += CELL_W + GAP
    y += CELL_H + LABEL_H + GAP

out = os.path.join(outdir, "图板_角色扩充_预览.png")
sheet.save(out)
print("saved", out, sheet.size)