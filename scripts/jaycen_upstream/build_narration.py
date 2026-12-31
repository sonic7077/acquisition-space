#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 TTS 分段（audio/chunks/a*.wav）裁首尾静音 → 段间停顿 GAP → audio/narration.wav，
并打印每段 span（抄进 align_cues.py 的 CHUNK_SPANS / CHUNK_COUNTS）。

用法（在本文件所在目录，一般放 audio/ 下）：python3 build_narration.py [--gap 0.42]
  · 默认只挑 chunks/a<数字>.wav（a0,a1,…,a10），其它文件忽略；要改顺序用 --order a0,a1,...
  · 输出还会写 out/chunks.json：{"chunks": [{"name": "a0", "t0": 0.0, "t1": 28.8}, ...]}
"""
import argparse
import glob
import json
import os
import re
import wave

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE) if os.path.basename(HERE) == "audio" else HERE
PAD = 0.06


def load(p):
    w = wave.open(p)
    sr, ch, n = w.getframerate(), w.getnchannels(), w.getnframes()
    a = np.frombuffer(w.readframes(n), dtype=np.int16).astype(np.float32) / 32768.0
    a = a.reshape(-1, ch) if ch > 1 else a[:, None]
    return a, sr


def trim(a, sr):
    win = int(0.01 * sr)
    env = np.sqrt(np.convolve((a.mean(1)) ** 2, np.ones(win) / win, "same"))
    act = np.where(env > 0.008)[0]
    i0 = max(0, act[0] - int(PAD * sr))
    i1 = min(len(a), act[-1] + int(PAD * sr))
    return a[i0:i1]


def _natkey(p):
    m = re.search(r"(\d+)", os.path.basename(p))
    return (int(m.group(1)) if m else 0, p)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--gap", type=float, default=0.42, help="段间停顿秒（默认 0.42）")
    ap.add_argument("--order", default="", help='可选，逗号分隔：a0,a1,a2（默认按 chunks/a*.wav 数字排序）')
    args = ap.parse_args()

    cdir = os.path.join(HERE, "chunks")
    if args.order:
        ORDER = [x.strip() for x in args.order.split(",") if x.strip()]
    else:
        ORDER = [os.path.splitext(os.path.basename(p))[0]
                 for p in sorted(glob.glob(os.path.join(cdir, "a*.wav")), key=_natkey)
                 if re.match(r"^a\d+\.wav$", os.path.basename(p))]   # 只认 a<数字>.wav，忽略 a6_new 之类备份
    assert ORDER, f"没找到分段 wav：{cdir}/a*.wav"

    out = []
    sr0 = None
    spans = []
    t = 0.0
    for k in ORDER:
        a, sr = load(os.path.join(cdir, k + ".wav"))
        assert sr0 in (None, sr), f"采样率不一致: {k}"
        sr0 = sr
        a = trim(a, sr)
        if out:
            g = np.zeros((int(args.gap * sr), a.shape[1]), dtype=np.float32)
            out.append(g)
            t += args.gap
        spans.append({"name": k, "t0": round(t, 3), "t1": round(t + len(a) / sr, 3)})
        out.append(a)
        t += len(a) / sr

    cat = np.concatenate(out, 0)
    pcm = np.clip(cat * 32767, -32768, 32767).astype(np.int16)
    out_path = os.path.join(HERE, "narration.wav")
    w = wave.open(out_path, "wb")
    w.setnchannels(pcm.shape[1])
    w.setsampwidth(2)
    w.setframerate(sr0)
    w.writeframes(pcm.tobytes())
    w.close()

    os.makedirs(os.path.join(ROOT, "out"), exist_ok=True)
    with open(os.path.join(ROOT, "out", "chunks.json"), "w") as f:
        json.dump({"chunks": spans}, f, ensure_ascii=False, indent=1)

    print("narration.wav", round(len(cat) / sr0, 2), "s")
    for s in spans:
        print(f"  chunk {s['name']}  {s['t0']:.2f} – {s['t1']:.2f}")
    print("→ 把上方 span 填进 align_cues.py 的 CHUNK_SPANS，并给每段数一下句数填 CHUNK_COUNTS")


if __name__ == "__main__":
    main()