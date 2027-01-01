"""Stage and render Flat Vector Explainer videos (stagekit-texture SVG + shouzhuo-sfx + 1920x1080@30fps)."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import logging
import math
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import wave

if __package__:
    from .lanshu_runtime import (
        find_tool,
        managed_runtime_base,
        safe_environment,
    )
    from .markmap_runtime import runtime_settings as markmap_runtime_settings
    from .video_schemes import render_options
    from .video_story import validate_directed_timing
else:
    from lanshu_runtime import (
        find_tool,
        managed_runtime_base,
        safe_environment,
    )
    from markmap_runtime import runtime_settings as markmap_runtime_settings
    from video_schemes import render_options
    from video_story import validate_directed_timing

LOG = logging.getLogger(__name__)

UPSTREAM = Path(__file__).resolve().parent / "flat_upstream"
STAGEKIT_DIR = UPSTREAM / "stagekit"
ENGINE_DIR = UPSTREAM / "engine"
BGM_FILE = UPSTREAM / "bgm" / "relax_science.m4a"
SFX_RENDERER = UPSTREAM / "sfx" / "render_sfx.py"
BROWSER_LAUNCH = Path(__file__).resolve().parent / "markmap_upstream" / "scripts" / "browser_launch.mjs"

FPS = 30
VALID_STAGES = ("service_window", "night_desk", "notice_board", "lecture_hall", "money_table")
VALID_TRANS = ("cut", "dissolve", "zoom", "push")

_NUM_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:万|千|百|亿|元|块|岁|年|月|天|%|倍|折|份|种|条|步|层)?")
_CN_NUM_UNIT_RE = re.compile(
    r"([零〇一二两三四五六七八九十百千万]{1,6})\s*(多)?\s*(万|千|百)?\s*(块钱|块|元|岁|年后|年|个月|月|份|栏|步|种|项|条)"
)
_LEAD_FILLER_RE = re.compile(
    r"^(?:那么|所以|其实|另外|同时|还有|比如|比如说|但是|不过|如果说|如果你|如果|要是|接下来|然后|首先|其次|最后|"
    r"你得把|你得先|你得|你要把|你要|你可以|你今天就|今天就|先把|先看|先问清楚|先确认|再看|再要一份|再按|再比|再跟|"
    r"按同一款|按你准备的|按|照着|查查|找到|看看|翻到|把|用)\s*"
)
_DOMAIN_TOKENS: tuple[str, ...] = (
    "百万医疗险", "癌症复发险", "重疾险", "医疗险", "防癌险", "意外险", "年金险", "养老金",
    "续保条款", "保证续保", "院外购药", "院外买药", "免赔额", "等待期", "健康告知", "既往症",
    "费率表", "保费涨幅", "费率可调", "保障范围", "医保报销", "住院费用", "自付费用", "三栏对照",
    "同条件对比", "预算分配", "身体情况", "核保结论", "合同条款", "家庭保障", "现金价值",
)
_OUTRO_NOISE_RE = re.compile(r"(?:我是.{1,10}(?:顾问|规划师|经纪|老师|专家)|欢迎咨询|独立顾问|风险与保障规划)")


def runtime_ready() -> bool:
    """Return True when Flat Vector assets, shouzhuo-sfx, BGM, and Playwright+Chrome runtime are all ready."""
    required = (
        STAGEKIT_DIR / "lib.js",
        STAGEKIT_DIR / "ui.js",
        STAGEKIT_DIR / "kit.js",
        STAGEKIT_DIR / "film" / "fx.js",
        STAGEKIT_DIR / "film" / "typo.js",
        STAGEKIT_DIR / "film" / "act80.js",
        ENGINE_DIR / "flat_stages.js",
        ENGINE_DIR / "flat_player.js",
        ENGINE_DIR / "index.html",
        ENGINE_DIR / "render_flat_pipe.mjs",
        BGM_FILE,
        SFX_RENDERER,
        BROWSER_LAUNCH,
    )
    if not all(p.is_file() for p in required):
        return False
    return markmap_runtime_settings() is not None


def _cn_to_int(s: str) -> int | None:
    digits = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
    units = {"十": 10, "百": 100, "千": 1000, "万": 10000}
    if not s:
        return None
    if s.isdigit():
        return int(s)
    total = 0
    section = 0
    num = 0
    for ch in s:
        if ch in digits:
            num = digits[ch]
        elif ch in units:
            u = units[ch]
            if u == 10000:
                section = (section + num) * u
                total += section
                section = 0
            else:
                if num == 0 and u == 10 and section == 0:
                    num = 1
                section += num * u
            num = 0
        else:
            return None
    val = total + section + num
    return val if val > 0 else None


def _extract_numeric_tokens(text: str) -> list[str]:
    """Extract readable Arabic-normalized figure tokens (supporting both Arabic & Chinese numerals)."""
    out: list[str] = []
    seen: set[str] = set()
    raw = str(text or "")
    for m in _NUM_RE.finditer(raw):
        tok = re.sub(r"\s+", "", m.group(0)).replace("块钱", "元").replace("块", "元")
        if len(tok) >= 2 and tok not in seen:
            seen.add(tok)
            out.append(tok)
    for m in _CN_NUM_UNIT_RE.finditer(raw):
        num_str, approx, scale, unit = m.group(1), m.group(2) or "", m.group(3) or "", m.group(4)
        val = _cn_to_int(num_str + scale)
        if val is None:
            continue
        norm_u = "元" if unit in ("块", "块钱", "元") else ("月" if unit == "个月" else unit)
        suffix = "+" if approx else ""
        if norm_u == "元" and val >= 10000 and val % 10000 == 0:
            tok = f"{val // 10000}万{suffix}元"
        elif norm_u in ("年后", "年", "岁", "份", "栏", "步", "种", "项", "条", "月", "元"):
            tok = f"{val}{suffix}{norm_u}"
        else:
            tok = f"{val}{norm_u}"
        if tok not in seen:
            seen.add(tok)
            out.append(tok)
    return out


def _clean_text(text: str, limit: int = 18) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    s = re.sub(r"[#*`>\[\]]+", "", s).strip()
    s = s.rstrip("….")
    if len(s) <= limit:
        return s
    # Prefer cutting at an internal punctuation or space boundary without ugly ellipsis
    head = s[:limit]
    for sep in ("，", "、", "。", " ", "：", "的", "和", "与"):
        pos = head.rfind(sep)
        if pos >= max(3, int(limit * 0.55)):
            cand = head[:pos].strip("，。、；：,.;: 的和与")
            if cand:
                return cand
    return head.rstrip("，。、；：,.;: 的和与在把要")


def _clean_phrase(text: str, limit: int = 10, fallback: str = "") -> str:
    """Distill a complete, non-ellipsized concise phrase by stripping filler prefixes."""
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    s = re.sub(r"[#*`>\[\]「」\"'“”]+", "", s).strip()
    s = s.strip("，。！？、；：,.;:!? ")
    for _ in range(2):
        stripped = _LEAD_FILLER_RE.sub("", s).strip("，。！？、；：,.;:!? ")
        if stripped and len(stripped) >= 2:
            s = stripped
    if not s:
        return _clean_text(fallback, limit)
    if len(s) <= limit:
        return s
    # Try domain concepts contained in this text when very tight
    if limit <= 7:
        for term in _DOMAIN_TOKENS:
            if term in s and len(term) <= limit:
                return term
    # Split clauses and pick the best-fitting clean clause
    clauses = [c.strip() for c in re.split(r"[，。！？、；：,!?;:\s]+", s) if len(c.strip()) >= 2]
    for c in clauses:
        c2 = _LEAD_FILLER_RE.sub("", c).strip() or c
        if 2 <= len(c2) <= limit:
            return c2
    return _clean_text(s, limit)


def _extract_key_token(text: str, fallback: str = "核心要点", limit: int = 7) -> str:
    raw = str(text or "")
    if _OUTRO_NOISE_RE.search(raw) and len(raw) < 42:
        return _clean_phrase(fallback, limit, "核心要点")
    nums = _extract_numeric_tokens(raw)
    if nums:
        for tok in nums:
            if 2 <= len(tok) <= limit:
                return tok
    for term in _DOMAIN_TOKENS:
        if term in raw and len(term) <= limit:
            return term
    clauses = [c.strip() for c in re.split(r"[，。！？、；：,!?;:\n]+", raw) if len(c.strip()) >= 2]
    for c in clauses:
        ph = _clean_phrase(c, limit)
        if 2 <= len(ph) <= limit:
            return ph
    return _clean_phrase(fallback, limit, "核心要点")


def _split_clauses(text: str) -> list[str]:
    parts = [p.strip() for p in re.split(r"[，。！？；;!?\n]+", str(text or "")) if len(p.strip()) >= 2]
    if len(parts) <= 1:
        parts = [p.strip() for p in re.split(r"\s+", str(text or "")) if len(p.strip()) >= 2]
    return parts or [str(text or "").strip()]


def group_caption_sentences(captions: list[list], duration: float, *, max_blocks: int = 36) -> list[dict]:
    """Merge fragmented Whisper/TTS captions into clean sentence-level blocks covering [0, duration]."""
    dur = max(1.0, float(duration))
    norm = [
        [max(0.0, float(c[0])), min(dur, float(c[1])), str(c[2]).strip()]
        for c in (captions or [])
        if len(c) >= 3 and str(c[2]).strip() and float(c[1]) > float(c[0])
    ]
    if not norm:
        return [{"idx": 1, "from": 0.0, "to": round(dur, 2), "text": ""}]

    target_block_chars = 26 if len(norm) <= 40 else 36
    blocks: list[dict] = []
    cur_from = norm[0][0]
    cur_to = norm[0][1]
    cur_texts = [norm[0][2]]

    for i in range(1, len(norm)):
        s, e, txt = norm[i]
        prev_txt = cur_texts[-1]
        gap = s - cur_to
        joined_len = sum(len(t) for t in cur_texts)
        ends_sent = prev_txt.endswith(("。", "！", "？", "!", "?"))
        if ends_sent or gap >= 0.38 or (joined_len >= target_block_chars and (e - cur_from) >= 2.2):
            blocks.append({
                "idx": len(blocks) + 1,
                "from": round(cur_from, 2),
                "to": round(cur_to, 2),
                "text": " ".join(cur_texts),
            })
            cur_from, cur_to, cur_texts = s, e, [txt]
        else:
            cur_to = e
            cur_texts.append(txt)

    blocks.append({
        "idx": len(blocks) + 1,
        "from": round(cur_from, 2),
        "to": round(cur_to, 2),
        "text": " ".join(cur_texts),
    })
    # If still more than max_blocks, merge adjacent shortest pairs while preserving full timeline coverage
    while len(blocks) > max_blocks:
        best_i = min(range(len(blocks) - 1), key=lambda k: (blocks[k + 1]["to"] - blocks[k]["from"]))
        merged = {
            "idx": 0,
            "from": blocks[best_i]["from"],
            "to": blocks[best_i + 1]["to"],
            "text": blocks[best_i]["text"] + " " + blocks[best_i + 1]["text"],
        }
        blocks[best_i : best_i + 2] = [merged]
    for i, b in enumerate(blocks, 1):
        b["idx"] = i
    return blocks


def _stage_closeup_cam(stage: str) -> dict[str, float]:
    """Safe closeup camera calibrated to clear segHUD (top-left), potHUD (top-right), subtitle (bottom), and never slice characters."""
    if stage == "service_window":
        return {"cx": 810, "cy": 715, "k": 1.48}
    if stage == "night_desk":
        return {"cx": 960, "cy": 675, "k": 1.48}
    if stage == "notice_board":
        return {"cx": 1047, "cy": 540, "k": 1.28}
    if stage == "lecture_hall":
        return {"cx": 1245, "cy": 548, "k": 1.38}
    # money_table: shifts advisor (x=305) + outstretched hand cleanly off left frame & keeps banner above top edge
    return {"cx": 1185, "cy": 640, "k": 1.38}


def _closeup_overlays(stage: str, callout_txt: str, close_span: float) -> list[dict]:
    until = round(max(0.95, min(2.6, close_span - 0.15)), 2)
    lbl = _clean_phrase(callout_txt, 6)
    if stage == "night_desk":
        return [
            {"kind": "sparks", "x": 940, "y": 725, "at": 0.28, "color": "#ffcf6a"},
            {"kind": "burst", "ch": "!", "x": 1140, "y": 525, "at": 0.36, "until": until},
        ]
    if stage == "notice_board":
        return [{"kind": "ring", "x": 849, "y": 479, "rx": 165, "ry": 82, "at": 0.26, "color": "#3d8f4f"}]
    if stage == "lecture_hall":
        return [
            {"kind": "ring", "x": 1199, "y": 442, "rx": 135, "ry": 46, "at": 0.26, "color": "#3f6fa8"},
            {"kind": "sparks", "x": 1548, "y": 442, "at": 0.72, "color": "#f0c25c"},
        ]
    if stage == "money_table":
        if lbl:
            return [{"kind": "callout", "text": lbl, "x": 1140, "y": 382, "toX": 1140, "toY": 502, "at": 0.32, "until": until, "size": 36}]
        return [{"kind": "sparks", "x": 1140, "y": 520, "at": 0.3, "color": "#f0c25c"}]
    # service_window
    if lbl:
        return [{"kind": "callout", "text": lbl, "x": 1145, "y": 540, "toX": 872, "toY": 625, "at": 0.32, "until": until, "size": 36}]
    return [{"kind": "sparks", "x": 806, "y": 634, "at": 0.3, "color": "#f0c25c"}]


def _extract_distinct_points(act_caps: list[list], chunk_text: str, title: str) -> list[str]:
    """Extract 3+ distinct short phrases from an act's captions so props never duplicate one truncated clause."""
    raw_items: list[str] = []
    for c in act_caps:
        t = str(c[2] if len(c) >= 3 else "").strip()
        if t and not _OUTRO_NOISE_RE.search(t):
            raw_items.extend(_split_clauses(t))
    if len(raw_items) < 3:
        raw_items.extend(_split_clauses(chunk_text))

    points: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        ph = _clean_phrase(item, 9)
        if ph and len(ph) >= 2 and ph not in seen:
            seen.add(ph)
            points.append(ph)
    for term in _DOMAIN_TOKENS:
        if term in chunk_text and term not in seen:
            seen.add(term)
            points.append(term)
    defaults = [_clean_phrase(title, 8, "核心要点"), "核对条款", "算清预算"]
    for d in defaults:
        if len(points) >= 3:
            break
        if d and d not in seen:
            seen.add(d)
            points.append(d)
    return points


def _build_distinct_money_piles(chunk_text: str, points: list[str], nums: list[str]) -> list[dict]:
    """Build 3 guaranteed-distinct money_table piles tailored to the act's real numbers/timeframes."""
    # Recognize common 3-timepoint pattern (今年 / 三年后 / 十年后)
    if "今年" in chunk_text and ("三年" in chunk_text or "十年" in chunk_text):
        return [
            {"label": "今年", "amount": nums[0] if nums else "先看现价", "count": 2},
            {"label": "三年后", "amount": "看年龄涨幅", "count": 3},
            {"label": "十年后", "amount": "看续保费率", "count": 4},
        ]
    # Recognize budget breakdown pattern (每人 / 两份 / 每月)
    if any(k in chunk_text for k in ("预算", "每人", "两份", "四千", "两千", "三百")):
        return [
            {"label": "每人每年", "amount": nums[0] if len(nums) >= 1 else "单人保费", "count": 2},
            {"label": "两份合计", "amount": nums[1] if len(nums) >= 2 else "家庭总预算", "count": 4},
            {"label": "摊到每月", "amount": nums[2] if len(nums) >= 3 else "月均留存", "count": 3},
        ]
    # Recognize compare/claim items
    p0 = _clean_phrase(points[0], 6, "第一项")
    p1 = _clean_phrase(points[1] if len(points) > 1 else "核心责任", 6, "第二项")
    p2 = _clean_phrase(points[2] if len(points) > 2 else "长期续保", 6, "第三项")
    if p1 == p0:
        p1 = "重点核对"
    if p2 in (p0, p1):
        p2 = "长期稳定"
    a0 = nums[0] if len(nums) >= 1 else "基础核对"
    a1 = nums[1] if len(nums) >= 2 else "关键支出"
    a2 = nums[2] if len(nums) >= 3 else "提前预留"
    return [
        {"label": p0, "amount": _clean_text(a0, 6), "count": 2},
        {"label": p1, "amount": _clean_text(a1, 6), "count": 4},
        {"label": p2, "amount": _clean_text(a2, 6), "count": 3},
    ]


def _stage_props_from_text(
    stage: str,
    title: str,
    chunk_text: str,
    idx: int,
    *,
    act_caps: list[list] | None = None,
    desk_step_no: int = 1,
) -> dict:
    points = _extract_distinct_points(act_caps or [], chunk_text, title)
    nums = _extract_numeric_tokens(chunk_text)
    p0 = points[0]
    p1 = points[1] if len(points) > 1 else "核对条款细节"
    p2 = points[2] if len(points) > 2 else "结合预算规划"
    key_tok = _extract_key_token(chunk_text, _clean_phrase(title, 6, "核心要点"), limit=6)
    short_title = _clean_phrase(title, 10, "保障规划拆解")

    if stage == "service_window":
        return {
            "sign": short_title,
            "screen_top": "核 验 重 点",
            "screen_big": _clean_text(nums[0] if nums else key_tok, 6),
            "screen_sub": _clean_phrase(p0, 10),
            "screen_wait": _clean_phrase(p1, 10),
            "banner": _clean_text(f"{short_title} · 核心核对", 18),
            "doc_text": _clean_phrase(key_tok, 4, "方案单"),
            "stamp": "先查清",
            "guide": "核对清单",
        }
    if stage == "night_desk":
        calc_num = _clean_text(nums[0], 7) if nums else f"第{desk_step_no}步"
        return {
            "calc_num": calc_num,
            "paper_title": short_title,
            "paper_expr": _clean_phrase(p0, 14),
            "paper_result": _clean_phrase(p1 if len(p1) >= 3 else key_tok, 10),
        }
    if stage == "notice_board":
        chips = [_clean_phrase(p, 6) for p in points[:3]]
        while len(chips) < 3:
            chips.append(("先看条款", "对齐条件", "量力预算")[len(chips)])
        return {
            "board_title": short_title,
            "ok_title": "正确做法",
            "ok_sub": _clean_phrase(p0, 8),
            "no_title": "避坑提醒",
            "no_sub": _clean_phrase(p1, 8),
            "chips": chips,
        }
    if stage == "lecture_hall":
        return {
            "banner": short_title,
            "screen_title": _clean_phrase(p0, 12),
            "opt1": "① " + _clean_phrase(p1, 7),
            "opt2": "② " + _clean_phrase(p2, 7),
            "note": "具体以合同条款与承保结果为准",
            "podium_label": "拆 解",
        }
    return {
        "table_title": short_title,
        "piles": _build_distinct_money_piles(chunk_text, points, nums),
    }


def _choose_stage_for_text(
    text: str,
    group_idx: int,
    used_counts: dict[str, int] | None = None,
    prev_stage: str = "",
) -> str:
    """Balanced semantic stage picker across all 5 physical stages so none are starved."""
    low = text or ""
    if group_idx == 0:
        return "service_window"
    counts = used_counts or {}
    scores: dict[str, float] = {s: -3.2 * counts.get(s, 0) for s in VALID_STAGES}
    # Encourage unused stages to appear at least once
    for s in VALID_STAGES:
        if counts.get(s, 0) == 0:
            scores[s] += 2.6

    if any(k in low for k in ("预算", "两千", "四千", "三百", "两份", "今年", "三年后", "十年后", "分配", "三栏", "相加")):
        scores["money_table"] += 4.2
    if any(k in low for k in ("费率表", "纸", "写", "填", "算", "年龄", "价格表", "估算", "多少钱")):
        scores["night_desk"] += 3.8
    if any(k in low for k in ("对比", "两份报价", "对齐", "续保", "调整保费", "误区", "避坑", "不在保障", "免责", "区别")):
        scores["notice_board"] += 4.6
    if any(k in low for k in ("住院", "医保", "免赔额", "院外", "报销", "合同", "责任", "条款", "总结", "肺炎", "药")):
        scores["lecture_hall"] += 4.6
    if any(k in low for k in ("身体情况", "能不能买", "窗口", "核验", "问清楚", "材料", "办理")):
        scores["service_window"] += 3.8

    if prev_stage in scores:
        scores[prev_stage] -= 10.0

    return max(VALID_STAGES, key=lambda s: (scores[s], -counts.get(s, 0)))


def _snap_split_time(target_t: float, norm_caps: list[list], min_t: float, max_t: float) -> float:
    """Snap a planned act boundary to the nearest natural caption pause within ±1.8s."""
    best_t = target_t
    best_score = 999.0
    for i in range(len(norm_caps) - 1):
        cand = norm_caps[i][1]
        if not (min_t <= cand <= max_t):
            continue
        dist = abs(cand - target_t)
        if dist > 2.2:
            continue
        gap = max(0.0, norm_caps[i + 1][0] - cand)
        ends_sent = str(norm_caps[i][2]).endswith(("。", "！", "？", "!", "?"))
        score = dist - (0.9 if ends_sent else 0.0) - min(0.8, gap * 1.5)
        if score < best_score:
            best_score = score
            best_t = cand
    return round(best_t, 3)


def _repair_stage_props(stage: str, props: dict, fallback_props: dict) -> dict:
    """Eliminate ellipsis-truncated strings and duplicate money_table cards even on imperfect LLM output."""
    merged = {**fallback_props, **{k: v for k, v in (props or {}).items() if v is not None}}
    if stage == "money_table":
        piles = merged.get("piles")
        if not isinstance(piles, list) or len(piles) < 2:
            merged["piles"] = fallback_props["piles"]
        else:
            clean_piles = []
            labels_seen: set[str] = set()
            for idx, item in enumerate(piles[:3]):
                fb_item = fallback_props["piles"][min(idx, len(fallback_props["piles"]) - 1)]
                if not isinstance(item, dict):
                    clean_piles.append(fb_item)
                    continue
                lbl = _clean_text(item.get("label") or fb_item["label"], 7)
                amt = _clean_text(item.get("amount") or fb_item["amount"], 7)
                if not lbl or lbl in labels_seen:
                    lbl = fb_item["label"]
                labels_seen.add(lbl)
                cnt = max(1, min(5, int(item.get("count") or fb_item.get("count") or (idx + 2))))
                clean_piles.append({"label": lbl, "amount": amt or fb_item["amount"], "count": cnt})
            while len(clean_piles) < 3:
                clean_piles.append(fallback_props["piles"][len(clean_piles)])
            if all(int(p.get("count") or 1) <= 1 for p in clean_piles):
                for idx_p, p_item in enumerate(clean_piles):
                    p_item["count"] = [2, 3, 4][idx_p % 3]
            merged["piles"] = clean_piles
            if isinstance(merged.get("table_title"), str):
                merged["table_title"] = merged["table_title"].rstrip("…").strip() or fallback_props.get("table_title", "")
    elif stage == "notice_board":
        chips = merged.get("chips")
        if not isinstance(chips, list) or len(chips) < 3:
            merged["chips"] = fallback_props["chips"]
        else:
            cleaned_chips = [_clean_text(c, 7) for c in chips[:3]]
            if len(set(cleaned_chips)) < 2:
                merged["chips"] = fallback_props["chips"]
            else:
                merged["chips"] = cleaned_chips
    else:
        for k, v in list(merged.items()):
            if isinstance(v, str):
                merged[k] = v.rstrip("…").strip() or fallback_props.get(k, "")
    return merged


def _build_badge(owner_persona: dict | None) -> dict | None:
    if not isinstance(owner_persona, dict):
        return None
    name = _clean_text(owner_persona.get("name") or "", 12)
    role = _clean_text(owner_persona.get("industry") or owner_persona.get("role") or "", 16)
    if not (name or role):
        return None
    return {"name": name or "主讲顾问", "role": role}


def _expand_act_to_shots(
    *,
    act_idx: int,
    t_from: float,
    t_to: float,
    stage: str,
    props: dict,
    pot: str,
    punch: str,
    callout_txt: str,
    shot_no_start: int,
) -> tuple[list[dict], list[dict], int]:
    """Expand one semantic Act into a Wide Shot + Safe Closeup Shot sharing sceneAt."""
    g_span = max(0.8, t_to - t_from)
    shot_no = shot_no_start
    out_shots: list[dict] = []
    out_actions: list[dict] = []
    clean_pot = _clean_text(pot, 7) or ("" if stage in ("process_map", "object_scene") else "核心要点")
    clean_punch = _clean_text(punch, 6)

    # Stage-safe coordinates for transient wide-shot huazi (avoids signs, bulletin boards, screens & HUDs)
    huazi_pos = {
        "service_window": (740, 340),
        "night_desk": (880, 320),
        "notice_board": (420, 255),
        "lecture_hall": (590, 290),
        "money_table": (760, 355),
    }
    hx, hy = huazi_pos.get(stage, (740, 320))
    # Transient punchy huazi (1.35s) ONLY when there is a meaningful punch word different from noise
    wide_overlays: list[dict] = []
    if clean_punch and len(clean_punch) >= 2 and "…" not in clean_punch:
        wide_overlays.append({
            "kind": "huazi",
            "text": clean_punch,
            "x": hx,
            "y": hy,
            "at": round(min(0.55, g_span * 0.16), 2),
            "until": round(min(1.95, max(1.15, g_span * 0.42)), 2),
            "size": 74,
            "rot": -3 if act_idx % 2 == 0 else 3,
        })

    if stage in ("process_map", "object_scene"):
        # Keep every node in frame, use smooth dissolve between acts and varied semantic SFX.
        trans = "cut" if act_idx == 0 else "dissolve"
        shot = {"from": t_from, "to": t_to, "sceneAt": t_from, "stage": stage,
                "props": props, "cam": {"cx": 960, "cy": 540, "k": 1.0},
                "trans": trans, "tab": f"镜 {shot_no + 1:02d}", "pot": clean_pot, "overlays": []}
        acts_sfx: list[dict] = []
        if act_idx > 0:
            acts_sfx.append({
                "t": round(max(0.05, t_from - 0.12), 3),
                "action": "whoosh",
                "direction": "ltr" if act_idx % 2 else "rtl",
                "duration_sec": 0.45,
            })
        for item in props["items"]:
            kind = str(item.get("kind") or "drawn")
            if kind in ("meter", "ticket") or item.get("motion") == "pulse":
                sfx_kind = "select"
            elif kind == "bin":
                sfx_kind = "press"
            else:
                sfx_kind = "soft_click"
            acts_sfx.append({"t": round(t_from + float(item["at"]), 3), "action": sfx_kind})
        return [shot], acts_sfx, shot_no + 1

    if g_span >= 4.4:
        mid = round(t_from + g_span * 0.52, 3)
        shot_no += 1
        trans_a = "cut" if act_idx == 0 else ("push" if act_idx % 3 == 0 else "dissolve")
        out_shots.append({
            "from": round(t_from, 3),
            "to": mid,
            "sceneAt": round(t_from, 3),
            "stage": stage,
            "props": props,
            "cam": {"cx": 960, "cy": 540, "k": 1.0},
            "trans": trans_a,
            "tab": f"镜 {shot_no:02d}",
            "pot": clean_pot,
            "overlays": wide_overlays,
        })
        if act_idx > 0:
            out_actions.append({
                "t": round(max(0.05, t_from - 0.08), 3),
                "action": "whoosh",
                "variant": "short",
                "direction": "ltr" if act_idx % 2 == 0 else "rtl",
            })
        shot_no += 1
        close_span = t_to - mid
        out_shots.append({
            "from": mid,
            "to": round(t_to, 3),
            "sceneAt": round(t_from, 3),
            "stage": stage,
            "props": props,
            "cam": _stage_closeup_cam(stage),
            "trans": "cut",
            "tab": f"镜 {shot_no:02d}",
            "pot": clean_pot,
            "overlays": _closeup_overlays(stage, callout_txt or clean_pot, close_span),
        })
        out_actions.append({"t": round(mid + 0.12, 3), "action": "click"})
    else:
        shot_no += 1
        trans = "cut" if act_idx == 0 else ("dissolve" if act_idx % 2 == 1 else "push")
        out_shots.append({
            "from": round(t_from, 3),
            "to": round(t_to, 3),
            "sceneAt": round(t_from, 3),
            "stage": stage,
            "props": props,
            "cam": {"cx": 960, "cy": 540, "k": 1.0},
            "trans": trans,
            "tab": f"镜 {shot_no:02d}",
            "pot": clean_pot,
            "overlays": wide_overlays,
        })
        if act_idx > 0:
            out_actions.append({"t": round(max(0.05, t_from), 3), "action": "whoosh", "variant": "short", "direction": "ltr"})

    return out_shots, out_actions, shot_no


def build_default_flat_plan(
    title: str,
    body: str,
    captions: list[list],
    duration: float,
    owner_persona: dict | None = None,
) -> dict:
    """Build a balanced, speech-aligned multi-stage stagekit-texture shot plan directly from narration captions."""
    dur = max(2.0, float(duration))
    norm_caps = [
        [max(0.0, float(c[0])), min(dur, float(c[1])), str(c[2]).strip()]
        for c in (captions or [])
        if len(c) >= 3 and str(c[2]).strip() and float(c[1]) > float(c[0])
    ]
    if not norm_caps:
        norm_caps = [[0.0, dur, _clean_text(body or title, 28)]]

    # Dynamic natural act count (~8-11s per act; never hard-capped at 8 for long videos!)
    if dur <= 8.0:
        target_acts = min(3, max(2, len(norm_caps)))
    else:
        target_acts = max(3, min(12, int(round(dur / 9.2))))

    # Compute act boundaries snapped to natural caption sentence pauses
    boundaries = [0.0]
    for k in range(1, target_acts):
        ideal = dur * k / target_acts
        prev_b = boundaries[-1]
        snapped = _snap_split_time(ideal, norm_caps, prev_b + 3.0, dur - 2.5)
        boundaries.append(snapped)
    boundaries.append(round(dur, 3))

    shots: list[dict] = []
    actions: list[dict] = []
    shot_no = 0
    prev_stage = ""
    used_counts: dict[str, int] = {}
    desk_step_no = 0

    for g_idx in range(len(boundaries) - 1):
        g_from = boundaries[g_idx]
        g_to = boundaries[g_idx + 1]
        if g_to <= g_from + 0.3:
            continue
        g_caps = [c for c in norm_caps if c[1] > g_from + 0.05 and c[0] < g_to - 0.05]
        # Exclude trailing owner self-intro sentence from visual prop text
        content_caps = [c for c in g_caps if not _OUTRO_NOISE_RE.search(c[2])] or g_caps
        g_text = " ".join(c[2] for c in content_caps) or body or title

        stage = _choose_stage_for_text(g_text, g_idx, used_counts=used_counts, prev_stage=prev_stage)
        prev_stage = stage
        used_counts[stage] = used_counts.get(stage, 0) + 1
        if stage == "night_desk":
            desk_step_no += 1

        props = _stage_props_from_text(stage, title, g_text, g_idx, act_caps=content_caps, desk_step_no=desk_step_no)
        pot_word = _extract_key_token(g_text, _clean_phrase(title, 6, "核心要点"), limit=6)
        nums_in_act = _extract_numeric_tokens(g_text)
        punch_word = nums_in_act[0] if nums_in_act else (pot_word if g_idx % 2 == 0 else "")
        callout_word = _extract_key_token(content_caps[-1][2] if content_caps else g_text, pot_word, limit=6)

        act_shots, act_actions, shot_no = _expand_act_to_shots(
            act_idx=g_idx,
            t_from=g_from,
            t_to=g_to,
            stage=stage,
            props=props,
            pot=pot_word,
            punch=punch_word,
            callout_txt=callout_word,
            shot_no_start=shot_no,
        )
        shots.extend(act_shots)
        actions.extend(act_actions)

    return {
        "title": _clean_text(title, 20),
        "topic": _clean_phrase(title, 12, "核心拆解"),
        "duration": round(dur, 3),
        "badge": _build_badge(owner_persona),
        "shots": shots,
        "subtitles": norm_caps,
        "actions": actions,
        "source": "rule_flat_plan",
    }


_DIRECTED_FIELDS = {
    "service_window": "sign screen_top screen_big screen_sub screen_wait banner doc_text stamp guide",
    "night_desk": "calc_num paper_title paper_expr paper_result",
    "notice_board": "board_title ok_title ok_sub no_title no_sub",
    "lecture_hall": "banner screen_title opt1 opt2 note podium_label",
    "money_table": "table_title",
    "process_map": "title mode",
    "object_scene": "title",
}


def normalize_layer(layer):
    """Compile a bounded path grammar, never pass raw SVG through."""
    from decimal import Decimal
    if not isinstance(layer, list) or len(layer) != 2:
        raise ValueError("需要[色名,路径]")
    color, path = layer
    if color not in ("ink", "teal", "gold", "coral", "white", "sky"):
        raise ValueError("色名仅允许 ink teal gold coral white sky")
    if not isinstance(path, str) or not 1 <= len(path) <= 1024:
        raise ValueError("路径长度须为1至1024字符")
    tokens = re.findall(r"[A-Za-z]|[-+]?[0-9.]+|[^ ,\t\r\n]", path)
    if not tokens or tokens[0] not in ("M", "m"):
        raise ValueError("路径须以M起笔")
    x = y = sx = sy = Decimal(0)
    out, i, cmd, drawn = [], 0, "", False
    while i < len(tokens):
        if tokens[i].isalpha():
            cmd = tokens[i]
            i += 1
        op = cmd.upper()
        if op == "Z":
            out.append("Z")
            x, y, cmd = sx, sy, ""
            continue
        count = {"M":2, "L":2, "H":1, "V":1, "Q":4, "C":6}.get(op)
        if not count or i + count > len(tokens):
            raise ValueError("仅支持M L H V Q C Z，须补齐坐标")
        nums = tokens[i:i+count]
        if any(not re.fullmatch(r"[-+]?(?:[0-9]{1,3}(?:\.[0-9]{1,4})?|\.[0-9]{1,4})", n) for n in nums):
            raise ValueError("坐标缺失或含非法字符")
        values = [Decimal(n) for n in nums]
        i += count
        if op in ("H", "V"):
            values = [values[0], 0 if cmd.islower() else y] if op == "H" else [0 if cmd.islower() else x, values[0]]
            op = "L"
        if cmd.islower():
            values = [v + (x if j % 2 == 0 else y) for j,v in enumerate(values)]
        if any(v < 0 or v > 100 for v in values):
            raise ValueError("绝对坐标超出0至100")
        x, y = values[-2:]
        if op == "M":
            sx, sy, cmd = x, y, "l" if cmd == "m" else "L"
        else:
            drawn = True
        out.append(op + " ".join(format(v.normalize(), "f") for v in values))
    result = " ".join(out)
    if not drawn or len(out) > 128 or len(result) > 1024:
        raise ValueError("路径需有线段，展开后最多128条命令、1024字符")
    return [color, result]


def sanitize_motion_track(track):
    """Deterministically normalize LLM-authored motion keyframes into valid check_motion_track bounds.

    Preserves artistic motion intent while eliminating brittle float/clamp/start-frame/spacing rejections.
    """
    fallback = [[0, 0, 0, 0], [800, 0, -5, 0]]
    if not isinstance(track, list) or not track:
        return fallback

    frames = []
    for k in track:
        if not isinstance(k, (list, tuple)) or len(k) != 4:
            continue
        try:
            t_ms = int(round(float(k[0])))
            dx = int(round(float(k[1])))
            dy = int(round(float(k[2])))
            rot = int(round(float(k[3])))
        except (TypeError, ValueError, OverflowError):
            continue
        frames.append([
            max(0, min(4000, t_ms)),
            max(-15, min(15, dx)),
            max(-15, min(15, dy)),
            max(-35, min(35, rot)),
        ])

    if not frames:
        return fallback

    frames.sort(key=lambda f: f[0])

    # Ensure keyframe 0 is strictly [0, 0, 0, 0]
    if frames[0] != [0, 0, 0, 0]:
        if frames[0][0] == 0:
            # Preserve the model's pose by shifting it forward by 150ms
            frames = [[0, 0, 0, 0]] + [[min(4000, f[0] + 150), f[1], f[2], f[3]] for f in frames]
        else:
            frames = [[0, 0, 0, 0]] + frames

    # Downsample to <= 6 frames while preserving start & end keyframes
    if len(frames) > 6:
        mid = frames[1:-1]
        picks = [mid[int(round(i * (len(mid) - 1) / 3.0))] for i in range(4)]
        frames = [frames[0], *picks, frames[-1]]

    # Enforce >= 100ms spacing between consecutive keyframes within [0, 4000]
    dedup = [frames[0]]
    for f in frames[1:]:
        prev_t = dedup[-1][0]
        next_t = max(f[0], prev_t + 100)
        dedup.append([next_t, f[1], f[2], f[3]])
    frames = dedup

    if frames[-1][0] > 4000:
        max_t = float(frames[-1][0])
        rescaled = [frames[0]]
        for idx_f, f in enumerate(frames[1:], 1):
            scaled_t = int(round(f[0] * 4000.0 / max_t))
            min_t = rescaled[-1][0] + 100
            max_allowed = 4000 - (len(frames) - 1 - idx_f) * 100
            t_final = max(min_t, min(max_allowed, scaled_t))
            rescaled.append([t_final, f[1], f[2], f[3]])
        frames = rescaled

    if len(frames) < 2:
        frames.append([800, 0, -5, 0])

    # Ensure at least one frame has non-zero motion
    if not any(any(k[1:]) for k in frames):
        frames[1][2] = -5

    return frames


def sanitize_component(item):
    """Deterministically normalize LLM-authored vector component parts/tracks before strict validation."""
    if not isinstance(item, dict):
        return item
    out = dict(item)
    layers = out.get("layers")
    if isinstance(layers, list) and len(layers) > 12:
        out["layers"] = layers[:12]
        layers = out["layers"]
    n_layers = len(layers) if isinstance(layers, list) else 0

    # Resolve mutual exclusion between `parts` and top-level `track`
    has_parts = "parts" in out
    has_track = "track" in out
    if has_parts and has_track:
        raw_parts = out.get("parts")
        if isinstance(raw_parts, list) and len(raw_parts) > 0:
            out.pop("track", None)
            has_track = False
        else:
            out.pop("parts", None)
            has_parts = False

    if has_parts:
        raw_parts = out.get("parts")
        if isinstance(raw_parts, list):
            used: set[int] = set()
            clean_parts = []
            for p in raw_parts:
                if not isinstance(p, dict):
                    continue
                raw_ids = p.get("layers")
                if not isinstance(raw_ids, list):
                    continue
                ids = []
                for j in raw_ids:
                    try:
                        ji = int(round(float(j)))
                    except (TypeError, ValueError):
                        continue
                    if 1 <= ji <= n_layers and ji not in used and ji not in ids:
                        ids.append(ji)
                if not ids:
                    continue
                used.update(ids)
                raw_pivot = p.get("pivot")
                if isinstance(raw_pivot, (list, tuple)) and len(raw_pivot) == 2:
                    try:
                        px = max(0, min(100, int(round(float(raw_pivot[0])))))
                        py = max(0, min(100, int(round(float(raw_pivot[1])))))
                    except (TypeError, ValueError):
                        px, py = 50, 50
                else:
                    px, py = 50, 50
                clean_parts.append({
                    "layers": ids,
                    "pivot": [px, py],
                    "track": sanitize_motion_track(p.get("track")),
                })
            if len(clean_parts) > 4:
                # Keep the 4 parts controlling the most layers, preserving original order
                top4_idx = sorted(
                    range(len(clean_parts)),
                    key=lambda i: (-len(clean_parts[i]["layers"]), i),
                )[:4]
                top4_set = set(top4_idx)
                clean_parts = [p for i, p in enumerate(clean_parts) if i in top4_set]
            if clean_parts:
                out["parts"] = clean_parts
            else:
                out.pop("parts", None)
        else:
            out.pop("parts", None)

    if "track" in out and "parts" not in out:
        out["track"] = sanitize_motion_track(out["track"])

    return out


def check_motion_track(track):
    """A reusable part animation: milliseconds, local X/Y and rotation. No executable input."""
    if (not isinstance(track, list) or not 2 <= len(track) <= 6
            or any(not isinstance(k, list) or len(k) != 4 or any(type(v) is not int for v in k)
                   or not (0 <= k[0] <= 4000 and abs(k[1]) <= 15 and abs(k[2]) <= 15 and abs(k[3]) <= 35)
                   for k in track)
            or track[0] != [0, 0, 0, 0]
            or any(b[0] - a[0] < 100 for a, b in zip(track, track[1:]))
            or not any(any(k[1:]) for k in track)):
        raise ValueError("局部动作需要2至6帧，从[0,0,0,0]开始，间隔至少100毫秒，位移不超过15，旋转不超过35度")
    return track


def check_component(item):
    layers = item.get("layers")
    if not isinstance(layers, list) or not 2 <= len(layers) <= 12:
        raise ValueError("每个物件需2至12层几何图形")
    for n, layer in enumerate(layers):
        try:
            layers[n] = normalize_layer(layer)
        except ValueError as exc:
            raise ValueError(f"实物图形第{n+1}层：{exc}") from None
    parts = item.get("parts", [])
    if not isinstance(parts, list) or len(parts) > 4 or ("parts" in item and "track" in item):
        raise ValueError("最多4个活动部件，parts与track互斥")
    used = set()
    for part in parts:
        if not isinstance(part, dict) or set(part) != {"layers", "pivot", "track"}:
            raise ValueError("部件需要layers、pivot和track")
        ids, pivot = part["layers"], part["pivot"]
        if (not isinstance(ids, list) or not 1 <= len(ids) <= len(layers)
                or any(type(j) is not int or not 1 <= j <= len(layers) for j in ids)
                or len(set(ids)) != len(ids) or used.intersection(ids)):
            raise ValueError("活动图层从1开始，不可重复或越界")
        used.update(ids)
        if (not isinstance(pivot, list) or len(pivot) != 2
                or any(type(v) is not int or not 0 <= v <= 100 for v in pivot)):
            raise ValueError("旋转中心需要0到100的整数坐标")
        check_motion_track(part["track"])
    return {k:item[k] for k in ("layers","parts") if k in item}


VALID_FLAT_THEMES = ("night_city", "warm_study", "day_city", "clinic_hall", "studio_blue")
VALID_OBJECT_KINDS = ("drawn", "meter", "ticket", "bin")
VALID_ACTOR_COATS = ("gold", "teal", "coral", "white", "sky")
VALID_PROP_TONES = ("ink", "teal", "gold", "coral", "white", "sky")


def _check_actor(actor):
    if actor is None:
        return
    if not isinstance(actor, dict):
        raise ValueError("人物表演参数必须是对象")
    side = actor.get("side")
    coat = actor.get("coat", "gold")
    mood = actor.get("mood", "talk")
    if side not in ("left", "right"):
        raise ValueError("人物位置 side 须为 left 或 right")
    if coat not in VALID_ACTOR_COATS:
        raise ValueError("人物服装色名仅允许 gold/teal/coral/white/sky")
    if mood not in ("talk", "point", "think", "nod"):
        raise ValueError("人物姿态 mood 仅允许 talk/point/think/nod")


def _check_objects(props):
    if "backdrop" in props and props["backdrop"] not in VALID_FLAT_THEMES:
        raise ValueError("场景氛围 backdrop 仅允许 night_city/warm_study/day_city/clinic_hall/studio_blue")
    if "actor" in props:
        _check_actor(props["actor"])
    items = props.get("items")
    if not isinstance(items, list) or not 2 <= len(items) <= 4:
        raise ValueError("实物动画需要2至4个有原文依据的物件")
    for index, item in enumerate(items, 1):
        if (not isinstance(item, dict) or item.get("motion") not in ("rise", "slide", "swing", "pulse")
                or not all(isinstance(item.get(k), str) and item[k].strip() for k in ("label", "anchor"))
                or len(item["label"]) > 10):
            raise ValueError("实物动画缺少短标签、原文锚点或受支持的动作")
        kind = str(item.get("kind") or "drawn").strip()
        if kind not in VALID_OBJECT_KINDS:
            raise ValueError(f"第{index}物件类型 kind 仅允许 drawn/meter/ticket/bin")
        if "badge" in item and item["badge"] is not None:
            if not isinstance(item["badge"], str) or len(item["badge"].strip()) > 12:
                raise ValueError(f"第{index}物件 badge 须为不超过12字的短文本")
        if kind == "drawn":
            try:
                check_component(item)
            except ValueError as exc:
                raise ValueError(f"第{index}物件：{exc}") from None
            if "track" in item:
                check_motion_track(item["track"])
        elif kind == "meter":
            total = item.get("total")
            filled = item.get("filled")
            if type(total) is not int or not 2 <= total <= 10 or type(filled) is not int or not 0 <= filled <= total:
                raise ValueError(f"第{index}物件计量格 meter 需要整数 total(2–10) 与 filled(0–total)")
            for fk in ("unit_text", "caption"):
                if fk in item and item[fk] is not None and (not isinstance(item[fk], str) or len(item[fk]) > 14):
                    raise ValueError(f"第{index}物件计量格 {fk} 须为不超过14字的文本")
            if "tone" in item and item["tone"] not in VALID_PROP_TONES:
                raise ValueError(f"第{index}物件计量格 tone 无效")
        elif kind == "ticket":
            if not isinstance(item.get("head"), str) or not item["head"].strip() or len(item["head"]) > 14:
                raise ValueError(f"第{index}物件票据 ticket 缺少不超过14字的 head")
            if not isinstance(item.get("value"), str) or not item["value"].strip() or len(item["value"]) > 14:
                raise ValueError(f"第{index}物件票据 ticket 缺少不超过14字的 value")
            if "foot" in item and item["foot"] is not None and (not isinstance(item["foot"], str) or len(item["foot"]) > 14):
                raise ValueError(f"第{index}物件票据 foot 须为不超过14字的文本")
            if "tone" in item and item["tone"] not in VALID_PROP_TONES:
                raise ValueError(f"第{index}物件票据 tone 无效")
        elif kind == "bin":
            if not isinstance(item.get("tag"), str) or not item["tag"].strip() or len(item["tag"]) > 10:
                raise ValueError(f"第{index}物件托盘 bin 缺少不超过10字的 tag")
            if "value" in item and item["value"] is not None and (not isinstance(item["value"], str) or len(item["value"]) > 12):
                raise ValueError(f"第{index}物件托盘 value 须为不超过12字的文本")
            if "tone" in item and item["tone"] not in VALID_PROP_TONES:
                raise ValueError(f"第{index}物件托盘 tone 无效")
        if "position" in item:
            pos = item["position"]
            if (not isinstance(pos, list) or len(pos) != 3 or any(type(v) is not int for v in pos)
                    or not 240 <= pos[0] <= 1680 or not 440 <= pos[1] <= 640 or not 160 <= pos[2] <= 340):
                raise ValueError("物件位置为[中心x 240–1680,中心y 440–640,大小160–340]整数")
        if "link_to" in item:
            target = item["link_to"]
            if type(target) is not int or not 1 <= target <= len(items) or target == index:
                raise ValueError("连线必须指向本幕另一物件，序号从1开始")
    for i, item in enumerate(items):
        for j, other in enumerate(items[:i]):
            if "position" not in item and "position" not in other:
                continue
            def box(o, n):
                stride = 1660 / len(items)
                return o.get("position", [130+stride*(n+.5),535,min(438,stride-78)])
            x,y,size = box(item,i)
            u,v,width = box(other,j)
            if abs(x-u) < (size+width)/2+24:
                raise ValueError("物件水平间距不足，请分开主体和标签")


def _check_scene(stage, props):
    if not isinstance(stage, str) or stage not in _DIRECTED_FIELDS or not isinstance(props, dict):
        raise ValueError("平涂分镜缺少有效舞台或道具")
    for key in _DIRECTED_FIELDS[stage].split():
        if not isinstance(props.get(key), str) or not props[key].strip():
            raise ValueError(f"平涂场景 {stage} 缺少 {key}")
    if stage == "object_scene":
        _check_objects(props)
    if stage == "notice_board":
        chips = props.get("chips")
        if not isinstance(chips, list) or len(chips) != 3 or not all(isinstance(x, str) and x.strip() for x in chips) or len(set(chips)) != 3:
            raise ValueError("正误对比需要三个不同的提示词")
    if stage == "money_table":
        piles = props.get("piles")
        if not isinstance(piles, list) or len(piles) != 3 or not all(
            isinstance(x, dict) and isinstance(x.get("label"), str) and x["label"].strip()
            and isinstance(x.get("amount"), str) and x["amount"].strip() and type(x.get("count")) is int
            and 1 <= x["count"] <= 5 for x in piles
        ) or len({x["label"] for x in piles}) != 3:
            raise ValueError("金额分配缺少三组有效数据")
    if stage == "process_map":
        mode, items = props["mode"], props.get("items")
        if (mode not in ("timeline", "cause", "steps", "compare") or not isinstance(items, list)
                or not 2 <= len(items) <= (2 if mode == "compare" else 4)
                or not all(isinstance(x, dict) and isinstance(x.get("label"), str)
                           and 0 < len(x["label"].strip()) <= 10 and isinstance(x.get("anchor"), str) and x["anchor"].strip() for x in items)):
            raise ValueError("动态关系图需要有效的模式、短标签和原文锚点")


_ANCHOR_NOISE_RE = re.compile(r"[\s，。、；：！？,.!?;:\"'“”‘’（）()【】\[\]—\-·…《》<>]+")


class AnchorResolutionError(ValueError):
    """Raised when an object/process anchor cannot be aligned in spoken order."""

    def __init__(self, message: str, *, index: int, anchor: str, speech_preview: str = "") -> None:
        super().__init__(message)
        self.index = index
        self.anchor = anchor
        self.speech_preview = speech_preview


def _find_anchor_pass(needle: str, hay: str, lo: int, hi: int, mode: str) -> tuple[int, int] | None:
    if not needle or lo >= hi:
        return None
    if mode == "exact":
        pos = hay.find(needle, lo, hi)
        return (pos, pos + len(needle)) if pos >= 0 else None
    if mode == "subseq":
        if len(needle) < 2:
            return None
        max_span = len(needle) + 6
        scan = lo
        first_ch = needle[0]
        while scan < hi:
            p0 = hay.find(first_ch, scan, hi)
            if p0 < 0:
                return None
            limit = min(hi, p0 + max_span)
            cur = p0 + 1
            ok = True
            for ch in needle[1:]:
                nxt = hay.find(ch, cur, limit)
                if nxt < 0:
                    ok = False
                    break
                cur = nxt + 1
            if ok:
                return (p0, cur)
            scan = p0 + 1
        return None
    if mode == "stem":
        if len(needle) < 3:
            return None
        min_len = max(2, math.ceil(len(needle) * 0.5))
        for sub_len in range(len(needle) - 1, min_len - 1, -1):
            for s in range(len(needle) - sub_len + 1):
                sub = needle[s : s + sub_len]
                pos = hay.find(sub, lo, hi)
                if pos >= 0:
                    return (pos, pos + sub_len)
        return None
    return None


def _match_anchor_in_window(
    needle: str,
    window_str: str,
    cursor: int,
    strict_begin: int,
    strict_end: int,
) -> tuple[int, int, bool] | None:
    """Return (pos_start, pos_end, in_strict) prioritizing strict in-beat exact match before boundary/stem matches."""
    n_win = len(window_str)
    s_lo = max(cursor, strict_begin)
    for mode in ("exact", "subseq", "stem"):
        hit = _find_anchor_pass(needle, window_str, s_lo, strict_end, mode)
        if hit is not None:
            return hit[0], hit[1], True
        hit_win = _find_anchor_pass(needle, window_str, cursor, n_win, mode)
        if hit_win is not None:
            return hit_win[0], hit_win[1], False
    return None


def resolve_spoken_anchors(
    anchors: list[str],
    captions: list,
    start: float,
    end: float,
    *,
    allow_reorder: bool = False,
    fallback_pacing: bool = False,
) -> tuple[list[dict], list[int]]:
    """Align anchor strings to spoken timestamps within [start, end), handling boundary-split captions & punctuation."""
    b_start = float(start)
    b_end = max(b_start + 0.4, float(end))
    beat_dur = b_end - b_start

    window_chars: list[str] = []
    raw_times: list[float] = []
    raw_texts: list[str] = []
    for row in captions or []:
        if isinstance(row, dict):
            ra, rb, rtxt = float(row.get("start", 0.0)), float(row.get("end", 0.0)), str(row.get("text") or "")
        elif isinstance(row, (list, tuple)) and len(row) >= 3:
            ra, rb, rtxt = float(row[0]), float(row[1]), str(row[2] or "")
        else:
            continue
        if rb <= b_start - 0.5 or ra >= b_end + 0.5:
            continue
        stripped = rtxt.strip()
        if stripped:
            raw_texts.append(stripped)
        raw_clean = re.sub(r"\s+", "", rtxt)
        if not raw_clean:
            continue
        n_raw = len(raw_clean)
        for idx_c, ch in enumerate(raw_clean):
            if _ANCHOR_NOISE_RE.fullmatch(ch):
                continue
            t_ch = round(ra + (rb - ra) * idx_c / n_raw, 3)
            window_chars.append(ch)
            raw_times.append(t_ch)

    window_str = "".join(window_chars)
    speech_preview = " ".join(raw_texts).strip()
    if len(speech_preview) > 72:
        speech_preview = speech_preview[:72] + "…"

    strict_indices = [i for i, t in enumerate(raw_times) if b_start - 0.02 <= t < b_end]
    if strict_indices:
        strict_begin = strict_indices[0]
        strict_end = strict_indices[-1] + 1
    else:
        strict_begin = 0
        strict_end = len(window_chars)

    clean_anchors = [_ANCHOR_NOISE_RE.sub("", str(a or "")) for a in anchors]

    def _run_sequential(order: list[int]) -> tuple[list[dict] | None, tuple[int, str] | None]:
        cursor = 0
        prev_t = b_start
        max_clamped_t = max(b_start, round(b_end - 0.12, 3))
        out: list[dict] = []
        for slot_pos, orig_i in enumerate(order, 1):
            needle = clean_anchors[orig_i]
            hit = _match_anchor_in_window(needle, window_str, cursor, strict_begin, strict_end) if needle else None
            if hit is None:
                return None, (slot_pos, str(anchors[orig_i] or ""))
            p0, p1, in_strict = hit
            cursor = p1
            t_raw = raw_times[p0]
            if in_strict:
                t_val = max(b_start, t_raw)
            else:
                # Clamped boundary-overlapping caption: preserve forward progression without exceeding beat end
                t_val = max(b_start, min(max_clamped_t, t_raw))
                if slot_pos > 1 and t_val <= prev_t:
                    t_val = min(max_clamped_t, round(prev_t + min(0.25, beat_dur * 0.12), 3))
            prev_t = max(prev_t, t_val)
            out.append({
                "at": round(max(0.0, min(beat_dur - 0.05, t_val - b_start)), 3),
                "anchor": str(anchors[orig_i] or ""),
                "matched": True,
            })
        return out, None

    base_order = list(range(len(anchors)))
    seq_res, seq_err = _run_sequential(base_order)
    if seq_res is not None:
        return seq_res, base_order

    if allow_reorder and len(anchors) >= 2:
        ind_hits: list[tuple[int, int]] = []
        all_found = True
        for orig_i, needle in enumerate(clean_anchors):
            hit = _match_anchor_in_window(needle, window_str, 0, strict_begin, strict_end) if needle else None
            if hit is None:
                all_found = False
                break
            ind_hits.append((hit[0], orig_i))
        if all_found:
            reordered = [orig_i for _, orig_i in sorted(ind_hits)]
            re_res, _ = _run_sequential(reordered)
            if re_res is not None:
                return re_res, reordered

    if fallback_pacing and anchors:
        # Final-retry graceful pacing: match every anchor that can be anchored in order,
        # and place any conceptual-paraphrase anchor cleanly onto a monotonic beat slot.
        n_items = len(anchors)
        working_order = base_order
        if allow_reorder and n_items >= 2:
            ranked: list[tuple[int, int, int]] = []
            for orig_i, needle in enumerate(clean_anchors):
                hit = _match_anchor_in_window(needle, window_str, 0, strict_begin, strict_end) if needle else None
                ranked.append((0 if hit is not None else 1, hit[0] if hit is not None else orig_i, orig_i))
            if any(r[0] == 0 for r in ranked):
                # Only reorder items that matched; keep unmatched slots in relative position
                matched_pairs = sorted((r[1], r[2]) for r in ranked if r[0] == 0)
                if len(matched_pairs) == n_items:
                    working_order = [orig_i for _, orig_i in matched_pairs]

        cursor = 0
        matched_ats: list[float | None] = []
        max_clamped_t = max(b_start, round(b_end - 0.12, 3))
        for orig_i in working_order:
            needle = clean_anchors[orig_i]
            hit = _match_anchor_in_window(needle, window_str, cursor, strict_begin, strict_end) if needle else None
            if hit is not None:
                p0, p1, in_strict = hit
                cursor = p1
                t_val = max(b_start, raw_times[p0]) if in_strict else max(b_start, min(max_clamped_t, raw_times[p0]))
                matched_ats.append(round(max(0.0, min(beat_dur - 0.12, t_val - b_start)), 3))
            else:
                matched_ats.append(None)

        usable_end = max(0.2, round(beat_dur - min(0.45, beat_dur * 0.14), 3))
        filled_ats: list[float] = []
        for idx_i, at_val in enumerate(matched_ats):
            if at_val is not None:
                if filled_ats and at_val <= filled_ats[-1]:
                    at_val = min(round(beat_dur - 0.08, 3), round(filled_ats[-1] + 0.15, 3))
                filled_ats.append(at_val)
                continue
            prev_at = filled_ats[-1] if filled_ats else 0.0
            nxt_known = next((v for v in matched_ats[idx_i + 1 :] if v is not None), None)
            span_end = nxt_known if nxt_known is not None else usable_end
            run_len = 1
            for look in matched_ats[idx_i + 1 :]:
                if look is None:
                    run_len += 1
                else:
                    break
            step = max(0.15, (max(prev_at + 0.15, span_end) - prev_at) / (run_len + (1 if nxt_known is not None else 0)))
            cand = prev_at if (idx_i == 0 and prev_at == 0.0) else round(prev_at + step, 3)
            filled_ats.append(round(max(0.0, min(beat_dur - 0.12, cand)), 3))

        out_fb = [
            {"at": filled_ats[k], "anchor": str(anchors[orig_i] or ""), "matched": matched_ats[k] is not None}
            for k, orig_i in enumerate(working_order)
        ]
        return out_fb, working_order

    bad_idx, bad_anchor = seq_err or (1, str(anchors[0] if anchors else ""))
    raise AnchorResolutionError(
        f"锚点「{bad_anchor}」未按顺序出现在 {b_start:g}–{b_end:g} 秒口播原话中",
        index=bad_idx,
        anchor=bad_anchor,
        speech_preview=speech_preview,
    )


def _fit_track_to_remaining(
    track: list,
    remaining_ms: int,
    *,
    allow_compact: bool = False,
    too_short_error: str,
) -> list:
    """Scale or compact a valid motion track into remaining_ms without dropping poses unless allow_compact=True."""
    if track[-1][0] <= remaining_ms:
        return track
    min_needed = 100 * (len(track) - 1)
    if remaining_ms < min_needed:
        if not allow_compact:
            raise ValueError(too_short_error)
        if remaining_ms < 100:
            return []
        end_ms = max(100, min(4000, int(remaining_ms)))
        return check_motion_track([list(track[0]), [end_ms, track[-1][1], track[-1][2], track[-1][3]]])
    fitted = []
    for n, (ms, x, y, angle) in enumerate(track):
        earliest = fitted[-1][0] + 100 if fitted else 0
        latest = remaining_ms - 100 * (len(track) - 1 - n)
        fitted.append([max(earliest, min(latest, round(ms * remaining_ms / track[-1][0]))), x, y, angle])
    return check_motion_track(fitted)


def _sync_process(
    props,
    captions,
    start,
    end,
    *,
    allow_reorder: bool = False,
    fallback_pacing: bool = False,
):
    raw_items = list(props["items"])
    try:
        resolved, order = resolve_spoken_anchors(
            [str(it.get("anchor") or "") for it in raw_items],
            captions,
            start,
            end,
            allow_reorder=allow_reorder,
            fallback_pacing=fallback_pacing,
        )
    except AnchorResolutionError as exc:
        preview_hint = f"（该时段实际口播：「{exc.speech_preview}」）" if exc.speech_preview else ""
        raise ValueError(
            f"动态关系图的锚点与当前字幕或口播顺序不符：{start:g}至{end:g}秒，第{exc.index}项「{exc.anchor}」。"
            f"请从该时段上一个锚点之后逐字摘取，不跨幕。{preview_hint}"
        ) from None

    old_to_new = {old_i + 1: new_i + 1 for new_i, old_i in enumerate(order)}
    ordered_items = [dict(raw_items[old_i]) for old_i in order]
    if order != list(range(len(raw_items))):
        for it in ordered_items:
            if "link_to" in it and isinstance(it["link_to"], int) and it["link_to"] in old_to_new:
                it["link_to"] = old_to_new[it["link_to"]]

    b_start = float(start)
    b_end = max(b_start + 0.4, float(end))
    beat_dur = b_end - b_start
    items: list[dict] = []
    prev_at = 0.0
    for idx_1, (item, info) in enumerate(zip(ordered_items, resolved), 1):
        at_rel = float(info["at"])
        remaining = max(0, round((beat_dur - at_rel) * 1000))

        # On final-retry graceful pacing, nudge at_rel slightly earlier if needed to fit minimum keyframe window
        if fallback_pacing:
            req_tracks = ([item["track"]] if "track" in item else []) + [
                p["track"] for p in (item.get("parts") or []) if isinstance(p, dict) and p.get("track")
            ]
            min_need = max((100 * (len(tr) - 1) for tr in req_tracks if len(tr) >= 2), default=0)
            if min_need and remaining < min_need:
                min_at = prev_at + (0.05 if idx_1 > 1 else 0.0)
                target_at = max(min_at, round(beat_dur - (min_need + 60) / 1000.0, 3))
                if target_at < at_rel:
                    at_rel = round(max(0.0, target_at), 3)
                    remaining = max(0, round((beat_dur - at_rel) * 1000))

        if "track" in item:
            check_motion_track(item["track"])
            if item["track"][-1][0] > remaining:
                if not fallback_pacing:
                    raise ValueError("局部动作超出本幕剩余时间，请缩短动作")
                fitted_tr = _fit_track_to_remaining(
                    item["track"],
                    remaining,
                    allow_compact=True,
                    too_short_error="局部动作超出本幕剩余时间，请缩短动作",
                )
                if fitted_tr:
                    item = {**item, "track": fitted_tr}
                else:
                    item = {k: v for k, v in item.items() if k != "track"}
        if item.get("parts"):
            parts = []
            for number, part in enumerate(item["parts"], 1):
                track = part["track"]
                fitted_tr = _fit_track_to_remaining(
                    track,
                    remaining,
                    allow_compact=fallback_pacing,
                    too_short_error=f"{start:g}秒幕第{idx_1}物件第{number}部件仅剩{remaining}毫秒，需提前锚点或减少关键帧",
                )
                if fitted_tr:
                    parts.append({**part, "track": fitted_tr})
            if parts:
                item = {**item, "parts": parts}
            else:
                item = {k: v for k, v in item.items() if k != "parts"}
        prev_at = at_rel
        items.append({**item, "at": round(at_rel, 3)})
    return {**props, "items": items}


def require_flat_plan(plan, duration):
    if not isinstance(plan, dict) or plan.get("source") != "ai_flat_storyboard":
        raise ValueError("平涂缺少有效 AI 分镜，已停止生成")
    validate_directed_timing(plan.get("shots"), duration, flat=True)
    for shot in plan["shots"]:
        _check_scene(shot.get("stage"), shot.get("props"))
        if shot["stage"] in ("process_map", "object_scene") and not all(
            isinstance(item.get("at"), (int, float)) and 0 <= item["at"] < shot["to"] - shot["from"]
            for item in shot["props"]["items"]
        ):
            raise ValueError("动态关系图缺少有效时间锚点")
        if shot["stage"] == "object_scene":
            for item in shot["props"]["items"]:
                for move in [item.get("track")] + [p["track"] for p in item.get("parts", [])]:
                    if move and move[-1][0] > round((shot["to"]-shot["from"]-item["at"])*1000):
                        raise ValueError("缓存动作超出本幕剩余时间")
    return plan


def sanitize_flat_plan(
    raw: dict | None,
    *,
    title: str,
    body: str,
    captions: list[list],
    duration: float,
    owner_persona: dict | None = None,
    strict: bool = False,
    allow_reorder: bool = False,
    fallback_pacing: bool = False,
) -> dict:
    """Compile AI acts once. A production renderer must consume the exact directed plan."""
    dur = max(2.0, float(duration))
    if strict:
        validate_directed_timing((raw or {}).get("acts"), dur, flat=True)
        norm_caps = [[float(a), float(b), str(line)] for a, b, line, *_ in captions if b > a and str(line).strip()]
        if not norm_caps:
            raise ValueError("平涂分镜缺少口播时间轴")
    else:
        fallback = build_default_flat_plan(title, body, captions, duration, owner_persona=owner_persona)
        if not isinstance(raw, dict):
            return fallback
        norm_caps = fallback["subtitles"]

    # Path A: New semantic Act-based AI director output (`acts[]`)
    if isinstance(raw.get("acts"), list) and len(raw["acts"]) >= (1 if strict else 2):
        raw_acts = [a for a in raw["acts"] if isinstance(a, dict)]
        if not strict and len(raw_acts) < 2:
            return fallback
        shots: list[dict] = []
        actions: list[dict] = []
        shot_no = 0
        prev_stage = ""
        used_counts: dict[str, int] = {}
        desk_step_no = 0
        n = len(raw_acts)
        prev_end = 0.0

        for i, act in enumerate(raw_acts):
            t_from = prev_end
            if strict and i != n - 1:
                t_to = round(act["to"], 3)
            elif i == n - 1:
                t_to = round(dur, 3)
            else:
                raw_to = act.get("to")
                ideal_to = float(raw_to) if isinstance(raw_to, (int, float)) else (dur * (i + 1) / n)
                ideal_to = max(t_from + 2.4, min(dur - 2.0, ideal_to))
                t_to = _snap_split_time(ideal_to, norm_caps, t_from + 2.4, dur - 2.0)
            if t_to <= t_from + 0.4:
                if strict:
                    raise ValueError("平涂分镜过短")
                continue
            prev_end = t_to

            act_caps = [c for c in norm_caps if c[1] > t_from + 0.05 and c[0] < t_to - 0.05]
            content_caps = [c for c in act_caps if not _OUTRO_NOISE_RE.search(c[2])] or act_caps
            act_text = " ".join(c[2] for c in content_caps) or body or title

            stage = str(act.get("stage") or "").strip()
            if strict:
                if not act_caps:
                    raise ValueError(f"第 {i + 1} 幕没有对应的口播字幕")
                _check_scene(stage, act.get("props"))
                if stage == "money_table":
                    amounts = [x["amount"].strip() for x in act["props"]["piles"]]
                    spoken = set(_extract_numeric_tokens(act_text))
                    spoken.update(re.findall(r"\d+(?:\.\d+)?(?:万|千|百|亿)?元", act_text))
                    if len(set(amounts)) != 3 or not all(amount in spoken for amount in amounts):
                        raise ValueError(f"第 {i + 1} 幕需要三个不同的原文金额，请保留单位或改用其他场景")
            elif stage not in VALID_STAGES:
                stage = _choose_stage_for_text(act_text, i, used_counts=used_counts, prev_stage=prev_stage)
            prev_stage = stage
            used_counts[stage] = used_counts.get(stage, 0) + 1
            if stage == "night_desk":
                desk_step_no += 1

            if strict:
                props = act["props"]
                if stage in ("process_map", "object_scene"):
                    props = _sync_process(
                        props,
                        act_caps,
                        t_from,
                        t_to,
                        allow_reorder=allow_reorder,
                        fallback_pacing=fallback_pacing,
                    )
            else:
                fb_props = _stage_props_from_text(stage, title, act_text, i, act_caps=content_caps, desk_step_no=desk_step_no)
                props = _repair_stage_props(stage, act.get("props") if isinstance(act.get("props"), dict) else {}, fb_props)
            pot = _clean_text(act.get("pot") or _extract_key_token(act_text, title, limit=6), 7)
            if _OUTRO_NOISE_RE.search(pot):
                pot = _extract_key_token(act_text, title, limit=6)
            punch = _clean_text(act.get("punch") or "", 6)
            callout_txt = _clean_text(act.get("callout") or pot, 6)

            if strict:
                # No staging notes in on-screen stamps or callouts.
                pot = str(act.get("pot") or "").strip()
                if len(pot) > 7 or pot not in act_text:
                    pot = ""
                if not pot and isinstance(props, dict) and isinstance(props.get("items"), list):
                    for it in props["items"]:
                        anc = str((it or {}).get("anchor") or "").strip()
                        if 2 <= len(anc) <= 7 and anc in act_text:
                            pot = anc
                            break
                punch = punch if punch in act_text else ""
                callout_txt = callout_txt if callout_txt in act_text else pot
            act_shots, act_actions, shot_no = _expand_act_to_shots(
                act_idx=i,
                t_from=t_from,
                t_to=t_to,
                stage=stage,
                props=props,
                pot=pot,
                punch=punch,
                callout_txt=callout_txt,
                shot_no_start=shot_no,
            )
            shots.extend(act_shots)
            actions.extend(act_actions)

        if not shots:
            if strict:
                raise ValueError("未生成可渲染的平涂镜头")
            return fallback
        shots[-1]["to"] = round(dur, 3)
        raw_theme = str(raw.get("theme") or "").strip()
        theme = raw_theme if raw_theme in VALID_FLAT_THEMES else "warm_study"
        chapters: list[dict] = []
        if isinstance(raw.get("chapters"), list):
            for ch in raw["chapters"][:7]:
                if isinstance(ch, dict) and isinstance(ch.get("title"), str) and ch["title"].strip():
                    ch_from = float(ch.get("from", ch.get("start", 0.0)) or 0.0)
                    chapters.append({"from": round(max(0.0, min(dur, ch_from)), 3), "title": _clean_text(ch["title"], 10)})
            chapters.sort(key=lambda c: c["from"])
        return {
            "title": _clean_text(raw.get("title") or title, 20),
            "topic": _clean_phrase(raw.get("topic") or title, 12, "核心拆解"),
            "theme": theme,
            "chapters": chapters,
            "duration": round(dur, 3),
            "badge": _build_badge(owner_persona),
            "shots": shots,
            "subtitles": norm_caps,
            "actions": actions,
            "source": "ai_flat_storyboard",
        }

    # Path B: Legacy direct `shots[]` compatibility
    if not isinstance(raw.get("shots"), list) or len(raw["shots"]) < 2:
        return fallback
    raw_shots = [s for s in raw["shots"] if isinstance(s, dict)]
    if len(raw_shots) < 2:
        return fallback

    cleaned: list[dict] = []
    actions = []
    n = len(raw_shots)
    desk_step_no = 0
    for i, item in enumerate(raw_shots):
        stage = str(item.get("stage") or "").strip()
        if stage not in VALID_STAGES:
            stage = VALID_STAGES[i % len(VALID_STAGES)]
        if stage == "night_desk":
            desk_step_no += 1
        trans = str(item.get("trans") or "cut").strip().lower()
        if trans not in VALID_TRANS:
            trans = "cut"
        if i == 0:
            trans = "cut"
        t_from = 0.0 if i == 0 else cleaned[-1]["to"]
        t_to = round(dur, 3) if i == n - 1 else (
            min(dur, float(item["to"])) if isinstance(item.get("to"), (int, float)) else round(((i + 1) / n) * dur, 3)
        )
        if t_to <= t_from + 0.8 and i < n - 1:
            t_to = round(min(dur, t_from + max(1.2, (dur - t_from) / max(1, n - i))), 3)
        if t_to <= t_from + 0.2:
            continue
        cam_raw = item.get("cam") if isinstance(item.get("cam"), dict) else {}
        k = max(1.0, min(1.6, float(cam_raw.get("k") or 1.0)))
        cam = _stage_closeup_cam(stage) if k > 1.15 else {"cx": 960, "cy": 540, "k": 1.0}
        act_caps = [c for c in norm_caps if c[1] > t_from + 0.05 and c[0] < t_to - 0.05]
        act_text = " ".join(c[2] for c in act_caps) or body or title
        fb_props = _stage_props_from_text(stage, title, act_text, i, act_caps=act_caps, desk_step_no=desk_step_no)
        props = _repair_stage_props(stage, item.get("props") if isinstance(item.get("props"), dict) else {}, fb_props)
        ovs = []
        for ov in (item.get("overlays") or [])[:2]:
            if isinstance(ov, dict) and ov.get("kind") in ("huazi", "callout", "burst", "ring", "sparks"):
                ovs.append(ov)
        scene_at = t_from
        if cleaned and cleaned[-1]["stage"] == stage and props == cleaned[-1]["props"]:
            scene_at = cleaned[-1]["sceneAt"]
        cleaned.append({
            "from": round(t_from, 3),
            "to": round(t_to, 3),
            "sceneAt": round(scene_at, 3),
            "stage": stage,
            "props": props,
            "cam": cam,
            "trans": trans,
            "tab": f"镜 {len(cleaned) + 1:02d}",
            "pot": _clean_text(item.get("pot") or _extract_key_token(act_text, title, limit=6), 7),
            "overlays": ovs,
        })
        if len(cleaned) > 1 and trans in ("push", "dissolve", "zoom"):
            actions.append({"t": round(max(0.05, t_from - 0.06), 3), "action": "whoosh", "variant": "short", "direction": "ltr"})
        elif len(cleaned) > 1:
            actions.append({"t": round(t_from + 0.1, 3), "action": "click"})

    if not cleaned:
        return fallback
    cleaned[-1]["to"] = round(dur, 3)

    raw_theme = str(raw.get("theme") or "").strip()
    theme = raw_theme if raw_theme in VALID_FLAT_THEMES else "warm_study"
    chapters: list[dict] = []
    if isinstance(raw.get("chapters"), list):
        for ch in raw["chapters"][:7]:
            if isinstance(ch, dict) and isinstance(ch.get("title"), str) and ch["title"].strip():
                ch_from = float(ch.get("from", ch.get("start", 0.0)) or 0.0)
                chapters.append({"from": round(max(0.0, min(dur, ch_from)), 3), "title": _clean_text(ch["title"], 10)})
        chapters.sort(key=lambda c: c["from"])

    return {
        "title": _clean_text(raw.get("title") or title, 20),
        "topic": _clean_phrase(raw.get("topic") or title, 12, "核心拆解"),
        "theme": theme,
        "chapters": chapters,
        "duration": round(dur, 3),
        "badge": _build_badge(owner_persona),
        "shots": cleaned,
        "subtitles": norm_caps,
        "actions": actions,
        "source": "ai_flat_storyboard",
    }


def _build_local_font_css(stage_dir: Path) -> str:
    """Expose local Noto Sans SC variable woff2 fonts inside stage_dir/fonts/ over HTTP for headless Linux parity."""
    base = managed_runtime_base()
    if not base:
        return ""
    nm = base / "lanshu" / "node_modules"
    noto_dir = nm / "@fontsource-variable" / "noto-sans-sc" / "files"
    if not noto_dir.is_dir():
        return ""
    fonts_link = stage_dir / "fonts"
    if not fonts_link.exists():
        try:
            fonts_link.symlink_to(noto_dir)
        except OSError:
            shutil.copytree(noto_dir, fonts_link)

    css_lines: list[str] = []
    # Load CJK subsets cleanly by matching @fontsource's own index.css unicode-range declarations when available!
    index_css = nm / "@fontsource-variable" / "noto-sans-sc" / "index.css"
    if index_css.is_file():
        raw_css = index_css.read_text(encoding="utf-8", errors="ignore")
        # Rewrite relative ./files/ URLs to ./fonts/ and alias both "Noto Sans SC Variable" and "Noto Sans SC"
        rewritten = raw_css.replace("./files/", "./fonts/")
        aliased = rewritten.replace("'Noto Sans SC Variable'", "'Noto Sans SC'").replace('"Noto Sans SC Variable"', '"Noto Sans SC"')
        return rewritten + "\n" + aliased

    for wf in sorted(noto_dir.glob("*.woff2"))[:12]:
        for fam in ("Noto Sans SC Variable", "Noto Sans SC"):
            css_lines.append(
                f'@font-face {{ font-family: "{fam}"; font-style: normal; font-weight: 100 900; '
                f'font-display: block; src: url("./fonts/{wf.name}") format("woff2"); }}'
            )
    return "\n".join(css_lines)


def _render_flat_sfx(work: Path, actions: list[dict], duration: float) -> Path | None:
    """Synthesize procedural 4-engine SFX WAV via vendored shouzhuo-sfx/render_sfx.py."""
    if not actions or not SFX_RENDERER.is_file():
        return None
    actions_path = work / "flat_actions.json"
    sfx_wav = work / "flat_sfx.wav"
    normalized = []
    for a in actions:
        if not isinstance(a, dict):
            continue
        at_sec = float(a.get("at_sec") if "at_sec" in a else a.get("t", -1))
        if not (0.0 <= at_sec <= max(0.1, duration - 0.05)):
            continue
        act_name = str(a.get("action") or "soft_click")
        entry = {"action": act_name, "at_sec": round(at_sec, 3)}
        if act_name == "whoosh":
            entry["direction"] = a.get("direction") if a.get("direction") in ("ltr", "rtl") else "ltr"
            entry["duration_sec"] = float(a.get("duration_sec") or 0.45)
        normalized.append(entry)
    if not normalized:
        return None
    payload = {
        "duration_sec": round(float(duration), 3),
        "actions": normalized,
    }
    actions_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        res = subprocess.run(
            [sys.executable, str(SFX_RENDERER), str(actions_path), "--out", str(sfx_wav)],
            cwd=SFX_RENDERER.parent,
            capture_output=True,
            text=True,
            timeout=60,
        )
        if res.returncode == 0 and sfx_wav.is_file() and sfx_wav.stat().st_size > 1024:
            return sfx_wav
        LOG.warning("shouzhuo-sfx render_sfx skipped (rc=%s): %s", res.returncode, (res.stderr or "")[-200:])
    except Exception as exc:
        LOG.warning("shouzhuo-sfx render_sfx error: %s", exc)
    return None


def _mix_flat_audio(
    work: Path,
    voice_wav: Path,
    sfx_wav: Path | None,
    duration: float,
    out_wav: Path,
    ffmpeg_bin: str,
    *,
    enable_bgm: bool = True,
) -> Path:
    """3-track broadcast mix faithful to flat-vector-explainer Episode 68/69/78 spec (voice + ducked BGM + ducked SFX + alimiter)."""
    if not enable_bgm or not BGM_FILE.is_file():
        # Pure voice (+ optional SFX) cleanly formatted to 48k stereo
        if sfx_wav and sfx_wav.is_file():
            fc = (
                "[0:a]pan=stereo|c0=c0|c1=c0,asplit=2[v_sc][v_mix];"
                "[1:a]volume=0.6[s0];"
                "[s0][v_sc]sidechaincompress=threshold=0.03:ratio=5:attack=12:release=280[s_duck];"
                "[v_mix][s_duck]amix=inputs=2:normalize=0:duration=first,alimiter=limit=0.891:level=disabled[aout]"
            )
            subprocess.run(
                [ffmpeg_bin, "-y", "-v", "error", "-i", str(voice_wav), "-i", str(sfx_wav),
                 "-filter_complex", fc, "-map", "[aout]", "-ar", "48000", "-ac", "2", "-t", f"{duration:.3f}", str(out_wav)],
                check=True, timeout=120,
            )
            return out_wav
        subprocess.run(
            [ffmpeg_bin, "-y", "-v", "error", "-i", str(voice_wav),
             "-af", "pan=stereo|c0=c0|c1=c0,alimiter=limit=0.891:level=disabled",
             "-ar", "48000", "-ac", "2", "-t", f"{duration:.3f}", str(out_wav)],
            check=True, timeout=120,
        )
        return out_wav

    dur = max(1.0, float(duration))
    fade_in = min(1.5, dur * 0.15)
    fade_out = min(4.0, dur * 0.25)
    fade_st = max(0.0, dur - fade_out)

    # Auto loop count for 142s BGM track (crossfade 1.5s => +140.5s per segment)
    if dur <= 140.0:
        bgm_chain = f"[1:a]atrim=0:{dur + 0.3:.3f},asetpts=PTS-STARTPTS"
    elif dur <= 282.0:
        bgm_chain = (
            "[1:a]atrim=0:142,asplit=2[b1][b2];"
            "[b1][b2]acrossfade=d=1.5:c1=tri:c2=tri,"
            f"atrim=0:{dur + 0.3:.3f},asetpts=PTS-STARTPTS"
        )
    elif dur <= 422.5:
        bgm_chain = (
            "[1:a]atrim=0:142,asplit=3[b1][b2][b3];"
            "[b1][b2]acrossfade=d=1.5:c1=tri:c2=tri[b12];"
            "[b12][b3]acrossfade=d=1.5:c1=tri:c2=tri,"
            f"atrim=0:{dur + 0.3:.3f},asetpts=PTS-STARTPTS"
        )
    else:
        bgm_chain = (
            "[1:a]atrim=0:142,asplit=4[b1][b2][b3][b4];"
            "[b1][b2]acrossfade=d=1.5:c1=tri:c2=tri[b12];"
            "[b12][b3]acrossfade=d=1.5:c1=tri:c2=tri[b123];"
            "[b123][b4]acrossfade=d=1.5:c1=tri:c2=tri,"
            f"atrim=0:{dur + 0.3:.3f},asetpts=PTS-STARTPTS"
        )

    bgm_chain += f",afade=t=in:st=0:d={fade_in:.2f},afade=t=out:st={fade_st:.2f}:d={fade_out:.2f},volume=-9dB[bgm_raw];"

    if sfx_wav and sfx_wav.is_file():
        fc = (
            "[0:a]pan=stereo|c0=c0|c1=c0,asplit=3[v_bgm][v_sfx][v_mix];"
            + bgm_chain
            + "[bgm_raw][v_bgm]sidechaincompress=threshold=0.03:ratio=5:attack=20:release=420[bgm_duck];"
            + "[2:a]volume=0.6[sfx_raw];"
            + "[sfx_raw][v_sfx]sidechaincompress=threshold=0.03:ratio=5:attack=12:release=280[sfx_duck];"
            + "[v_mix][bgm_duck][sfx_duck]amix=inputs=3:normalize=0:duration=first,alimiter=limit=0.891:level=disabled[aout]"
        )
        cmd = [
            ffmpeg_bin, "-y", "-v", "error",
            "-i", str(voice_wav), "-i", str(BGM_FILE), "-i", str(sfx_wav),
            "-filter_complex", fc, "-map", "[aout]",
            "-ar", "48000", "-ac", "2", "-t", f"{dur:.3f}", str(out_wav),
        ]
    else:
        fc = (
            "[0:a]pan=stereo|c0=c0|c1=c0,asplit=2[v_bgm][v_mix];"
            + bgm_chain
            + "[bgm_raw][v_bgm]sidechaincompress=threshold=0.03:ratio=5:attack=20:release=420[bgm_duck];"
            + "[v_mix][bgm_duck]amix=inputs=2:normalize=0:duration=first,alimiter=limit=0.891:level=disabled[aout]"
        )
        cmd = [
            ffmpeg_bin, "-y", "-v", "error",
            "-i", str(voice_wav), "-i", str(BGM_FILE),
            "-filter_complex", fc, "-map", "[aout]",
            "-ar", "48000", "-ac", "2", "-t", f"{dur:.3f}", str(out_wav),
        ]

    subprocess.run(cmd, check=True, timeout=180)
    return out_wav


class FlatRenderStall(RuntimeError):
    """Renderer produced no output for too long (headless Chrome / ffmpeg hang)."""


FLAT_STALL_SECONDS = int(os.environ.get("ACQUISITION_FLAT_STALL_SECONDS", "150") or 150)
FLAT_SCREENSHOT_FORMAT = (os.environ.get("ACQUISITION_FLAT_FRAME_FORMAT", "jpeg") or "jpeg").strip().lower()
FLAT_X264_PRESET = (os.environ.get("ACQUISITION_FLAT_X264_PRESET", "faster") or "faster").strip()


def _kill_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


def _stream_checked(
    cmd: list[str], *, cwd: Path, env: dict[str, str], timeout: int,
    on_line=None, stall_seconds: int | None = None, registry: set | None = None,
    registry_lock: threading.Lock | None = None, abort: threading.Event | None = None,
) -> str:
    """Run a renderer subprocess with an enforced wall-clock timeout AND a no-output stall watchdog.

    The previous implementation only checked the timeout after stdout closed, so a hung headless
    Chrome kept the job frozen (e.g. stuck at 63%) until the outer 40 min deadline.
    """
    stall = stall_seconds or FLAT_STALL_SECONDS
    proc = subprocess.Popen(
        cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
        start_new_session=True,
    )
    if registry is not None and registry_lock is not None:
        with registry_lock:
            registry.add(proc)
    lines: list[str] = []
    state = {"last": time.monotonic()}

    def _pump() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            state["last"] = time.monotonic()
            lines.append(line)
            if on_line is not None:
                try:
                    on_line(line)
                except Exception:  # progress reporting must never break the render
                    pass

    reader = threading.Thread(target=_pump, name="flat-render-pump", daemon=True)
    reader.start()
    started = time.monotonic()
    try:
        while True:
            try:
                rc = proc.wait(timeout=2)
                break
            except subprocess.TimeoutExpired:
                pass
            now_t = time.monotonic()
            if abort is not None and abort.is_set():
                _kill_tree(proc)
                raise RuntimeError("平涂矢量渲染已中止（其他分段失败）")
            if now_t - started > timeout:
                _kill_tree(proc)
                raise RuntimeError(f"平涂矢量渲染超时（>{timeout}s）")
            if now_t - state["last"] > stall:
                _kill_tree(proc)
                raise FlatRenderStall(f"平涂矢量渲染超过 {stall}s 无进展，已终止卡死的渲染进程")
    finally:
        if proc.poll() is None:
            _kill_tree(proc)
        reader.join(timeout=5)
        if registry is not None and registry_lock is not None:
            with registry_lock:
                registry.discard(proc)
    if rc != 0:
        raise RuntimeError(f"平涂矢量渲染失败（code={rc}）: {''.join(lines[-20:])[-800:]}")
    return "".join(lines)


def _run_checked(cmd: list[str], *, cwd: Path, env: dict[str, str], timeout: int, stream_progress: bool = False) -> str:
    if not stream_progress:
        res = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
        if res.returncode != 0:
            tail = ((res.stderr or "") + "\n" + (res.stdout or "")).strip()[-800:]
            raise RuntimeError(f"命令执行失败（code={res.returncode}）: {tail}")
        return res.stdout or ""

    def _echo(line: str) -> None:
        if line.startswith("PROGRESS ") or line.startswith("FRAMES "):
            print(line.strip(), flush=True)

    return _stream_checked(cmd, cwd=cwd, env=env, timeout=timeout, on_line=_echo)


def flat_parallel_chunks(total_frames: int) -> int:
    """Split long renders into 2 parallel Chromium workers only when the host has enough CPU.

    On small 2-vCPU servers two headless Chromes + two x264 encoders thrash each other and are
    slower than one sequential worker.
    """
    override = (os.environ.get("ACQUISITION_FLAT_PARALLEL") or "").strip()
    if override.isdigit():
        return max(1, min(2, int(override))) if total_frames > 1200 else 1
    if total_frames <= 1200:
        return 1
    return 2 if (os.cpu_count() or 2) >= 4 else 1


def flat_chunk_timeout(frames: int) -> int:
    # ~1.0 s/frame worst case on slow servers, never below 15 min.
    return max(900, int(frames * 1.0) + 120)


class _FrameProgress:
    """Aggregate `FRAMES done total` lines from every chunk into one PROGRESS/ETA stream."""

    def __init__(self, total: int, base: int = 26, span: int = 68) -> None:
        self.total = max(1, total)
        self.base, self.span = base, span
        self.done: dict[int, int] = {}
        self.lock = threading.Lock()
        self.started = time.monotonic()
        self.last_pct = -1

    def feed(self, chunk: int, line: str) -> None:
        if not line.startswith("FRAMES "):
            return
        try:
            done = int(line.split()[1])
        except (IndexError, ValueError):
            return
        with self.lock:
            self.done[chunk] = done
            total_done = min(self.total, sum(self.done.values()))
            elapsed = max(0.001, time.monotonic() - self.started)
            eta = int((self.total - total_done) * elapsed / total_done) if total_done else -1
            pct = self.base + total_done * self.span // self.total
            print(f"FRAMES {total_done} {self.total} {eta}", flush=True)
            if pct != self.last_pct:
                self.last_pct = pct
                print(f"PROGRESS {pct}", flush=True)


def render_flat(manifest_path: Path) -> dict:
    """Render a Flat Vector Explainer video (1920x1080@30fps) from job manifest + narration.wav + captions.json."""
    settings = markmap_runtime_settings()
    if settings is None or not runtime_ready():
        raise RuntimeError("平涂矢量渲染环境未就绪，请先在管理员设置中补齐视频运行环境")
    mm_root, node_cli, browser, _mm_bin = settings
    ffmpeg_bin = find_tool("ffmpeg")
    if not ffmpeg_bin:
        raise RuntimeError("缺少 FFmpeg，无法渲染平涂矢量视频")

    work = manifest_path.parent.resolve()
    spec = json.loads(manifest_path.read_text(encoding="utf-8"))
    voice_wav = work / "narration.wav"
    if not voice_wav.is_file():
        raise RuntimeError("缺少 narration.wav 配音文件")
    with wave.open(str(voice_wav), "rb") as wf:
        duration = wf.getnframes() / float(wf.getframerate())

    captions = json.loads((work / "captions.json").read_text(encoding="utf-8"))
    title = str(spec.get("generic_title") or spec.get("title") or "平涂矢量拆解").strip()
    body = str(spec.get("body") or "").strip()
    owner_persona = spec.get("owner_persona") if isinstance(spec.get("owner_persona"), dict) else None
    options = render_options(spec.get("prompt", ""))
    enable_bgm = bool(options.get("music", True))

    raw_plan = None
    plan_file = work / "flat_plan.json"
    if plan_file.is_file():
        try:
            raw_plan = json.loads(plan_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw_plan = None

    canvas_scene_file = work / "flat_canvas_scene.js"
    blueprint_file = work / "flat_blueprint.json"
    use_canvas_mode = False
    blueprint: dict = {}
    if canvas_scene_file.is_file():
        from scripts.flat_canvas_sandbox import strip_js_fence, validate_flat_canvas_js

        scene_code = strip_js_fence(canvas_scene_file.read_text(encoding="utf-8"))
        ok_canvas, canvas_reason = validate_flat_canvas_js(scene_code, check_node_syntax=True)
        if not ok_canvas:
            raise RuntimeError(f"平涂精修画布脚本校验失败：{canvas_reason}")
        if blueprint_file.is_file():
            try:
                loaded_bp = json.loads(blueprint_file.read_text(encoding="utf-8"))
                if isinstance(loaded_bp, dict):
                    blueprint = loaded_bp
            except (OSError, ValueError):
                blueprint = {}
        use_canvas_mode = True

    # Stage self-contained browser project
    stage = work / "_flat_stage"
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir(parents=True, exist_ok=True)
    shutil.copytree(ENGINE_DIR, stage / "engine")
    shutil.copyfile(BROWSER_LAUNCH, stage / "engine" / "browser_launch.mjs")

    # Symlink Playwright node_modules from managed Markmap runtime (zero extra npm installs!)
    nm_link = stage / "node_modules"
    if not nm_link.exists():
        nm_link.symlink_to(mm_root / "node_modules")

    # Local Noto Sans SC variable fonts for identical typography on macOS & bare Linux servers
    (stage / "fonts.css").write_text(_build_local_font_css(stage), encoding="utf-8")

    if use_canvas_mode:
        shutil.copyfile(ENGINE_DIR / "flat_canvas_host.html", stage / "index.html")
        (stage / "scene.js").write_text(scene_code, encoding="utf-8")
        canvas_cfg = {
            "duration": round(duration, 3),
            "title": str(blueprint.get("title") or title)[:40],
            "subtitles": captions,
            "chapters": blueprint.get("chapters") or [],
            "cuts": blueprint.get("cuts") or [],
            "persona": _build_badge(owner_persona),
        }
        (stage / "canvas_config.json").write_text(json.dumps(canvas_cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        sfx_actions = blueprint.get("actions") or []
        plan = {
            "source": "ai_flat_canvas_refined",
            "shots": blueprint.get("cuts") or [],
            "actions": sfx_actions,
        }
    else:
        plan = require_flat_plan(raw_plan, duration) if spec.get("strict_ai_director") else sanitize_flat_plan(raw_plan, title=title, body=body, captions=captions, duration=duration, owner_persona=owner_persona)
        shutil.copytree(STAGEKIT_DIR, stage / "stagekit")
        shutil.copyfile(ENGINE_DIR / "index.html", stage / "index.html")
        (stage / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
        sfx_actions = plan.get("actions") or []
    print("PROGRESS 12", flush=True)

    # Synthesize procedural SFX + 3-track broadcast audio mix
    sfx_wav = _render_flat_sfx(work, sfx_actions, duration)
    mix_wav = stage / "mix.wav"
    _mix_flat_audio(work, voice_wav, sfx_wav, duration, mix_wav, ffmpeg_bin, enable_bgm=enable_bgm)
    print("PROGRESS 24", flush=True)

    env = {
        **safe_environment(),
        "MARKMAP_BROWSER_PATH": str(browser),
        "MARKMAP_FFMPEG_PATH": str(ffmpeg_bin),
        "NODE_PATH": str(mm_root / "node_modules"),
    }

    total_frames = max(1, int(round(duration * FPS)))
    out_mp4 = work / "video.mp4"
    render_script = stage / "engine" / "render_flat_pipe.mjs"
    tracker = _FrameProgress(total_frames)
    frame_args = ["--format", FLAT_SCREENSHOT_FORMAT, "--preset", FLAT_X264_PRESET, "--crf", "18"]

    def _render_range(chunk: int, f0: int, f1: int, target: Path, *, audio: Path | None,
                      registry: set | None = None, registry_lock: threading.Lock | None = None,
                      abort: threading.Event | None = None, full: bool = False) -> None:
        cmd = [
            *node_cli, str(render_script),
            "--dir", str(stage),
            *([] if full else ["--from", str(f0), "--to", str(f1)]),
            "--out", str(target),
            "--ffmpeg", str(ffmpeg_bin),
            *frame_args,
        ]
        if audio is not None:
            cmd += ["--audio", str(audio)]
        attempts = 2
        for attempt in range(1, attempts + 1):
            tracker.feed(chunk, "FRAMES 0")
            try:
                _stream_checked(
                    cmd, cwd=stage, env=env, timeout=flat_chunk_timeout(f1 - f0),
                    on_line=lambda line, _c=chunk: tracker.feed(_c, line),
                    registry=registry, registry_lock=registry_lock, abort=abort,
                )
                return
            except FlatRenderStall:
                if attempt >= attempts or (abort is not None and abort.is_set()):
                    raise
                print(f"[flat] chunk {chunk} stalled, retrying ({attempt}/{attempts - 1})", file=sys.stderr, flush=True)

    chunks = flat_parallel_chunks(total_frames)
    if chunks > 1:
        mid = total_frames // 2
        c1, c2 = stage / "chunk_0.mp4", stage / "chunk_1.mp4"
        registry: set = set()
        registry_lock = threading.Lock()
        abort = threading.Event()
        pool = ThreadPoolExecutor(max_workers=2)
        futs = [
            pool.submit(_render_range, 0, 0, mid, c1, audio=None,
                        registry=registry, registry_lock=registry_lock, abort=abort),
            pool.submit(_render_range, 1, mid, total_frames, c2, audio=None,
                        registry=registry, registry_lock=registry_lock, abort=abort),
        ]
        try:
            for fut in as_completed(futs):
                fut.result()
        except BaseException:
            # One chunk failed: stop the sibling immediately instead of waiting for it to finish.
            abort.set()
            with registry_lock:
                running_procs = list(registry)
            for proc in running_procs:
                _kill_tree(proc)
            raise
        finally:
            pool.shutdown(wait=True, cancel_futures=True)

        concat_txt = stage / "concat.txt"
        concat_txt.write_text(f"file '{c1.name}'\nfile '{c2.name}'\n", encoding="utf-8")
        video_only = stage / "video_only.mp4"
        _run_checked(
            [ffmpeg_bin, "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(concat_txt), "-c", "copy", str(video_only)],
            cwd=stage, env=env, timeout=120,
        )
        _run_checked(
            [
                ffmpeg_bin, "-y", "-v", "error", "-i", str(video_only), "-i", str(mix_wav),
                "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                "-af", "apad", "-shortest", "-movflags", "+faststart", str(out_mp4),
            ],
            cwd=stage, env=env, timeout=180,
        )
    else:
        _render_range(0, 0, total_frames, out_mp4, audio=mix_wav, full=True)

    print("PROGRESS 95", flush=True)
    meta = {
        "lanshu_engine": "flat_canvas_2d" if use_canvas_mode else "flat_stagekit",
        "storyboard_source": plan.get("source", "rule_flat_plan"),
        "resolution": "1920x1080",
        "aspect_ratio": "16:9",
        "fps": FPS,
        "shots": len(plan.get("shots") or []),
        "sfx_enabled": bool(sfx_wav and sfx_wav.is_file()),
        "bgm_enabled": enable_bgm,
        "duration": round(duration, 3),
    }
    (work / "flat-render.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    shutil.rmtree(stage, ignore_errors=True)
    return meta
