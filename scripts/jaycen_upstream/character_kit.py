#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""character_kit.py — v3 角色表演扩充【预览版，等鹿哥确认后并入 film_kit 正式角色库】

不修改 film_kit 现有主角/黑团默认实现；全部 opt-in：
  主角
    hero_face(d, t, mood)           表情叠加：neutral / surprised / think / suspicious / happy / angry
    hero_arm_extra(d, t, kind)      新手臂：think（托腮思考）/ stop（伸手叫停）
    hero_act(d, t, acts, moods)     一次搞定：眨眼 + 手臂 + 表情
  黑团
    draw_blob3(d, t, pop=1, squash=0, eyes=open/squint/closed/happy/angry/dizzy/sweat)
  配角（站在任意地面，脚底中心 (x,y)，统一 36×58 左右像素小人）
    draw_customer(d, x, y, t=0)     客户（女，开衫，拿保单夹）
    draw_boss(d, x, y, t=0)         老板/企业主（西装领带，眼镜）
    draw_staff(d, x, y, t=0)        机构/柜员（制服帽、工牌、记录板）

配色沿用主角的深描边 + 平涂阶梯块；每人常驻微动只有眨眼/呼吸 1px。
"""
import math
import random
from PIL import Image, ImageDraw
import numpy as np

import film_kit as FK
from film_kit import P

# ---------------------------------------------------------------------
#  主角：表情 + 新手臂
# ---------------------------------------------------------------------
EYE_BOX = (116, 160, 122, 167)


def hero_face(d, t, mood="neutral"):
    """在 draw_hero_left 之后调用，覆盖眼部重画表情。mood=neutral 直接跳过。"""
    if not mood or mood == "neutral":
        return
    x0, y0, x1, y1 = EYE_BOX
    d.rectangle([x0, y0, x1, y1], fill=FK.H_FACE)
    ink = FK.H_FACE_DARK
    white = "#f4efe0"
    if mood == "surprised":
        # 瞪大眼：白眼仁 + 靠右的瞳孔
        d.rectangle([115, 159, 122, 166], fill=ink)
        d.rectangle([116, 160, 121, 165], fill=white)
        d.rectangle([118, 161, 120, 164], fill=ink)
        d.point((119, 162), fill="#ffffff")
        # 眉毛抬高一丢
        d.line([(114, 157), (121, 156)], fill=ink)
    elif mood == "think":
        # 眯眼朝右上想：一条眼线 + 小瞳孔点 + 皱眉
        d.rectangle([116, 162, 121, 163], fill=ink)
        d.rectangle([119, 160, 121, 162], fill=ink)
        d.line([(114, 157), (120, 158)], fill=ink)
    elif mood == "suspicious":
        # 半睁眼（上眼皮压下来）+ 斜眉
        d.rectangle([116, 162, 121, 163], fill=ink)
        d.rectangle([117, 164, 120, 166], fill=ink)
        d.line([(114, 157), (121, 159)], fill=ink)
    elif mood == "happy":
        # 弯弯笑眼 ^
        d.line([(116, 164), (118, 162), (120, 164)], fill=ink, width=2)
    elif mood == "angry":
        # 斜眉压眼 + 窄眼
        d.line([(114, 158), (121, 161)], fill=ink, width=2)
        d.rectangle([117, 162, 121, 164], fill=ink)
    # 其他未知值：只盖掉原眼，不画（等同闭眼）


_HERO_ARMS = {
    "think": lambda d, t: _hero_arm_think(d),
    "stop": lambda d, t: _hero_arm_stop(d, t),
}


def _hero_arm_think(d):
    # 肩 (127,175) → 肘 (146,182) → 手托在下巴 (132,169)
    d.line([(127, 176), (146, 182)], fill=FK.HERO_OUT, width=11)
    d.line([(146, 182), (134, 170)], fill=FK.HERO_OUT, width=10)
    d.line([(127, 176), (146, 182)], fill=FK.HERO_SL, width=7)
    d.line([(146, 182), (134, 170)], fill=FK.HERO_SL, width=6)
    d.rectangle([127, 165, 136, 172], fill=FK.HERO_OUT)
    d.rectangle([128, 166, 135, 171], fill=FK.HERO_SL_D)
    d.rectangle([129, 167, 134, 170], fill=FK.HERO_CUFF)
    # 拳头贴下巴
    d.ellipse([124, 160, 134, 170], fill=FK.HERO_OUT)
    d.ellipse([125, 161, 133, 169], fill=FK.HERO_SKIN)
    d.line([(128, 163), (131, 163)], fill=FK.HERO_SKIN_D)
    d.line([(128, 166), (131, 166)], fill=FK.HERO_SKIN_D)


def _hero_arm_stop(d, t):
    # 伸手叫停：肩 (127,176) → 肘 (142,168) → 手掌立在 (152,155)
    wv = int(round(math.sin(t * 5.0) * 1))
    d.line([(127, 176), (142, 169)], fill=FK.HERO_OUT, width=11)
    d.line([(142, 169), (151 + wv, 160)], fill=FK.HERO_OUT, width=10)
    d.line([(127, 176), (142, 169)], fill=FK.HERO_SL, width=7)
    d.line([(142, 169), (151 + wv, 160)], fill=FK.HERO_SL, width=6)
    d.rectangle([144 + wv, 156, 151 + wv, 163], fill=FK.HERO_OUT)
    d.rectangle([145 + wv, 157, 150 + wv, 162], fill=FK.HERO_CUFF)
    # 竖起的手掌（四指 + 拇指）
    hx, hy = 152 + wv, 148
    d.rectangle([hx - 2, hy, hx + 10, hy + 14], fill=FK.HERO_OUT)
    d.rectangle([hx, hy + 2, hx + 8, hy + 12], fill=FK.HERO_SKIN)
    for fx in (hx + 1, hx + 4, hx + 7):
        d.line([(fx + 1, hy + 3), (fx + 1, hy + 8)], fill=FK.HERO_SKIN_D)
    d.rectangle([hx - 3, hy + 6, hx, hy + 11], fill=FK.HERO_OUT)
    d.rectangle([hx - 2, hy + 7, hx, hy + 10], fill=FK.HERO_SKIN)


def hero_act(d, t, acts=(), moods=()):
    """主角一体化表演（预览版）：
      acts=[(t0, t1, "point"/"raise"/"think"/"stop"), ...]
      moods=[(t0, t1, "surprised"/"think"/"suspicious"/"happy"/"angry"), ...]
    """
    FK.hero_blink(d, t)
    cur = None
    for (t0, t1, kind) in acts:
        if t0 <= t < t1:
            cur = kind
    if cur in _HERO_ARMS:
        _HERO_ARMS[cur](d, t)
    elif cur:
        FK.hero_arm(d, t, cur)
    mood = "neutral"
    for (t0, t1, m) in moods:
        if t0 <= t < t1:
            mood = m
    hero_face(d, t, mood)


# ---------------------------------------------------------------------
#  黑团：新眼神（复制 body 几何，保证与原版同像素）
# ---------------------------------------------------------------------
def draw_blob3(d, t, pop=1.0, squash=0.0, eyes="open"):
    """右椅黑团 v3：eyes 除 open/squint/closed 外新增 happy / angry / dizzy / sweat。"""
    u = FK.eout(FK.clamp(pop))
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
    d.polygon([(Tx(x), Ty(y)) for (x, y) in body], fill=FK.BLOB_BODY, outline=FK.BLOB_RIM, width=1)
    d.ellipse([Tx(cx - 24), Ty(125), Tx(cx + 24), Ty(165)], fill=FK.BLOB_RIM)
    d.ellipse([Tx(cx - 23), Ty(126), Tx(cx + 23), Ty(164)], fill=FK.BLOB_HEAD)

    def R(x0, y0, x1, y1, col):
        d.rectangle([Tx(x0), Ty(y0), Tx(x1), Ty(y1)], fill=col)

    def L(p0, p1, col, w=2):
        d.line([(Tx(p0[0]), Ty(p0[1])), (Tx(p1[0]), Ty(p1[1]))], fill=col, width=w)

    if eyes in ("open", "squint", "closed"):
        if eyes != "closed":
            h = 5 if eyes == "open" else 2
            ey = 138 + (1 if eyes == "squint" else 0)
            for ex0 in (355, 376):
                R(ex0, ey, ex0 + 10, ey + h - 1, FK.BLOB_EYE)
                for k in range(0, 11, 2):
                    for j in range(0, h, 2):
                        d.point((Tx(ex0 + k), Ty(ey + j)), fill=FK.BLOB_EYE_HI)
        else:
            for ex0 in (355, 376):
                L((ex0, 140), (ex0 + 10, 140), FK.BLOB_EYE, 2)
    elif eyes == "happy":
        # 弯弯笑眼（两个 ^）
        for ex0 in (354, 375):
            L((ex0, 143), (ex0 + 5, 138), FK.BLOB_EYE_HI, 2)
            L((ex0 + 5, 138), (ex0 + 10, 143), FK.BLOB_EYE_HI, 2)
        # 小腮红
        R(347, 148, 352, 150, "#6d4a52")
        R(384, 148, 389, 150, "#6d4a52")
    elif eyes == "angry":
        # 压眉 + 窄眼
        L((354, 135), (365, 140), "#d8a05a", 2)
        L((387, 135), (376, 140), "#d8a05a", 2)
        for ex0 in (355, 376):
            R(ex0, 141, ex0 + 10, 143, FK.BLOB_EYE)
            R(ex0 + 3, 141, ex0 + 7, 142, FK.BLOB_EYE_HI)
    elif eyes == "dizzy":
        # XX 眼
        for ex0 in (355, 376):
            L((ex0, 136), (ex0 + 9, 146), FK.BLOB_EYE_HI, 2)
            L((ex0 + 9, 136), (ex0, 146), FK.BLOB_EYE_HI, 2)
        # 头顶转圈小星
        ang = t * 3.0
        sx = 368 + math.cos(ang) * 8
        sy = 121 + math.sin(ang) * 3
        R(sx - 1, sy - 1, sx + 1, sy + 1, "#ffd76a")
    elif eyes == "sweat":
        # 担心眉 + 汗滴
        L((354, 141), (365, 137), "#d8a05a", 2)
        L((387, 141), (376, 137), "#d8a05a", 2)
        for ex0 in (355, 376):
            R(ex0, 139, ex0 + 10, 143, FK.BLOB_EYE)
            R(ex0 + 2, 139, ex0 + 3, 140, FK.BLOB_EYE_HI)
        # 汗滴
        wx, wy = 393, 131
        d.polygon([(Tx(wx), Ty(wy - 7)), (Tx(wx - 4), Ty(wy + 1)), (Tx(wx + 4), Ty(wy + 1))], fill="#7fd4e8")
        d.ellipse([Tx(wx - 4), Ty(wy - 1), Tx(wx + 4), Ty(wy + 5)], fill="#7fd4e8")
        d.point((Tx(wx - 1), Ty(wy + 1)), fill="#e6fbff")
    else:
        # 未知值回退 open
        draw_blob3(d, t, pop, squash, "open")


# ---------------------------------------------------------------------
#  配角（统一 w=36, h=58；给出脚底中心 x,y；深描边平涂像素风）
# ---------------------------------------------------------------------
OUT = "#1a120c"
SKIN = "#d6a176"
SKIN_D = "#b47d55"
SKIN_HI = "#e6b68c"


def _char_frame(d, x, y, w=36, h=58):
    """脚底中心 (x,y) → 局部坐标绘制器 R/L/E + 地面影子"""
    ox, oy = int(round(x - w / 2)), int(round(y - h))

    def R(x0, y0, x1, y1, fill, outline=None, grow=0):
        if outline:
            d.rectangle([ox + x0 - grow, oy + y0 - grow, ox + x1 + grow, oy + y1 + grow], fill=outline)
        d.rectangle([ox + x0, oy + y0, ox + x1, oy + y1], fill=fill)

    def L(x0, y0, x1, y1, fill, width=1):
        d.line([(ox + x0, oy + y0), (ox + x1, oy + y1)], fill=fill, width=width)

    def E(x0, y0, x1, y1, fill, outline=None):
        if outline:
            d.ellipse([ox + x0 - 1, oy + y0 - 1, ox + x1 + 1, oy + y1 + 1], fill=outline)
        d.ellipse([ox + x0, oy + y0, ox + x1, oy + y1], fill=fill)
    return R, L, E, ox, oy


def _blink(t, period=3.5, dur=0.14):
    return (t % period) < dur


def draw_customer(d, x, y, t=0.0):
    """客户（女，中年）：开衫 + 米色内搭 + 手拿保单夹；眨眼常驻"""
    R, L, E, ox, oy = _char_frame(d, x, y)
    # 地面影子 + 鞋
    d.ellipse([x - 17, y - 4, x + 17, y + 2], fill="#11181b")
    R(9, 53, 16, 57, "#3a2a24", OUT, 1); R(20, 53, 27, 57, "#3a2a24", OUT, 1)
    # 腿
    R(10, 43, 16, 54, "#34445a", OUT, 1); R(20, 43, 26, 54, "#34445a", OUT, 1)
    # 开衫身体
    R(5, 26, 31, 45, "#3f7180", OUT, 1)
    R(15, 26, 21, 44, "#e9dfc8")                 # 内搭
    R(6, 28, 9, 43, "#356170"); R(27, 28, 30, 43, "#356170")  # 衣襟阴影
    R(17, 30, 19, 42, "#3a6674")                 # 开衫缝
    for by in (31, 36, 41):
        R(23, by, 24, by + 1, "#e0b64c")         # 扣子
    # 手臂（左手垂，右手拿保单夹）
    R(2, 28, 7, 43, "#3f7180", OUT, 1)
    R(3, 43, 6, 47, SKIN, OUT, 1)
    R(29, 28, 34, 40, "#3f7180", OUT, 1)
    R(30, 40, 34, 44, SKIN, OUT, 1)
    # 保单夹（右手边）
    R(27, 34, 35, 45, "#efe3c4", OUT, 1)
    R(28, 36, 34, 37, "#b99752")
    L(29, 40, 33, 40, "#8a7650")
    # 脖子 + 围巾领
    R(14, 21, 22, 28, SKIN_D, OUT, 1)
    R(12, 24, 24, 28, "#d6a13c", OUT, 1)
    # 后发 + 发髻
    E(6, 3, 28, 24, OUT)
    E(7, 4, 27, 23, "#3b2a22")
    E(2, 5, 11, 15, OUT); E(3, 6, 10, 14, "#3b2a22")
    # 脸
    R(10, 9, 26, 23, SKIN, OUT, 1)
    R(11, 21, 25, 23, SKIN_D)
    # 刘海
    R(8, 6, 27, 12, "#3b2a22")
    R(10, 12, 15, 15, "#3b2a22")
    R(21, 12, 26, 14, "#3b2a22")
    L(11, 8, 17, 8, "#5a4132")
    # 眼睛 + 眉 + 嘴
    blink = _blink(t, 3.4)
    for ex in (13, 21):
        if blink:
            L(ex, 16, ex + 2, 16, OUT)
        else:
            R(ex, 15, ex + 1, 17, "#241a14")
            d.point((ox + ex, oy + 15), fill="#fff4dd")
    L(12, 13, 15, 12, "#4a3528"); L(20, 12, 23, 13, "#4a3528")
    L(16, 20, 19, 20, "#8a4a44")


def draw_boss(d, x, y, t=0.0):
    """老板/企业主（男）：深蓝西装 + 红领带 + 金丝眼镜，手里一份文件"""
    R, L, E, ox, oy = _char_frame(d, x, y, w=38, h=60)
    ox, oy = int(round(x - 19)), int(round(y - 60))
    def R2(x0, y0, x1, y1, fill, outline=None, grow=0):
        if outline:
            d.rectangle([ox + x0 - grow, oy + y0 - grow, ox + x1 + grow, oy + y1 + grow], fill=outline)
        d.rectangle([ox + x0, oy + y0, ox + x1, oy + y1], fill=fill)
    d.ellipse([x - 18, y - 4, x + 18, y + 2], fill="#11181b")
    R2(9, 55, 17, 59, "#161210", OUT, 1); R2(21, 55, 29, 59, "#161210", OUT, 1)
    R2(10, 44, 17, 56, "#232f44", OUT, 1); R2(21, 44, 28, 56, "#232f44", OUT, 1)
    # 西装
    R2(4, 25, 34, 46, "#2b3a52", OUT, 1)
    R2(17, 26, 21, 45, "#e8e3d4")                # 衬衫
    R2(18, 28, 20, 38, "#b8473a")                # 领带
    R2(17, 38, 21, 41, "#9a3a30")                # 领带尖
    R2(9, 27, 15, 38, "#344661"); R2(23, 27, 29, 38, "#344661")   # 翻领
    L(17, 27, 12, 31, "#1b2538"); L(21, 27, 26, 31, "#1b2538")
    R2(27, 31, 29, 32, "#e0b64c")                # 领针
    # 手臂：左垂，右拿文件
    R2(1, 28, 6, 44, "#2b3a52", OUT, 1)
    R2(2, 44, 5, 47, SKIN, OUT, 1)
    R2(32, 28, 37, 40, "#2b3a52", OUT, 1)
    R2(33, 40, 37, 44, SKIN, OUT, 1)
    R2(27, 36, 38, 49, "#efe6cf", OUT, 1)
    L(29, 40, 35, 40, "#8a7650"); L(29, 43, 33, 43, "#8a7650")
    # 头
    R2(14, 17, 24, 26, SKIN_D, OUT, 1)
    R2(8, 2, 30, 22, OUT)
    R2(9, 3, 29, 19, "#18181c")
    R2(10, 7, 28, 22, SKIN, OUT, 1)
    R2(11, 20, 27, 22, SKIN_D)
    # 后移发际线 + 侧发
    R2(9, 3, 29, 8, "#18181c")
    R2(8, 7, 12, 17, "#18181c"); R2(26, 7, 30, 17, "#18181c")
    L(12, 5, 22, 5, "#3c3c44")
    # 眼镜 + 眼睛 + 眉 + 嘴
    blink = _blink(t, 3.9)
    for ex in (13, 21):
        if blink:
            L(ex, 15, ex + 3, 15, OUT)
        else:
            R2(ex, 14, ex + 2, 16, "#241a14")
            d.point((ox + ex, oy + 14), fill="#fff4dd")
        d.rectangle([ox + ex - 2, oy + 12, ox + ex + 5, oy + 18], outline="#c9a24a")
    L(18, 15, 20, 15, "#c9a24a")
    L(12, 10, 16, 11, "#2a2018"); L(21, 11, 26, 10, "#2a2018")
    L(16, 21, 23, 21, "#7a4038")
    # 下巴阴影
    L(13, 19, 25, 19, SKIN_D)


def draw_staff(d, x, y, t=0.0):
    """机构 / 柜员：白衬衫 + 深蓝马甲 + 制服帽 + 金工牌 + 记录板。"""
    R, L, E, ox, oy = _char_frame(d, x, y, w=36, h=58)
    d.ellipse([x - 17, y - 4, x + 17, y + 2], fill="#11181b")
    R(9, 53, 16, 57, "#201a16", OUT, 1); R(20, 53, 27, 57, "#201a16", OUT, 1)
    R(10, 43, 16, 54, "#2d3a4d", OUT, 1); R(20, 43, 26, 54, "#2d3a4d", OUT, 1)
    # 白衬衫 + 马甲
    R(5, 26, 31, 45, "#e8e4d6", OUT, 1)
    R(4, 27, 13, 45, "#2f4660", OUT, 1)
    R(23, 27, 32, 45, "#2f4660", OUT, 1)
    R(13, 26, 23, 40, "#e8e4d6")
    R(17, 27, 19, 39, "#3c6b7a")                 # 领带窄
    # 工牌
    R(21, 34, 28, 39, "#f2e6c4", OUT, 1)
    R(22, 35, 27, 36, "#e0a12e")
    L(22, 38, 26, 38, "#9a8a6a")
    # 左臂垂，右臂夹记录板
    R(2, 28, 8, 43, "#2f4660", OUT, 1)
    R(3, 43, 7, 47, SKIN, OUT, 1)
    R(29, 29, 34, 39, "#2f4660", OUT, 1)
    R(30, 39, 34, 43, SKIN, OUT, 1)
    R(26, 33, 35, 48, "#c79a5a", OUT, 1)         # 记录板
    R(27, 35, 34, 46, "#f0e7cf")
    R(31, 32, 34, 35, "#b0b6bc", OUT, 1)         # 夹子
    L(29, 39, 33, 39, "#8a7650"); L(29, 42, 32, 42, "#8a7650")
    # 脖子
    R(14, 22, 22, 28, SKIN_D, OUT, 1)
    # 头
    R(10, 10, 26, 24, SKIN, OUT, 1)
    R(11, 22, 25, 24, SKIN_D)
    # 后发
    R(8, 8, 12, 19, "#241d18", OUT, 1)
    R(24, 8, 28, 19, "#241d18", OUT, 1)
    # 制服帽（帽顶+金带+帽檐）
    R(8, 2, 28, 10, "#22354d", OUT, 1)
    R(10, 1, 26, 3, "#2d4665", OUT, 1)
    R(9, 8, 27, 10, "#d9a53c")
    R(7, 10, 29, 12, "#162435", OUT, 1)
    R(15, 4, 21, 7, "#e0b64c")                   # 帽徽
    # 眼睛 + 眉 + 嘴
    blink = _blink(t, 3.2)
    for ex in (13, 21):
        if blink:
            L(ex, 17, ex + 2, 17, OUT)
        else:
            R(ex, 16, ex + 1, 18, "#241a14")
            d.point((ox + ex, oy + 16), fill="#fff4dd")
    L(12, 14, 15, 14, "#3a2c22"); L(20, 14, 23, 14, "#3a2c22")
    L(16, 21, 20, 21, "#8a4a44")