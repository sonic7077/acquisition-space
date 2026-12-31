#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""regress_check.py — 一行命令做「逐字节零回归」回归校验（v3 新增）

用法（在任意目录跑都行，脚本会自己切进工程目录）：
  python3 regress_check.py --ep ~/Doubao/chats/.../baoxian_money_film \
      --baseline <skill>/examples/ep01_regression_baseline.json
  python3 regress_check.py --ep <dir> --baseline <json> --check-video
  python3 regress_check.py --ep <dir> --baseline <json> --json report.json

校验内容：
  1. 按 baseline["stills"] 里的每个时间点调用该集 film.render_frame(t)，
     比 1920×1080 RGB 像素 md5（与编码无关，只看画面是否逐字节一致）。
  2. 可选 --check-video：比 baseline["silent_file"] 的整片 mp4 md5（仅在整片重渲后才有意义）。
  3. 退出码：0 全等 PASS；1 有差异 FAIL。

baseline 结构（见 examples/ep01_regression_baseline.json）：
  {"episode": "...", "stills": {"1": "md5", ...}, "silent_file": "out/xxx_silent.mp4", "silent_md5": "..."}
也兼容旧式扁平 dict {"1":"md5",...}。
"""
import argparse
import hashlib
import json
import os
import sys
import time


def md5_bytes(b):
    return hashlib.md5(b).hexdigest()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ep", required=True, help="本集工程目录（含 film.py / film_kit.py）")
    ap.add_argument("--baseline", required=True, help="基线 JSON")
    ap.add_argument("--check-video", action="store_true", help="同时比 silent mp4 的 md5")
    ap.add_argument("--json", default="", help="把结果写成 JSON")
    a = ap.parse_args()

    ep = os.path.abspath(os.path.expanduser(a.ep))
    base = json.load(open(os.path.expanduser(a.baseline), encoding="utf-8"))
    if "stills" in base:
        stills = base["stills"]
    else:
        stills = base
    os.chdir(ep)
    if ep not in sys.path:
        sys.path.insert(0, ep)
    import film  # noqa: E402

    t0 = time.time()
    bad = []
    total = len(stills)
    for ts in sorted(stills, key=lambda s: float(s)):
        want = stills[ts]
        got = md5_bytes(film.render_frame(float(ts)).tobytes())
        if got != want:
            bad.append({"kind": "still", "t": float(ts), "want": want, "got": got})
    print(f"[stills] {total - len(bad)}/{total} 全等  ({time.time() - t0:.1f}s)")
    for b in bad:
        print(f"  ✗ t={b['t']}  want {b['want']}  got {b['got']}")

    video = None
    if a.check_video:
        rel = base.get("silent_file", "out/baoxian_money_silent.mp4")
        vp = os.path.join(ep, rel)
        want = base.get("silent_md5", "")
        if not os.path.exists(vp):
            video = {"file": vp, "want": want, "got": None, "ok": False, "note": "文件不存在"}
            print(f"[video] ✗ 文件不存在：{vp}")
            bad.append({"kind": "video", **video})
        else:
            h = hashlib.md5()
            with open(vp, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
            got = h.hexdigest()
            ok = (got == want)
            video = {"file": vp, "want": want, "got": got, "ok": ok}
            print(f"[video] {'✓ 全等' if ok else '✗ 不一致'}  {got}")
            if not ok:
                bad.append({"kind": "video", **video})

    ok = not bad
    print(("PASS" if ok else "FAIL") + f"  (stills {total}, diff {len([b for b in bad if b['kind']=='still'])}"
          + (f", video {'ok' if video and video['ok'] else 'diff'}" if a.check_video else "") + ")")
    if a.json:
        json.dump({"ok": ok, "stills_total": total, "diffs": bad, "video": video},
                  open(a.json, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()