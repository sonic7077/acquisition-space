#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""《片名》声轨：旁白 + BGM（人声闪避）+ 音效 → audio/mix_raw.wav
音色与混音全在 audio/audio_kit.py（从 skill 的 scripts/audio_kit.py 拷来）；
母带/封装用 audio_kit 的 CLI（见 references/audio-spec.md）。

本文件只写两件事：
  1. build_sfx()：按 C(i)（第 i 句开口时刻）和 CUTS（切点）排音效事件
  2. main()：调 mix_final
"""
import json
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import audio_kit as K
from audio_kit import (put, roll, coin_stream, sq, chirp, whoosh, ding, thud, glitch,
                       click, pop, coin, tick, wood, abacus, page, stone, stamp)

SR = K.SR
DUR = 30.0                      # = film.py 的 DUR
N = int(round(SR * DUR))

_c = json.load(open(os.path.join(ROOT, "out", "cues_times.json")))
STARTS = _c["starts"]
CUTS = [15.0]                   # = film.py 的 STAGE_CUTS


def C(i):
    return STARTS[i]


def build_sfx():
    sfx = np.zeros(N, np.float32)

    # 切点转场 whoosh：每处切点前一拍（-0.21s），和转场 0.42s 对齐
    for k, cy in enumerate(CUTS):
        put(sfx, cy - 0.21, whoosh(0.42, 0.28, seed=41 + k))

    # ---- 镜头 0：开场 ----
    put(sfx, 0.34, whoosh(0.22, 0.16, seed=10))            # 名片滑入
    put(sfx, C(1), pop(400, 800, 0.09, 0.24))              # 一句一个动作音
    put(sfx, C(1) + 0.06, coin(0.20, 987.8))
    coin_stream(sfx, C(1) + 0.4, C(3) - 0.2, step=0.22, vol=0.075, f=960.0)   # 金币流
    roll(sfx, C(2), 1.2, 860, 8)                           # 数字滚动
    put(sfx, C(2) + 1.32, ding(1568.0, 0.5, 0.22))

    # ---- 镜头 1：下一镜 ----
    put(sfx, C(4), pop(420, 820, 0.08, 0.20))
    put(sfx, C(4) + 0.08, abacus(7, 0.05, 0.15))
    put(sfx, C(4) + 0.5, page(0.24, 0.16, seed=62))
    put(sfx, C(4) + 0.8, stamp(0.42))
    put(sfx, C(4) + 0.92, ding(2093.0, 0.5, 0.20))
    return sfx


def main():
    sfx = build_sfx()
    K.mix_final(os.path.join(HERE, "narration.wav"),
                os.path.join(HERE, "bed.wav"),
                sfx,
                os.path.join(HERE, "mix_raw.wav"),
                dur=DUR)


if __name__ == "__main__":
    main()