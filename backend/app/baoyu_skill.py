"""Standalone Baoyu (宝玉) Full-Body Graphic-Post Engine (`baoyu-xhs-images` + `baoyu-infographic` + `baoyu-cover-image`).

Directly reads and executes the unmodified official skill files under `skills_upstream/`:
- `skills_upstream/baoyu-xhs-images/`: 10 visual styles × 8 information layouts × 3 outline
  strategies (A Story-Driven / B Information-Dense / C Visual-First), visual elements,
  watermark, Reference Image Chain (`--ref` from Page 1 cover), prompt-first single-page edit,
  page add/delete with automatic renumbering, and full directory artifacts (`source.md`,
  `analysis.md`, `outline-strategy-*.md`, `outline.md`, `prompts/NN-*.md`, `NN-*.png`).
- `skills_upstream/baoyu-infographic/`: 20 layouts × 17 styles × 3 aspects with verbatim
  data preservation (`analysis.md`, `structured-content.md`, `prompts/infographic.md`, `infographic.png`).
- `skills_upstream/baoyu-cover-image/`: 6 types × 9 palettes × 6 renderings × 4 text levels ×
  3 moods × 4 fonts × 6 aspects + optional reference image upload (`refs/ref-01.*`,
  `prompts/cover.md`, `cover.png`).
"""
from __future__ import annotations

from datetime import datetime
from io import BytesIO
import json
import logging
from pathlib import Path
import re
import shutil
import time
from typing import Any
from urllib.parse import urlsplit

import httpx
from PIL import Image, ImageOps

from .integrations.common import IntegrationError, config as integration_config
from .integrations import video_covers
from .net_proxy import system_proxy_url

LOG = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[2]
BAOYU_XHS_DIR = REPO_ROOT / "skills_upstream" / "baoyu-xhs-images"
BAOYU_INFOGRAPHIC_DIR = REPO_ROOT / "skills_upstream" / "baoyu-infographic"
BAOYU_COVER_DIR = REPO_ROOT / "skills_upstream" / "baoyu-cover-image"

# ---------------------------------------------------------------------------
# Complete official catalogs (100% aligned with skills_upstream/baoyu-*/SKILL.md)
# ---------------------------------------------------------------------------

XHS_STYLES: list[dict[str, str]] = [
    {"id": "cute", "name": "可爱甜美（cute）", "desc": "经典小红书少女感、柔粉手绘贴纸与星星点缀"},
    {"id": "fresh", "name": "清新自然（fresh）", "desc": "薄荷绿/天空蓝清爽通透、自然有机感"},
    {"id": "warm", "name": "温暖亲切（warm）", "desc": "暖米/焦糖治愈色调、生活故事与情感共鸣"},
    {"id": "bold", "name": "醒目冲击（bold）", "desc": "高对比撞色、痛点警示与避坑吸睛"},
    {"id": "minimal", "name": "极简高级（minimal）", "desc": "大留白克制构图、专业商务与高端质感"},
    {"id": "retro", "name": "复古怀旧（retro）", "desc": "胶片暖黄与复古报刊贴纸风"},
    {"id": "pop", "name": "波普活力（pop）", "desc": "高饱和波普撞色、漫画动感吸睛"},
    {"id": "notion", "name": "Notion 极简手绘（notion）", "desc": "单线手绘涂鸦 + 粉彩高亮，知识干货/专业科普首选"},
    {"id": "chalkboard", "name": "黑板粉笔（chalkboard）", "desc": "深黑板面彩色粉笔板书，教学拆解与课堂感"},
    {"id": "study-notes", "name": "手写学霸笔记（study-notes）", "desc": "逼真纸面手写蓝笔 + 红笔批注 + 荧光笔高亮"},
]

XHS_LAYOUTS: list[dict[str, str]] = [
    {"id": "sparse", "name": "留白冲击（sparse）", "desc": "1–2 个核心信息，极高视觉冲击（适合封面/结尾）"},
    {"id": "balanced", "name": "标准均衡（balanced）", "desc": "3–4 个要点，图文节奏均衡"},
    {"id": "dense", "name": "高密知识卡（dense）", "desc": "5–8 个要点，结构化网格干货卡"},
    {"id": "list", "name": "清单排行（list）", "desc": "4–7 条枚举/榜单/核对清单"},
    {"id": "comparison", "name": "左右对比（comparison）", "desc": "双栏对照、误区 vs 真相、优缺点对比"},
    {"id": "flow", "name": "流程步骤（flow）", "desc": "3–6 步时间轴/办理流程/操作路径"},
    {"id": "mindmap", "name": "中心导图（mindmap）", "desc": "中心主题放射 4–8 条核心分支"},
    {"id": "quadrant", "name": "四象限图（quadrant）", "desc": "四象限/环形分区维度拆解"},
]

XHS_STRATEGIES: list[dict[str, str]] = [
    {"id": "a", "name": "策略 A · 故事驱动型（Story-Driven）", "desc": "痛点共鸣 → 经历转折 → 真实方案 → 行动总结", "recommended_styles": "warm, cute, fresh"},
    {"id": "b", "name": "策略 B · 信息密集型（Information-Dense）", "desc": "核心结论先行 → 干货信息卡 → 对比拆解 → 选购建议", "recommended_styles": "notion, minimal, chalkboard"},
    {"id": "c", "name": "策略 C · 视觉优先型（Visual-First）", "desc": "强主视觉钩子 → 细节场景 → 金句冲击 → 极简收尾", "recommended_styles": "bold, pop, retro"},
]

XHS_ELEMENT_OPTIONS: dict[str, list[dict[str, str]]] = {
    "background": [
        {"id": "default", "label": "跟随风格默认"},
        {"id": "solid-white", "label": "纯净白底"},
        {"id": "solid-pastel", "label": "柔和粉彩底"},
        {"id": "paper-texture", "label": "手账纸纹底"},
        {"id": "grid", "label": "方格笔记底"},
        {"id": "gradient-linear", "label": "柔和线性渐变"},
        {"id": "gradient-radial", "label": "中心柔光渐变"},
        {"id": "solid-saturated", "label": "高饱和撞色底"},
    ],
    "decorations": [
        {"id": "hand-drawn-lines", "label": "手绘线条/箭头"},
        {"id": "stars-sparkles", "label": "星光闪耀"},
        {"id": "clouds", "label": "手绘云朵"},
        {"id": "hearts", "label": "爱心贴纸"},
        {"id": "leaves", "label": "自然叶片"},
        {"id": "confetti", "label": "彩纸点缀"},
        {"id": "flowers", "label": "小花装饰"},
    ],
    "emphasis": [
        {"id": "default", "label": "跟随风格默认"},
        {"id": "highlight-marker", "label": "荧光笔高亮"},
        {"id": "circle-mark", "label": "手绘红圈标注"},
        {"id": "underline", "label": "手绘下划线"},
        {"id": "star-burst", "label": "爆炸贴标签"},
    ],
}

INFOGRAPHIC_LAYOUTS: list[dict[str, str]] = [
    {"id": "bento-grid", "name": "便当盒网格（bento-grid）", "desc": "多模块总览（默认推荐）"},
    {"id": "linear-progression", "name": "线性递进（linear-progression）", "desc": "时间线、步骤流程、教程路径"},
    {"id": "binary-comparison", "name": "二元对比（binary-comparison）", "desc": "A vs B、前后对比、优缺点"},
    {"id": "comparison-matrix", "name": "多维对比矩阵（comparison-matrix）", "desc": "多产品/多方案交叉对比表"},
    {"id": "hierarchical-layers", "name": "金字塔层级（hierarchical-layers）", "desc": "优先级层级、资产/保障金字塔"},
    {"id": "tree-branching", "name": "树状分类（tree-branching）", "desc": "知识体系、险种分类树"},
    {"id": "hub-spoke", "name": "中心辐射（hub-spoke）", "desc": "核心概念向四周展开要点"},
    {"id": "structural-breakdown", "name": "结构剖面（structural-breakdown）", "desc": "条款/产品拆解爆炸视图"},
    {"id": "iceberg", "name": "冰山模型（iceberg）", "desc": "表面现象 vs 底层隐藏真相"},
    {"id": "bridge", "name": "桥梁方案（bridge）", "desc": "现状痛点 → 跨越桥梁 → 理想结果"},
    {"id": "funnel", "name": "漏斗筛选（funnel）", "desc": "筛选标准、转化/核保路径"},
    {"id": "isometric-map", "name": "等距场景图（isometric-map）", "desc": "空间关系、全景生态图"},
    {"id": "dashboard", "name": "数据仪表盘（dashboard）", "desc": "关键指标、保费/保额 KPI 看板"},
    {"id": "periodic-table", "name": "元素周期表（periodic-table）", "desc": "多类别规则/清单矩阵"},
    {"id": "comic-strip", "name": "连环分格（comic-strip）", "desc": "故事分镜、情景科普"},
    {"id": "story-mountain", "name": "故事山峰（story-mountain）", "desc": "冲突起伏与转折弧线"},
    {"id": "jigsaw", "name": "拼图组合（jigsaw）", "desc": "互补模块如何拼出完整方案"},
    {"id": "venn-diagram", "name": "韦恩交集图（venn-diagram）", "desc": "多概念重叠与边界关系"},
    {"id": "winding-roadmap", "name": "蜿蜒路线图（winding-roadmap）", "desc": "人生阶段规划与里程碑"},
    {"id": "circular-flow", "name": "闭环循环（circular-flow）", "desc": "复利周期与持续流程"},
]

INFOGRAPHIC_STYLES: list[dict[str, str]] = [
    {"id": "craft-handmade", "name": "手工纸艺（craft-handmade）", "desc": "温暖手绘剪纸质感（默认）"},
    {"id": "corporate-memphis", "name": "扁平矢量（corporate-memphis）", "desc": "现代明快扁平商业插画"},
    {"id": "ikea-manual", "name": "宜家说明书（ikea-manual）", "desc": "极简清晰线条图解"},
    {"id": "technical-schematic", "name": "工程蓝图（technical-schematic）", "desc": "精密制图与专业参数风"},
    {"id": "chalkboard", "name": "黑板粉笔（chalkboard）", "desc": "彩色粉笔板书教学风"},
    {"id": "storybook-watercolor", "name": "绘本水彩（storybook-watercolor）", "desc": "柔和叙事水彩插画"},
    {"id": "bold-graphic", "name": "波普漫画（bold-graphic）", "desc": "粗线网点高视觉冲击"},
    {"id": "aged-academia", "name": "复古学术（aged-academia）", "desc": "典雅羊皮纸与经典图鉴"},
    {"id": "claymation", "name": "3D 黏土（claymation）", "desc": "立体定格黏土公仔质感"},
    {"id": "kawaii", "name": "日系可爱（kawaii）", "desc": "马卡龙粉彩萌趣风"},
    {"id": "cyberpunk-neon", "name": "赛博霓虹（cyberpunk-neon）", "desc": "暗底霓虹科技未来感"},
    {"id": "origami", "name": "几何折纸（origami）", "desc": "折纸立体几何分层"},
    {"id": "pixel-art", "name": "复古像素（pixel-art）", "desc": "8-bit 像素游戏信息图"},
    {"id": "ui-wireframe", "name": "极简线框（ui-wireframe）", "desc": "灰度产品界面线框风"},
    {"id": "subway-map", "name": "地铁线路图（subway-map）", "desc": "彩色交汇轨道节点风"},
    {"id": "knolling", "name": "平铺陈列（knolling）", "desc": "整齐俯拍物件拆解图"},
    {"id": "lego-brick", "name": "积木拼搭（lego-brick）", "desc": "乐高模块化积木风"},
]

COVER_TYPES: list[dict[str, str]] = [
    {"id": "hero", "name": "主视觉焦点（hero）", "desc": "60-70% 大视觉中心 + 标题叠加，冲击力强"},
    {"id": "conceptual", "name": "概念分区（conceptual）", "desc": "抽象几何与清晰信息分区，适合知识干货"},
    {"id": "typography", "name": "大字报排版（typography）", "desc": "标题占 40%+ 绝对主角，观点鲜明"},
    {"id": "metaphor", "name": "视觉隐喻（metaphor）", "desc": "具象物件/场景表达抽象概念，易引发共鸣"},
    {"id": "scene", "name": "氛围场景（scene）", "desc": "叙事环境与情绪光影，故事感强"},
    {"id": "minimal", "name": "极简留白（minimal）", "desc": "单一焦点 + 60%+ 留白，高端克制"},
]

COVER_PALETTES: list[dict[str, str]] = [
    {"id": "warm", "name": "暖调（warm）", "desc": "暖橙/琥珀/米白，亲切信任"},
    {"id": "elegant", "name": "雅致（elegant）", "desc": "香槟金/深灰/暖白，高端专业"},
    {"id": "cool", "name": "冷调（cool）", "desc": "科技蓝/青灰，理性清晰"},
    {"id": "dark", "name": "深邃（dark）", "desc": "暗夜深底 + 亮色焦点，高对比"},
    {"id": "earth", "name": "大地（earth）", "desc": "森林绿/陶土棕/米色，稳重自然"},
    {"id": "vivid", "name": "鲜明（vivid）", "desc": "高饱和明快撞色，强吸睛"},
    {"id": "pastel", "name": "粉彩（pastel）", "desc": "马卡龙低饱和柔色，轻松亲和"},
    {"id": "mono", "name": "黑白灰（mono）", "desc": "纯粹单色灰阶，报刊极简"},
    {"id": "retro", "name": "复古（retro）", "desc": "胶片怀旧低明度撞色"},
]

COVER_RENDERINGS: list[dict[str, str]] = [
    {"id": "flat-vector", "name": "扁平矢量（flat-vector）", "desc": "干净利落现代矢量插画"},
    {"id": "hand-drawn", "name": "手绘线条（hand-drawn）", "desc": "自然笔触与亲和手绘感"},
    {"id": "painterly", "name": "水彩厚涂（painterly）", "desc": "艺术质感与柔和笔刷肌理"},
    {"id": "digital", "name": "数字质感（digital）", "desc": "精细光影与现代商业视觉"},
    {"id": "pixel", "name": "像素风（pixel）", "desc": "复古像素游戏视觉"},
    {"id": "chalk", "name": "粉笔黑板（chalk）", "desc": "黑板粉笔质感教学风"},
]

COVER_TEXT_LEVELS: list[dict[str, str]] = [
    {"id": "title-only", "name": "仅主标题（默认）", "desc": "只展示精准主标题，最清晰"},
    {"id": "title-subtitle", "name": "主标题 + 副标题", "desc": "主标题配简短语境副标题"},
    {"id": "text-rich", "name": "主副标题 + 标签", "desc": "主副标题加 2–4 个关键词角标"},
    {"id": "none", "name": "纯画面无文字", "desc": "不放任何文字，纯视觉表达"},
]

COVER_MOODS: list[dict[str, str]] = [
    {"id": "subtle", "name": "克制柔和（subtle）", "desc": "低对比沉静质感"},
    {"id": "balanced", "name": "均衡自然（balanced）", "desc": "标准饱和与层次（默认）"},
    {"id": "bold", "name": "强烈张力（bold）", "desc": "高对比、强视觉冲击"},
]

COVER_FONTS: list[dict[str, str]] = [
    {"id": "clean", "name": "现代无衬线（clean）", "desc": "几何利落、易读性强"},
    {"id": "handwritten", "name": "温暖手写体（handwritten）", "desc": "亲切自然、个人 IP 感"},
    {"id": "serif", "name": "经典衬线体（serif）", "desc": "权威报刊、深度专栏感"},
    {"id": "display", "name": "醒目展示体（display）", "desc": "粗厚吸睛大标题"},
]

COVER_ASPECTS: list[dict[str, Any]] = [
    {"id": "3:4", "name": "3:4 竖版（图文贴/小红书推荐）", "api_size": "1024x1536", "dims": [1080, 1440]},
    {"id": "16:9", "name": "16:9 宽屏横版", "api_size": "1536x1024", "dims": [1600, 900]},
    {"id": "2.35:1", "name": "2.35:1 电影/公众号头条宽幅", "api_size": "1536x1024", "dims": [1410, 600]},
    {"id": "4:3", "name": "4:3 横版信息卡", "api_size": "1536x1024", "dims": [1200, 900]},
    {"id": "3:2", "name": "3:2 经典摄影横幅", "api_size": "1536x1024", "dims": [1350, 900]},
    {"id": "1:1", "name": "1:1 方形封面", "api_size": "1024x1024", "dims": [1080, 1080]},
]

INFOGRAPHIC_ASPECTS: list[dict[str, Any]] = [
    {"id": "portrait", "name": "竖版 3:4（适合图文贴/小红书长图）", "ratio": "3:4", "api_size": "1024x1536", "dims": [1080, 1440]},
    {"id": "landscape", "name": "横版 16:9（适合宽屏信息图）", "ratio": "16:9", "api_size": "1536x1024", "dims": [1600, 900]},
    {"id": "square", "name": "方版 1:1（适合信息卡片）", "ratio": "1:1", "api_size": "1024x1024", "dims": [1080, 1080]},
]


def _read_ref_md(path: Path, limit: int = 4500) -> str:
    try:
        return path.read_text(encoding="utf-8")[:limit]
    except OSError:
        return ""


def _slugify(text: str, fallback: str = "topic") -> str:
    ascii_part = re.sub(r"[^a-zA-Z0-9]+", "-", str(text or "")).strip("-").lower()
    if len(ascii_part) >= 3:
        return ascii_part[:32]
    # Keep short safe deterministic slug for Chinese titles
    clean = re.sub(r"[^\w\u4e00-\u9fff]+", "-", str(text or "")).strip("-")[:18]
    return clean or fallback


def _timestamp_tag() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _backup_if_exists(path: Path) -> Path | None:
    if not path.is_file():
        return None
    bkp = path.with_name(f"{path.stem}-backup-{_timestamp_tag()}{path.suffix}")
    shutil.copy2(path, bkp)
    return bkp


def _resolve_image_gen_cfg(app: Any) -> dict[str, Any]:
    """Read unified image generation model settings (`image_generation`, falling back to legacy `cover_image`)."""
    cfg = integration_config(app, "image_generation")
    if cfg.get("enabled") and cfg.get("api_key_encrypted") and cfg.get("base_url") and cfg.get("model"):
        return cfg
    legacy = integration_config(app, "cover_image")
    if legacy.get("enabled") and legacy.get("api_key_encrypted") and legacy.get("base_url") and legacy.get("model"):
        return legacy
    return cfg or legacy


def is_image_gen_configured(app: Any) -> dict[str, Any]:
    cfg = _resolve_image_gen_cfg(app)
    enabled = bool(cfg.get("enabled") and cfg.get("api_key_encrypted") and cfg.get("base_url") and cfg.get("model"))
    return {
        "enabled": enabled,
        "model": str(cfg.get("model") or "").strip(),
    }


def get_baoyu_catalog(app: Any) -> dict[str, Any]:
    """Return full, un-trimmed official Baoyu catalogs verified against skills_upstream/baoyu-*."""
    xhs_preset_files = sorted(f.stem for f in (BAOYU_XHS_DIR / "references" / "presets").glob("*.md")) if BAOYU_XHS_DIR.is_dir() else []
    info_layout_files = sorted(f.stem for f in (BAOYU_INFOGRAPHIC_DIR / "references" / "layouts").glob("*.md")) if BAOYU_INFOGRAPHIC_DIR.is_dir() else []
    info_style_files = sorted(f.stem for f in (BAOYU_INFOGRAPHIC_DIR / "references" / "styles").glob("*.md")) if BAOYU_INFOGRAPHIC_DIR.is_dir() else []
    cover_palette_files = sorted(f.stem for f in (BAOYU_COVER_DIR / "references" / "palettes").glob("*.md")) if BAOYU_COVER_DIR.is_dir() else []
    cover_render_files = sorted(f.stem for f in (BAOYU_COVER_DIR / "references" / "renderings").glob("*.md")) if BAOYU_COVER_DIR.is_dir() else []

    return {
        "image_gen": is_image_gen_configured(app),
        "installed_skills": {
            "baoyu-xhs-images": {"ready": BAOYU_XHS_DIR.is_dir(), "presets": len(xhs_preset_files)},
            "baoyu-infographic": {"ready": BAOYU_INFOGRAPHIC_DIR.is_dir(), "layouts": len(info_layout_files), "styles": len(info_style_files)},
            "baoyu-cover-image": {"ready": BAOYU_COVER_DIR.is_dir(), "palettes": len(cover_palette_files), "renderings": len(cover_render_files)},
        },
        "xhs": {
            "styles": XHS_STYLES,
            "layouts": XHS_LAYOUTS,
            "strategies": XHS_STRATEGIES,
            "elements": XHS_ELEMENT_OPTIONS,
        },
        "infographic": {
            "layouts": INFOGRAPHIC_LAYOUTS,
            "styles": INFOGRAPHIC_STYLES,
            "aspects": INFOGRAPHIC_ASPECTS,
        },
        "cover": {
            "types": COVER_TYPES,
            "palettes": COVER_PALETTES,
            "renderings": COVER_RENDERINGS,
            "text_levels": COVER_TEXT_LEVELS,
            "moods": COVER_MOODS,
            "fonts": COVER_FONTS,
            "aspects": COVER_ASPECTS,
        },
    }


# ---------------------------------------------------------------------------
# Unified AI Image Generator with Reference Image Chain (--ref) support
# ---------------------------------------------------------------------------

def _edits_endpoint(gen_url: str) -> str:
    if gen_url.endswith("/images/generations"):
        return gen_url[: -len("/images/generations")] + "/images/edits"
    return gen_url.rstrip("/") + "/edits"


def generate_baoyu_image_bytes(
    app: Any,
    *,
    prompt_text: str,
    api_size: str = "1024x1536",
    target_dims: tuple[int, int] = (1080, 1440),
    ref_image_path: Path | None = None,
    compact_fallback_prompt: str = "",
) -> tuple[bytes, bool]:
    """Call admin-configured AI image model with Reference Image Chain (--ref) + automatic retry once."""
    cfg = _resolve_image_gen_cfg(app)
    if not (cfg.get("enabled") and cfg.get("api_key_encrypted") and cfg.get("base_url") and cfg.get("model")):
        raise IntegrationError("请先在「系统设置 → AI模型 → 封面生图」配置并启用图像生成模型")

    url = video_covers.endpoint(cfg.get("base_url"))
    transport = getattr(getattr(app, "state", None), "integration_transport", None)
    if transport is None:
        video_covers._ensure_public_host(url)
    api_key = app.state.secrets.decrypt(cfg["api_key_encrypted"])
    model = str(cfg["model"]).strip()
    timeout = httpx.Timeout(
        video_covers.READ_TIMEOUT_SECONDS,
        connect=video_covers.CONNECT_TIMEOUT_SECONDS,
        write=video_covers.WRITE_TIMEOUT_SECONDS,
        pool=video_covers.POOL_TIMEOUT_SECONDS,
    )
    proxy_url = None if transport is not None else system_proxy_url(url)

    ref_used = False
    # Attempt Reference Image Chain via /images/edits when ref_image_path exists
    if ref_image_path is not None and ref_image_path.is_file():
        edit_url = _edits_endpoint(url)
        ref_prompt = (
            "VISUAL CONSISTENCY ANCHOR: Strictly match the illustration style, character design, line weight, "
            "color palette, and typography aesthetic of the attached reference image (Page 1 cover).\n\n"
            + prompt_text
        )
        try:
            ref_bytes = ref_image_path.read_bytes()
            with video_covers._make_cover_client(timeout=timeout, transport=transport, proxy=proxy_url) as client:
                resp = client.post(
                    edit_url,
                    headers={"Authorization": f"Bearer {api_key}"},
                    data={"model": model, "prompt": ref_prompt[:3800], "n": "1", "size": api_size},
                    files={"image": (ref_image_path.name, ref_bytes, "image/png")},
                )
            if resp.is_success:
                with video_covers._make_cover_client(timeout=timeout, transport=transport, proxy=proxy_url) as dl_client:
                    raw = video_covers.decoded_image(dl_client, resp, edit_url)
                with Image.open(BytesIO(raw), formats=("PNG", "JPEG", "WEBP")) as src:
                    buf = BytesIO()
                    ImageOps.fit(src.convert("RGB"), target_dims, Image.Resampling.LANCZOS).save(buf, format="PNG")
                    return buf.getvalue(), True
        except Exception as exc:
            LOG.info("Baoyu --ref /images/edits unsupported or failed (%s); falling back to /images/generations with anchor prompt", exc)

    # Standard /images/generations (with official SKILL.md auto-retry once on failure)
    effective_prompt = prompt_text
    if ref_image_path is not None and ref_image_path.is_file():
        effective_prompt = (
            "SERIES VISUAL CONSISTENCY: Maintain the EXACT same illustration style, color palette, paper texture, "
            "hand-drawn line weight, and typography hierarchy as Page 1 cover of this series.\n\n"
            + prompt_text
        )
    last_err: Exception | None = None
    for attempt in range(2):
        try:
            with video_covers._make_cover_client(timeout=timeout, transport=transport, proxy=proxy_url) as client:
                response, used_compact, winning_proxy = video_covers._post_cover_with_fallback(
                    client,
                    url,
                    api_key,
                    {
                        "model": model,
                        "prompt": effective_prompt[:3900],
                        "n": 1,
                        "size": api_size,
                        "quality": "high",
                    },
                    fallback_prompt=(compact_fallback_prompt or effective_prompt[:900]),
                    allow_sleep=(transport is None),
                    transport=transport,
                    detected_proxy=proxy_url,
                )
                if transport is None and winning_proxy != proxy_url:
                    with video_covers._make_cover_client(timeout=timeout, proxy=winning_proxy) as dl_client:
                        raw = video_covers.decoded_image(dl_client, response, url, used_compact_fallback=used_compact)
                else:
                    raw = video_covers.decoded_image(client, response, url, used_compact_fallback=used_compact)
            with Image.open(BytesIO(raw), formats=("PNG", "JPEG", "WEBP")) as src:
                buf = BytesIO()
                ImageOps.fit(src.convert("RGB"), target_dims, Image.Resampling.LANCZOS).save(buf, format="PNG")
                return buf.getvalue(), ref_used
        except Exception as exc:
            last_err = exc
            if attempt == 0:
                LOG.warning("Baoyu image generation attempt 1 failed (%s), auto-retrying once per SKILL.md", exc)
                if transport is None:
                    time.sleep(1.5)
    raise last_err if last_err is not None else IntegrationError("图像生成失败")


# ---------------------------------------------------------------------------
# Skill 1: baoyu-xhs-images (Full 6-Step Workflow + Single-Page Edit/Add/Delete)
# ---------------------------------------------------------------------------

def _fallback_xhs_analysis_and_outlines(title: str, body: str, page_count: int = 5) -> dict[str, Any]:
    """Deterministic fallback when text LLM is unavailable or returns invalid JSON."""
    clean_title = (title or "核心干货分享").strip()
    paras = [p.strip() for p in re.split(r"\n+", body or "") if len(p.strip()) >= 8]
    if not paras:
        paras = [clean_title]
    count = max(3, min(10, int(page_count or 5)))
    mid_n = max(1, count - 2)

    def _chunk_points(idx: int) -> list[str]:
        if not paras:
            return [clean_title]
        p = paras[idx % len(paras)]
        sents = [s.strip() for s in re.split(r"[。！？；]+", p) if len(s.strip()) >= 4]
        return sents[:4] or [p[:60]]

    def _build_pages(strategy_id: str, layout_mid: str) -> list[dict[str, Any]]:
        pages: list[dict[str, Any]] = [
            {
                "page": 1,
                "type": "cover",
                "title": clean_title[:24],
                "subtitle": "一篇讲透核心要点，建议先收藏",
                "points": [clean_title[:28]],
                "visual": "醒目居中主题视觉插画与核心标签卡，40% 呼吸留白",
                "layout": "sparse",
            }
        ]
        for k in range(mid_n):
            pts = _chunk_points(k)
            heading = pts[0][:18] if pts else f"核心要点 {k + 1}"
            pages.append({
                "page": k + 2,
                "type": "content",
                "title": f"0{k + 1} {heading}",
                "subtitle": "",
                "points": pts,
                "visual": (
                    "真实生活前后对比分镜与人物情绪插画"
                    if strategy_id == "a"
                    else ("结构化卡片网格 + 图标标注 + 高亮关键词" if strategy_id == "b" else "大视觉意象主图 + 精炼金句大字")
                ),
                "layout": layout_mid,
            })
        pages.append({
            "page": count,
            "type": "ending",
            "title": "一张清单收尾 · 照着核对",
            "subtitle": "记住这 3 条，少走弯路",
            "points": [p[:26] for p in paras[-3:]] or [clean_title],
            "visual": "勾选核对清单卡片 + 温暖收尾徽章",
            "layout": "sparse",
        })
        return pages

    return {
        "analysis": {
            "content_type": "专业干货 / 避坑指南",
            "topic": clean_title,
            "target_audience": "关注家庭决策与实用干货的读者",
            "tone": "专业清晰、实用可落地",
            "selling_points": [p[:30] for p in paras[:3]],
            "recommended_count": count,
            "recommended_strategy": "b",
            "recommended_style": "notion",
            "recommended_layout": "balanced",
        },
        "strategies": [
            {
                "id": "a",
                "name": "策略 A · 故事驱动型",
                "style": "warm",
                "layout": "balanced",
                "style_reason": "温暖治愈色调增强真实故事代入感与情感共鸣",
                "pages": _build_pages("a", "balanced"),
            },
            {
                "id": "b",
                "name": "策略 B · 信息密集型",
                "style": "notion",
                "layout": "dense",
                "style_reason": "Notion 手绘知识卡信息密度高、收藏率极佳",
                "pages": _build_pages("b", "dense"),
            },
            {
                "id": "c",
                "name": "策略 C · 视觉优先型",
                "style": "bold",
                "layout": "sparse",
                "style_reason": "高对比吸睛标题与大主视觉，滑屏停留率最高",
                "pages": _build_pages("c", "list"),
            },
        ],
    }


def analyze_xhs_content(
    app: Any,
    session_dir: Path,
    *,
    title: str,
    body: str,
    page_count: int = 5,
    audience_hint: str = "",
    style_hint: str = "",
) -> dict[str, Any]:
    """baoyu-xhs-images Steps 1–3: save source.md, run deep analysis -> analysis.md, generate 3 strategy outlines A/B/C."""
    session_dir.mkdir(parents=True, exist_ok=True)
    source_path = session_dir / "source.md"
    _backup_if_exists(source_path)
    source_path.write_text(f"# {title}\n\n{body}\n", encoding="utf-8")

    analysis_fw = _read_ref_md(BAOYU_XHS_DIR / "references" / "workflows" / "analysis-framework.md", 3000)
    outline_tpl = _read_ref_md(BAOYU_XHS_DIR / "references" / "workflows" / "outline-template.md", 3000)

    data: dict[str, Any] | None = None
    try:
        from .video_director import _call_director_llm, _extract_json_object

        valid_styles = [s["id"] for s in XHS_STYLES]
        valid_layouts = [l["id"] for l in XHS_LAYOUTS]
        sys_prompt = (
            "你是官方 `baoyu-xhs-images` 小红书/图文贴信息图策划专家。\n"
            "严格按下方分析框架与大纲规范，基于用户原文一次性完成：\n"
            "1. 深度内容分析（内容类型、核心卖点、受众、调性、推荐张数、推荐策略/风格/布局）；\n"
            "2. 输出 3 套差异化大纲策略（a=故事驱动型，b=信息密集型，c=视觉优先型），每套必须有不同的页面节奏和不同的推荐视觉风格！\n"
            f"可用 style 枚举：{valid_styles}\n"
            f"可用 layout 枚举：{valid_layouts}\n"
            "每页内容必须忠实于原文数字、条款与观点，严禁虚构事实。\n"
            "严格返回单个 JSON 对象：\n"
            "{\n"
            '  "analysis": {"content_type": "...", "topic": "...", "target_audience": "...", "tone": "...", "selling_points": ["..."], "recommended_count": 5, "recommended_strategy": "b", "recommended_style": "notion", "recommended_layout": "balanced"},\n'
            '  "strategies": [\n'
            '    {"id": "a", "name": "策略 A · 故事驱动型", "style": "warm", "layout": "balanced", "style_reason": "...", "pages": [{"page": 1, "type": "cover", "title": "...", "subtitle": "...", "points": ["..."], "visual": "...", "layout": "sparse"}, ...]},\n'
            '    {"id": "b", ...},\n'
            '    {"id": "c", ...}\n'
            "  ]\n"
            "}\n\n"
            f"分析框架参考：\n{analysis_fw[:1800]}\n\n大纲模板参考：\n{outline_tpl[:1800]}"
        )
        user_payload = (
            f"期望张数：{max(2, min(10, int(page_count or 5)))} 张\n"
            f"受众补充：{audience_hint or '默认按正文判断'}\n"
            f"风格偏好：{style_hint or '自动推荐'}\n"
            f"稿件标题：{title}\n"
            f"稿件正文：\n{body[:8000]}"
        )
        raw = _call_director_llm(
            app,
            system_prompt=sys_prompt,
            user_payload=user_payload,
            max_tokens=4200,
            temperature=0.35,
            timeout=90,
        )
        parsed = _extract_json_object(raw or "") if raw else None
        if parsed and isinstance(parsed.get("strategies"), list) and len(parsed["strategies"]) >= 3:
            valid_style_set = set(valid_styles)
            valid_layout_set = set(valid_layouts)
            clean_strats: list[dict[str, Any]] = []
            for idx, st in enumerate(parsed["strategies"][:3]):
                if not isinstance(st, dict) or not isinstance(st.get("pages"), list) or not st["pages"]:
                    continue
                sid = str(st.get("id") or ("a", "b", "c")[idx]).lower()
                s_style = str(st.get("style") or "notion").strip()
                if s_style not in valid_style_set:
                    s_style = ("warm", "notion", "bold")[idx]
                s_layout = str(st.get("layout") or "balanced").strip()
                if s_layout not in valid_layout_set:
                    s_layout = "balanced"
                clean_pages: list[dict[str, Any]] = []
                for p_i, pg in enumerate(st["pages"][:10], 1):
                    if not isinstance(pg, dict):
                        continue
                    p_type = str(pg.get("type") or ("cover" if p_i == 1 else ("ending" if p_i == len(st["pages"]) else "content")))
                    p_layout = str(pg.get("layout") or ("sparse" if p_type in ("cover", "ending") else s_layout))
                    if p_layout not in valid_layout_set:
                        p_layout = "sparse" if p_type in ("cover", "ending") else "balanced"
                    pts = pg.get("points") if isinstance(pg.get("points"), list) else []
                    clean_pages.append({
                        "page": p_i,
                        "type": p_type,
                        "title": str(pg.get("title") or f"第 {p_i} 页").strip()[:60],
                        "subtitle": str(pg.get("subtitle") or "").strip()[:80],
                        "points": [str(x).strip()[:120] for x in pts[:8] if str(x).strip()],
                        "visual": str(pg.get("visual") or "清晰信息卡与手绘图标插画").strip()[:220],
                        "layout": p_layout,
                    })
                if clean_pages:
                    clean_strats.append({
                        "id": sid,
                        "name": str(st.get("name") or f"策略 {sid.upper()}").strip(),
                        "style": s_style,
                        "layout": s_layout,
                        "style_reason": str(st.get("style_reason") or "").strip(),
                        "pages": clean_pages,
                    })
            if len(clean_strats) == 3:
                an = parsed.get("analysis") if isinstance(parsed.get("analysis"), dict) else {}
                data = {
                    "analysis": {
                        "content_type": str(an.get("content_type") or "干货分享"),
                        "topic": str(an.get("topic") or title),
                        "target_audience": str(an.get("target_audience") or "目标读者"),
                        "tone": str(an.get("tone") or "清晰实用"),
                        "selling_points": [str(x) for x in (an.get("selling_points") or [])[:5]],
                        "recommended_count": max(2, min(10, int(an.get("recommended_count") or len(clean_strats[1]["pages"])))),
                        "recommended_strategy": str(an.get("recommended_strategy") or "b").lower(),
                        "recommended_style": str(an.get("recommended_style") or clean_strats[1]["style"]),
                        "recommended_layout": str(an.get("recommended_layout") or clean_strats[1]["layout"]),
                    },
                    "strategies": clean_strats,
                }
    except Exception as exc:
        LOG.warning("baoyu-xhs-images LLM analysis failed, using structured fallback: %s", exc)

    if data is None:
        data = _fallback_xhs_analysis_and_outlines(title, body, page_count=page_count)

    # Persist real Skill artifacts: analysis.md & outline-strategy-a/b/c.md
    an = data["analysis"]
    analysis_md = (
        f"# 内容深度分析（baoyu-xhs-images）\n\n"
        f"- **主题**：{an['topic']}\n"
        f"- **内容类型**：{an['content_type']}\n"
        f"- **目标受众**：{an['target_audience']}\n"
        f"- **调性风格**：{an['tone']}\n"
        f"- **建议张数**：{an['recommended_count']} 张\n"
        f"- **推荐策略 / 风格 / 布局**：策略 {an['recommended_strategy'].upper()} / `{an['recommended_style']}` / `{an['recommended_layout']}`\n\n"
        f"## 核心卖点\n"
        + "\n".join(f"- {pt}" for pt in (an.get("selling_points") or [title]))
        + "\n"
    )
    (session_dir / "analysis.md").write_text(analysis_md, encoding="utf-8")

    for strat in data["strategies"]:
        md = _format_xhs_outline_md(strat, elements={})
        (session_dir / f"outline-strategy-{strat['id']}.md").write_text(md, encoding="utf-8")

    return {**data, "analysis_md": analysis_md}


def _format_xhs_outline_md(strategy: dict[str, Any], elements: dict[str, Any], watermark: str = "") -> str:
    lines = [
        "---",
        f"strategy: {strategy.get('id', 'b')}",
        f"name: {strategy.get('name', '')}",
        f"style: {strategy.get('style', 'notion')}",
        f"layout: {strategy.get('layout', 'balanced')}",
        f"image_count: {len(strategy.get('pages') or [])}",
    ]
    if elements:
        lines.append(f"elements: {json.dumps(elements, ensure_ascii=False)}")
    if watermark:
        lines.append(f"watermark: {watermark}")
    lines.append("---\n")
    for pg in strategy.get("pages") or []:
        lines.append(f"## P{pg['page']} {pg.get('title', '')}")
        lines.append(f"**Type**: {pg.get('type', 'content')}")
        if pg.get("subtitle"):
            lines.append(f"**Subtitle**: {pg['subtitle']}")
        lines.append(f"**Layout**: {pg.get('layout', 'balanced')}")
        lines.append(f"**Visual**: {pg.get('visual', '')}")
        if pg.get("points"):
            lines.append("**Points**:")
            for pt in pg["points"]:
                lines.append(f"- {pt}")
        lines.append("")
    return "\n".join(lines)


def _extract_canvas_layout_section(layout_id: str) -> str:
    canvas_md = _read_ref_md(BAOYU_XHS_DIR / "references" / "elements" / "canvas.md", 12000)
    if not canvas_md:
        return f"Layout: {layout_id}"
    pat = re.compile(rf"(?im)^###?\s+[^\n]*\b{re.escape(layout_id)}\b[^\n]*\n([\s\S]*?)(?=^###?\s|\Z)")
    m = pat.search(canvas_md)
    if m:
        return m.group(0).strip()[:1200]
    meta = next((l for l in XHS_LAYOUTS if l["id"] == layout_id), None)
    return f"## Layout: {layout_id}\n- Description: {meta['desc'] if meta else layout_id}"


def assemble_xhs_page_prompt(
    page: dict[str, Any],
    *,
    total_pages: int,
    style: str,
    elements: dict[str, Any] | None = None,
    watermark: str = "",
) -> str:
    """Assemble official baoyu-xhs-images page prompt directly from references/presets/<style>.md + elements/canvas.md."""
    preset_md = _read_ref_md(BAOYU_XHS_DIR / "references" / "presets" / f"{style}.md", 2600)
    layout_id = str(page.get("layout") or ("sparse" if page.get("type") in ("cover", "ending") else "balanced"))
    layout_section = _extract_canvas_layout_section(layout_id)
    el = elements if isinstance(elements, dict) else {}

    extra_el_lines: list[str] = []
    if el.get("background") and el["background"] != "default":
        extra_el_lines.append(f"- Background override: {el['background']}")
    if isinstance(el.get("decorations"), list) and el["decorations"]:
        extra_el_lines.append(f"- Decorations: {', '.join(str(d) for d in el['decorations'])}")
    if el.get("emphasis") and el["emphasis"] != "default":
        extra_el_lines.append(f"- Emphasis style: {el['emphasis']}")

    points_md = "\n".join(f"  - {pt}" for pt in (page.get("points") or []))
    pos_label = {"cover": "Cover", "ending": "Ending"}.get(str(page.get("type") or ""), "Content")
    wm_section = (
        f"\n---\n\n## Watermark\n\nInclude a subtle watermark \"{watermark}\" positioned at bottom-right "
        "with approximately 45% visibility. The watermark should be legible but not distracting from the main content.\n"
        if watermark.strip()
        else ""
    )

    return (
        "Create a Xiaohongshu (Little Red Book) style infographic following these guidelines:\n\n"
        "## Image Specifications\n"
        "- **Type**: Infographic\n"
        "- **Orientation**: Portrait (vertical)\n"
        "- **Aspect Ratio**: 3:4\n"
        f"- **Style Preset**: {style}\n\n"
        "## Core Principles\n"
        "- Hand-drawn quality throughout (unless preset is study-notes realistic handwritten paper)\n"
        "- Keep information concise, highlight keywords and core concepts with crisp Chinese legibility\n"
        "- Use ample whitespace for easy mobile visual scanning\n"
        "- Maintain clear visual hierarchy and safe margins (10% padding on all sides)\n\n"
        "## Language\n"
        "- Use Simplified Chinese matching all text content below verbatim (no garbled characters, no random English)\n"
        "- Match Chinese punctuation style (“”，。！)\n\n"
        "---\n\n"
        f"## Style Specification ({style})\n\n{preset_md}\n"
        + ("\n**Custom Element Adjustments**:\n" + "\n".join(extra_el_lines) + "\n" if extra_el_lines else "")
        + "\n---\n\n"
        f"{layout_section}\n\n"
        "---\n\n"
        "## Content\n\n"
        f"- **Position**: {pos_label} (Page {page.get('page', 1)} of {total_pages})\n"
        f"- **Title**: {page.get('title', '')}\n"
        + (f"- **Subtitle**: {page['subtitle']}\n" if page.get("subtitle") else "")
        + (f"- **Key Points**:\n{points_md}\n" if points_md else "")
        + f"- **Visual Concept**: {page.get('visual', '')}\n"
        + wm_section
    )


def prepare_xhs_prompts(
    session_dir: Path,
    *,
    topic_slug: str,
    strategy: dict[str, Any],
    pages: list[dict[str, Any]],
    style: str,
    layout: str,
    elements: dict[str, Any] | None = None,
    watermark: str = "",
) -> list[dict[str, Any]]:
    """Write confirmed outline.md and prompts/NN-{type}-{slug}.md before generating images."""
    prompts_dir = session_dir / "prompts"
    prompts_dir.mkdir(parents=True, exist_ok=True)
    slug = _slugify(topic_slug, "xhs")
    norm_pages: list[dict[str, Any]] = []
    for idx, pg in enumerate(pages[:10], 1):
        p_type = str(pg.get("type") or ("cover" if idx == 1 else ("ending" if idx == len(pages) else "content")))
        if p_type not in ("cover", "content", "ending"):
            p_type = "content"
        p_layout = str(pg.get("layout") or ("sparse" if p_type in ("cover", "ending") else layout))
        norm = {
            "page": idx,
            "type": p_type,
            "title": str(pg.get("title") or f"第 {idx} 页").strip(),
            "subtitle": str(pg.get("subtitle") or "").strip(),
            "points": [str(x).strip() for x in (pg.get("points") or []) if str(x).strip()],
            "visual": str(pg.get("visual") or "").strip(),
            "layout": p_layout,
        }
        norm_pages.append(norm)

    outline_doc = _format_xhs_outline_md(
        {**strategy, "style": style, "layout": layout, "pages": norm_pages},
        elements=elements or {},
        watermark=watermark,
    )
    outline_path = session_dir / "outline.md"
    _backup_if_exists(outline_path)
    outline_path.write_text(outline_doc, encoding="utf-8")

    items: list[dict[str, Any]] = []
    for norm in norm_pages:
        num = f"{norm['page']:02d}"
        base_name = f"{num}-{norm['type']}-{slug}"
        prompt_rel = f"prompts/{base_name}.md"
        image_name = f"{base_name}.png"
        prompt_text = str(pages[norm["page"] - 1].get("prompt_text") or "").strip() or assemble_xhs_page_prompt(
            norm,
            total_pages=len(norm_pages),
            style=style,
            elements=elements,
            watermark=watermark,
        )
        p_file = session_dir / prompt_rel
        _backup_if_exists(p_file)
        p_file.write_text(prompt_text, encoding="utf-8")
        items.append({
            **norm,
            "prompt_file": prompt_rel,
            "prompt_text": prompt_text,
            "filename": image_name,
            "role": "cover" if norm["page"] == 1 else "image",
            "ratio": "3:4",
            "dimensions": [1080, 1440],
        })
    return items


# ---------------------------------------------------------------------------
# Skill 2: baoyu-infographic (20 Layouts × 17 Styles, Verbatim Data Preservation)
# ---------------------------------------------------------------------------

def plan_baoyu_infographic(
    app: Any,
    session_dir: Path,
    *,
    title: str,
    body: str,
) -> dict[str, Any]:
    """baoyu-infographic Steps 1–3: save analysis.md + verbatim structured-content.md + 3-5 layout×style combos."""
    session_dir.mkdir(parents=True, exist_ok=True)
    (session_dir / "source.md").write_text(f"# {title}\n\n{body}\n", encoding="utf-8")

    valid_layouts = {l["id"] for l in INFOGRAPHIC_LAYOUTS}
    valid_styles = {s["id"] for s in INFOGRAPHIC_STYLES}
    parsed: dict[str, Any] | None = None

    try:
        from .video_director import _call_director_llm, _extract_json_object

        sys_prompt = (
            "你是官方 `baoyu-infographic` 高密度信息图规划专家。\n"
            "核心铁律：必须逐字原样保留原文所有数字、金额、比例、产品名和条款（verbatim），严禁编造或篡改数据。\n"
            f"可用 layout（20选1）：{sorted(valid_layouts)}\n"
            f"可用 style（17选1）：{sorted(valid_styles)}\n"
            "输出严格 JSON：\n"
            "{\n"
            '  "learning_objectives": ["读者看完这张图立刻掌握..."],\n'
            '  "sections": [{"heading": "模块标题", "key_concept": "核心概念", "verbatim_data": ["原样数字/事实"], "visual_element": "建议视觉元素", "labels": ["中文标签"]}],\n'
            '  "recommendations": [\n'
            '    {"layout": "bento-grid", "style": "craft-handmade", "reason": "推荐理由"}\n'
            "  ]\n"
            "}"
        )
        raw = _call_director_llm(
            app,
            system_prompt=sys_prompt,
            user_payload=f"标题：{title}\n正文：\n{body[:8000]}",
            max_tokens=3000,
            temperature=0.25,
            timeout=70,
        )
        obj = _extract_json_object(raw or "") if raw else None
        if obj and isinstance(obj.get("sections"), list) and obj["sections"]:
            recs = []
            for r in (obj.get("recommendations") or [])[:5]:
                if isinstance(r, dict) and r.get("layout") in valid_layouts and r.get("style") in valid_styles:
                    recs.append({
                        "layout": r["layout"],
                        "style": r["style"],
                        "reason": str(r.get("reason") or "").strip(),
                    })
            if not recs:
                recs = [
                    {"layout": "bento-grid", "style": "craft-handmade", "reason": "多模块便当盒结构，兼顾高信息密度与亲和可读性"},
                    {"layout": "comparison-matrix", "style": "corporate-memphis", "reason": "适合多维度参数与要点对比"},
                    {"layout": "linear-progression", "style": "ikea-manual", "reason": "适合按步骤拆解执行路径"},
                ]
            parsed = {
                "learning_objectives": [str(x) for x in (obj.get("learning_objectives") or [])[:4]],
                "sections": obj["sections"][:8],
                "recommendations": recs,
            }
    except Exception as exc:
        LOG.warning("baoyu-infographic LLM plan failed, using verbatim fallback: %s", exc)

    if parsed is None:
        paras = [p.strip() for p in re.split(r"\n+", body or "") if len(p.strip()) >= 6]
        sections = [
            {
                "heading": f"模块 {idx + 1}",
                "key_concept": p[:28],
                "verbatim_data": [p[:110]],
                "visual_element": "清晰图标与卡片框",
                "labels": [p[:16]],
            }
            for idx, p in enumerate(paras[:6])
        ] or [{"heading": title, "key_concept": title, "verbatim_data": [body[:120]], "visual_element": "核心卡片", "labels": [title[:16]]}]
        parsed = {
            "learning_objectives": [f"一张图看懂：{title}"],
            "sections": sections,
            "recommendations": [
                {"layout": "bento-grid", "style": "craft-handmade", "reason": "多模块总览便当盒布局 + 温暖手工纸艺风"},
                {"layout": "comparison-matrix", "style": "corporate-memphis", "reason": "清晰多维度对比矩阵 + 扁平矢量商业风"},
                {"layout": "hierarchical-layers", "style": "technical-schematic", "reason": "金字塔优先级分层 + 精密工程图解风"},
            ],
        }

    # Save structured-content.md verbatim
    sc_lines = [f"# {title}\n", "## Learning Objectives"]
    for lo in parsed["learning_objectives"]:
        sc_lines.append(f"- {lo}")
    sc_lines.append("\n## Sections (Verbatim Data)")
    for idx, sec in enumerate(parsed["sections"], 1):
        sc_lines.append(f"\n### {idx}. {sec.get('heading', '')}")
        sc_lines.append(f"- Key Concept: {sec.get('key_concept', '')}")
        sc_lines.append(f"- Visual Element: {sec.get('visual_element', '')}")
        for vd in sec.get("verbatim_data") or []:
            sc_lines.append(f"  - {vd}")
    structured_md = "\n".join(sc_lines) + "\n"
    (session_dir / "structured-content.md").write_text(structured_md, encoding="utf-8")
    return {**parsed, "structured_content_md": structured_md}


def assemble_infographic_prompt(
    session_dir: Path,
    *,
    title: str,
    structured_content_md: str,
    layout: str,
    style: str,
    aspect: str = "portrait",
    watermark: str = "",
) -> tuple[str, dict[str, Any]]:
    """Assemble official baoyu-infographic prompt directly from references/base-prompt.md + layouts/<layout>.md + styles/<style>.md."""
    aspect_spec = next((a for a in INFOGRAPHIC_ASPECTS if a["id"] == aspect), INFOGRAPHIC_ASPECTS[0])
    base_tpl = _read_ref_md(BAOYU_INFOGRAPHIC_DIR / "references" / "base-prompt.md", 3000)
    layout_md = _read_ref_md(BAOYU_INFOGRAPHIC_DIR / "references" / "layouts" / f"{layout}.md", 2400)
    style_md = _read_ref_md(BAOYU_INFOGRAPHIC_DIR / "references" / "styles" / f"{style}.md", 2400)

    prompt = (
        base_tpl.replace("{{LAYOUT}}", layout)
        .replace("{{STYLE}}", style)
        .replace("{{ASPECT_RATIO}}", aspect_spec["ratio"])
        .replace("{{LANGUAGE}}", "Simplified Chinese (简体中文)")
        .replace("{{LAYOUT_GUIDELINES}}", layout_md or layout)
        .replace("{{STYLE_GUIDELINES}}", style_md or style)
        .replace("{{CONTENT}}", structured_content_md[:2400])
        .replace("{{TEXT_LABELS}}", f"主标题：{title}（所有文字与数字必须清晰准确排印简体中文）")
    )
    if watermark.strip():
        prompt += f"\n\n## Watermark\nInclude a subtle watermark \"{watermark.strip()}\" at bottom-right.\n"

    prompts_dir = session_dir / "prompts"
    prompts_dir.mkdir(parents=True, exist_ok=True)
    p_file = prompts_dir / "infographic.md"
    _backup_if_exists(p_file)
    p_file.write_text(prompt, encoding="utf-8")
    return prompt, aspect_spec


# ---------------------------------------------------------------------------
# Skill 3: baoyu-cover-image (6 Dimensions + Reference Image Support)
# ---------------------------------------------------------------------------

def recommend_baoyu_cover_dimensions(title: str, body: str) -> dict[str, str]:
    corpus = f"{title} {(body or '')[:1200]}"
    if any(k in corpus for k in ("保险", "金融", "规划", "理财", "保单", "重疾", "医疗险", "养老")):
        return {
            "type": "conceptual",
            "palette": "elegant",
            "rendering": "flat-vector",
            "text_level": "title-subtitle",
            "mood": "balanced",
            "font": "clean",
            "aspect": "3:4",
            "reason": "专业规划与科普内容推荐「概念分区 + 雅致色板 + 扁平矢量」",
        }
    if any(k in corpus for k in ("避坑", "警惕", "千万别", "误区", "真相")):
        return {
            "type": "typography",
            "palette": "vivid",
            "rendering": "flat-vector",
            "text_level": "text-rich",
            "mood": "bold",
            "font": "display",
            "aspect": "3:4",
            "reason": "避坑警示类推荐「大字报排版 + 鲜明对比 + 强情绪张力」",
        }
    return {
        "type": "metaphor",
        "palette": "warm",
        "rendering": "hand-drawn",
        "text_level": "title-only",
        "mood": "balanced",
        "font": "handwritten",
        "aspect": "3:4",
        "reason": "推荐「视觉隐喻 + 暖调手绘」提升图文首图亲和力与点击率",
    }


def assemble_baoyu_cover_prompt(
    session_dir: Path,
    *,
    title: str,
    subtitle: str,
    body: str,
    cover_type: str,
    palette: str,
    rendering: str,
    text_level: str,
    mood: str,
    font: str,
    aspect: str,
    watermark: str = "",
    ref_filename: str = "",
) -> tuple[str, dict[str, Any]]:
    """Assemble official baoyu-cover-image prompts/cover.md directly from references/ files."""
    aspect_spec = next((a for a in COVER_ASPECTS if a["id"] == aspect), COVER_ASPECTS[0])
    palette_md = _read_ref_md(BAOYU_COVER_DIR / "references" / "palettes" / f"{palette}.md", 1600)
    rendering_md = _read_ref_md(BAOYU_COVER_DIR / "references" / "renderings" / f"{rendering}.md", 1600)
    types_md = _read_ref_md(BAOYU_COVER_DIR / "references" / "types.md", 2600)

    type_block = ""
    m_tp = re.search(rf"(?im)^###?\s+[^\n]*\b{re.escape(cover_type)}\b[^\n]*\n([\s\S]*?)(?=^###?\s|\Z)", types_md)
    if m_tp:
        type_block = m_tp.group(0).strip()[:800]

    mood_desc = {
        "subtle": "Use low contrast, muted colors, light visual weight, calm aesthetic.",
        "balanced": "Use medium contrast, normal saturation, balanced visual weight.",
        "bold": "Use high contrast, vivid saturated colors, heavy visual weight, dynamic energy.",
    }.get(mood, "Use medium contrast, balanced visual weight.")

    font_desc = {
        "clean": "Use clean geometric sans-serif Chinese typography. Modern, minimal letterforms.",
        "handwritten": "Use warm hand-lettered Chinese typography with organic brush strokes.",
        "serif": "Use elegant serif Chinese typography with refined editorial letterforms.",
        "display": "Use bold decorative display Chinese typography with heavy expressive headlines.",
    }.get(font, "Use clean bold Chinese typography.")

    text_block = {
        "none": "No text elements anywhere on the image.",
        "title-only": f"Title (MUST render verbatim in crisp Simplified Chinese): {title}",
        "title-subtitle": f"Title (verbatim): {title}\nSubtitle: {subtitle or '一篇看懂核心要点'}",
        "text-rich": f"Title (verbatim): {title}\nSubtitle: {subtitle or '核心要点全解析'}\nTags: 干货收藏 / 避坑清单",
    }.get(text_level, f"Title (verbatim): {title}")

    fm_lines = [
        "---",
        f"type: {cover_type}",
        f"palette: {palette}",
        f"rendering: {rendering}",
        f"text: {text_level}",
        f"mood: {mood}",
        f"font: {font}",
        f"aspect: {aspect_spec['id']}",
    ]
    if ref_filename:
        fm_lines.extend([
            "references:",
            "  - ref_id: 01",
            f"    filename: refs/{ref_filename}",
            "    usage: style",
        ])
    fm_lines.append("---\n")

    summary = re.sub(r"\s+", " ", (body or "")).strip()[:280]
    prompt = (
        "\n".join(fm_lines)
        + "# Content Context\n"
        + f"Article title: {title}\n"
        + f"Content summary: {summary}\n\n"
        + "# Visual Design\n"
        + f"Type: {cover_type} | Palette: {palette} | Rendering: {rendering} | Font: {font} | Mood: {mood} | Aspect: {aspect_spec['id']} | Language: Simplified Chinese\n\n"
        + "# Text Elements\n"
        + f"{text_block}\n\n"
        + "# Mood & Font Application\n"
        + f"- Mood: {mood_desc}\n"
        + f"- Font: {font_desc}\n\n"
        + "# Composition Principles\n"
        + "- Maintain 40–55% clean breathing whitespace and 10% safe margins\n"
        + "- Simplified stylized visual anchor; NO realistic human faces or messy gibberish text\n\n"
        + (f"# Type Notes\n{type_block}\n\n" if type_block else "")
        + (f"# Palette Notes\n{palette_md}\n\n" if palette_md else "")
        + (f"# Rendering Notes\n{rendering_md}\n\n" if rendering_md else "")
        + (
            f"# Reference Style — MUST INCORPORATE\nCRITICAL: Match the color mood, texture, and visual family of refs/{ref_filename}.\n\n"
            if ref_filename
            else ""
        )
        + (f"# Watermark\nInclude a subtle watermark \"{watermark.strip()}\" at bottom-right.\n" if watermark.strip() else "")
    )

    prompts_dir = session_dir / "prompts"
    prompts_dir.mkdir(parents=True, exist_ok=True)
    p_file = prompts_dir / "cover.md"
    _backup_if_exists(p_file)
    p_file.write_text(prompt, encoding="utf-8")
    return prompt, aspect_spec
