#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""《片名》· 本集 film.py 骨架（一集只写：本文件 stage_xxx + script_data.py + audio/make_audio.py）
通用底座全在 film_kit.py（画布/原语/图标/夜市 A 壳/角色/知识装置/大字标注/转场/叠加/CLI）；
v3 模块（同目录拷贝）：scene_kit.py 6 套场景壳 / motion_kit.py 动画预设 / chart_kit.py 数据图表；
完整 10 镜 · 67 句旧基线范例见 jaycen-pixel-finance/examples/ep01_film.py；
v2 知识装置图板见 examples/v2_component_sheet.py；v3 图板见 examples/v3_{scene,chart,motion}_sheet.py；
角色扩充预览见 examples/v3_character_preview.py（预览版，待鹿哥确认后再在正式集用 character_kit）。
v2 分镜密度：≤6s/镜（3 分钟 ≥30–40 镜）、每 1–1.5s 一次可见变化、≥3 张新地图；镜头仍固定死。
v3 起手：渲染前跑 `python3 preflight.py`（0 error 才渲染）；场景从 SK.paper_bg/desk_bg/trading_bg/city_bg/boardroom_bg/phone_bg 挑。

用法：
  python3 film.py still 3.0 out/a.png
  python3 film.py preview 3 8 12
  python3 preflight.py            # 渲染前预检（v3）
  python3 film.py render          → out/silent.mp4（按 Episode.silent 改）
  python3 film.py contact         → out/contact_sheet.jpg
"""
import os, sys, math
from PIL import Image, ImageDraw
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import film_kit as FK
import scene_kit as SK       # v3 场景皮肤（6 壳，统一返回 (img, d)）
import motion_kit as MK      # v3 动画预设（打字机/箭头/聚焦框/blit）
import chart_kit as CK       # v3 数据图表（hbar/vbar/line/stack/donut/gauge/formula/delta）
import script_data as SD
from film_kit import (
    LW, LH, GOLD, GOLD_L, CREAM, RED, TEAL,
    clamp, eout, eio, mix, pop, flash,
    P, panel, tag_plate, coin, flow_coins, along, pipe, big_num, dust, mini_icon,
    icon_bank, icon_house, icon_lawbook,
    street_bg, hanging_board, premium_box, draw_hero_left, hero_perform, draw_blob2,
    draw_coin_stack, draw_policy,
)

DUR = 30.0   # 成片秒数（= 旁白 + 头尾留白，取整到 0.1）

_CUES = FK.load_cues(os.path.join(HERE, "out", "cues_times.json"), SD.LINES)
C = _CUES.C            # C(i)：第 i 句开口时刻（分镜/音效全用它对位）
CUE_END = _CUES.cue_end
CUES = _CUES.cues
CHAPS = SD.CHAPS
CHAP_T = _CUES.chap_t

# ---------- 切点（逻辑时钟；±WIPE/2 = 转场窗口）----------
T_S0_END = 15.0
WIPE = 0.42


# ---------- 镜头 0：夜市 A 壳（开场） ----------
def stage_open(t):
    img, d = street_bg(t)
    dust(d, t)
    # 主角：常驻眨眼 + acts=[(t0, t1, "point"/"raise"), ...]
    hero_perform(d, t, [(C(1), C(3), "point"), (C(3), C(4), "raise")])
    draw_blob2(d, t, eyes="open")
    hanging_board(d, 196, 30, 340, 118, t)
    premium_box(d, 240, 174, lid_open=0.0, t=t)
    draw_policy(d, 296, 174, t, glow=0.0)
    return img


# ---------- 镜头 1：下一镜（v3 场景壳 + 图表 + 动效预设示例；左上 0..135×0..50 留给名片） ----------
def stage_next(t):
    # v3 场景皮肤：paper_bg(t, "cream"/"cool"/"kraft") / desk_bg / trading_bg / city_bg / boardroom_bg / phone_bg
    img, d = SK.paper_bg(t, "cream")
    u = pop(t, C(4))
    # 浅纸配 ink 标题 + chart theme="light"（深底场景配 light 字 + theme="dark"）
    P(d, (60, 52), "关键词（示例）", 24, "#2b2418", anchor="lm")
    # v3 数据图表：随句生长；一屏 1–2 个图，避开左上名片
    # CK.hbar(d, 60, 78, 420, [("甲", 52.0), ("乙", 31.0), ("丙", 17.0)],
    #         u=u, theme="light", hl={0}, row_h=26)
    # CK.vbar(d, 70, 190, 410, 88, [("第一年", 12), ("第二年", 19), ("第三年", 28)],
    #         u=u, theme="light", hl={2})
    # v3 动效预设：聚焦框/箭头/打字机（只动物件）
    # MK.draw_focus_box(d, 48, 40, 432, 196, u, fill="#d97a1e", w=2, corner=10)
    # MK.text_typewriter(d, (66, 150), "逐字出现", u, size=24, fill="#2b2418")
    # v2 知识装置示例（opt-in）：
    # FK.popup_card(d, 250, 118, 156, 72, date="2025.01.27", body="正文", kind="notice", u=u)
    # FK.timeline_calendar(d, 260, 140, days=30, hi=12, label="每天 2 小时", u=u)
    # v3 节目壳补件（opt-in；资源条避开左上名片区）：
    # FK.resource_bar(d, 68, 72, [("利润", "100"), ("价格", "10000"), ("年数", "?")], lit=[True, True, False], title="你的账本")
    # FK.concept_card(d, 240, 120, "估值", u=pop(t, C(4)), tone="paper")
    # FK.next_episode_card(d, 240, 176, "下一集讲什么？", u=pop(t, C(4)), tone="paper")
    if t >= C(4):
        CK.hbar(d, 60, 78, 420, [("甲", 52.0), ("乙", 31.0), ("丙", 17.0)],
                u=u, theme="light", hl={0}, row_h=26)
        MK.draw_underline(d, 60, 168, 58, u, fill="#d97a1e", h=3)
    return img


# =====================================================================
#  接线：把本集的镜头表 / 切点 / 名片交给 film_kit 底座
# =====================================================================
STAGE_CUTS = [T_S0_END]
STAGE_FNS = [stage_open, stage_next]
# 转场五式：push / vpush / checker / cut（硬切不占窗口） / dissolve（叠化 0.42s）；与 STAGE_FNS 等长
WIPE_KIND = ["push"]

# v2 大字标注层（1080p 直画；opt-in）：一句一条 ≤14–16 字，ink 浅底 / light 深底，默认 low（y≈800，字幕上方）
LABELS = [
    # {"t0": C(1), "t1": C(2), "text": "利润涨了 4.5 倍", "hl": ["4.5 倍"], "style": "ink", "pos": "low"},
]

# 左上角名片：本名 + 执业证号（合规展示，别改）；右上角栏目角标默认不画（show_logo=False）
NAMECARD = FK.Namecard()

EP = FK.Episode(
    here=HERE, dur=DUR, cues=CUES, chaps=CHAPS, chap_t=CHAP_T,
    cuts=STAGE_CUTS, stage_fns=STAGE_FNS, wipe_kind=WIPE_KIND,
    namecard=NAMECARD, silent="out/silent.mp4",
    contact_out="out/contact_sheet.jpg",
    labels=LABELS,
)


def build_logical(t):
    return EP.build_logical(t)


def overlay_1080(img, t):
    return EP.overlay_1080(img, t)


def render_frame(t):
    return EP.render_frame(t)


if __name__ == "__main__":
    FK.cli(EP)