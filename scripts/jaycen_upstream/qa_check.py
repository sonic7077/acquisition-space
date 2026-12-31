#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""成片四检（放工程根目录，和 film.py / script_data.py 同级）：
  [1] 静置检测：10fps 相邻帧差 < 0.02 且连续 ≥ 0.5s 判失败；黑帧（均值 < 4）判失败
  [2] 字幕字形：字幕 / 章节条 / 名片 / 片尾署名 用到的字在 Zpix 里必须有字形
  [3] 旁白-字幕对齐：narration.wav 语音起点 vs cues_times.json 每句 t0，最大偏差 > 0.12s 判失败
用法：python3 qa_check.py [--mp4 out/片名_1080p.mp4] [--wav audio/narration.wav]
不传 --mp4 时自动找 out/*_1080p.mp4（没有就找 out/*.mp4 且排除 silent）；其余参数从 film.EP 读。
"""
import argparse
import glob
import os
import subprocess
import sys
import wave

import numpy as np
from PIL import ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def _find_mp4():
    c = sorted(glob.glob(os.path.join(HERE, "out", "*_1080p.mp4")))
    if c:
        return max(c, key=os.path.getmtime)
    c = [p for p in glob.glob(os.path.join(HERE, "out", "*.mp4")) if "silent" not in p]
    return max(c, key=os.path.getmtime) if c else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mp4", default="")
    ap.add_argument("--wav", default=os.path.join(HERE, "audio", "narration.wav"))
    ap.add_argument("--thr", type=float, default=0.02, help="静置帧差阈值")
    ap.add_argument("--off", type=float, default=0.12, help="字幕-人声最大允许偏差秒")
    args = ap.parse_args()

    import film as FILM  # noqa: E402  （EP 里有 cues / chaps / namecard / dur）
    EP = FILM.EP
    mp4 = args.mp4 or _find_mp4()
    assert mp4 and os.path.exists(mp4), "找不到成片 mp4，用 --mp4 指定"
    font_path = os.environ.get("FILM_KIT_FONT") or os.path.join(HERE, "fonts", "Zpix.ttf")
    if not os.path.exists(font_path):
        import film_kit as FK
        font_path = FK.FONT

    ok = True

    def fail(msg):
        nonlocal ok
        ok = False
        print("  ✗", msg)

    # ---------------- 1) 静置检测 ----------------
    print("[1] 静置检测（10fps 相邻帧平均绝对差，192x108 灰度）")
    cmd = ["ffmpeg", "-v", "error", "-i", mp4, "-vf", "fps=10,scale=192:108",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    raw = subprocess.run(cmd, capture_output=True).stdout
    frames = np.frombuffer(raw, np.uint8).reshape(-1, 108, 192, 3).astype(np.float32)
    diffs = np.abs(frames[1:] - frames[:-1]).mean(axis=(1, 2, 3))
    print(f"  解码帧数 {len(frames)}（10fps × {len(frames) / 10.0:.1f}s / 设计 {EP.dur}s）  "
          f"最小帧差 {diffs.min():.3f}  最大 {diffs.max():.3f}")
    static = diffs < args.thr
    runs, i = [], 0
    while i < len(static):
        if static[i]:
            j = i
            while j < len(static) and static[j]:
                j += 1
            if (j - i) / 10.0 >= 0.5:
                runs.append((round(i / 10.0, 1), round(j / 10.0, 1)))
            i = j
        else:
            i += 1
    if runs:
        print("  静置段（≥0.5s）:", runs)
        fail(f"发现 {len(runs)} 段静置")
    else:
        print("  ✓ 无 ≥0.5s 的静置段")
    means = frames.mean(axis=(1, 2, 3))
    if (means < 4).any():
        fail(f"发现黑帧（最暗均值 {means.min():.2f}）")
    else:
        print(f"  ✓ 无黑帧（最暗帧均值 {means.min():.1f}）")

    # ---------------- 2) 字形检查 ----------------
    print("[2] 字幕字形覆盖")
    font = ImageFont.truetype(font_path, 72)
    miss = set()
    for (_, _, segs) in EP.cues:
        for s, _ in segs:
            for ch in s:
                if ch.strip() == "":
                    continue
                m = font.getmask(ch)
                if m.size[0] == 0 or m.size[1] == 0:
                    miss.add(ch)
    if miss:
        fail(f"Zpix 缺字: {sorted(miss)}")
    else:
        print("  ✓ 字幕全部字形在 Zpix 中存在")
    f2 = ImageFont.truetype(font_path, 36)
    nc = EP.namecard
    names = list(EP.chaps) + [nc.name1 + nc.role1, nc.org, nc.lic, "林见鹿"]
    bad = set()
    for name in names:
        for ch in name:
            if ch.strip() and f2.getmask(ch).size[0] == 0:
                bad.add(ch)
    if bad:
        fail(f"章节条/名片缺字: {sorted(bad)}")
    else:
        print("  ✓ 章节条/名片字形完整")

    # ---------------- 3) 旁白-字幕对齐 ----------------
    print("[3] 旁白断句起点 vs 字幕起点")
    w = wave.open(args.wav, "rb")
    sr = w.getframerate()
    a = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
    a = a.reshape(-1, w.getnchannels()).mean(axis=1)
    hop, win = int(sr * 0.01), int(sr * 0.03)
    n = (len(a) - win) // hop
    rms = np.array([np.sqrt(np.mean(a[i * hop:i * hop + win] ** 2)) for i in range(n)])
    act = rms > 10 ** (-40 / 20)
    segs, i = [], 0
    while i < n:
        if act[i]:
            j = i
            while j < n and act[j]:
                j += 1
            segs.append([i * 0.01, j * 0.01])
            i = j
        else:
            i += 1
    merged = []
    for sg in segs:
        if merged and sg[0] - merged[-1][1] < 0.16:
            merged[-1][1] = sg[1]
        else:
            merged.append(sg)
    starts = [m[0] for m in merged]
    max_off = 0.0
    for (t0, t1, _segs) in EP.cues:
        near = min(starts, key=lambda x: abs(x - t0))
        max_off = max(max_off, abs(near - t0))
    if max_off > args.off:
        fail(f"人声/字幕偏差最大 {max_off:.2f}s")
    else:
        print(f"  ✓ 最大偏差 {max_off:.2f}s（阈值 {args.off}s，{len(EP.cues)} 句）")

    print("\n结果:", "PASS ✓" if ok else "FAIL ✗")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()