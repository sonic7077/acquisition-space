#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v2 组件图板：把 film_kit 新增的知识装置 / 群演 / 大字标注层画成静帧样张。
用法：python3 v2_component_sheet.py [输出目录]
产出：图板_知识装置.png（2列×3行 逻辑画布组件）、样张_大字标注_深底light.png、样张_大字标注_浅底ink.png（1080p 直画）
"""
import os
import sys
from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import film_kit as FK
from film_kit import (
    LW, LH, W, H, GOLD, GOLD_L, CREAM, RED, TEAL, ORANGE, P, tag_plate, panel, dust,
    popup_card, choice_ab, layer_plaque, lock_vault, rule_reveal, fast_forward_chip,
    timeline_calendar, question_cards, hud_checklist, stamp, draw_crowd,
    draw_big_label, draw_subtitle, draw_chapter_bar, draw_namecard,
)


def _bg(col="#0f1a26"):
    img = Image.new("RGB", (LW, LH), col)
    d = ImageDraw.Draw(img)
    return img, d


def _cap(d, text, x=8, y=6):
    tag_plate(d, x + int(FK.tw(d, text, 12)) // 2 + 7, y + 8, text, 12, fill="#26303c", ink="#f6f1e6")


def tile_popup():
    img, d = _bg("#0e1826")
    _cap(d, "popup_card · fast_forward_chip · rule_reveal")
    popup_card(d, 122, 78, w=196, h=72, date="2025.01.27", body="一天少 5890 亿美元",
               title="系统提示", kind="info")
    popup_card(d, 356, 78, w=176, h=72, date="2025.10", body="两大客户占近四成营收",
               title="黄灯警告", kind="warn")
    fast_forward_chip(d, 132, 152, year="2025.10")
    rule_reveal(d, 336, 152, 224, "规则：大家愿意付多少年", u=1.0)
    rule_reveal(d, 240, 208, 360, "它以后真能涨那么快吗？这条翻到一半", u=0.55)
    dust(d, 1.3, n=14, seed=4)
    return img


def tile_choice():
    img, d = _bg("#0e1826")
    _cap(d, "choice_ab")
    choice_ab(d, 240, 92, "坚持\n自己造", "认输\n从头再来", picked="B", cursor="B", wrong="A", u=1.0)
    choice_ab(d, 240, 196, "攒钱\n分红", "每年砸钱\n写 CUDA", picked="A", cursor=None, wrong=None, u=1.0)
    dust(d, 2.0, n=12, seed=7)
    return img


def tile_layer():
    img, d = _bg("#0e1826")
    _cap(d, "layer_plaque · lock_vault · stamp")
    layer_plaque(d, 150, 76, 1, "谁付钱", locked=False)
    layer_plaque(d, 330, 76, 3, "喇叭在谁手里", locked=True)
    lock_vault(d, 128, 176, locked=True, label="第三层")
    lock_vault(d, 268, 176, locked=False, label="已解锁")
    stamp(d, 390, 150, "套牢", RED, angle=-10)
    stamp(d, 396, 216, "停工", "#c0392b", angle=6)
    return img


def tile_time():
    img, d = _bg("#0e1826")
    _cap(d, "timeline_calendar · question_cards")
    timeline_calendar(d, 130, 100, days=30, hi=12, label="每天 2 小时")
    timeline_calendar(d, 350, 100, days=30, hi=30, label="一年 700 多小时", u=0.55)
    question_cards(d, 240, 204, ["谁在替我付钱？", "会员费为什么\n省不下来？", "喇叭在谁手里？"], lit=1)
    dust(d, 1.0, n=10, seed=2)
    return img


def tile_hud():
    img, d = _bg("#0e1826")
    _cap(d, "hud_checklist · draw_crowd")
    hud_checklist(d, 24, 40, title="这份活：雇，还是包？", items=["找谁", "谈价", "盯人"], checked=[0, 2], w=150)
    hud_checklist(d, 196, 40, title="你的活", items=["谁能接", "说得清", "好检查"], checked=[1, 2], w=132)
    hud_checklist(d, 350, 40, title="物品栏", items=["屏幕 ×1", "电池 ×1"], checked=[], w=112)
    draw_crowd(d, 30, 330, 252, 10, seed=5, kind="stand")
    draw_crowd(d, 340, 474, 266, 8, seed=9, kind="heads")
    return img


def tile_reveal():
    img, d = _bg("#0e1826")
    _cap(d, "rule_reveal · question_cards(lit=3)")
    rule_reveal(d, 240, 70, 320, "隐藏规则", u=1.0, h=26)
    rule_reveal(d, 150, 120, 210, "越容易被卡住，越要收进公司", u=1.0)
    question_cards(d, 240, 190, ["谁付钱？", "谁先掏钱？", "喇叭在谁手里？"], lit=3)
    dust(d, 0.6, n=10, seed=11)
    return img


TILES = [tile_popup, tile_choice, tile_layer, tile_time, tile_hud, tile_reveal]


def make_sheet(outdir):
    os.makedirs(outdir, exist_ok=True)
    cols, rows = 2, 3
    tw_, th_ = 960, 540
    sheet = Image.new("RGB", (cols * tw_, rows * th_), (6, 8, 12))
    for i, fn in enumerate(TILES):
        tile = fn().resize((tw_, th_), Image.NEAREST)
        sheet.paste(tile, ((i % cols) * tw_, (i // cols) * th_))
    p = os.path.join(outdir, "图板_知识装置.png")
    sheet.save(p)
    print("saved", p)


def _base_scene():
    img, d = FK.street_bg(2.2)
    FK.hero_perform(d, 2.2, [])
    FK.draw_blob2(d, 2.2, eyes="open")
    FK.hanging_board(d, 196, 30, 340, 118, 2.2)
    FK.premium_box(d, 240, 174, lid_open=0.0, t=2.2)
    FK.draw_policy(d, 296, 174, 2.2, glow=0.0)
    return img.resize((W, H), Image.NEAREST)


def make_label_samples(outdir):
    os.makedirs(outdir, exist_ok=True)
    # 深底：白字黑描边 + 关键词黄（light）
    im = _base_scene()
    chaps = ["引子", "谁付钱", "谁先掏钱", "喇叭在谁手里", "揭晓", "现实版本"]
    cues = [(4.4, 7.2, [("免费从来不是", "w"), ("没人付钱", "y"), ("，", "w")])]
    labels = [{"t0": 3.9, "t1": 7.4, "text": "免费从来不是没人付钱", "hl": ["没人付钱"],
               "style": "light", "pos": "low", "size": 96}]
    FK.overlay_1080(im, 5.0, cues, chaps, [0, 2, 4, 6, 8, 10], namecard=None,
                    show_logo=False, labels=labels)
    p = os.path.join(outdir, "样张_大字标注_深底light.png")
    im.save(p)
    print("saved", p)
    # 浅底：黑字白描边 + 关键词橙（ink），带淡格纸纹
    bg = Image.new("RGB", (W, H), "#efe6cf")
    d = ImageDraw.Draw(bg)
    for y in range(0, H, 96):
        d.line([(0, y), (W, y)], fill="#e2d6ba", width=2)
    for x in range(0, W, 96):
        d.line([(x, 0), (x, H)], fill="#e2d6ba", width=2)
    # 放个深一点的木牌底，看黑字压浅纸的读感
    im2 = bg.copy()
    cues2 = [(4.4, 7.2, [("利润涨了", "w"), ("4.5 倍", "y"), ("，身价反而少了三分之一。", "w")])]
    labels2 = [{"t0": 3.9, "t1": 7.4, "text": "利润涨了 4.5 倍", "hl": ["4.5 倍"],
                "style": "ink", "pos": "low", "size": 96}]
    FK.overlay_1080(im2, 5.0, cues2, chaps, [0, 2, 4, 6, 8, 10], namecard=None,
                    show_logo=False, labels=labels2)
    p2 = os.path.join(outdir, "样张_大字标注_浅底ink.png")
    im2.save(p2)
    print("saved", p2)


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "out")
    FK.init_shell()
    make_sheet(out)
    make_label_samples(out)