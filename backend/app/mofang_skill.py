"""Standalone 42-魔方排版 (mofang) Full-Body Backend Engine for WeChat Official Account.

Directly loads and executes the unmodified official 42-魔方排版 skill package under
`skills_upstream/42-mofang/`:
- All 50 official YAML themes + custom saved user YAML themes
- Official `scripts/extract_skeleton.py` & `scripts/extract_palette.py`
- Full 4-dimension feasibility self-assessment (green / yellow / red gate)
- All 5 palette modes (builtin 50 themes + recommendation, reference HTML extraction,
  image color extraction, 1-3 brand color derivation, natural-language style description)
- All 18 WeChat-safe inline HTML templates from `references/components.md` + `component-map.md`
- Dual generation strategies: standard 18-component template mode & AI component-by-component
  source replication mode
- Block/keyword local HTML revision and clean save to draft for WeChat draft-box pushing
"""
from __future__ import annotations

import base64
import colorsys
from collections import Counter
import html
import importlib.util
from io import BytesIO
import json
import logging
from pathlib import Path
import re
import sys
from typing import Any
from urllib.parse import urljoin

import httpx
from PIL import Image
import yaml

from .integrations.link_import import _is_safe_public_url

LOG = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[2]
MOFANG_SKILL_DIR = REPO_ROOT / "skills_upstream" / "42-mofang"
MOFANG_THEMES_DIR = MOFANG_SKILL_DIR / "themes"
MOFANG_SCRIPTS_DIR = MOFANG_SKILL_DIR / "scripts"
MOFANG_REFS_DIR = MOFANG_SKILL_DIR / "references"

PALETTE_KEYS: tuple[str, ...] = (
    "primary",
    "accent",
    "bg_main",
    "bg_outer",
    "text_main",
    "text_dark_bg",
    "card_bg",
    "quote_bg",
    "highlight_bg",
    "divider",
)

SAFE_COLOR_RE = re.compile(
    r"^(?:#[0-9a-fA-F]{3}|#[0-9a-fA-F]{6}|rgba?\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}(?:\s*,\s*(?:0|1|0?\.\d+))?\s*\)|transparent)$"
)

COMPONENT_CATALOG: list[dict[str, Any]] = [
    {"type": "section_heading", "num": 1, "label": "章节标题（编号方块+渐变线）"},
    {"type": "subheading", "num": 2, "label": "小节标题（左边框）"},
    {"type": "paragraph", "num": 3, "label": "正文段落"},
    {"type": "intro_card", "num": 5, "label": "引言/摘要卡片（深色底）"},
    {"type": "blockquote", "num": 6, "label": "引用框（浅色底+左边框）"},
    {"type": "info_box", "num": 7, "label": "信息框/要点框"},
    {"type": "two_column", "num": 8, "label": "对比双栏"},
    {"type": "steps_card", "num": 9, "label": "步骤卡片"},
    {"type": "numbered_list", "num": 10, "label": "带编号列表"},
    {"type": "accent_paragraph", "num": 11, "label": "左边框重点段落"},
    {"type": "centered_quote", "num": 12, "label": "居中金句"},
    {"type": "divider", "num": 13, "label": "分割线"},
    {"type": "bullet_list", "num": 14, "label": "无序列表（小圆环）"},
    {"type": "data_grid", "num": 15, "label": "数据卡片网格"},
    {"type": "info_grid", "num": 16, "label": "信息网格（标签+值）"},
    {"type": "verdict_card", "num": 17, "label": "结尾判断卡片（深色底）"},
    {"type": "qa_block", "num": 18, "label": "FAQ 问答块"},
    {"type": "image", "num": 0, "label": "图片（GIF/静态规范）"},
    {"type": "image_chart", "num": 0, "label": "图表/SVG（自动降级）"},
]
COMPONENT_LABEL_MAP: dict[str, str] = {c["type"]: c["label"] for c in COMPONENT_CATALOG}

DEFAULT_THEME_ID = "yuelu-zaowu"

# Official SKILL.md industry recommendation rules (lines 169-176)
INDUSTRY_THEME_RULES: list[tuple[str, tuple[str, ...], list[str], str]] = [
    (
        "保险/金融/商务",
        ("保险", "保单", "重疾", "医疗险", "养老", "年金", "增额", "理赔", "核保", "金融", "理财", "基金", "资产", "财税", "商务", "顾问", "规划"),
        ["elegant-gold", "minimal-navy", "focus-navy", "bold-navy"],
        "稳重、专业可信赖，适合深度科普与高客单咨询长文",
    ),
    (
        "科技/互联网/开发者",
        ("AI", "模型", "代码", "开发", "编程", "算法", "架构", "系统", "开源", "工具", "产品", "SaaS", "科技", "互联网"),
        ["cyber", "bytedance", "github-readme", "minimal-blue"],
        "科技感强、冷静理性，适合工具测评与技术分析",
    ),
    (
        "生活/情感/育儿",
        ("生活", "情感", "育儿", "孩子", "家庭", "父母", "婚姻", "成长", "日常", "治愈", "情绪", "亲子", "爸妈"),
        ["lavender-dream", "mint-fresh", "coffee-house", "sunset-amber"],
        "温暖亲切、阅读柔和，适合故事分享与生活感悟",
    ),
    (
        "设计/创意/艺术",
        ("设计", "美学", "排版", "摄影", "创意", "艺术", "视觉", "品牌", "极简", "建筑", "展览"),
        ["bauhaus-primary", "apple", "ink-minimal", "yuelu-zaowu"],
        "克制有格调、杂志感突出",
    ),
    (
        "健康/运动/户外",
        ("健康", "体检", "运动", "健身", "减脂", "跑步", "饮食", "养生", "睡眠", "户外", "营养"),
        ["sports", "mint-fresh", "focus-green", "minimal-green"],
        "清新有活力、自然舒展",
    ),
    (
        "新闻/观点/深度",
        ("观点", "深度", "报告", "政策", "趋势", "复盘", "避坑", "真相", "行业", "观察", "分析"),
        ["nyt-classic", "sspai-red", "chinese", "default"],
        "严肃权威、重点层次分明",
    ),
]

_SKELETON_MOD: Any = None
_PALETTE_MOD: Any = None


def _ensure_requests_shim() -> None:
    """Provide a minimal `requests` shim backed by httpx when requests is not installed in venv."""
    if "requests" in sys.modules:
        return
    try:
        __import__("requests")
        return
    except ImportError:
        pass
    import types

    shim = types.ModuleType("requests")

    def _shim_get(url: str, headers: dict[str, str] | None = None, timeout: float = 20.0, **kwargs: Any):
        return httpx.get(url, headers=headers, timeout=timeout, follow_redirects=True)

    shim.get = _shim_get  # type: ignore[attr-defined]
    sys.modules["requests"] = shim


def _load_upstream_script(name: str) -> Any:
    global _SKELETON_MOD, _PALETTE_MOD
    if name == "extract_skeleton" and _SKELETON_MOD is not None:
        return _SKELETON_MOD
    if name == "extract_palette" and _PALETTE_MOD is not None:
        return _PALETTE_MOD
    path = MOFANG_SCRIPTS_DIR / f"{name}.py"
    if not path.is_file():
        raise RuntimeError(f"42-魔方完全体脚本缺失: {path}")
    _ensure_requests_shim()
    spec = importlib.util.spec_from_file_location(f"mofang_upstream_{name}", str(path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载 42-魔方脚本: {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if name == "extract_skeleton":
        _SKELETON_MOD = mod
    elif name == "extract_palette":
        _PALETTE_MOD = mod
    return mod


def _hex_to_rgb(hex_str: str) -> tuple[int, int, int]:
    h = str(hex_str or "").strip().lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if len(h) != 6:
        raise ValueError(f"Invalid hex color: {hex_str}")
    return int(h[:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _rgb_to_hex(r: int, g: int, b: int) -> str:
    return f"#{max(0, min(255, int(r))):02x}{max(0, min(255, int(g))):02x}{max(0, min(255, int(b))):02x}"


def _brightness(rgb: tuple[int, int, int]) -> float:
    return (rgb[0] * 299 + rgb[1] * 587 + rgb[2] * 114) / 1000.0


def _saturation(rgb: tuple[int, int, int]) -> float:
    return colorsys.rgb_to_hls(rgb[0] / 255.0, rgb[1] / 255.0, rgb[2] / 255.0)[2]


def _safe_color(val: Any, fallback: str) -> str:
    s = str(val or "").strip()
    if s and SAFE_COLOR_RE.match(s):
        return s
    return fallback


def complete_palette(raw: dict[str, Any] | None) -> dict[str, str]:
    """Ensure a 10-token palette is complete and safe, deriving missing optional keys per _template.yaml."""
    src = raw if isinstance(raw, dict) else {}
    primary = _safe_color(src.get("primary"), "#b8623a")
    text_main = _safe_color(src.get("text_main"), "#3e3830")
    bg_main = _safe_color(src.get("bg_main"), "#f4efe6")

    derived = derive_palette_from_brand(primary, text_hex=text_main, bg_hex=bg_main)
    out: dict[str, str] = {}
    for key in PALETTE_KEYS:
        out[key] = _safe_color(src.get(key), derived[key])
    return out


def derive_palette_from_brand(
    primary_hex: str,
    *,
    text_hex: str | None = None,
    bg_hex: str | None = None,
) -> dict[str, str]:
    """Derive a full 10-token palette using official scripts/extract_palette.py --derive + quote_bg/divider."""
    p_clean = _safe_color(primary_hex, "#b8623a")
    if not p_clean.startswith("#"):
        p_clean = "#b8623a"
    t_clean = _safe_color(text_hex, "") if text_hex else None
    if t_clean and not t_clean.startswith("#"):
        t_clean = None
    b_clean = _safe_color(bg_hex, "") if bg_hex else None
    if b_clean and not b_clean.startswith("#"):
        b_clean = None

    mod = _load_upstream_script("extract_palette")
    base = dict(mod.derive_from_primary(p_clean, t_clean, b_clean))
    pr = _hex_to_rgb(p_clean)
    h, l, s = colorsys.rgb_to_hls(pr[0] / 255.0, pr[1] / 255.0, pr[2] / 255.0)
    # Derive divider = lighter tint of accent/primary per _template.yaml
    div_rgb = colorsys.hls_to_rgb(h, min(0.86, max(0.72, l + 0.30)), min(0.35, s * 0.65))
    divider = _rgb_to_hex(int(div_rgb[0] * 255), int(div_rgb[1] * 255), int(div_rgb[2] * 255))
    # Derive quote_bg = dark card background (per _template.yaml: default = text_main)
    quote_bg = base.get("text_main") or "#2e2820"
    base["quote_bg"] = quote_bg
    base["divider"] = divider
    return {k: str(base.get(k) or "") for k in PALETTE_KEYS}


def _theme_group_for_id(theme_id: str, custom: bool = False) -> str:
    if custom:
        return "自定义保存"
    if theme_id.startswith("minimal-"):
        return "简约系列"
    if theme_id.startswith("focus-"):
        return "聚焦系列"
    if theme_id.startswith("elegant-"):
        return "雅致系列"
    if theme_id.startswith("bold-"):
        return "醒目系列"
    return "特色主题"


def _parse_theme_yaml(path: Path, *, custom: bool = False) -> dict[str, Any] | None:
    try:
        raw_text = path.read_text(encoding="utf-8")
        # Tolerate known upstream typo where 4 official YAML files have stray "" inside rgba(...)
        sanitized_yaml = re.sub(r'(rgba\([^"\n]*?)""([^"\n]*?\))', r'\1\2', raw_text)
        data = yaml.safe_load(sanitized_yaml)
    except Exception as exc:
        LOG.warning("Failed to parse mofang theme YAML %s: %s", path, exc)
        return None
    if not isinstance(data, dict):
        return None
    tid = str(data.get("name") or path.stem).strip()
    if not tid or tid.startswith("_"):
        return None
    display = str(data.get("display") or tid).strip().strip('"').strip("'")
    pal_raw = data.get("palette") if isinstance(data.get("palette"), dict) else {}
    palette = complete_palette(pal_raw)
    # Extract leading comment lines as description if present
    notes = [
        line.lstrip("#").strip()
        for line in raw_text.splitlines()[:4]
        if line.strip().startswith("#")
    ]
    desc = " · ".join(n for n in notes if n and n != display)[:80] or display
    return {
        "id": tid,
        "name": display,
        "group": _theme_group_for_id(tid, custom=custom),
        "description": desc,
        "custom": custom,
        "palette": palette,
    }


def list_official_and_custom_themes(data_dir: Path | None = None) -> list[dict[str, Any]]:
    """Load ALL 50 official YAML themes from skills_upstream/42-mofang/themes/ plus saved custom themes."""
    themes: list[dict[str, Any]] = []
    seen: set[str] = set()
    if MOFANG_THEMES_DIR.is_dir():
        for path in sorted(MOFANG_THEMES_DIR.glob("*.yaml")):
            if path.name.startswith("_"):
                continue
            item = _parse_theme_yaml(path, custom=False)
            if item and item["id"] not in seen:
                themes.append(item)
                seen.add(item["id"])

    if data_dir is not None:
        custom_dir = Path(data_dir) / "mofang_themes"
        if custom_dir.is_dir():
            for path in sorted(custom_dir.glob("*.yaml")):
                item = _parse_theme_yaml(path, custom=True)
                if item:
                    if item["id"] in seen:
                        themes = [t for t in themes if t["id"] != item["id"]]
                    themes.insert(0, item)
                    seen.add(item["id"])
    return themes


def get_theme_by_id(theme_id: str, data_dir: Path | None = None) -> dict[str, Any]:
    themes = list_official_and_custom_themes(data_dir)
    by_id = {t["id"]: t for t in themes}
    if theme_id in by_id:
        return by_id[theme_id]
    if DEFAULT_THEME_ID in by_id:
        return by_id[DEFAULT_THEME_ID]
    if themes:
        return themes[0]
    return {
        "id": DEFAULT_THEME_ID,
        "name": "月鹿造物专属风格",
        "group": "特色主题",
        "description": "莫兰迪绿灰+橘棕+米白",
        "custom": False,
        "palette": complete_palette(None),
    }


def recommend_themes_for_content(
    title: str,
    body: str,
    *,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """Recommend top 3 official themes based on SKILL.md Step 4 Option 1 industry table."""
    corpus = f"{title or ''}\n{(body or '')[:2500]}"
    best_domain = "保险/金融/商务"
    best_hits = -1
    best_ids = ["elegant-gold", "minimal-navy", "focus-navy"]
    best_reason = "稳重、专业可信赖，适合深度科普与高客单咨询长文"

    for domain, keywords, cand_ids, reason in INDUSTRY_THEME_RULES:
        hits = sum(corpus.lower().count(kw.lower()) for kw in keywords)
        if hits > best_hits:
            best_hits = hits
            best_domain = domain
            best_ids = cand_ids
            best_reason = reason

    if best_hits <= 0:
        best_domain = "综合深度内容"
        best_ids = ["yuelu-zaowu", "elegant-gold", "minimal-navy"]
        best_reason = "阅读舒适度高、重点层次清晰，适配多数公众号长文"

    all_themes = {t["id"]: t for t in list_official_and_custom_themes(data_dir)}
    recs: list[dict[str, Any]] = []
    for tid in best_ids:
        t = all_themes.get(tid)
        if t and len(recs) < 3:
            recs.append({
                "id": t["id"],
                "name": t["name"],
                "reason": best_reason,
                "palette": t["palette"],
            })
    return {"domain": best_domain, "recommendations": recs}


def save_custom_theme(
    data_dir: Path,
    *,
    name: str,
    display: str,
    palette: dict[str, Any],
) -> dict[str, Any]:
    """Save a user-customized palette as an official-format YAML file in data_dir/mofang_themes/."""
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(name or "").strip()).strip("-_").lower()[:40]
    if not slug:
        slug = f"custom-{abs(hash(display or str(palette))) % 100000}"
    if slug.startswith("_"):
        slug = f"custom-{slug.lstrip('_')}"
    clean_display = (str(display or "").strip() or slug)[:60]
    clean_pal = complete_palette(palette)

    custom_dir = Path(data_dir) / "mofang_themes"
    custom_dir.mkdir(parents=True, exist_ok=True)
    target = custom_dir / f"{slug}.yaml"
    doc = {
        "name": slug,
        "display": clean_display,
        "palette": clean_pal,
    }
    header = f"# 自定义魔方主题：{clean_display}\n"
    target.write_text(
        header + yaml.safe_dump(doc, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return {
        "id": slug,
        "name": clean_display,
        "group": "自定义保存",
        "description": clean_display,
        "custom": True,
        "palette": clean_pal,
        "file_path": str(target),
    }


def extract_palette_from_image_bytes(image_bytes: bytes) -> dict[str, Any]:
    """Option 3 (图片抽色): extract 3-5 dominant colors from an uploaded image & derive complete 10-token palette."""
    if not image_bytes or len(image_bytes) > 15 * 1024 * 1024:
        raise ValueError("请上传 15MB 以内的有效图片（PNG / JPG / WEBP）")
    try:
        with Image.open(BytesIO(image_bytes)) as img:
            rgb_img = img.convert("RGB")
            rgb_img.thumbnail((240, 240))
            quant = rgb_img.quantize(colors=10, method=Image.Quantize.MEDIANCUT)
            pal_raw = quant.getpalette() or []
            counts = quant.getcolors() or []
    except Exception as exc:
        raise ValueError(f"图片解析失败，请确认文件格式正确：{exc}") from None

    swatches: list[tuple[tuple[int, int, int], int]] = []
    for cnt, idx in sorted(counts, key=lambda x: -x[0]):
        base = idx * 3
        if base + 2 < len(pal_raw):
            swatches.append(((pal_raw[base], pal_raw[base + 1], pal_raw[base + 2]), cnt))

    if not swatches:
        raise ValueError("未能从图片中提取有效色彩")

    # Pick most expressive chromatic color as primary
    primary_rgb = max(
        swatches,
        key=lambda item: (
            _saturation(item[0]) * (1.0 if 45 <= _brightness(item[0]) <= 215 else 0.45),
            item[1],
        ),
    )[0]
    primary_hex = _rgb_to_hex(*primary_rgb)

    # Pick secondary chromatic color with different hue if available
    p_hue = colorsys.rgb_to_hls(primary_rgb[0] / 255.0, primary_rgb[1] / 255.0, primary_rgb[2] / 255.0)[0]
    accent_hex = ""
    for rgb, _ in swatches:
        if _rgb_to_hex(*rgb) == primary_hex:
            continue
        if _saturation(rgb) >= 0.20 and 45 <= _brightness(rgb) <= 220:
            hue = colorsys.rgb_to_hls(rgb[0] / 255.0, rgb[1] / 255.0, rgb[2] / 255.0)[0]
            if min(abs(hue - p_hue), 1.0 - abs(hue - p_hue)) > 0.05:
                accent_hex = _rgb_to_hex(*rgb)
                break

    # Pick clean light background & dark text for readable mobile typography
    light_rgb = next((rgb for rgb, _ in swatches if _brightness(rgb) >= 232 and _saturation(rgb) <= 0.25), None)
    dark_rgb = next((rgb for rgb, _ in swatches if _brightness(rgb) <= 78), None)
    bg_hex = _rgb_to_hex(*light_rgb) if light_rgb else "#f8f6f2"
    text_hex = _rgb_to_hex(*dark_rgb) if dark_rgb else "#2e2820"

    palette = derive_palette_from_brand(primary_hex, text_hex=text_hex, bg_hex=bg_hex)
    if accent_hex:
        palette["accent"] = accent_hex
    extracted_swatches = [_rgb_to_hex(*rgb) for rgb, _ in swatches[:6]]
    return {
        "palette": palette,
        "swatches": extracted_swatches,
        "source": "image_extract",
    }


_STYLE_DESC_PRESETS: list[tuple[tuple[str, ...], str, str, str, str]] = [
    (("黑白", "性冷淡", "极简", "灰", "高级灰", "素雅"), "极简黑白灰", "#262626", "#222222", "#fafafa"),
    (("粉", "少女", "温柔", "甜", "樱花", "蜜桃"), "温柔蜜桃粉", "#d96c8a", "#3d2c33", "#fdf7f8"),
    (("莫兰迪", "绿灰", "温暖", "杂志", "复古", "咖啡", "大地", "焦糖"), "复古暖棕杂志", "#b8623a", "#3e3830", "#f4efe6"),
    (("金", "奢华", "高端", "金融", "保险", "稳重", "商务"), "商务古铜金", "#b68944", "#2c2823", "#fbf9f5"),
    (("深蓝", "海蓝", "科技", "专业", "理性", "冷静", "蓝"), "理性深海蓝", "#1f4f8a", "#1f2937", "#f8fafc"),
    (("绿", "森林", "薄荷", "清新", "自然", "养生", "健康"), "森系翡翠绿", "#226448", "#22312a", "#f5f9f6"),
    (("红", "国潮", "中国", "喜庆", "醒目", "朱红", "少数派"), "朱红焦点风", "#c93b2b", "#2c2423", "#fdfaf7"),
    (("紫", "薰衣草", "优雅", "梦幻", "浪漫"), "优雅薰衣草紫", "#7c5cbf", "#2d263b", "#f9f7fc"),
    (("赛博", "霓虹", "暗黑", "酷", "未来"), "赛博深青风", "#0891b2", "#1e293b", "#f4f8fb"),
    (("橙", "活力", "日落", "琥珀", "阳光", "暖阳"), "日落暖阳橙", "#d96b27", "#36281f", "#fdf8f3"),
]


def palette_from_description(app: Any, description: str) -> dict[str, Any]:
    """Option 5 (描述风格): generate 2 candidate palettes from natural-language description (LLM + rule fallback)."""
    desc = str(description or "").strip()
    if not desc:
        raise ValueError("请输入风格描述，例如「性冷淡黑白灰」「温暖杂志焦糖棕」「专业保险深蓝金」")

    candidates: list[dict[str, Any]] = []
    # Try LLM first if configured
    try:
        from .video_director import _call_director_llm, _extract_json_object

        raw = _call_director_llm(
            app,
            system_prompt=(
                "你是微信公众号视觉配色专家。根据用户的中文风格描述，给出 2 套高可读性的公众号配色候选。"
                "正文背景必须是浅色高可读底色（亮度高），正文字色必须是深色高对比文字。"
                "严格输出 JSON：{\"candidates\": [{\"name\": \"风格名\", \"reason\": \"一句话理由\", "
                "\"primary\": \"#rrggbb\", \"accent\": \"#rrggbb\", \"text_main\": \"#rrggbb\", \"bg_main\": \"#rrggbb\"}]}"
            ),
            user_payload=f"用户风格描述：{desc}",
            max_tokens=600,
            temperature=0.4,
            timeout=30,
        )
        parsed = _extract_json_object(raw or "") if raw else None
        if parsed and isinstance(parsed.get("candidates"), list):
            for item in parsed["candidates"][:3]:
                if not isinstance(item, dict):
                    continue
                p_hex = _safe_color(item.get("primary"), "")
                if not p_hex.startswith("#"):
                    continue
                t_hex = _safe_color(item.get("text_main"), "#2e2820")
                b_hex = _safe_color(item.get("bg_main"), "#f9f8f6")
                pal = derive_palette_from_brand(p_hex, text_hex=t_hex, bg_hex=b_hex)
                a_hex = _safe_color(item.get("accent"), "")
                if a_hex.startswith("#"):
                    pal["accent"] = a_hex
                candidates.append({
                    "name": str(item.get("name") or desc[:16]).strip(),
                    "reason": str(item.get("reason") or f"契合「{desc[:24]}」氛围").strip(),
                    "palette": pal,
                })
    except Exception as exc:
        LOG.info("Mofang description palette LLM fallback: %s", exc)

    if not candidates:
        scored: list[tuple[int, tuple[tuple[str, ...], str, str, str, str]]] = []
        for entry in _STYLE_DESC_PRESETS:
            hits = sum(1 for kw in entry[0] if kw in desc)
            if hits > 0:
                scored.append((hits, entry))
        scored.sort(key=lambda x: -x[0])
        chosen = [e for _, e in scored[:2]] or [_STYLE_DESC_PRESETS[2], _STYLE_DESC_PRESETS[3]]
        for _, label, primary, text_main, bg_main in chosen:
            candidates.append({
                "name": label,
                "reason": f"按「{desc[:28]}」自动匹配的公众号高对比色板",
                "palette": derive_palette_from_brand(primary, text_hex=text_main, bg_hex=bg_main),
            })

    return {"description": desc, "candidates": candidates}


def fetch_reference_html_safe(url: str) -> tuple[str, str]:
    """SSRF-safe public URL fetch with WeChat anti-bot detection."""
    current = (url or "").strip()
    if not current:
        raise ValueError("请输入参考文章 URL 或直接粘贴 HTML 源码")
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    with httpx.Client(timeout=15.0, follow_redirects=False, trust_env=False) as client:
        for _ in range(3):
            if not _is_safe_public_url(current, resolve_dns=True):
                raise ValueError("仅允许解析公网 http/https 文章链接，已拒绝内网或无效地址")
            resp = client.get(current, headers=headers)
            if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("location"):
                current = urljoin(current, resp.headers["location"])
                continue
            resp.raise_for_status()
            text = resp.text[:1_500_000]
            if any(marker in text for marker in ("环境异常", "完成验证后即可继续访问", "请在微信客户端打开链接")):
                return (
                    "",
                    "抓取触发微信安全验证（环境异常），请在浏览器打开参考文章后保存网页源码或从 135 编辑器复制 HTML 粘贴到下方源码框解析。",
                )
            return text, ""
    raise ValueError("文章链接重定向次数过多")


def _extract_html_title(full_html: str) -> str:
    for pat in (
        r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']',
        r'<h1[^>]*id=["\']activity-name["\'][^>]*>([\s\S]*?)</h1>',
        r"<title[^>]*>([\s\S]*?)</title>",
    ):
        m = re.search(pat, full_html, re.IGNORECASE)
        if m:
            txt = re.sub(r"<[^>]+>", "", html.unescape(m.group(1))).strip()
            if txt:
                return txt[:120]
    return ""


def analyze_reference_with_mofang(
    *,
    url: str = "",
    html_source: str = "",
) -> dict[str, Any]:
    """Run official scripts/extract_skeleton.py + scripts/extract_palette.py + 4-dimension feasibility gate."""
    raw_html = (html_source or "").strip()
    notice = ""
    if not raw_html:
        raw_html, notice = fetch_reference_html_safe(url)
    if not raw_html:
        return {
            "ok": False,
            "title": "",
            "skeleton": [],
            "extracted_palette": complete_palette(None),
            "reference_body_html": "",
            "feasibility": {
                "similarity_pct": 0,
                "level": "red",
                "component_types": 0,
                "component_total": 0,
                "svg_count": 0,
                "major_colors": 0,
                "dimensions": {"variety": 1, "consistency": 1, "svg_safety": 1, "color_discipline": 1},
                "risks": [notice or "未获取到参考文章正文"],
                "recommendation": notice or "请手动保存参考文章网页源码为 HTML 后粘贴解析，或跳过参考文章直接使用 50 套内置主题。",
            },
            "notice": notice,
        }

    skel_mod = _load_upstream_script("extract_skeleton")
    pal_mod = _load_upstream_script("extract_palette")

    title = _extract_html_title(raw_html)
    body_html = skel_mod.extract_body(raw_html)
    raw_skeleton = skel_mod.extract_skeleton(body_html, max_components=60)
    skeleton: list[dict[str, Any]] = [
        {
            "index": idx,
            "type": item["type"],
            "label": COMPONENT_LABEL_MAP.get(item["type"], item["type"]),
            "preview": item.get("preview") or "",
        }
        for idx, item in enumerate(raw_skeleton, 1)
    ]

    # Official extract_palette.py color extraction
    counter = pal_mod.collect_colors(body_html)
    raw_pal = pal_mod.classify_palette(counter)
    extracted_palette = complete_palette(raw_pal)

    # Official SKILL.md 4-dimension feasibility self-assessment
    non_para_types = {it["type"] for it in skeleton if it["type"] not in ("paragraph", "image")}
    variety_count = len(non_para_types)
    if variety_count <= 2:
        dim_variety = 5
    elif variety_count <= 5:
        dim_variety = 4
    elif variety_count <= 8:
        dim_variety = 3
    else:
        dim_variety = 2

    svg_count = len(re.findall(r"<svg\b", body_html, re.IGNORECASE))
    has_foreign = bool(re.search(r"foreignobject|<filter\b", body_html, re.IGNORECASE))
    has_hscroll = bool(re.search(r"overflow-x:\s*(?:auto|scroll)", body_html, re.IGNORECASE))
    flex_count = len(re.findall(r"display:\s*flex", body_html, re.IGNORECASE))
    if svg_count >= 8 or has_foreign or has_hscroll or flex_count >= 12:
        dim_svg = 1
    elif svg_count >= 3 or flex_count >= 5:
        dim_svg = 3
    else:
        dim_svg = 5

    # Major chromatic color buckets
    color_buckets: Counter[tuple[int, int, int]] = Counter()
    for rgb, cnt in counter.items():
        if _saturation(rgb) > 0.25 and 40 < _brightness(rgb) < 225:
            color_buckets[(rgb[0] // 28, rgb[1] // 28, rgb[2] // 28)] += cnt
    major_colors = len([k for k, v in color_buckets.items() if v >= 2]) or len(color_buckets)
    if major_colors <= 3:
        dim_colors = 5
    elif major_colors <= 6:
        dim_colors = 3
    else:
        dim_colors = 2

    # Style consistency check (also detect coarse script classification per SKILL.md failure mode)
    type_counts = Counter(it["type"] for it in skeleton)
    dominant_non_para = max((cnt for tp, cnt in type_counts.items() if tp not in ("paragraph", "image")), default=0)
    non_para_total = sum(cnt for tp, cnt in type_counts.items() if tp not in ("paragraph", "image"))
    coarse_recognition = non_para_total >= 5 and dominant_non_para / max(1, non_para_total) >= 0.85

    if dim_svg == 1 and (major_colors >= 4 or flex_count >= 12):
        dim_consistency = 1
    elif variety_count >= 7 or major_colors >= 6 or coarse_recognition:
        dim_consistency = 3
    else:
        dim_consistency = 5

    avg_score = (dim_variety + dim_consistency + dim_svg + dim_colors) / 4.0
    similarity_pct = int(round(avg_score * 20)) if skeleton else 0
    if dim_svg == 1:
        similarity_pct = min(similarity_pct, 36)

    risks: list[str] = []
    if svg_count >= 3:
        risks.append(f"原文章含 {svg_count} 处 SVG 元素，微信会清除滤镜/foreignObject/外链，生成时将自动降级为正文段落或图片占位")
    if has_hscroll:
        risks.append("原文章含横向滑动容器，已标记为高复杂度风险，建议降级为纵向卡片或更换参考文章")
    if flex_count >= 5:
        risks.append(f"原文章含 {flex_count} 处复杂 Flex 布局，微信编辑器稳定性有限，建议用标准 Table 组件模板替代")
    if major_colors > 4:
        risks.append(f"原文章主色系较多（约 {major_colors} 种），建议在配色步选用内置 50 套主题或品牌色收口")
    if coarse_recognition:
        risks.append("脚本识别粒度偏粗（多数组件归为同一类型），建议在下方骨架清单手动微调组件类型，或启用「高还原度逐组件 AI 复刻」")
    if len(skeleton) > 30:
        risks.append(f"抽取到 {len(skeleton)} 个组件（偏长），建议删减后半段仅保留前 15–25 个核心节奏组件")
    if not skeleton:
        risks.append("未识别到有效正文骨架，可能触发了微信访问验证，请粘贴完整 HTML 源码重试")

    if similarity_pct >= 70 and skeleton:
        level = "green"
        recommendation = "🟢 值得做：结构规整、样式统一，可直接确认骨架进入配色与生成。"
    elif similarity_pct >= 40 and skeleton:
        level = "yellow"
        recommendation = "🟡 可做但有折扣：建议二选一——① 继续照排并接受部分复杂样式降级；② 跳过参考骨架，改用内置 50 套主题默认排版（简洁稳定）。"
    else:
        level = "red"
        recommendation = "🔴 强烈建议换一篇参考文章：当前属于 SVG 密集或深度定制型文章，强复刻耗时且还原度偏低；建议换结构规整的文章或直接选用内置主题。"

    return {
        "ok": bool(skeleton),
        "title": title,
        "skeleton": skeleton,
        "extracted_palette": extracted_palette,
        "reference_body_html": body_html[:40000],
        "feasibility": {
            "similarity_pct": similarity_pct,
            "level": level,
            "component_types": variety_count,
            "component_total": len(skeleton),
            "svg_count": svg_count,
            "major_colors": major_colors,
            "coarse_recognition": coarse_recognition,
            "dimensions": {
                "variety": dim_variety,
                "consistency": dim_consistency,
                "svg_safety": dim_svg,
                "color_discipline": dim_colors,
            },
            "risks": risks,
            "recommendation": recommendation,
        },
        "notice": notice,
    }


# ---------------------------------------------------------------------------
# Official 42-Mofang 18-component HTML renderer (from references/components.md)
# Zero Baoyu CJK preprocessing mixed in!
# ---------------------------------------------------------------------------

def _inline_mofang_emphasis(text: str, pal: dict[str, str], *, on_dark: bool = False) -> str:
    """Apply official components.md #4 inline emphasis: ==highlight==, **bold-primary**, __underline__."""
    esc = html.escape(str(text or ""))
    if on_dark:
        esc = re.sub(
            r"\*\*([^*\n]{1,120})\*\*",
            lambda m: f'<strong style="color: {pal["accent"]}; font-weight: 600;">{m.group(1)}</strong>',
            esc,
        )
        esc = re.sub(
            r"==([^=\n]{1,100})==",
            lambda m: f'<strong style="color: {pal["accent"]}; font-weight: 600;">{m.group(1)}</strong>',
            esc,
        )
        return esc
    esc = re.sub(
        r"==([^=\n]{1,100})==",
        lambda m: f'<span style="background-color: {pal["highlight_bg"]}; padding: 1px 4px;">{m.group(1)}</span>',
        esc,
    )
    esc = re.sub(
        r"\*\*([^*\n]{1,120})\*\*",
        lambda m: f'<strong style="color: {pal["primary"]}; font-weight: 600;">{m.group(1)}</strong>',
        esc,
    )
    esc = re.sub(
        r"__([^_\n]{1,120})__",
        lambda m: f'<span style="border-bottom: 2px solid {pal["accent"]};">{m.group(1)}</span>',
        esc,
    )
    return esc


def _parse_user_markdown_units(body: str) -> list[dict[str, Any]]:
    """Parse user's Markdown / plain copy into semantic units for the 18 official Mofang components."""
    lines = (body or "").splitlines()
    units: list[dict[str, Any]] = []
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i].strip()
        if not line:
            i += 1
            continue
        if re.match(r"^[-_*]{3,}$", line):
            units.append({"type": "divider"})
            i += 1
            continue

        # Markdown table -> two_column (2 cols) or data_grid (3-4 cols)
        if line.startswith("|") and line.endswith("|") and i + 1 < n and re.match(r"^\|[\s:|\-]+\|$", lines[i + 1].strip()):
            headers = [c.strip() for c in line.strip("|").split("|")]
            i += 2
            rows: list[list[str]] = []
            while i < n and lines[i].strip().startswith("|") and lines[i].strip().endswith("|"):
                rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
                i += 1
            if len(headers) == 2 and rows:
                units.append({"type": "two_column", "headers": headers, "rows": rows})
            elif len(headers) >= 3 and rows:
                units.append({"type": "data_grid", "headers": headers, "rows": rows})
            else:
                units.append({"type": "paragraph", "text": " | ".join(headers)})
            continue

        # Headings
        if line.startswith("### "):
            units.append({"type": "subheading", "text": line[4:].strip()})
            i += 1
            continue
        if line.startswith("## "):
            units.append({"type": "section_heading", "text": line[3:].strip()})
            i += 1
            continue
        if line.startswith("# "):
            units.append({"type": "section_heading", "text": line[2:].strip()})
            i += 1
            continue
        if re.match(r"^(?:[一二三四五六七八九十]+[、.．]|0?[1-9][、.．]\s*[^\d])", line) and len(line) <= 32 and not re.match(r"^\d+[\.、]\s+", line):
            clean_h = re.sub(r"^(?:[一二三四五六七八九十]+|0?[1-9])[、.．]\s*", "", line).strip()
            units.append({"type": "section_heading", "text": clean_h or line})
            i += 1
            continue

        # Explicit tags
        m_tag = re.match(r"^(?:【(导语|摘要|引言|要点|核心要点|提示|金句|结论|总结|判断)】[:：]?|(导语|摘要|引言|要点|核心要点|提示|金句|结论|总结|判断)[:：])\s*(.*)$", line)
        if m_tag:
            tag = m_tag.group(1) or m_tag.group(2)
            rest = (m_tag.group(3) or "").strip()
            collected = [rest] if rest else []
            i += 1
            while i < n and lines[i].strip() and not re.match(r"^(?:#{1,3}\s|【|---|[-*•]\s|\d+[\.、]\s)", lines[i].strip()):
                collected.append(lines[i].strip())
                i += 1
            joined = " ".join(collected).strip()
            if tag in ("导语", "摘要", "引言"):
                units.append({"type": "intro_card", "text": joined})
            elif tag == "金句":
                units.append({"type": "centered_quote", "text": joined})
            elif tag in ("结论", "总结", "判断"):
                units.append({"type": "verdict_card", "text": joined})
            else:
                units.append({"type": "info_box", "title": tag, "items": collected or [joined]})
            continue

        # Steps card: 第X步 / Step X
        if re.match(r"^(?:第[一二三四五六七八九十\d]+步|Step\s*\d+)[:：]?\s*", line, re.IGNORECASE):
            steps: list[tuple[str, str]] = []
            while i < n:
                ms = re.match(r"^(第[一二三四五六七八九十\d]+步|Step\s*\d+)[:：]?\s*(.*)$", lines[i].strip(), re.IGNORECASE)
                if not ms:
                    break
                steps.append((ms.group(1), ms.group(2).strip()))
                i += 1
            if len(steps) >= 2:
                units.append({"type": "steps_card", "steps": steps})
            else:
                units.append({"type": "subheading", "text": f"{steps[0][0]} {steps[0][1]}".strip()})
            continue

        # Q&A block
        mq = re.match(r"^(?:Q|问)\s*[:：]\s*(.+)$", line, re.IGNORECASE)
        if mq and i + 1 < n:
            ma = re.match(r"^(?:A|答)\s*[:：]\s*(.+)$", lines[i + 1].strip(), re.IGNORECASE)
            if ma:
                units.append({"type": "qa_block", "question": mq.group(1).strip(), "answer": ma.group(1).strip()})
                i += 2
                continue

        # Blockquote
        if line.startswith("> "):
            q_lines: list[str] = []
            while i < n and lines[i].strip().startswith("> "):
                q_lines.append(lines[i].strip()[2:].strip())
                i += 1
            joined_q = " ".join(q_lines)
            if not units and len(joined_q) >= 24:
                units.append({"type": "intro_card", "text": joined_q})
            else:
                units.append({"type": "blockquote", "text": joined_q})
            continue

        # Numbered list
        if re.match(r"^\d+[\.、]\s+", line):
            items: list[tuple[str, str]] = []
            while i < n and re.match(r"^\d+[\.、]\s+", lines[i].strip()):
                cur = re.sub(r"^\d+[\.、]\s+", "", lines[i].strip())
                if "：" in cur and len(cur.split("：", 1)[0]) <= 18:
                    k, v = cur.split("：", 1)
                    items.append((k.strip(), v.strip()))
                else:
                    items.append((cur, ""))
                i += 1
            units.append({"type": "numbered_list", "items": items})
            continue

        # Bullet list
        if re.match(r"^[-*•·]\s+", line):
            b_items: list[str] = []
            while i < n and re.match(r"^[-*•·]\s+", lines[i].strip()):
                b_items.append(re.sub(r"^[-*•·]\s+", "", lines[i].strip()))
                i += 1
            units.append({"type": "bullet_list", "items": b_items})
            continue

        # Key: value info_grid
        mkv = re.match(r"^([^：:]{2,10})[:：]\s*(.{3,})$", line)
        if mkv and not line.startswith(("http://", "https://")):
            kv_rows: list[tuple[str, str]] = []
            j = i
            while j < n:
                cur = lines[j].strip()
                m2 = re.match(r"^([^：:]{2,10})[:：]\s*(.{2,})$", cur)
                if not m2 or cur.startswith(("http://", "https://")):
                    break
                kv_rows.append((m2.group(1).strip(), m2.group(2).strip()))
                j += 1
            if len(kv_rows) >= 2:
                units.append({"type": "info_grid", "rows": kv_rows})
                i = j
                continue

        # Image Markdown ![alt](src)
        m_img = re.match(r"^!\[([^\]]*)\]\(([^)]+)\)$", line)
        if m_img:
            units.append({"type": "image", "alt": m_img.group(1), "src": m_img.group(2)})
            i += 1
            continue

        # Default paragraph
        units.append({"type": "paragraph", "text": line})
        i += 1

    # Promote opening paragraph to intro_card if no intro_card exists and article has >= 4 units
    if len(units) >= 4 and units[0]["type"] == "paragraph" and not any(u["type"] == "intro_card" for u in units):
        units[0] = {"type": "intro_card", "text": units[0]["text"]}
    # Promote closing short summary paragraph to verdict_card if article has >= 5 units
    if len(units) >= 5 and units[-1]["type"] == "paragraph" and len(units[-1]["text"]) <= 160 and not any(u["type"] == "verdict_card" for u in units):
        units[-1] = {"type": "verdict_card", "text": units[-1]["text"]}
    return units


def _align_units_to_skeleton(
    units: list[dict[str, Any]],
    skeleton: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Map user's parsed units onto confirmed reference skeleton rhythm per references/component-map.md."""
    if not skeleton:
        return units

    # Degradation rule 1: collapse >2 consecutive identical non-paragraph components in skeleton
    clean_skel: list[str] = []
    for item in skeleton:
        tp = str(item.get("type") or "paragraph").strip()
        if tp == "image_chart":
            tp = "paragraph"
        if tp != "paragraph" and len(clean_skel) >= 1 and clean_skel[-1] == tp:
            continue
        clean_skel.append(tp)

    # Extract user text pool and structural units
    out: list[dict[str, Any]] = []
    unit_idx = 0
    for sk_type in clean_skel:
        if unit_idx >= len(units):
            break
        cur = units[unit_idx]
        if sk_type == "divider":
            out.append({"type": "divider"})
            continue
        if sk_type == "image":
            if cur["type"] == "image":
                out.append(cur)
                unit_idx += 1
            else:
                out.append({"type": "image", "alt": "正文配图", "src": ""})
            continue
        if cur["type"] == sk_type:
            out.append(cur)
            unit_idx += 1
            continue
        # Adapt plain paragraph text into the skeleton's target visual component cleanly
        if cur["type"] == "paragraph":
            txt = cur.get("text", "")
            if sk_type in ("intro_card", "blockquote", "accent_paragraph", "centered_quote", "verdict_card", "section_heading", "subheading"):
                if sk_type in ("section_heading", "subheading") and len(txt) > 36:
                    parts = re.split(r"[。！？：]", txt, maxsplit=1)
                    out.append({"type": sk_type, "text": parts[0][:28]})
                    if len(parts) > 1 and parts[1].strip():
                        out.append({"type": "paragraph", "text": parts[1].strip()})
                else:
                    out.append({"type": sk_type, "text": txt})
                unit_idx += 1
                continue
            if sk_type == "info_box":
                sents = [s.strip() for s in re.split(r"[。！？；]+", txt) if s.strip()]
                out.append({"type": "info_box", "title": "核心要点", "items": sents[:4] or [txt]})
                unit_idx += 1
                continue
            if sk_type == "two_column":
                sents = [s.strip() for s in re.split(r"[。！？；]+", txt) if s.strip()]
                if len(sents) >= 2:
                    mid = len(sents) // 2
                    out.append({
                        "type": "two_column",
                        "headers": ["对比一", "对比二"],
                        "rows": [["。".join(sents[:mid]), "。".join(sents[mid:])]],
                    })
                    unit_idx += 1
                    continue
            if sk_type == "steps_card":
                sents = [s.strip() for s in re.split(r"[。！？；]+", txt) if s.strip()]
                if len(sents) >= 2:
                    labels = ["第一步", "第二步", "第三步", "第四步"]
                    out.append({"type": "steps_card", "steps": [(labels[k], s) for k, s in enumerate(sents[:4])]})
                    unit_idx += 1
                    continue
            if sk_type == "bullet_list":
                sents = [s.strip() for s in re.split(r"[。！？；]+", txt) if s.strip()]
                out.append({"type": "bullet_list", "items": sents[:5] or [txt]})
                unit_idx += 1
                continue
            if sk_type == "numbered_list":
                sents = [s.strip() for s in re.split(r"[。！？；]+", txt) if s.strip()]
                out.append({"type": "numbered_list", "items": [(s, "") for s in (sents[:5] or [txt])]})
                unit_idx += 1
                continue
            if sk_type == "qa_block" and ("？" in txt or "?" in txt):
                q, _, a = re.split(r"([？?])", txt, maxsplit=1)
                if a.strip():
                    out.append({"type": "qa_block", "question": q.strip() + "？", "answer": a.strip()})
                    unit_idx += 1
                    continue
        # Otherwise preserve user's rich unit natively so no content is lost
        out.append(cur)
        unit_idx += 1

    # Overflow rule from component-map.md: append remaining user content cleanly
    while unit_idx < len(units):
        out.append(units[unit_idx])
        unit_idx += 1
    return out


def _render_single_mofang_component(
    unit: dict[str, Any],
    pal: dict[str, str],
    *,
    section_num: int,
    block_idx: int,
    is_first: bool,
    is_last: bool,
    image_pool: list[str],
    image_cursor: list[int],
) -> tuple[str, int]:
    """Render one component strictly using official references/components.md inline HTML."""
    tp = unit.get("type", "paragraph")
    mark = f' data-mf-block="{block_idx}" data-mf-type="{html.escape(tp)}"'

    if tp == "section_heading":
        section_num += 1
        title_html = _inline_mofang_emphasis(unit.get("text", ""), pal)
        frag = (
            f'<section{mark} style="margin: 36px 0 20px 0; box-sizing: border-box;">'
            '<section style="display: table; width: 100%;">'
            '<section style="display: table-cell; width: 40px; vertical-align: middle;">'
            f'<span style="display: inline-block; width: 30px; height: 30px; background-color: {pal["primary"]}; '
            f'color: {pal["text_dark_bg"]}; text-align: center; line-height: 30px; font-weight: bold; '
            f'border-radius: 4px; font-size: 15px;">{section_num}</span>'
            "</section>"
            '<section style="display: table-cell; padding-left: 10px; vertical-align: middle;">'
            f'<h2 style="font-size: 18px; color: {pal["text_main"]}; margin: 0; font-weight: bold;">{title_html}</h2>'
            "</section>"
            "</section>"
            f'<section style="height: 2px; background: linear-gradient(to right, {pal["accent"]} 0%, {pal["divider"]} 60%, transparent 100%); margin-top: 12px;"></section>'
            "</section>"
        )
        return frag, section_num

    if tp == "subheading":
        title_html = _inline_mofang_emphasis(unit.get("text", ""), pal)
        return (
            f'<section{mark} style="margin: 24px 0 14px 0; border-left: 4px solid {pal["accent"]}; padding-left: 12px; box-sizing: border-box;">'
            f'<h3 style="font-size: 16px; color: {pal["primary"]}; margin: 0; font-weight: bold;">{title_html}</h3>'
            "</section>",
            section_num,
        )

    if tp == "intro_card":
        margin = "0 0 24px 0" if is_first else ("30px 0 0 0" if is_last else "24px 0")
        txt = _inline_mofang_emphasis(unit.get("text", ""), pal, on_dark=True)
        return (
            f'<section{mark} style="background-color: {pal["quote_bg"]}; padding: 22px 18px; margin: {margin}; border-radius: 6px; box-sizing: border-box;">'
            f'<p style="font-size: 15px; color: {pal["text_dark_bg"]}; line-height: 1.9; margin: 0;">{txt}</p>'
            "</section>",
            section_num,
        )

    if tp == "blockquote":
        txt = _inline_mofang_emphasis(unit.get("text", ""), pal)
        return (
            f'<section{mark} style="background-color: {pal["highlight_bg"]}; border-left: 4px solid {pal["accent"]}; '
            'padding: 16px 18px; margin: 20px 0; border-radius: 0 6px 6px 0; box-sizing: border-box;">'
            f'<p style="font-size: 14px; color: {pal["text_main"]}; line-height: 1.8; margin: 0;">{txt}</p>'
            "</section>",
            section_num,
        )

    if tp == "info_box":
        title = html.escape(str(unit.get("title") or "核心要点"))
        items = unit.get("items") or [unit.get("text") or ""]
        rows_html = []
        for idx, it in enumerate(items):
            mb = "10px" if idx + 1 < len(items) else "0"
            rows_html.append(
                f'<p style="font-size: 14px; color: {pal["text_main"]}; line-height: 1.8; margin: 0 0 {mb} 0;">'
                f"{idx + 1}. {_inline_mofang_emphasis(str(it), pal)}</p>"
            )
        return (
            f'<section{mark} style="background-color: {pal["card_bg"]}; padding: 18px; margin: 24px 0; '
            f'border: 1px solid {pal["divider"]}; border-radius: 6px; box-sizing: border-box;">'
            f'<p style="font-size: 15px; color: {pal["primary"]}; margin: 0 0 12px 0;"><strong>{title}：</strong></p>'
            + "".join(rows_html)
            + "</section>",
            section_num,
        )

    if tp == "two_column":
        headers = unit.get("headers") or ["对比一", "对比二"]
        rows = unit.get("rows") or [["", ""]]
        left_body = "<br>".join(_inline_mofang_emphasis(r[0], pal) for r in rows if len(r) >= 1)
        right_body = "<br>".join(_inline_mofang_emphasis(r[1], pal) for r in rows if len(r) >= 2)
        return (
            f'<section{mark} style="display: table; width: 100%; border-spacing: 10px; margin: 24px 0; box-sizing: border-box;">'
            f'<section style="display: table-cell; width: 48%; background-color: {pal["card_bg"]}; padding: 16px; '
            f'border-left: 4px solid {pal["primary"]}; vertical-align: top; border-radius: 0 6px 6px 0; box-sizing: border-box;">'
            f'<p style="font-size: 13px; color: {pal["primary"]}; margin: 0 0 8px 0;"><strong>{html.escape(str(headers[0]))}</strong></p>'
            f'<p style="font-size: 14px; color: {pal["text_main"]}; line-height: 1.8; margin: 0;">{left_body}</p>'
            "</section>"
            f'<section style="display: table-cell; width: 48%; background-color: {pal["card_bg"]}; padding: 16px; '
            f'border-left: 4px solid {pal["bg_outer"]}; vertical-align: top; border-radius: 0 6px 6px 0; box-sizing: border-box;">'
            f'<p style="font-size: 13px; color: {pal["bg_outer"]}; margin: 0 0 8px 0;"><strong>{html.escape(str(headers[1] if len(headers) > 1 else "对比二"))}</strong></p>'
            f'<p style="font-size: 14px; color: {pal["text_main"]}; line-height: 1.8; margin: 0;">{right_body}</p>'
            "</section>"
            "</section>",
            section_num,
        )

    if tp == "steps_card":
        steps = unit.get("steps") or []
        inner = []
        for idx, (label, desc) in enumerate(steps):
            sep = f'margin-bottom: 16px; padding-bottom: 16px; border-bottom: 1px solid {pal["divider"]};' if idx + 1 < len(steps) else ""
            inner.append(
                f'<section style="{sep}">'
                f'<p style="font-size: 13px; color: {pal["text_dark_bg"]}; background-color: {pal["primary"]}; '
                'display: inline-block; padding: 2px 10px; margin: 0 0 8px 0; border-radius: 3px;">'
                f"{html.escape(str(label))}</p>"
                f'<p style="font-size: 14px; color: {pal["text_main"]}; line-height: 1.8; margin: 0;">{_inline_mofang_emphasis(str(desc), pal)}</p>'
                "</section>"
            )
        return (
            f'<section{mark} style="background-color: {pal["card_bg"]}; border: 1px solid {pal["divider"]}; '
            'padding: 20px; margin: 24px 0; border-radius: 6px; box-sizing: border-box;">'
            + "".join(inner)
            + "</section>",
            section_num,
        )

    if tp == "numbered_list":
        items = unit.get("items") or []
        inner = []
        for idx, item in enumerate(items):
            head, desc = item if isinstance(item, (list, tuple)) and len(item) >= 2 else (str(item), "")
            mb = "14px" if idx + 1 < len(items) else "0"
            if desc:
                inner.append(
                    f'<p style="font-size: 14px; color: {pal["text_main"]}; line-height: 1.8; margin: 0 0 8px 0;">'
                    f'<span style="color: {pal["primary"]}; font-weight: bold;">{idx + 1}.</span> '
                    f'<strong style="color: {pal["text_main"]}; font-weight: 600;">{_inline_mofang_emphasis(str(head), pal)}</strong></p>'
                    f'<p style="font-size: 14px; color: {pal["text_main"]}; line-height: 1.8; margin: 0 0 {mb} 0; padding-left: 20px;">'
                    f'{_inline_mofang_emphasis(str(desc), pal)}</p>'
                )
            else:
                inner.append(
                    f'<p style="font-size: 14px; color: {pal["text_main"]}; line-height: 1.8; margin: 0 0 {mb} 0;">'
                    f'<span style="color: {pal["primary"]}; font-weight: bold;">{idx + 1}.</span> '
                    f'{_inline_mofang_emphasis(str(head), pal)}</p>'
                )
        return (
            f'<section{mark} style="background-color: {pal["card_bg"]}; padding: 16px 18px; border-radius: 6px; margin: 20px 0; box-sizing: border-box;">'
            + "".join(inner)
            + "</section>",
            section_num,
        )

    if tp == "accent_paragraph":
        txt = _inline_mofang_emphasis(unit.get("text", ""), pal)
        return (
            f'<p{mark} style="font-size: 14px; color: {pal["text_main"]}; line-height: 1.8; margin: 0 0 14px 0; '
            f'padding-left: 16px; border-left: 3px solid {pal["accent"]}; box-sizing: border-box;">{txt}</p>',
            section_num,
        )

    if tp == "centered_quote":
        txt = _inline_mofang_emphasis(unit.get("text", ""), pal, on_dark=True)
        return (
            f'<section{mark} style="background-color: {pal["primary"]}; padding: 24px 18px; margin: 30px 0; '
            'border-radius: 6px; text-align: center; box-sizing: border-box;">'
            f'<p style="font-size: 16px; color: {pal["text_dark_bg"]}; line-height: 1.8; margin: 0; letter-spacing: 1px;">'
            f"<strong>{txt}</strong></p></section>",
            section_num,
        )

    if tp == "divider":
        return f'<section{mark} style="border-top: 2px dashed {pal["divider"]}; margin: 28px 0;"></section>', section_num

    if tp == "bullet_list":
        items = unit.get("items") or []
        inner = []
        for idx, it in enumerate(items):
            mb = "10px" if idx + 1 < len(items) else "0"
            inner.append(
                f'<p style="font-size: 14px; color: {pal["text_main"]}; line-height: 1.8; margin: 0 0 {mb} 0; padding-left: 18px;">'
                f'<span style="display: inline-block; width: 8px; height: 8px; border: 2px solid {pal["primary"]}; '
                'border-radius: 50%; margin-right: 8px; vertical-align: middle;"></span>'
                f'{_inline_mofang_emphasis(str(it), pal)}</p>'
            )
        return f'<section{mark} style="margin: 16px 0;">{"".join(inner)}</section>', section_num

    if tp == "data_grid":
        headers = unit.get("headers") or []
        rows = unit.get("rows") or []
        cells = []
        for idx, col_h in enumerate(headers[:4]):
            val = rows[0][idx] if rows and idx < len(rows[0]) else "—"
            sub = "<br>".join(html.escape(r[idx]) for r in rows[1:3] if idx < len(r))
            cells.append(
                '<section style="display: table-cell; background-color: #ffffff; border-radius: 8px; padding: 14px 10px; text-align: center; vertical-align: top; box-sizing: border-box;">'
                f'<p style="font-size: 13px; color: {pal["divider"]}; margin: 0 0 4px 0;">{html.escape(str(col_h))}</p>'
                f'<p style="font-size: 17px; color: {pal["primary"]}; font-weight: bold; margin: 0 0 4px 0;">{html.escape(str(val))}</p>'
                + (f'<p style="font-size: 12px; color: {pal["divider"]}; line-height: 1.4; margin: 0;">{sub}</p>' if sub else "")
                + "</section>"
            )
        return (
            f'<section{mark} style="display: table; width: 100%; table-layout: fixed; border-spacing: 6px; margin: 20px 0;">'
            f'<section style="display: table-row;">{"".join(cells)}</section></section>',
            section_num,
        )

    if tp == "info_grid":
        kv_rows = unit.get("rows") or []
        inner = []
        for k, v in kv_rows:
            inner.append(
                '<section style="display: table; width: 100%; margin: 0 0 10px 0;">'
                f'<section style="display: table-cell; width: 90px; font-size: 14px; color: {pal["divider"]}; vertical-align: top; padding-top: 2px;">{html.escape(str(k))}</section>'
                f'<section style="display: table-cell; font-size: 14px; color: {pal["text_main"]}; line-height: 1.7; vertical-align: top;">{_inline_mofang_emphasis(str(v), pal)}</section>'
                "</section>"
            )
        return f'<section{mark} style="margin: 16px 0 20px 0;">{"".join(inner)}</section>', section_num

    if tp == "verdict_card":
        txt = _inline_mofang_emphasis(unit.get("text", ""), pal, on_dark=True)
        return (
            f'<section{mark} style="background-color: {pal["quote_bg"]}; padding: 20px 18px; margin: 20px 0 0 0; border-radius: 6px; box-sizing: border-box;">'
            f'<p style="font-size: 15px; color: {pal["text_dark_bg"]}; line-height: 1.9; letter-spacing: 0.5px; margin: 0;">{txt}</p>'
            "</section>",
            section_num,
        )

    if tp == "qa_block":
        q = html.escape(str(unit.get("question") or ""))
        a = _inline_mofang_emphasis(unit.get("answer") or "", pal)
        return (
            f'<section{mark} style="background-color: {pal["card_bg"]}; padding: 18px 18px; margin: 16px 0; border-radius: 6px; box-sizing: border-box;">'
            f'<p style="font-size: 15px; color: {pal["primary"]}; font-weight: 600; line-height: 1.8; margin: 0 0 8px 0; letter-spacing: 0.5px;">{q}</p>'
            f'<p style="font-size: 15px; color: {pal["text_main"]}; line-height: 1.8; margin: 0; letter-spacing: 0.5px;">{a}</p>'
            "</section>",
            section_num,
        )

    if tp == "image":
        src = str(unit.get("src") or "").strip()
        if not src and image_cursor[0] < len(image_pool):
            src = image_pool[image_cursor[0]]
            image_cursor[0] += 1
        alt = html.escape(str(unit.get("alt") or "配图"))
        if src:
            is_gif = ".gif" in src.lower() or "动图" in alt
            img_style = "width: 160px; max-width: 45%; border-radius: 8px;" if is_gif else "max-width: 100%; border-radius: 8px;"
            return (
                f'<p{mark} style="text-align: center; margin: 24px 0;">'
                f'<img src="{html.escape(src)}" alt="{alt}" style="{img_style}"></p>',
                section_num,
            )
        idx_ph = image_cursor[0]
        image_cursor[0] += 1
        return (
            f'<section{mark} style="background-color: {pal["card_bg"]}; border: 1px dashed {pal["divider"]}; '
            'padding: 18px; margin: 24px 0; border-radius: 8px; text-align: center; box-sizing: border-box;">'
            f'<!-- IMG:{idx_ph} -->'
            f'<p style="font-size: 13px; color: {pal["divider"]}; margin: 0;">[ 配图位置 {idx_ph + 1}：{alt} — 可在「本地上传」添加图片 ]</p>'
            "</section>",
            section_num,
        )

    # Default #3 paragraph
    txt = _inline_mofang_emphasis(unit.get("text", ""), pal)
    return (
        f'<p{mark} style="font-size: 15px; color: {pal["text_main"]}; line-height: 1.8; margin: 0 0 20px 0;">{txt}</p>',
        section_num,
    )


def sanitize_wechat_html(raw_html: str) -> str:
    """Enforce components.md technical rules: inline CSS only, no <style>/<script>/<iframe>/<filter>/<foreignObject>."""
    cleaned = str(raw_html or "").strip()
    cleaned = re.sub(r"^```(?:html)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE).strip()
    cleaned = re.sub(r"<(script|style|iframe|object|embed|form|link|meta)\b[\s\S]*?</\1>", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"<(script|style|iframe|object|embed|form|link|meta)\b[^>]*/?>", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"<(filter|foreignObject)\b[\s\S]*?</\1>", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\son[a-z]+\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s>]+)", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"javascript\s*:", "", cleaned, flags=re.IGNORECASE)
    return cleaned


def render_mofang_template_html(
    body: str,
    *,
    palette: dict[str, Any] | None = None,
    theme_id: str = DEFAULT_THEME_ID,
    skeleton: list[dict[str, Any]] | None = None,
    image_urls: list[str] | None = None,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """Strategy 1: Pure 42-Mofang 18-component inline HTML rendering."""
    theme = get_theme_by_id(theme_id, data_dir=data_dir)
    pal = complete_palette(palette if palette else theme["palette"])
    parsed_units = _parse_user_markdown_units(body)
    aligned = _align_units_to_skeleton(parsed_units, skeleton)

    imgs = [str(u).strip() for u in (image_urls or []) if str(u).strip()]
    img_cursor = [0]
    section_num = 0
    fragments: list[str] = []
    block_summaries: list[dict[str, Any]] = []

    for idx, unit in enumerate(aligned):
        frag, section_num = _render_single_mofang_component(
            unit,
            pal,
            section_num=section_num,
            block_idx=idx + 1,
            is_first=(idx == 0),
            is_last=(idx == len(aligned) - 1),
            image_pool=imgs,
            image_cursor=img_cursor,
        )
        fragments.append(frag)
        plain = re.sub(r"<[^>]+>", " ", frag)
        plain = re.sub(r"\s+", " ", html.unescape(plain)).strip()
        block_summaries.append({
            "index": idx + 1,
            "type": unit.get("type", "paragraph"),
            "label": COMPONENT_LABEL_MAP.get(unit.get("type", "paragraph"), unit.get("type", "paragraph")),
            "preview": plain[:42] + ("…" if len(plain) > 42 else ""),
        })

    # Append remaining attached draft images cleanly if not consumed by inline slots
    while img_cursor[0] < len(imgs):
        src = imgs[img_cursor[0]]
        img_cursor[0] += 1
        b_idx = len(fragments) + 1
        fragments.append(
            f'<p data-mf-block="{b_idx}" data-mf-type="image" style="text-align: center; margin: 24px 0;">'
            f'<img src="{html.escape(src)}" alt="正文配图" style="max-width: 100%; border-radius: 8px;"></p>'
        )

    full_html = (
        f'<section style="background-color: {pal["bg_outer"]}; padding: 4px; border-radius: 12px; box-sizing: border-box;">'
        f'<section style="background-color: {pal["bg_main"]}; border-radius: 12px; padding: 24px 12px; max-width: 800px; margin: 0 auto; box-sizing: border-box;">'
        + "".join(fragments)
        + "</section></section>"
    )
    return {
        "html": full_html,
        "strategy": "template",
        "theme_id": theme["id"],
        "theme_name": theme["name"],
        "palette": pal,
        "blocks": block_summaries,
        "component_count": len(fragments),
    }


def generate_mofang_html(
    app: Any,
    *,
    title: str,
    body: str,
    palette: dict[str, Any] | None = None,
    theme_id: str = DEFAULT_THEME_ID,
    skeleton: list[dict[str, Any]] | None = None,
    strategy: str = "template",
    reference_body_html: str = "",
    image_urls: list[str] | None = None,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """Generate WeChat HTML using either standard 18-component template or AI component-by-component replication."""
    theme = get_theme_by_id(theme_id, data_dir=data_dir)
    pal = complete_palette(palette if palette else theme["palette"])

    if strategy == "replicate" and reference_body_html.strip():
        try:
            from .video_director import _call_director_llm

            components_ref = (MOFANG_REFS_DIR / "components.md").read_text(encoding="utf-8")[:6000]
            skel_text = "\n".join(
                f"{i + 1}. [{it.get('type')}] {it.get('preview', '')}"
                for i, it in enumerate((skeleton or [])[:35])
            )
            sys_prompt = (
                "你是 42-魔方排版（mofang）微信公众号高还原度排版引擎。\n"
                "任务：对照参考文章真实 HTML 的结构节奏与视觉细节（字距、圆角、阴影、卡片层次、编号样式），"
                "逐组件复刻排版，但必须：\n"
                "1. 100% 替换为下方给定的 10 维色板，严禁保留参考文章原有配色；\n"
                "2. 100% 使用用户稿件正文，严禁抄袭参考文章的任何文字；\n"
                "3. 仅使用微信安全内联样式（禁止 <style>、外链 CSS、<script>、SVG 滤镜/foreignObject）；\n"
                "4. SVG 图表降级为正文段落或图片占位（<!-- IMG:0 -->）；\n"
                "5. 为每个顶层内容块加 data-mf-block=\"N\" 属性便于后续按段号局部修改；\n"
                "6. 直接输出完整 <section>...</section> HTML，不要任何解释文字或 Markdown 代码块包裹。\n\n"
                f"参考组件规范节选：\n{components_ref}"
            )
            user_payload = (
                f"【选定 10 维色板】\n{json.dumps(pal, ensure_ascii=False, indent=2)}\n\n"
                f"【确认后的骨架清单】\n{skel_text or '（按参考 HTML 骨架顺序）'}\n\n"
                f"【参考文章 HTML 源码节选】\n{reference_body_html[:14000]}\n\n"
                f"【用户稿件标题】{title}\n"
                f"【用户稿件正文】\n{body[:12000]}"
            )
            raw_html = _call_director_llm(
                app,
                system_prompt=sys_prompt,
                user_payload=user_payload,
                max_tokens=6000,
                temperature=0.25,
                timeout=110,
            )
            safe_html = sanitize_wechat_html(raw_html or "")
            if safe_html and "<section" in safe_html.lower() and len(safe_html) >= 200:
                # Inject attached image URLs into any <!-- IMG:N --> placeholders
                imgs = [str(u).strip() for u in (image_urls or []) if str(u).strip()]
                for idx, url in enumerate(imgs):
                    safe_html = safe_html.replace(
                        f"<!-- IMG:{idx} -->",
                        f'<p style="text-align: center; margin: 24px 0;"><img src="{html.escape(url)}" alt="正文配图" style="max-width: 100%; border-radius: 8px;"></p>',
                    )
                return {
                    "html": safe_html,
                    "strategy": "replicate",
                    "theme_id": theme["id"],
                    "theme_name": theme["name"],
                    "palette": pal,
                    "blocks": _extract_rendered_block_summaries(safe_html),
                    "component_count": len(re.findall(r'data-mf-block="', safe_html)) or 1,
                }
        except Exception as exc:
            LOG.warning("Mofang AI replicate failed, falling back to 18-component template: %s", exc)

    return render_mofang_template_html(
        body,
        palette=pal,
        theme_id=theme_id,
        skeleton=skeleton,
        image_urls=image_urls,
        data_dir=data_dir,
    )


def _extract_rendered_block_summaries(rendered_html: str) -> list[dict[str, Any]]:
    summaries: list[dict[str, Any]] = []
    for m in re.finditer(r'data-mf-block="(\d+)"(?:\s+data-mf-type="([^"]+)")?[^>]*>([\s\S]{0,600})', rendered_html):
        idx = int(m.group(1))
        tp = m.group(2) or "section"
        txt = re.sub(r"<[^>]+>", " ", m.group(3))
        txt = re.sub(r"\s+", " ", html.unescape(txt)).strip()
        summaries.append({
            "index": idx,
            "type": tp,
            "label": COMPONENT_LABEL_MAP.get(tp, tp),
            "preview": txt[:42] + ("…" if len(txt) > 42 else ""),
        })
    return summaries


def edit_mofang_html_locally(
    app: Any,
    *,
    current_html: str,
    instruction: str,
    palette: dict[str, Any],
    block_index: int | None = None,
    keyword: str = "",
) -> dict[str, Any]:
    """Step 6 local revision: revise targeted block or keyword match in generated Mofang HTML."""
    clean_inst = str(instruction or "").strip()
    if not clean_inst:
        raise ValueError("请输入具体修改意见（例如：把第 2 块改成居中金句 / 给核心数字加高亮）")
    if not (current_html or "").strip():
        raise ValueError("当前尚无已生成的排版 HTML")
    pal = complete_palette(palette)

    from .video_director import _call_director_llm

    target_hint = ""
    if block_index and block_index > 0:
        target_hint += f"优先修改 data-mf-block=\"{block_index}\" 所在区块。"
    if keyword.strip():
        target_hint += f"重点定位包含关键字「{keyword.strip()}」的段落或组件。"

    sys_prompt = (
        "你是 42-魔方排版局部修订器。只按用户指令局部修改给定公众号 HTML，未提及的段落和结构必须保持原样。"
        "必须遵守：纯内联样式、禁止 <style>/<script>、继续使用给定 10 维色板、保留 data-mf-block 属性。"
        "直接输出修订后的完整 HTML，不要解释、不要 Markdown 代码块。"
    )
    user_payload = (
        f"【色板】{json.dumps(pal, ensure_ascii=False)}\n"
        f"【定位提示】{target_hint or '按修改意见定位对应区块'}\n"
        f"【修改指令】{clean_inst}\n\n"
        f"【当前 HTML】\n{current_html[:28000]}"
    )
    revised = _call_director_llm(
        app,
        system_prompt=sys_prompt,
        user_payload=user_payload,
        max_tokens=6000,
        temperature=0.2,
        timeout=90,
    )
    safe_revised = sanitize_wechat_html(revised or "")
    if not safe_revised or len(safe_revised) < 100:
        raise RuntimeError("AI 模型未配置或未能返回有效的局部修订 HTML，请检查系统设置中的 AI 模型配置")
    return {
        "html": safe_revised,
        "blocks": _extract_rendered_block_summaries(safe_revised),
    }


def apply_wechat_cdn_images_to_mofang_html(rendered_html: str, image_urls: list[str] | None) -> str:
    """Replace preview URLs or <!-- IMG:N --> placeholders with uploaded WeChat CDN image URLs."""
    out = str(rendered_html or "")
    urls = [str(u).strip() for u in (image_urls or []) if str(u).strip()]
    if not urls:
        return out
    idx = 0

    def _replace_preview(match: re.Match[str]) -> str:
        nonlocal idx
        if idx < len(urls):
            rep = urls[idx]
            idx += 1
            return f'src="{html.escape(rep)}"'
        return match.group(0)

    out = re.sub(r'src="/api/assets/[^"]+/preview"', _replace_preview, out)
    for ph_idx, url in enumerate(urls):
        ph = f"<!-- IMG:{ph_idx} -->"
        if ph in out:
            out = out.replace(
                ph,
                f'<img src="{html.escape(url)}" alt="正文配图" style="max-width: 100%; border-radius: 8px; display: block; margin: 12px auto;">',
            )
    return out
