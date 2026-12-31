#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""cover_kit.py — 像素风保险科普封面三版提示词生成器（遵循《像素封面三版提示词模板》）

它不画图，负责把「顶部概念词 / 底部两行文案 / 中部场景」按锁定模板拼成
3:4 竖版、4:3 横版、16:9 宽屏三版 image_edit prompt，并做红线校验、命名与归档提示。
用法（工程里当模块）：
    import cover_kit as CV
    spec = CV.CoverSpec(num="78", topic="分红不保证", top="分红不保证",
                        bottoms=["不保证每年分多少", "保证的是必须分"],
                        scene="一张演示表，左两格实线，右两格虚线，折线左段平稳、右段上下起伏。")
    md = CV.render_markdown(spec)
    CV.write_markdown("04-封面/封面提示词_v1.md", spec)
命令行：
    python3 cover_kit.py --top "分红不保证" --bottom "不保证每年分多少" --bottom "保证的是必须分" \
        --scene "一张演示表……" --num 78 --topic 分红不保证 --out 封面提示词_v1.md
"""
import argparse
import os
import re
from dataclasses import dataclass, field

TECH = [
    ("生图工具", "image_edit（图生图，以上一版为版式锚点继承背景/字体/名签/配色）"),
    ("模型", "seedream_5.0_flash"),
    ("竖版 3:4", "width=1536，height=2048（返回约 1773×2364）"),
    ("横版 4:3", "width=2048，height=1536（返回约 2364×1773）"),
    ("宽屏 16:9", "width=2048，height=1152（返回约 2730×1536）"),
    ("锚点顺序", "竖版＝上一期已交付竖版；4:3＝本期竖版；16:9＝本期 4:3"),
]

COMMON_ASSETS = ("浅奶油米色方格网格纸背景（细密浅灰格线、轻微纸张颗粒）、"
                 "超大超粗圆润卡通黑体标题（纯黑填充、米白色厚描边、深灰偏移投影）、"
                 "左下角深墨绿底琥珀金像素阶梯边框名签（名签内第一行“林见鹿”米白粗像素字、"
                 "第二行“保险经纪”琥珀金小像素字）、琥珀金黄主点缀色、铁灰与深棕辅助色、"
                 "复古16-bit像素游戏美术语言")

ALLOWED_TEXT = ("画面中只能出现以下文字：顶部【{top}】；底部【{bottom}】；"
                "名签内“林见鹿”“保险经纪”。")

SCENE_BAN = ("场景内所有纸面、格子、折线、图标、标签上均不得出现任何阿拉伯数字、金额、利率、比例、年份、"
             "产品名、公司名、渠道名、品牌 logo、真实姓名、可辨认的字母或汉字水印。")

NO_GHOST = "标题下方到底部文案之间留空白，绝对不要在空白处生成任何额外的灰色大字、重影、残影、水印或装饰性汉字。"

BANNED_WORDS = ["稳赚", "保本高收益", "刚性兑付", "收益保证", "100%赔", "百分百赔", "确诊即赔", "最赚钱", "第一"]

@dataclass
class CoverSpec:
    top: str
    bottoms: list
    scene: str
    num: str = ""
    topic: str = ""
    version: str = "v1"
    prev_vertical_ref: str = "上一期已交付竖版封面 CDN"
    notes: str = ""


def validate(spec):
    warns, errs = [], []
    n = len(re.sub(r"[\s，。！？、；：,.!?;:·\-—]", "", spec.top))
    if not (3 <= n <= 6):
        warns.append(f"顶部概念词 {n} 字（模板建议 3–6 字）：{spec.top}")
    if not (1 <= len(spec.bottoms) <= 2):
        errs.append(f"底部文案行数 {len(spec.bottoms)}（必须 1–2 行）")
    for b in spec.bottoms:
        if not b.strip():
            errs.append("底部文案有空白行")
        # 零阿拉伯数字（仅允许 19xx/20xx 这类年份专名）
        for m in re.finditer(r"\d+", b):
            tok = m.group(0)
            if not (len(tok) == 4 and tok[:2] in ("19", "20")):
                errs.append(f"底部文案含阿拉伯数字「{tok}」：{b}（封面红线：零阿拉伯数字，年份除外）")
        for w in BANNED_WORDS:
            if w in b:
                errs.append(f"底部文案含禁用词「{w}」：{b}")
        if "保险经纪人" in b:
            errs.append("提身份要写「保险经纪从业人员」，不写「保险经纪人」")
    for m in re.finditer(r"\d+", spec.scene):
        tok = m.group(0)
        if not (len(tok) == 4 and tok[:2] in ("19", "20")):
            errs.append(f"场景描述含阿拉伯数字「{tok}」（场景内不得出现数字）")
    for w in BANNED_WORDS:
        if w in spec.scene:
            errs.append(f"场景描述含禁用词「{w}」")
    if "“" in spec.scene or "”" in spec.scene or "「" in spec.scene or "」" in spec.scene:
        warns.append("场景描述里出现引号文字——封面场景内部禁止可辨认文字，确认只是描述图形而非要渲染字")
    if not spec.scene.strip():
        errs.append("缺少中部场景描述")
    return warns, errs


def prompt_vertical(spec):
    bottom = "；".join(f"第{'一二'[i]}行“{b}”" for i, b in enumerate(spec.bottoms))
    return (
        f"以参考图这张同系列竖版封面为版式锚点，制作同系列新一集竖版封面，严格继承参考图全部版式资产："
        f"{COMMON_ASSETS}、居中三段式构图。\n\n"
        f"替换一：顶部标题改为【{spec.top}】，横向一排等大排列、水平居中，在画面宽度内完整不裁切，字体样式与参考图顶部标题完全同款。\n\n"
        f"替换二：中部主视觉插画换成【{spec.scene}】，不要保留参考图里的旧场景元素。所有像素物体色块平涂、边缘锐利，带轻微像素块状投影。\n\n"
        f"替换三：底部文案改为【{bottom}】，水平居中，使用与参考图底部同款黑色超粗卡通黑体加米白厚描边；上不遮挡插画、下不贴边。{NO_GHOST}\n\n"
        + ALLOWED_TEXT.format(top=spec.top, bottom=bottom)
        + SCENE_BAN +
        "所有汉字逐字准确、笔画完整、结构端正，无错字、漏字、多字、乱码、变形或残缺。整体信息层级分明、画面干净、氛围平和中立。"
    )


def prompt_43(spec):
    bottom = "／".join(f"“{b}”" for b in spec.bottoms)
    return (
        f"以参考图这张同系列封面为版式锚点，改造成 4:3 横版封面，严格继承参考图全部视觉资产："
        f"{COMMON_ASSETS}。\n\n"
        f"横版分区：画面左侧约45%为文字区，右侧约55%为插画区，两区靠网格纸留白自然过渡，不画分割线。\n\n"
        f"左侧文字区：上方横向一排标题【{spec.top}】，等大、水平居中于左区，字体与参考图顶部标题同款；"
        f"标题下方留空白，再排【底部{'两行' if len(spec.bottoms) == 2 else '一行'}：{bottom}】，"
        f"黑色超粗卡通黑体加米白厚描边，左区居中、不贴边。名签固定在左下角。\n\n"
        f"右侧插画区：保留本期竖版的【{spec.scene}】。色块平涂、边缘锐利、轻微像素块状投影；"
        f"场景内纸面、格子、折线、图标上完全空白，不写任何数字、利率、比例、年份、产品名或公司名。\n\n"
        f"{NO_GHOST}\n\n"
        + ALLOWED_TEXT.format(top=spec.top, bottom=bottom).replace("底部【", "底部【") + SCENE_BAN +
        "所有汉字逐字准确、笔画完整、结构端正，无错字、漏字、多字、乱码、变形或残缺。整体信息层级分明、画面干净、氛围平和中立。"
    )


def prompt_169(spec):
    bottom = "／".join(f"“{b}”" for b in spec.bottoms)
    return (
        f"以参考图这张同系列横版封面为版式锚点，改造成 16:9 宽屏封面，严格继承参考图全部视觉资产："
        f"{COMMON_ASSETS}。\n\n"
        f"宽屏分区：画面左侧约38%为文字区，右侧约62%为插画区，两区靠网格纸留白自然过渡，不画分割线。\n\n"
        f"左侧文字区：上方横向一排标题【{spec.top}】，等大、水平居中于左区，字体与参考图标题同款；"
        f"标题下方留空白，再排【{bottom}】，黑色超粗卡通黑体加米白厚描边，左区居中、不贴边。名签固定在左下角。\n\n"
        f"右侧插画区：保留本期的【{spec.scene}】。色块平涂、边缘锐利、轻微像素块状投影；"
        f"场景内纸面、格子、折线、图标上完全空白，不写任何数字、利率、比例、年份、产品名或公司名。\n\n"
        f"{NO_GHOST}\n\n"
        + ALLOWED_TEXT.format(top=spec.top, bottom=bottom) + SCENE_BAN +
        "所有汉字逐字准确、笔画完整、结构端正，无错字、漏字、多字、乱码、变形或残缺。整体信息层级分明、画面干净、氛围平和中立。"
    )


def filenames(spec):
    num = (spec.num + " ") if spec.num else ""
    topic = (spec.topic + " ") if spec.topic else ""
    stem = f"{num}{topic}".strip()
    v = f" {spec.version}" if spec.version else ""
    base = f"{stem}{v}.jpg" if stem else f"封面{v}.jpg"
    return {
        "vertical": base,
        "4x3": f"{stem} 4比3{v}.jpg".strip(),
        "16x9": f"{stem} 16比9{v}.jpg".strip(),
    }


def render_markdown(spec):
    warns, errs = validate(spec)
    names = filenames(spec)
    L = []
    L.append(f"# 像素封面提示词 · {spec.topic or spec.top}（{spec.version}）\n")
    if errs:
        L.append("## ⛔ 红线校验未通过（先改文案再出图）")
        for e in errs:
            L.append(f"- {e}")
        L.append("")
    if warns:
        L.append("## ⚠ 提醒")
        for w in warns:
            L.append(f"- {w}")
        L.append("")
    L.append("## 三要素")
    L.append(f"- 顶部概念词：{spec.top}")
    L.append(f"- 底部文案（{len(spec.bottoms)} 行）：" + " ／ ".join(spec.bottoms))
    L.append(f"- 中部像素场景：{spec.scene}")
    L.append("")
    L.append("## 锁定参数")
    for k, v in TECH:
        L.append(f"- {k}：{v}")
    L.append(f"- 竖版参考锚点：{spec.prev_vertical_ref}")
    L.append("- 4:3 锚点：本期竖版；16:9 锚点：本期 4:3（锚点顺序别乱）")
    L.append("")
    L.append("## 文件命名与归档")
    L.append(f"- 目录：本集 `04-封面/`")
    L.append(f"- 竖版 3:4：`{names['vertical']}`")
    L.append(f"- 横版 4:3：`{names['4x3']}`")
    L.append(f"- 宽屏 16:9：`{names['16x9']}`")
    L.append("")
    L.append("## 三版 Prompt")
    L.append("### 1) 竖版 3:4（width=1536，height=2048）\n```\n" + prompt_vertical(spec) + "\n```\n")
    L.append("### 2) 横版 4:3（width=2048，height=1536；reference=本期竖版）\n```\n" + prompt_43(spec) + "\n```\n")
    L.append("### 3) 宽屏 16:9（width=2048，height=1152；reference=本期 4:3）\n```\n" + prompt_169(spec) + "\n```\n")
    L.append("## 出图后验收")
    for it in ["顶部概念词逐字正确、完整不裁切",
               "底部各行逐字正确、上下没拆散专名",
               "名签「林见鹿 / 保险经纪」完整、左下角、不贴边",
               "场景内无数字/金额/利率/比例/年份/产品名/公司名/logo/头像",
               "无灰色大字重影、残影、水印",
               "横版左右分区无分割线",
               "三版尺寸与文件名归档到位"]:
        L.append(f"- [ ] {it}")
    if spec.notes:
        L.append("\n## 备注\n" + spec.notes)
    return "\n".join(L) + "\n"


def write_markdown(path, spec):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    md = render_markdown(spec)
    with open(path, "w", encoding="utf-8") as f:
        f.write(md)
    return md


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", required=True)
    ap.add_argument("--bottom", action="append", required=True)
    ap.add_argument("--scene", required=True)
    ap.add_argument("--num", default="")
    ap.add_argument("--topic", default="")
    ap.add_argument("--version", default="v1")
    ap.add_argument("--prev", default="上一期已交付竖版封面 CDN")
    ap.add_argument("--notes", default="")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    spec = CoverSpec(top=a.top, bottoms=a.bottom, scene=a.scene, num=a.num, topic=a.topic,
                     version=a.version, prev_vertical_ref=a.prev, notes=a.notes)
    md = write_markdown(a.out, spec)
    w, e = validate(spec)
    print(f"saved {a.out}  ({len(md)} chars, {len(e)} error, {len(w)} warn)")
    if e:
        for x in e:
            print("  ✗", x)


if __name__ == "__main__":
    main()