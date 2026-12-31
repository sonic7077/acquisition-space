#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""preflight.py — v3 渲染前预检（在本集工程目录跑：python3 preflight.py [--strict] [--no-sample]）

查什么（不需要先渲染，几秒出结果）：
  1 接线      切点/镜头数/转场式/章节条/句数与时间范围
  2 字幕      单句 ≤22 字、1080p 实际行宽不超安全区、每句黄词 2–3 个
  3 大字标注  t0<t1、字号/样式/位置合法；不压左上名片、不遮字幕、不压章节条；彼此不同时重叠；不超宽
  4 镜头时长  每镜 ≤6s（v2 密度）；过短/异常切点；转场式表
  5 变化点    每镜抽 4 帧看逻辑帧差，抓「整镜几乎不动」；给出每镜时长表
  6 基线提醒  ep01 等旧集不调用 v2 新字段时只出 warning，不拦渲染

退出码：0 = PASS（可渲染）；1 = FAIL（有 ERROR，需先改）；--strict 时 WARN 也算 FAIL。
"""
import argparse
import io
import os
import sys
import contextlib
import json

import numpy as np
from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import film_kit as FK

ALLOWED_WIPE = {"push", "vpush", "checker", "cut", "dissolve"}
SUB_SAFE_X = 60
NAMECARD_BOX = (36, 66, 36 + 484, 66 + 122)   # 1080p
BAR_BOTTOM = 54
SUB_TOP = 948 - 36
SUB_BOTTOM = 948 + 84


class Report:
    def __init__(self):
        self.errors = []
        self.warns = []
        self.lines = []

    def section(self, title):
        self.lines.append("")
        self.lines.append(title)

    def ok(self, msg):
        self.lines.append("  ✓ " + msg)

    def err(self, msg):
        self.errors.append(msg)
        self.lines.append("  ✗ " + msg)

    def warn(self, msg):
        self.warns.append(msg)
        self.lines.append("  ⚠ " + msg)

    def info(self, msg):
        self.lines.append("  · " + msg)


def _overlap(a, b):
    return not (a[2] <= b[0] or a[0] >= b[2] or a[3] <= b[1] or a[1] >= b[3])


def _norm_label(lab):
    if isinstance(lab, dict):
        d = dict(lab)
        text = d.get("text", "")
        t0, t1 = d.get("t0"), d.get("t1")
        kw = {k: v for k, v in d.items() if k not in ("t0", "t1", "text")}
    elif isinstance(lab, (tuple, list)) and len(lab) >= 3:
        t0, t1, text = lab[0], lab[1], lab[2]
        kw = dict(lab[3]) if len(lab) > 3 and isinstance(lab[3], dict) else {}
    else:
        return None
    if isinstance(text, (list, tuple)):
        plain = "".join(s for s, _ in text)
        segs = list(text)
    else:
        plain = str(text)
        segs = None
    return {"t0": t0, "t1": t1, "text": plain, "segs": segs, "kw": kw}


def _label_bbox(lab, draw):
    """复算 draw_big_label 的 1080p 包围盒 (x0,y0,x1,y1)"""
    kw = lab["kw"]
    fsize = int(kw.get("size", FK.BIG_FONT_SIZE))
    if lab["segs"] is not None:
        segs = lab["segs"]
    else:
        segs = FK._big_segments(lab["text"], kw.get("hl"))
    # 自动缩字号逻辑同 draw_big_label
    while True:
        font = FK.F(fsize)
        total = sum(draw.textlength(s, font=font) for s, _ in segs)
        if total <= FK.W - 120 or fsize <= 64:
            break
        fsize -= 4
    xy = kw.get("xy")
    if xy is not None:
        cx, cy = xy
    else:
        cx, cy = FK.BIG_POS.get(kw.get("pos", "low"), FK.BIG_POS["low"])
    # 锚点是 lm，y=cy 为中心
    return (cx - total / 2 - 4, cy - fsize * 0.58 - 4, cx + total / 2 + 4, cy + fsize * 0.58 + 4), fsize, total


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--strict", action="store_true", help="把 warning 也当 FAIL")
    ap.add_argument("--no-sample", action="store_true", help="跳过逐镜抽帧变化检测")
    ap.add_argument("--max-shot", type=float, default=6.0, help="v2 镜头时长上限（秒），默认 6.0")
    ap.add_argument("--max-chars", type=int, default=22, help="字幕单句字数上限，默认 22")
    ap.add_argument("--json", action="store_true", help="额外输出 JSON 摘要")
    args = ap.parse_args()

    rep = Report()
    # 导入本集 film.py（会加载 cues 并构造 EP）；关掉 import 时的打印
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            import film as FM
            import script_data as SD
    except Exception as e:
        print("preflight FAIL：无法导入 film.py / script_data.py")
        print("  ✗", type(e).__name__, e)
        sys.exit(1)

    EP = getattr(FM, "EP", None)
    if EP is None:
        print("preflight FAIL：film.py 里没有 EP = FK.Episode(...)")
        sys.exit(1)

    # ---------------- 1. 接线 ----------------
    rep.section("[1] 接线（切点 / 镜头 / 章节 / 句子）")
    cuts = list(EP.cuts)
    fns = list(EP.stage_fns)
    wipe = list(EP.wipe_kind)
    if len(fns) != len(cuts) + 1:
        rep.err(f"stage_fns 数量 {len(fns)} ≠ cuts+1（{len(cuts)+1}）")
    else:
        rep.ok(f"镜头 {len(fns)} 个 / 切点 {len(cuts)} 个")
    if not wipe:
        rep.err("wipe_kind 为空")
    else:
        bad = [k for k in wipe if k not in ALLOWED_WIPE]
        if bad:
            rep.err(f"wipe_kind 有未知转场：{bad}（可用 {sorted(ALLOWED_WIPE)}）")
        else:
            rep.ok(f"转场式：{[k for k in wipe]}")
        if len(wipe) != len(cuts):
            rep.warn(f"wipe_kind 长度 {len(wipe)} 与切点数 {len(cuts)} 不一致（会按索引用，建议对齐）")
    if any((b <= a) for a, b in zip(cuts[:-1], cuts[1:])) or any(c <= 0 or c >= EP.dur for c in cuts):
        rep.err(f"cut 切点必须严格递增且在 (0, {EP.dur}) 内：{cuts}")
    else:
        rep.ok("切点递增且落在片长内")
    chaps = list(getattr(EP, "chaps", []))
    chap_t = list(getattr(EP, "chap_t", []))
    if len(chaps) != len(chap_t):
        rep.err(f"CHAPS 数 {len(chaps)} ≠ chap_t 数 {len(chap_t)}")
    else:
        rep.ok(f"章节 {len(chaps)} 个：{chaps}")
    if not (3 <= len(chaps) <= 6):
        rep.warn(f"章节数 {len(chaps)} 不在 v2 建议的 3–6 个")
    if any((b < a) for a, b in zip(chap_t[:-1], chap_t[1:])) or any(t < 0 or t >= EP.dur for t in chap_t):
        rep.err(f"chap_t 异常：{chap_t}")
    cues = list(EP.cues)
    if len(cues) != len(SD.LINES):
        rep.err(f"cues 数 {len(cues)} ≠ script_data.LINES 数 {len(SD.LINES)}")
    else:
        rep.ok(f"句子 {len(cues)} 句")
    bad_cue = [i for i, (t0, t1, _) in enumerate(cues) if not (0 <= t0 < t1 <= EP.dur + 0.5)]
    if bad_cue:
        rep.err(f"字幕时间越界/倒置：句 {bad_cue[:10]}")
    else:
        rep.ok("字幕时间全部落在片长内")

    # ---------------- 2. 字幕 ----------------
    rep.section(f"[2] 字幕（单句 ≤{args.max_chars} 字 / 黄词 2–3）")
    img = Image.new("RGB", (8, 8))
    draw = ImageDraw.Draw(img)
    font72 = FK.F(72)
    long_lines, wide_lines, kw_bad = [], [], []
    for i, (ch, segs) in enumerate(SD.LINES):
        text = "".join(s for s, _ in segs)
        n = len(text)
        if n == 0:
            rep.err(f"第 {i} 句是空行")
            continue
        if n > args.max_chars:
            long_lines.append((i, n, text))
        width = sum(draw.textlength(s, font=font72) for s, _ in segs)
        if width > FK.W - 2 * SUB_SAFE_X:
            wide_lines.append((i, int(width), text))
        ny = sum(1 for _, k in segs if k == "y")
        if ny == 0 or ny > 3:
            kw_bad.append((i, ny, text))
    if long_lines:
        for i, n, text in long_lines[:8]:
            rep.warn(f"第 {i} 句 {n} 字超过 {args.max_chars}：{text[:26]}")
        if len(long_lines) > 8:
            rep.warn(f"…另有 {len(long_lines)-8} 句超字数")
    else:
        rep.ok("全部句子字数达标")
    if wide_lines:
        for i, w, text in wide_lines[:6]:
            rep.err(f"第 {i} 句行宽 {w}px 超出字幕安全区（上限 {FK.W - 2*SUB_SAFE_X}px）：{text[:20]}")
    else:
        rep.ok("字幕行宽全部在安全区内")
    if kw_bad:
        rep.info(f"黄词数不在 2–3 的句子：{len(kw_bad)} 句（旧基线常见 1–2 词，v2 建议 2–3）")
        for i, ny, text in kw_bad[:4]:
            rep.warn(f"第 {i} 句黄词 {ny} 个：{text[:22]}")
    else:
        rep.ok("每句黄词 2–3 个")
    over = [t for (_, t, _) in cues if t > EP.dur]
    if over:
        rep.warn(f"{len(over)} 句字幕停留终点超过片长（会被截断）")

    # ---------------- 3. 大字标注 ----------------
    rep.section("[3] 大字标注层（不压名片 / 不遮字幕 / 不超宽）")
    labels_raw = list(getattr(EP, "labels", None) or [])
    if not labels_raw:
        if EP.dur >= 30:
            rep.warn("未配置 labels 大字标注（v2 建议每 20–30s 至少 1 条关键结论）")
        else:
            rep.info("未配置 labels（短片可不加）")
    else:
        labs = []
        for k, raw in enumerate(labels_raw):
            lab = _norm_label(raw)
            if lab is None:
                rep.err(f"labels[{k}] 格式不合法")
                continue
            t0, t1 = lab["t0"], lab["t1"]
            if t0 is None or t1 is None or not (0 <= t0 < t1 <= EP.dur + 0.2):
                rep.err(f"labels[{k}] 时间不合法：t0={t0} t1={t1}（片长 {EP.dur}）")
                continue
            if len(lab["text"]) > 16:
                rep.warn(f"labels[{k}] 文案 {len(lab['text'])} 字（建议 ≤14–16）：{lab['text']}")
            kw = lab["kw"]
            fsz = int(kw.get("size", FK.BIG_FONT_SIZE))
            if fsz < 88 or fsz > 100:
                rep.warn(f"labels[{k}] 字号 {fsz} 不在 88–100")
            if kw.get("style", "ink") not in ("ink", "light"):
                rep.warn(f"labels[{k}] style={kw.get('style')} 未知，按 ink 画")
            if "xy" not in kw and kw.get("pos", "low") not in ("low", "mid", "top"):
                rep.warn(f"labels[{k}] pos={kw.get('pos')} 未知，按 low 画")
            bbox, real_fs, total = _label_bbox(lab, draw)
            if total > FK.W - 120 and real_fs <= 64:
                rep.err(f"labels[{k}] 缩到 64px 仍超宽：{lab['text']}")
            if _overlap(bbox, NAMECARD_BOX):
                rep.err(f"labels[{k}] 压到左上角名片：{lab['text']}")
            if bbox[3] > SUB_TOP:
                rep.err(f"labels[{k}] 遮到字幕带（底边 {bbox[3]:.0f} > {SUB_TOP}）：{lab['text']}")
            if bbox[1] < BAR_BOTTOM:
                rep.err(f"labels[{k}] 压到顶部章节条（顶边 {bbox[1]:.0f} < {BAR_BOTTOM}）：{lab['text']}")
            labs.append({"k": k, "t0": t0, "t1": t1, "bbox": bbox, "text": lab["text"]})
        # 同时段互相重叠
        for i in range(len(labs)):
            for j in range(i + 1, len(labs)):
                a, b = labs[i], labs[j]
                if min(a["t1"], b["t1"]) - max(a["t0"], b["t0"]) > 0.05 and _overlap(a["bbox"], b["bbox"]):
                    rep.warn(f"labels[{a['k']}] 与 labels[{b['k']}] 时间重叠且位置相撞")
        if not any(msg.startswith("labels[") for msg in rep.errors):
            rep.ok(f"{len(labs)} 条大字标注：不压名片、不遮字幕、不超宽")
        else:
            rep.info(f"已检查 {len(labs)} 条大字标注")

    # ---------------- 4. 镜头时长 ----------------
    rep.section(f"[4] 镜头时长（v2 建议 ≤{args.max_shot:g}s/镜）")
    bounds = [0.0] + cuts + [EP.dur]
    shot_rows = []
    over_shots, tiny_shots = [], []
    for i in range(len(bounds) - 1):
        a, b = bounds[i], bounds[i + 1]
        dur = b - a
        if i < len(cuts):
            nxt = wipe[i % len(wipe)] if wipe else "-"
        else:
            nxt = "结尾"
        flag = ""
        if dur > args.max_shot:
            over_shots.append((i, dur))
            flag = "超 6s"
        elif dur < 1.0:
            tiny_shots.append((i, dur))
            flag = "过短"
        shot_rows.append((i, a, b, dur, nxt, flag))
    avg = (EP.dur / max(1, len(shot_rows)))
    rep.info(f"平均 {avg:.1f}s/镜（共 {len(shot_rows)} 镜）")
    if over_shots and len(over_shots) == len(shot_rows):
        rep.warn(f"全部 {len(over_shots)} 镜都超过 {args.max_shot:g}s：旧基线排法；新集请按 v2 密度加镜")
    elif over_shots:
        rep.warn(f"{len(over_shots)} 镜超过 {args.max_shot:g}s：" + "、".join(f"#{i} {d:.1f}s" for i, d in over_shots[:8]))
    else:
        rep.ok("每镜时长都 ≤ 上限")
    if tiny_shots:
        rep.warn(f"{len(tiny_shots)} 镜不足 1s：" + "、".join(f"#{i} {d:.1f}s" for i, d in tiny_shots))
    rep.lines.append("      镜  起-止              时长    转场→    备注")
    for (i, a, b, dur, nxt, flag) in shot_rows:
        rep.lines.append(f"      {i:<2}  {a:6.1f}–{b:6.1f}s   {dur:5.1f}s   {nxt:<8} {flag}")

    # ---------------- 5. 每镜变化点 ----------------
    rep.section("[5] 每镜变化点（抽 4 帧看逻辑帧差）")
    if args.no_sample:
        rep.info("已跳过（--no-sample）")
    else:
        static_shots = []
        for i in range(len(bounds) - 1):
            a, b = bounds[i], bounds[i + 1]
            dur = b - a
            margin = min(0.5, max(0.05, dur * 0.08))
            ts = [a + margin + (dur - 2 * margin) * j / 3.0 for j in range(4)] if dur > 2 * margin else [a + dur * 0.2, a + dur * 0.8]
            frames = []
            for tt in ts:
                try:
                    im = EP.build_logical(tt).resize((96, 54), Image.BILINEAR)
                    frames.append(np.asarray(im).astype(np.float32) / 255.0)
                except Exception as e:
                    rep.err(f"镜头 #{i} 在 t={tt:.2f}s 调用 stage 报错：{type(e).__name__}: {e}")
                    frames = []
                    break
            if len(frames) < 2:
                continue
            diffs = [float(np.abs(frames[j] - frames[j - 1]).mean()) for j in range(1, len(frames))]
            mx = max(diffs)
            if mx < 0.004:
                static_shots.append((i, mx))
        if static_shots:
            rep.warn("以下镜头抽帧几乎没变化（检查是否漏了物件动作）：" + "、".join(f"#{i}(差{dx:.4f})" for i, dx in static_shots))
        else:
            rep.ok(f"{len(shot_rows)} 镜抽帧都有可见变化")
        if any("调用 stage 报错" in e for e in rep.errors):
            pass

    # ---------------- 总结 ----------------
    print("=" * 66)
    title = getattr(SD, "TITLE", None) or os.path.basename(os.path.abspath("."))
    print(f"preflight · {title} · {EP.dur:.1f}s")
    print("=" * 66)
    print("\n".join(rep.lines))
    print("")
    verdict = "PASS" if not rep.errors and (not args.strict or not rep.warns) else "FAIL"
    print(f"结果: {verdict}  （{len(rep.errors)} error / {len(rep.warns)} warn）")
    if args.json:
        print(json.dumps({
            "verdict": verdict, "errors": rep.errors, "warnings": rep.warns,
            "dur": EP.dur, "shots": len(shot_rows), "chapters": len(chaps),
            "labels": len(labels_raw),
        }, ensure_ascii=False))
    sys.exit(0 if verdict == "PASS" else 1)


if __name__ == "__main__":
    main()