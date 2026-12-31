#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""旁白 → 字幕句对齐（DP）：读 audio/narration.wav 的语音段 + script_data.plain_lines()
→ 输出 out/cues_times.json {"starts": [...], "ends": [...]}（单位秒，字幕/音效对位都用它）。

用法（放工程根目录，和 script_data.py 同级）：python3 align_cues.py
  CHUNK_COUNTS = 每个 TTS 分段里有几句（和 build_narration.py 打印的 chunk 顺序一一对应；
                 总和必须 == LINES 句数）
  CHUNK_SPANS  = 每段在 narration.wav 里的 (起, 止) 秒；抄 build_narration.py 的 chunk span。
                 也可以先留 None：按 >0.30s 的大停顿自动切段，段数对不上会报错让你手填。
  --counts "10,14,..." / --spans "0,28.8;29.2,66.8" 可临时覆盖，不改文件。
"""
import argparse
import json
import os
import sys
import wave

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))

# ============ 每集要填的两个常量 ============
CHUNK_SPANS = None            # 例：[(0, 28.80), (29.20, 66.80), ...]
CHUNK_COUNTS = []             # 例：[10, 14, 3, 2, 6, 10, 10, 12]
# ============================================


def detect_segments(path):
    w = wave.open(path)
    sr = w.getframerate()
    ch = w.getnchannels()
    n = w.getnframes()
    a = np.frombuffer(w.readframes(n), dtype=np.int16).astype(np.float32) / 32768
    a = a.reshape(-1, ch).mean(1)
    win = int(0.03 * sr)
    hop = int(0.01 * sr)
    e = np.sqrt(np.convolve(a ** 2, np.ones(win) / win, "same"))
    rms = e[::hop]
    act = rms > 0.01
    segs = []
    on = None
    for i, v in enumerate(act):
        if v and on is None:
            on = i
        if (not v) and on is not None:
            segs.append([on * 0.01, i * 0.01])
            on = None
    if on is not None:
        segs.append([on * 0.01, len(act) * 0.01])
    m = [segs[0]]
    for s in segs[1:]:
        if s[0] - m[-1][1] < 0.16:
            m[-1][1] = s[1]
        else:
            m.append(s)
    return m


def spoken_len(t):
    """字权重：汉字 1，逗号/顿号/冒号 1.0，句末标点 1.2，书名号 0"""
    n = 0.0
    for c in t:
        if c in "，、：":
            n += 1.0
        elif c in "。？！":
            n += 1.2
        elif c in "《》":
            n += 0
        else:
            n += 1.0
    return n


def auto_chunks(segs, gap=0.30):
    chunks = [[segs[0]]]
    for s in segs[1:]:
        if s[0] - chunks[-1][-1][1] > gap:
            chunks.append([s])
        else:
            chunks[-1].append(s)
    return chunks


def align(root=None, spans=None, counts=None):
    root = os.path.abspath(root or HERE)
    if root not in sys.path:
        sys.path.insert(0, root)
    import script_data as sd

    spans = spans if spans is not None else CHUNK_SPANS
    counts = counts if counts is not None else CHUNK_COUNTS
    segs = detect_segments(os.path.join(root, "audio", "narration.wav"))
    lines = sd.plain_lines()
    if spans is None:
        chs = auto_chunks(segs)
        spans = [(c[0][0], c[-1][1]) for c in chs]
        print("CHUNK_SPANS 自动切出", len(spans), "段：", [(round(a, 2), round(b, 2)) for a, b in spans])
    assert counts and len(counts) == len(spans), "CHUNK_COUNTS 必须和 CHUNK_SPANS 段数一致"
    assert len(lines) == sum(counts), f"LINES 句数 {len(lines)} != CHUNK_COUNTS 总和 {sum(counts)}"

    starts, ends, idx = [], [], 0
    for (t0, t1), c in zip(spans, counts):
        sub = [s for s in segs if s[0] >= t0 - 0.06 and s[0] < t1]
        ls = lines[idx:idx + c]
        idx += c
        if len(sub) < c:
            raise SystemExit(f"段 ({t0},{t1}) 只检测到 {len(sub)} 个语音段，不够 {c} 句；检查 span/句数")
        L = [spoken_len(x) for x in ls]
        tot = sum(L)
        span = sub[-1][1] - sub[0][0]
        rate = tot / span
        m = len(sub)
        INF = 1e18
        dp = [[INF] * (m + 1) for _ in range(c + 1)]
        bk = [[-1] * (m + 1) for _ in range(c + 1)]
        dp[0][0] = 0
        for k in range(1, c + 1):
            for j in range(k, m + 1):
                for i in range(k - 1, j):
                    if dp[k - 1][i] >= INF:
                        continue
                    d = sub[j - 1][1] - sub[i][0]
                    exp = L[k - 1] / rate
                    cost = ((d - exp) / exp) ** 2
                    if dp[k - 1][i] + cost < dp[k][j]:
                        dp[k][j] = dp[k - 1][i] + cost
                        bk[k][j] = i
        j = m
        k = c
        parts = []
        while k > 0:
            i = bk[k][j]
            parts.append((i, j))
            j = i
            k -= 1
        parts.reverse()
        for (i, j) in parts:
            s = sub[i][0]
            e = sub[j - 1][1]
            starts.append(round(s, 2))
            ends.append(round(e, 2))
    return starts, ends, lines


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=HERE)
    ap.add_argument("--counts", default="", help='例 "10,14,3"')
    ap.add_argument("--spans", default="", help='例 "0,28.8;29.2,66.8"')
    a = ap.parse_args()
    a_root = os.path.abspath(a.root)
    counts = [int(x) for x in a.counts.split(",") if x.strip()] or None
    spans = None
    if a.spans:
        spans = []
        for part in a.spans.split(";"):
            x, y = part.split(",")
            spans.append((float(x), float(y)))
    st, en, lines = align(a_root, spans, counts)
    for i, (s, e, t) in enumerate(zip(st, en, lines)):
        print(f"{i:2d} {s:6.2f} {e:6.2f} {e - s:5.2f} {len(t):2d} {t}")
    json.dump({"starts": st, "ends": en},
              open(os.path.join(a_root, "out", "cues_times.json"), "w"))
    print("→ out/cues_times.json", len(st), "句")