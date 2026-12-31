#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""caption_kit.py — 发布配文套件（接 kepu-caption-formula 公式；只做结构化拼装与红线校验，代写仍走配文流程）

公式：〔第X集｜〕核心概念 ＋ 是什么？＋ 一口气＋动作承诺 ＋ 第二钩子 ＋ 口语合规 ＋ #话题 ×4–6
产出：主推 + 3 备选（悬念前置 / 打误区 / 金句）、封面文字、四层标签、评论区置顶、自检清单。
用法：
    import caption_kit as CP
    spec = CP.CaptionSpec(
        concept="分红不保证", ep=1, series="保险世界观",
        action="一口气讲清楚",
        hook2="不保证每年分多少，保证的是必须分？",
        compliance="写进合同里的才算数，演示的数字别当承诺。",
        tags=["#分红险", "#保险知识", "#保险科普", "#家庭保障", "#保险世界观"],
        alts={
            "悬念前置": "演示表上写得漂亮，为啥到手差一截？分红不保证，一口气讲清楚",
            "打误区": "以为分红每年都有？这 3 个字先看清",
            "金句": "分红不保证：保证的必须分，浮动的别当承诺",
        },
        cover_top="分红不保证",
        cover_bottom="不保证每年分多少／保证的是必须分",
        pinned="你觉得分红险该看演示数字吗？评论区说说。",
    )
    print(CP.render_markdown(spec))
"""
import argparse
import os
import re
from dataclasses import dataclass, field

BANNED = ["稳赚", "保本高收益", "刚性兑付", "收益保证", "100%赔", "百分百赔", "确诊即赔", "最赚钱", "最划算", "第一名"]
HARD_DECL = ["以合同约定为准", "以合同为准", "具体以条款为准", "不构成任何投资建议"]


@dataclass
class CaptionSpec:
    concept: str
    ep: int = 0
    series: str = ""
    action: str = "一口气讲清楚"
    hook2: str = ""
    compliance: str = ""
    tags: list = field(default_factory=list)
    alts: dict = field(default_factory=dict)
    cover_top: str = ""
    cover_bottom: str = ""
    pinned: str = ""
    first_person: str = ""   # 需要身份时写「保险经纪从业人员」，不写「保险经纪人」


def main_caption(spec):
    prefix = f"第{spec.ep}集｜" if spec.ep else ""
    parts = [prefix + spec.concept + "是什么？" + spec.action]
    core = " ".join(p for p in parts if p).strip()
    tail = " ".join(x for x in [spec.hook2, spec.compliance] if x).strip()
    if tail:
        core += " " + tail
    if spec.tags:
        core += " " + " ".join(spec.tags)
    return core


def check(spec):
    errs, warns = [], []
    m = main_caption(spec)
    if len(spec.concept) < 2:
        warns.append("核心概念太短，确认是不是用户会搜的词")
    if not spec.hook2:
        warns.append("缺第二钩子（关系/秘密/利益/反常识至少一个）")
    if not spec.compliance:
        warns.append("缺口语合规句（别用生硬声明）")
    if not spec.alts:
        warns.append("缺 3 个备选标题（悬念前置/打误区/金句）")
    elif len(spec.alts) < 3:
        warns.append(f"备选标题只有 {len(spec.alts)} 个（建议 3 个角度不同）")
    if not (4 <= len(spec.tags) <= 6):
        errs.append(f"话题标签 {len(spec.tags)} 个（四层配方要求 4–6 个）")
    for t in spec.tags:
        if not t.startswith("#"):
            errs.append(f"标签要以 # 开头：{t}")
    if spec.series and ("#" + spec.series) not in spec.tags:
        warns.append(f"合集系列话题 #{spec.series} 没挂上")
    for txt in [m, spec.hook2, spec.compliance, spec.cover_bottom, spec.pinned] + list(spec.alts.values()):
        for w in BANNED:
            if w in (txt or ""):
                errs.append(f"含禁用词「{w}」：{txt}")
        for d in HARD_DECL:
            if d in (txt or ""):
                errs.append(f"生硬声明「{d}」揉成口语句：{txt}")
        if "保险经纪人" in (txt or ""):
            errs.append(f"身份写「保险经纪从业人员」，不写「保险经纪人」：{txt}")
    if spec.cover_top and spec.cover_bottom:
        if len(spec.cover_bottom) > 30:
            warns.append("封面底部问句偏长，建议 ≤2 行短句")
    else:
        warns.append("未给封面文字（顶部概念词 + 底部问句）")
    if not spec.pinned:
        warns.append("未给评论区置顶引导")
    return m, errs, warns


def render_markdown(spec):
    m, errs, warns = check(spec)
    L = [f"# 发布配文 · {spec.concept}\n"]
    if errs:
        L.append("## ⛔ 红线校验未通过")
        L += [f"- {e}" for e in errs]
        L.append("")
    if warns:
        L.append("## ⚠ 提醒")
        L += [f"- {w}" for w in warns]
        L.append("")
    L.append("## ★ 主推配文（A 体概念提问型，可直接复制）\n" + m + "\n")
    if spec.alts:
        L.append("## 备选标题")
        for k, v in spec.alts.items():
            L.append(f"- **{k}**：{v}")
        L.append("")
    if spec.cover_top or spec.cover_bottom:
        L.append("## 封面文字")
        L.append(f"- 顶部：{spec.cover_top}")
        L.append(f"- 底部：{spec.cover_bottom}")
        L.append("")
    if spec.tags:
        L.append("## 话题标签（四层配方）")
        L.append(" ".join(spec.tags))
        L.append("")
    if spec.pinned:
        L.append("## 作者评论区置顶")
        L.append(spec.pinned)
        L.append("")
    L.append("## 发布前自检")
    for it in ["核心概念前置（用户会搜的词）",
               "有第二钩子（关系/秘密/利益/反常识）",
               "1 主推 + 3 备选、角度不同",
               "封面顶部概念词 + 底部问句与主推呼应",
               "标签 4–6 个、四层齐全、无无关热词",
               "合规口语化、无禁用承诺词",
               "合集前缀「第X集｜」+ 固定系列话题",
               "评论区置顶提问已写"]:
        L.append(f"- [ ] {it}")
    return "\n".join(L) + "\n"


def write_markdown(path, spec):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    md = render_markdown(spec)
    with open(path, "w", encoding="utf-8") as f:
        f.write(md)
    return md


def main():
    ap = argparse.ArgumentParser(description="从 JSON 配置生成发布配文 markdown（字段同 CaptionSpec）")
    ap.add_argument("--json", required=True, help="CaptionSpec JSON 文件")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    import json
    cfg = json.load(open(a.json, encoding="utf-8"))
    spec = CaptionSpec(**cfg)
    md = write_markdown(a.out, spec)
    _, e, w = check(spec)
    print(f"saved {a.out}  ({len(md)} chars, {len(e)} error, {len(w)} warn)")
    for x in e:
        print("  ✗", x)


if __name__ == "__main__":
    main()