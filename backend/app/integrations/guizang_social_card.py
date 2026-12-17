"""Guizang Social Card Skill (guizang-social-card-skill) native integration engine.

Provides:
  1. Installed skill manifest & asset registry (`skills/guizang-social-card-skill/`).
  2. All 10 official Guizang Design System palettes (6 Editorial Magazine x E-ink + 4 Swiss International).
  3. Pure-Python OKLab/OKLCH + WCAG 2 + APCA brand theme deriver matching `scripts/gz-theme.mjs`.
  4. High-resolution PNG card renderer (Pillow + installed Guizang `.webp` paper/halftone backdrops)
     and standard Guizang HTML deck exporter (`index.html`).
  5. Boss-manual (`老板说明书`) visual search planner for scheduled & on-demand image collection.
"""
from __future__ import annotations

from html import escape
import hashlib
from io import BytesIO
import json
import logging
import math
from pathlib import Path
import re
import tempfile
from typing import Any, Callable

import httpx
from PIL import Image, ImageDraw, ImageOps

from scripts import social_cards as base_cards
from scripts.pyav_media import load_font
from .guizang_html_composer import compose_official_guizang_html, plan_guizang_deck
from .guizang_runtime import guizang_runtime_status, render_html_with_chromium

LOG = logging.getLogger(__name__)

SKILL_ROOT = Path(__file__).resolve().parents[3] / 'skills' / 'guizang-social-card-skill'
BACKGROUNDS_DIR = SKILL_ROOT / 'assets' / 'screenshot-backgrounds'


GUIZANG_THEMES: dict[str, dict[str, Any]] = {
    'ink-classic': {
        'id': 'ink-classic',
        'name': '墨色经典',
        'en_name': 'Ink Classic',
        'family': 'magazine',
        'description': '温暖宣纸底 + 纯黑墨字，适合商业评论、专业观点与方法论内容',
        'paper': '#F1EFEA',
        'paper_2': '#E7E4DC',
        'ink': '#0A0A0B',
        'text_body': '#2E2D2B',
        'text_secondary': '#595753',
        'text_helper': '#6E6C67',
        'line': '#D5D1C7',
        'accent': '#111111',
        'accent_ink': '#111111',
        'accent_display': '#111111',
        'accent_on': '#F1EFEA',
        'dark': False,
        'bg_file': 'style-a/monocle-classic.webp',
        'contrast': 'WCAG 12.3 / APCA 91',
    },
    'indigo-porcelain': {
        'id': 'indigo-porcelain',
        'name': '青花靛蓝',
        'en_name': 'Indigo Porcelain',
        'family': 'magazine',
        'description': '冷静瓷白 + 靛蓝点缀，适合保险规划、数据分析与理性科普',
        'paper': '#F1F3F5',
        'paper_2': '#E4E9EF',
        'ink': '#0A1F3D',
        'text_body': '#213652',
        'text_secondary': '#4C607A',
        'text_helper': '#61748D',
        'line': '#CED8E3',
        'accent': '#315D93',
        'accent_ink': '#315D93',
        'accent_display': '#315D93',
        'accent_on': '#F1F3F5',
        'dark': False,
        'bg_file': 'style-a/indigo-porcelain.webp',
        'contrast': 'WCAG 9.3 / APCA 87',
    },
    'forest-ink': {
        'id': 'forest-ink',
        'name': '林间墨绿',
        'en_name': 'Forest Ink',
        'family': 'magazine',
        'description': '素雅米白 + 沉稳森绿，适合健康医疗、家庭保障与长期主义主题',
        'paper': '#F5F1E8',
        'paper_2': '#E8E3D5',
        'ink': '#1A2E1F',
        'text_body': '#2D4132',
        'text_secondary': '#536858',
        'text_helper': '#647969',
        'line': '#D3D0C3',
        'accent': '#2E6B4F',
        'accent_ink': '#2E6B4F',
        'accent_display': '#2E6B4F',
        'accent_on': '#F5F1E8',
        'dark': False,
        'bg_file': 'style-a/forest-ink.webp',
        'contrast': 'WCAG 8.0 / APCA 83',
    },
    'kraft-paper': {
        'id': 'kraft-paper',
        'name': '牛皮暖纸',
        'en_name': 'Kraft Paper',
        'family': 'magazine',
        'description': '温润牛皮纸底 + 焦糖棕，适合真实客户故事、复盘手记与顾问随笔',
        'paper': '#EEDFC7',
        'paper_2': '#E3D0B1',
        'ink': '#2A1E13',
        'text_body': '#403123',
        'text_secondary': '#64513F',
        'text_helper': '#735F4B',
        'line': '#D2BEA0',
        'accent': '#9B5A2E',
        'accent_ink': '#804212',
        'accent_display': '#9B5A2E',
        'accent_on': '#EEDFC7',
        'dark': False,
        'bg_file': 'style-a/kraft-paper.webp',
        'contrast': 'WCAG 8.1 / APCA 77',
    },
    'dune': {
        'id': 'dune',
        'name': '沙丘画廊',
        'en_name': 'Dune',
        'family': 'magazine',
        'description': '暖沙画廊纸 + 雅致古铜，适合高净值规划、资产配置与克制美学',
        'paper': '#F0E6D2',
        'paper_2': '#E4D7BE',
        'ink': '#1F1A14',
        'text_body': '#362F26',
        'text_secondary': '#5E5447',
        'text_helper': '#6E6354',
        'line': '#D3C5AC',
        'accent': '#8F7650',
        'accent_ink': '#705833',
        'accent_display': '#8F7650',
        'accent_on': '#F0E6D2',
        'dark': False,
        'bg_file': 'style-a/dune.webp',
        'contrast': 'WCAG 9.2 / APCA 82',
    },
    'midnight-ink': {
        'id': 'midnight-ink',
        'name': '暗夜鎏金',
        'en_name': 'Midnight Ink',
        'family': 'magazine',
        'description': '唯一官方暗色电子杂志主题，黑底金字，适合深度洞察与夜读封面',
        'paper': '#0E0D0C',
        'paper_2': '#191714',
        'ink': '#ECE2CF',
        'text_body': '#D9CEBA',
        'text_secondary': '#B4A995',
        'text_helper': '#998F7D',
        'line': '#302B24',
        'accent': '#D4A04A',
        'accent_ink': '#E0AB56',
        'accent_display': '#D4A04A',
        'accent_on': '#0E0D0C',
        'dark': True,
        'bg_file': None,
        'contrast': 'WCAG 12.2 / APCA 76',
    },
    'ikb': {
        'id': 'ikb',
        'name': '克莱因蓝',
        'en_name': 'IKB Blue',
        'family': 'swiss',
        'description': '瑞士国际网格默认色，高对比深蓝强调块，适合产品评测与干货拆解',
        'paper': '#FAFAF8',
        'paper_2': '#F0F1EE',
        'ink': '#0A0A0A',
        'text_body': '#222222',
        'text_secondary': '#525252',
        'text_helper': '#666666',
        'line': '#D4D4D0',
        'accent': '#002FA7',
        'accent_ink': '#002FA7',
        'accent_display': '#002FA7',
        'accent_on': '#FFFFFF',
        'dark': False,
        'bg_file': 'style-b/ikb-dot-gradient.webp',
        'contrast': 'WCAG 14.7 / APCA 99',
    },
    'lemon': {
        'id': 'lemon',
        'name': '柠檬高亮黄',
        'en_name': 'Lemon Yellow',
        'family': 'swiss',
        'description': '亮眼荧光黄块 + 纯黑字体，适合消费避坑、活力清单与高频互动卡',
        'paper': '#FAFAF8',
        'paper_2': '#F2F1EA',
        'ink': '#0A0A0A',
        'text_body': '#222222',
        'text_secondary': '#525252',
        'text_helper': '#666666',
        'line': '#D4D4D0',
        'accent': '#FFD500',
        'accent_ink': '#7A5F00',
        'accent_display': '#7A5F00',
        'accent_on': '#0A0A0A',
        'dark': False,
        'bg_file': 'style-b/lemon-grid.webp',
        'contrast': 'WCAG 14.7 / APCA 99',
    },
    'lemon-green': {
        'id': 'lemon-green',
        'name': '柠绿荧光',
        'en_name': 'Lemon Green',
        'family': 'swiss',
        'description': '荧光柠绿高辨识度标记，适合健康科普、核保要点与新趋势解读',
        'paper': '#FAFAF8',
        'paper_2': '#EFF2EA',
        'ink': '#0A0A0A',
        'text_body': '#222222',
        'text_secondary': '#525252',
        'text_helper': '#666666',
        'line': '#D4D4D0',
        'accent': '#C5E803',
        'accent_ink': '#4A6400',
        'accent_display': '#4A6400',
        'accent_on': '#0A0A0A',
        'dark': False,
        'bg_file': 'style-b/lemon-green-dot-shadow.webp',
        'contrast': 'WCAG 14.7 / APCA 99',
    },
    'safety-orange': {
        'id': 'safety-orange',
        'name': '安全警示橙',
        'en_name': 'Safety Orange',
        'family': 'swiss',
        'description': '强风险警示橙 + 极简黑线，适合保险避坑提醒、条款红线与决策对比',
        'paper': '#FAFAF8',
        'paper_2': '#F4EFEA',
        'ink': '#0A0A0A',
        'text_body': '#222222',
        'text_secondary': '#525252',
        'text_helper': '#666666',
        'line': '#D4D4D0',
        'accent': '#FF6B35',
        'accent_ink': '#C2410C',
        'accent_display': '#FF6B35',
        'accent_on': '#FFFFFF',
        'dark': False,
        'bg_file': 'style-b/safety-orange-halftone.webp',
        'contrast': 'WCAG 14.7 / APCA 99',
    },
}

BRAND_COLOR_PRESETS: list[dict[str, str]] = [
    {'hex': '', 'label': '沿用所选主题默认配色'},
    {'hex': '#002FA7', 'label': '克莱因深蓝 (#002FA7)'},
    {'hex': '#1D4ED8', 'label': '科技靛蓝 (#1D4ED8)'},
    {'hex': '#B68944', 'label': '金融古铜金 (#B68944)'},
    {'hex': '#2E6B4F', 'label': '健康森墨绿 (#2E6B4F)'},
    {'hex': '#C8442C', 'label': '社论朱砂红 (#C8442C)'},
    {'hex': '#FF6B35', 'label': '避坑警示橙 (#FF6B35)'},
    {'hex': '#7C3AED', 'label': '深邃紫罗兰 (#7C3AED)'},
    {'hex': '#0F766E', 'label': '深青瓷蓝 (#0F766E)'},
    {'hex': '#9B5A2E', 'label': '焦糖暖棕 (#9B5A2E)'},
    {'hex': '#BE123C', 'label': '玫瑰绯红 (#BE123C)'},
    {'hex': '#1F2937', 'label': '商务曜石黑 (#1F2937)'},
]

GUIZANG_RECIPES: list[dict[str, Any]] = [
    {
        'id': 'xhs_editorial_deck',
        'name': '电子杂志多页组图（M01→M05→M07）',
        'family': 'magazine',
        'media_types': ['tietu', 'moments'],
        'ratio': '3:4',
        'structure_type': '干货组图',
        'description': 'M01 杂志封面 + M03/M05/M08 正文拆解 + M07 结语台账，默认 5 张 3:4 竖图',
    },
    {
        'id': 'xhs_swiss_deck',
        'name': '瑞士网格多页组图（S01→S02→S12）',
        'family': 'swiss',
        'media_types': ['tietu', 'moments'],
        'ratio': '3:4',
        'structure_type': '干货组图',
        'description': 'S01 瑞士大字封面 + S02 网格卡片 / S03 对比 / S04 步骤 + S12 结语页',
    },
    {
        'id': 'xhs_editorial_ledger',
        'name': '杂志核查清单台账（M05 / M08）',
        'family': 'magazine',
        'media_types': ['tietu', 'moments'],
        'ratio': '3:4',
        'structure_type': '对比清单卡',
        'description': '高密度编号清单台账，适合避坑核对、条款逐项拆解与实操步骤',
    },
    {
        'id': 'xhs_swiss_compare',
        'name': '瑞士双栏对比拆解（S03 / S05）',
        'family': 'swiss',
        'media_types': ['tietu', 'moments'],
        'ratio': '3:4',
        'structure_type': '对比清单卡',
        'description': '强视觉反差左右对比 + 风险提醒条，适合两款产品对比与常见误区纠偏',
    },
    {
        'id': 'moments_quote_single',
        'name': '杂志氛围金句单卡（M04 / M09）',
        'family': 'magazine',
        'media_types': ['moments'],
        'ratio': '3:4',
        'structure_type': '金句观点卡',
        'description': '单张大字核心论点 + 纤细分隔线 + 顾问签名尾注，适合朋友圈精炼刷屏',
    },
    {
        'id': 'wechat_editorial_pair',
        'name': '公众号杂志双封面 + 信息卡（W01）',
        'family': 'magazine',
        'media_types': ['wechat'],
        'ratio': '21:9 + 1:1',
        'structure_type': '封面对',
        'description': '21:9 头条宽封面（2100×900）+ 1:1 短标题方图（1080×1080）+ 可选正文信息卡',
    },
    {
        'id': 'wechat_swiss_pair',
        'name': '公众号瑞士双封面 + 信息卡（W02）',
        'family': 'swiss',
        'media_types': ['wechat'],
        'ratio': '21:9 + 1:1',
        'structure_type': '封面对',
        'description': '高对比瑞士大字双封面（21:9 + 1:1）+ 网格结构化信息卡，识别度极强',
    },
    {
        'id': 'video_editorial_cover',
        'name': '短视频杂志双比例封面（3:4 + 4:3）',
        'family': 'magazine',
        'media_types': ['video'],
        'ratio': '3:4 + 4:3',
        'structure_type': '封面主图',
        'description': '一次产出 3:4 竖版封面（900×1200）与 4:3 横版封面（1200×900），支持嵌入图库照片',
    },
    {
        'id': 'video_swiss_cover',
        'name': '短视频瑞士高对比封面（3:4 + 4:3）',
        'family': 'swiss',
        'media_types': ['video'],
        'ratio': '3:4 + 4:3',
        'structure_type': '封面主图',
        'description': '醒目色块标号 + 大号黑体标题，信息流刷屏点击率高',
    },
]

STRUCTURE_TYPES: tuple[str, ...] = (
    '人设场景图',
    '行业实拍图',
    '封面主图',
    '封面对',
    '干货组图',
    '对比清单卡',
    '金句观点卡',
    '正文信息卡',
    '背景素材图',
    '通用配图',
)

MEDIA_CHANNELS: list[dict[str, str]] = [
    {'id': 'boss', 'label': '老板人设与行业实拍', 'category_id': 'production-images-boss'},
    {'id': 'wechat', 'label': '公众号', 'category_id': 'production-images-wechat'},
    {'id': 'xhs', 'label': '小红书图文', 'category_id': 'production-images-xhs'},
    {'id': 'moments', 'label': '朋友圈', 'category_id': 'production-images-moments'},
    {'id': 'video', 'label': '短视频封面', 'category_id': 'production-images-video'},
    {'id': 'cards', 'label': '归藏社交卡片', 'category_id': 'production-images-cards'},
]

MEDIA_CHANNEL_LABELS = {m['id']: m['label'] for m in MEDIA_CHANNELS}
CATEGORY_TO_MEDIA_CHANNEL = {m['category_id']: m['id'] for m in MEDIA_CHANNELS}


def skill_info(data_dir: Path | None = None) -> dict[str, Any]:
    installed = SKILL_ROOT.is_dir() and (SKILL_ROOT / 'SKILL.md').is_file()
    file_count = sum(1 for p in SKILL_ROOT.rglob('*') if p.is_file()) if installed else 0
    bg_files = sorted(
        str(p.relative_to(BACKGROUNDS_DIR))
        for p in BACKGROUNDS_DIR.rglob('*.webp')
        if p.is_file()
    ) if BACKGROUNDS_DIR.is_dir() else []
    rt = guizang_runtime_status(data_dir)
    return {
        'id': 'guizang-social-card-skill',
        'name': '归藏社交卡片 Skill（guizang-social-card-skill）',
        'installed': installed,
        'path': str(SKILL_ROOT),
        'file_count': file_count,
        'theme_count': len(GUIZANG_THEMES),
        'recipe_count': 28,
        'background_count': len(bg_files),
        'runtime': rt,
        'license': 'AGPL-3.0（已附带原始 LICENSE 与 COMMERCIAL_LICENSING.md）',
        'themes': list(GUIZANG_THEMES.values()),
        'brand_presets': BRAND_COLOR_PRESETS,
        'recipes': GUIZANG_RECIPES,
        'media_channels': MEDIA_CHANNELS,
        'structure_types': list(STRUCTURE_TYPES),
    }


# ---------------------------------------------------------------------------
# Pure-Python OKLab / OKLCH + WCAG 2 + APCA brand theme deriver (gz-theme.mjs parity)
# ---------------------------------------------------------------------------

def _clamp(x: float, lo: float, hi: float) -> float:
    return min(hi, max(lo, x))


def _parse_hex(hex_str: str) -> tuple[float, float, float]:
    m = re.match(r'^#?([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$', str(hex_str or '').strip())
    if not m:
        raise ValueError(f'不是合法的十六进制色值：{hex_str}')
    h = m.group(1)
    if len(h) == 3:
        h = ''.join(c * 2 for c in h)
    return (int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0)


def _hex_to_rgb255(hex_str: str) -> tuple[int, int, int]:
    r, g, b = _parse_hex(hex_str)
    return (round(r * 255), round(g * 255), round(b * 255))


def _to_hex(rgb: tuple[float, float, float]) -> str:
    return '#' + ''.join(f'{round(_clamp(c, 0.0, 1.0) * 255):02X}' for c in rgb)


def _to_linear(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _from_linear(c: float) -> float:
    if c <= 0.0:
        return 0.0
    return 12.92 * c if c <= 0.0031308 else 1.055 * (c ** (1.0 / 2.4)) - 0.055


def _cbrt(x: float) -> float:
    return math.copysign(abs(x) ** (1.0 / 3.0), x)


def _rgb_to_oklab(rgb: tuple[float, float, float]) -> tuple[float, float, float]:
    r, g, b = (_to_linear(c) for c in rgb)
    l = _cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b)
    m = _cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b)
    s = _cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b)
    return (
        0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s,
        1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s,
        0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s,
    )


def _oklab_to_rgb(lab: tuple[float, float, float]) -> tuple[float, float, float]:
    L, a, b = lab
    l = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3
    m = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3
    s = (L - 0.0894841775 * a - 1.2914855480 * b) ** 3
    return (
        _from_linear(4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s),
        _from_linear(-1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s),
        _from_linear(-0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s),
    )


def _hex_to_oklch(hex_str: str) -> tuple[float, float, float]:
    L, a, b = _rgb_to_oklab(_parse_hex(hex_str))
    c = math.hypot(a, b)
    h = (math.degrees(math.atan2(b, a))) % 360.0 if c >= 1e-4 else 0.0
    return (L, c, h)


def _oklch_to_hex(l: float, c: float, h: float) -> str:
    l = _clamp(l, 0.0, 1.0)
    rad = math.radians(h)
    rgb = _oklab_to_rgb((l, c * math.cos(rad), c * math.sin(rad)))
    if not all(-1e-6 <= v <= 1.0 + 1e-6 for v in rgb):
        lo, hi = 0.0, c
        while hi - lo > 1e-5:
            mid = (lo + hi) / 2.0
            cand = _oklab_to_rgb((l, mid * math.cos(rad), mid * math.sin(rad)))
            if all(-1e-6 <= v <= 1.0 + 1e-6 for v in cand):
                lo = mid
            else:
                hi = mid
        rgb = _oklab_to_rgb((l, lo * math.cos(rad), lo * math.sin(rad)))
    return _to_hex(rgb)


def _wcag_contrast(fg: str, bg: str) -> float:
    def lum(h: str) -> float:
        r, g, b = (_to_linear(c) for c in _parse_hex(h))
        return 0.2126 * r + 0.7152 * g + 0.0722 * b
    la, lb = lum(fg), lum(bg)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def _apca_contrast(fg: str, bg: str) -> float:
    def y(h: str) -> float:
        r, g, b = (c ** 2.4 for c in _parse_hex(h))
        val = 0.2126729 * r + 0.7151522 * g + 0.072175 * b
        return val + (0.022 - val) ** 1.414 if val < 0.022 else val
    yt, yb = y(fg), y(bg)
    if abs(yb - yt) < 0.0005:
        return 0.0
    if yb > yt:
        s = (yb ** 0.56 - yt ** 0.57) * 1.14
        return 0.0 if s < 0.1 else (s - 0.027) * 100.0
    s = (yb ** 0.65 - yt ** 0.62) * 1.14
    return 0.0 if s > -0.1 else (s + 0.027) * 100.0


def _text_safe_accent(accent: str, paper: str) -> str:
    if abs(_apca_contrast(accent, paper)) >= 60 and _wcag_contrast(accent, paper) >= 4.5:
        return accent
    l, c, h = _hex_to_oklch(accent)
    dark = _hex_to_oklch(paper)[0] < 0.5
    for step in range(1, 180):
        nl = l + step * 0.005 if dark else l - step * 0.005
        if nl <= 0.02 or nl >= 0.98:
            break
        cand = _oklch_to_hex(nl, c, h)
        if abs(_apca_contrast(cand, paper)) >= 60 and _wcag_contrast(cand, paper) >= 4.5:
            return cand
    return '#FFFFFF' if dark else '#111111'


def derive_guizang_brand_theme(brand_hex: str, family: str = 'magazine') -> dict[str, Any]:
    """Derive a WCAG + APCA contrast-safe Guizang theme from a custom brand hex color."""
    clean_hex = _to_hex(_parse_hex(brand_hex))
    l, c, h = _hex_to_oklch(clean_hex)
    fam = 'swiss' if family == 'swiss' else 'magazine'
    if fam == 'magazine':
        # Editorial keeps chroma <= 0.12 and harmonious warm-tinted paper
        accent_l = _clamp(l, 0.36, 0.60)
        accent_c = min(c, 0.12)
        accent = _oklch_to_hex(accent_l, accent_c, h)
        paper = _oklch_to_hex(0.955, min(c * 0.08, 0.014), h)
        paper_2 = _oklch_to_hex(0.918, min(c * 0.12, 0.020), h)
        ink = _oklch_to_hex(0.18, min(c * 0.18, 0.032), h)
        line = _oklch_to_hex(0.84, min(c * 0.12, 0.018), h)
    else:
        accent_l = _clamp(l, 0.34, 0.84)
        accent_c = min(c, 0.28)
        accent = _oklch_to_hex(accent_l, accent_c, h)
        paper = '#FAFAF8'
        paper_2 = '#F1F1EE'
        ink = '#0A0A0A'
        line = '#D4D4D0'

    accent_ink = _text_safe_accent(accent, paper)
    accent_display = accent if abs(_apca_contrast(accent, paper)) >= 45 else accent_ink
    accent_on = '#FFFFFF' if abs(_apca_contrast('#FFFFFF', accent)) >= abs(_apca_contrast('#0A0A0A', accent)) else '#0A0A0A'
    text_body = _oklch_to_hex(0.28, 0.012, h) if fam == 'magazine' else '#222222'
    text_secondary = _oklch_to_hex(0.46, 0.014, h) if fam == 'magazine' else '#525252'
    text_helper = _oklch_to_hex(0.55, 0.012, h) if fam == 'magazine' else '#666666'

    wcag_body = round(_wcag_contrast(text_body, paper), 1)
    apca_body = round(abs(_apca_contrast(text_body, paper)))
    wcag_accent = round(_wcag_contrast(accent_ink, paper), 1)

    css_block = (
        f'[data-theme="brand"] {{\n'
        f'  --paper: {paper};\n'
        f'  --paper-2: {paper_2};\n'
        f'  --ink: {ink};\n'
        f'  --text-body: {text_body};\n'
        f'  --text-secondary: {text_secondary};\n'
        f'  --text-helper: {text_helper};\n'
        f'  --line: {line};\n'
        f'  --accent: {accent};\n'
        f'  --accent-ink: {accent_ink};\n'
        f'  --accent-display: {accent_display};\n'
        f'  --accent-on: {accent_on};\n'
        f'}}'
    )
    return {
        'id': 'brand',
        'name': f'品牌定制色（{clean_hex}）',
        'family': fam,
        'source_hex': clean_hex,
        'paper': paper,
        'paper_2': paper_2,
        'ink': ink,
        'text_body': text_body,
        'text_secondary': text_secondary,
        'text_helper': text_helper,
        'line': line,
        'accent': accent,
        'accent_ink': accent_ink,
        'accent_display': accent_display,
        'accent_on': accent_on,
        'dark': False,
        'bg_file': 'style-a/monocle-classic.webp' if fam == 'magazine' else 'style-b/ikb-dot-gradient.webp',
        'contrast': f'WCAG {wcag_body} / APCA {apca_body} · 强调字 {wcag_accent}',
        'css': css_block,
    }


def _resolve_theme(theme_id: str, family: str, brand_hex: str | None) -> dict[str, Any]:
    if brand_hex and str(brand_hex).strip():
        try:
            return derive_guizang_brand_theme(str(brand_hex).strip(), family=family)
        except ValueError:
            pass
    if theme_id in GUIZANG_THEMES:
        return dict(GUIZANG_THEMES[theme_id])
    return dict(GUIZANG_THEMES['ikb' if family == 'swiss' else 'indigo-porcelain'])


# ---------------------------------------------------------------------------
# Canvas & Guizang Visual Drawing Helpers
# ---------------------------------------------------------------------------

def _make_backdrop(w: int, h: int, theme: dict[str, Any]) -> Image.Image:
    paper_rgb = _hex_to_rgb255(theme['paper'])
    img = Image.new('RGB', (w, h), paper_rgb)
    bg_rel = theme.get('bg_file')
    if bg_rel:
        bg_path = BACKGROUNDS_DIR / bg_rel
        if bg_path.is_file():
            try:
                with Image.open(bg_path) as tex:
                    fitted = ImageOps.fit(tex.convert('RGB'), (w, h), method=Image.Resampling.LANCZOS)
                alpha = 0.14 if theme.get('family') == 'magazine' else 0.08
                img = Image.blend(img, fitted, alpha)
            except Exception:
                pass
    draw = ImageDraw.Draw(img)
    line_rgb = _hex_to_rgb255(theme['line'])
    if theme.get('family') == 'swiss':
        # Subtle Swiss structural grid markers along top/bottom margins
        draw.line((56, 84, w - 56, 84), fill=line_rgb, width=2)
        draw.line((56, h - 78, w - 56, h - 78), fill=line_rgb, width=2)
    else:
        # Editorial magazine subtle frame hairline & issue rule
        draw.rectangle((36, 36, w - 36, h - 36), outline=line_rgb, width=1)
        draw.line((64, 96, w - 64, 96), fill=line_rgb, width=1)
        draw.line((64, h - 86, w - 64, h - 86), fill=line_rgb, width=1)
    return img


def _paste_photo_well(
    canvas: Image.Image,
    photo_bytes: bytes,
    box: tuple[int, int, int, int],
    *,
    border_rgb: tuple[int, int, int] | None = None,
    scrim: bool = False,
) -> bool:
    x0, y0, x1, y1 = box
    bw, bh = max(1, x1 - x0), max(1, y1 - y0)
    try:
        with Image.open(BytesIO(photo_bytes)) as src:
            fitted = ImageOps.fit(src.convert('RGB'), (bw, bh), method=Image.Resampling.LANCZOS)
        if scrim:
            overlay = Image.new('RGBA', (bw, bh), (0, 0, 0, 0))
            od = ImageDraw.Draw(overlay)
            for row in range(int(bh * 0.45), bh):
                ratio = (row - bh * 0.45) / max(1.0, bh * 0.55)
                od.line((0, row, bw, row), fill=(10, 12, 16, int(175 * ratio)))
            fitted = Image.alpha_composite(fitted.convert('RGBA'), overlay).convert('RGB')
        canvas.paste(fitted, (x0, y0))
        if border_rgb:
            ImageDraw.Draw(canvas).rectangle((x0, y0, x1, y1), outline=border_rgb, width=2)
        return True
    except Exception:
        return False


def _draw_issue_header(
    draw: ImageDraw.ImageDraw,
    w: int,
    theme: dict[str, Any],
    *,
    left_label: str,
    right_label: str,
) -> None:
    is_swiss = theme.get('family') == 'swiss'
    accent = _hex_to_rgb255(theme['accent'])
    accent_on = _hex_to_rgb255(theme['accent_on'])
    helper = _hex_to_rgb255(theme['text_helper'])
    f_meta = load_font(22)
    if is_swiss:
        tw = int(draw.textlength(left_label, font=f_meta))
        draw.rectangle((56, 38, 56 + tw + 28, 72), fill=accent)
        draw.text((70, 44), left_label, font=f_meta, fill=accent_on)
        rw = int(draw.textlength(right_label, font=f_meta))
        draw.text((w - 56 - rw, 44), right_label, font=f_meta, fill=helper)
    else:
        draw.rectangle((64, 56, 72, 80), fill=accent)
        draw.text((84, 55), left_label, font=f_meta, fill=helper)
        rw = int(draw.textlength(right_label, font=f_meta))
        draw.text((w - 64 - rw, 55), right_label, font=f_meta, fill=helper)


def _draw_footer(draw: ImageDraw.ImageDraw, w: int, h: int, theme: dict[str, Any], text_left: str, text_right: str) -> None:
    f_foot = load_font(20)
    helper = _hex_to_rgb255(theme['text_helper'])
    pad = 56 if theme.get('family') == 'swiss' else 64
    y = h - 62 if theme.get('family') == 'swiss' else h - 70
    draw.text((pad, y), text_left, font=f_foot, fill=helper)
    rw = int(draw.textlength(text_right, font=f_foot))
    draw.text((w - pad - rw, y), text_right, font=f_foot, fill=helper)


def _draw_wrapped(
    draw: ImageDraw.ImageDraw,
    text: str,
    x: int,
    y: int,
    max_w: int,
    font,
    fill,
    *,
    line_gap: int = 12,
    max_lines: int = 12,
    bold: bool = False,
) -> int:
    lines = base_cards._wrap_text(text, font, max_w, max_lines=max_lines)
    size = getattr(font, 'size', 32)
    cur_y = y
    for line in lines:
        if bold:
            base_cards._draw_bold_text(draw, (x, cur_y), line, font, fill, stroke=1)
        else:
            draw.text((x, cur_y), line, font=font, fill=fill)
        cur_y += size + line_gap
    return cur_y


def _render_portrait_cover(
    title: str,
    subtitle: str,
    highlights: list[str],
    theme: dict[str, Any],
    *,
    w: int = 1080,
    h: int = 1440,
    recipe_code: str = 'M01',
    photo_bytes: bytes | None = None,
    page_tag: str = '01',
    total_pages: int = 5,
) -> bytes:
    img = _make_backdrop(w, h, theme)
    draw = ImageDraw.Draw(img)
    is_swiss = theme.get('family') == 'swiss'
    ink = _hex_to_rgb255(theme['ink'])
    body_c = _hex_to_rgb255(theme['text_body'])
    sec_c = _hex_to_rgb255(theme['text_secondary'])
    accent = _hex_to_rgb255(theme['accent'])
    accent_ink = _hex_to_rgb255(theme['accent_ink'])
    accent_on = _hex_to_rgb255(theme['accent_on'])
    paper_2 = _hex_to_rgb255(theme['paper_2'])
    line_c = _hex_to_rgb255(theme['line'])
    pad = 56 if is_swiss else 68

    _draw_issue_header(
        draw, w, theme,
        left_label=f'GUIZANG · {recipe_code}' if is_swiss else f'ISSUE · {recipe_code} 专题封面',
        right_label=f'{page_tag} / {total_pages:02d}',
    )

    f_title = load_font(74 if len(title) <= 16 else (64 if len(title) <= 24 else 56))
    f_sub = load_font(30)
    f_item = load_font(28)
    f_num = load_font(24)

    y = 128 if is_swiss else 136
    if is_swiss:
        draw.rectangle((pad, y, pad + 18, y + 210), fill=accent)
        tx = pad + 38
        y_after = _draw_wrapped(draw, title, tx, y, w - tx - pad, f_title, ink, line_gap=16, max_lines=4, bold=True)
    else:
        y_after = _draw_wrapped(draw, title, pad, y, w - pad * 2, f_title, ink, line_gap=18, max_lines=4, bold=True)

    if subtitle:
        y_after += 14
        y_after = _draw_wrapped(draw, subtitle, pad + (38 if is_swiss else 0), y_after, w - pad * 2 - (38 if is_swiss else 0), f_sub, sec_c, line_gap=10, max_lines=2)

    y_cur = max(y_after + 28, 430)

    # Photo well or structured accent focal block
    has_photo = False
    if photo_bytes:
        well_h = 470 if highlights else 640
        has_photo = _paste_photo_well(img, photo_bytes, (pad, y_cur, w - pad, y_cur + well_h), border_rgb=line_c, scrim=False)
        if has_photo:
            y_cur += well_h + 28

    if not has_photo:
        # Graphic editorial / Swiss summary callout band occupying balanced vertical weight
        band_h = 260
        if is_swiss:
            draw.rectangle((pad, y_cur, w - pad, y_cur + band_h), fill=accent)
            draw.text((pad + 34, y_cur + 28), 'CORE THESIS · 核心要点一览', font=f_num, fill=accent_on)
            lead = highlights[0] if highlights else subtitle or title
            _draw_wrapped(draw, lead, pad + 34, y_cur + 74, w - pad * 2 - 68, load_font(40), accent_on, line_gap=14, max_lines=3, bold=True)
        else:
            draw.rectangle((pad, y_cur, w - pad, y_cur + band_h), fill=paper_2, outline=line_c, width=1)
            draw.rectangle((pad, y_cur, pad + 10, y_cur + band_h), fill=accent)
            draw.text((pad + 34, y_cur + 28), '核心导读 · ISSUE LEAD', font=f_num, fill=accent_ink)
            lead = highlights[0] if highlights else subtitle or title
            _draw_wrapped(draw, lead, pad + 34, y_cur + 72, w - pad * 2 - 68, load_font(36), ink, line_gap=14, max_lines=3, bold=True)
        y_cur += band_h + 32

    # Bottom issue strip (3-4 crisp takeaway rows)
    strip_items = highlights[1:5] if (not has_photo and len(highlights) > 1) else highlights[:4]
    if not strip_items:
        strip_items = ['核心规则与真实限制一次说清', '结合真实场景对照，少走弯路', '收藏这份速查清单，随时核对']
    draw.line((pad, y_cur, w - pad, y_cur), fill=line_c, width=2 if is_swiss else 1)
    y_cur += 22
    for idx, item in enumerate(strip_items[:4], start=1):
        if y_cur > h - 160:
            break
        badge = f'{idx:02d}'
        if is_swiss:
            draw.rectangle((pad, y_cur + 4, pad + 52, y_cur + 42), fill=accent)
            draw.text((pad + 11, y_cur + 10), badge, font=f_num, fill=accent_on)
        else:
            draw.text((pad, y_cur + 4), badge, font=load_font(28), fill=accent_ink)
        y_next = _draw_wrapped(draw, item, pad + 72, y_cur + 2, w - pad * 2 - 72, f_item, body_c, line_gap=8, max_lines=2)
        y_cur = max(y_next + 14, y_cur + 68)
        draw.line((pad, y_cur - 6, w - pad, y_cur - 6), fill=line_c, width=1)

    _draw_footer(draw, w, h, theme, theme.get('name', '归藏排版'), 'GUIZANG SOCIAL CARD')
    out = BytesIO()
    img.save(out, format='PNG', optimize=True)
    return out.getvalue()


def _render_portrait_content_card(
    heading: str,
    points: list[str],
    theme: dict[str, Any],
    *,
    recipe_code: str,
    page_idx: int,
    total_pages: int,
    mode_kind: str = 'ledger',
    photo_bytes: bytes | None = None,
) -> bytes:
    w, h = 1080, 1440
    img = _make_backdrop(w, h, theme)
    draw = ImageDraw.Draw(img)
    is_swiss = theme.get('family') == 'swiss'
    ink = _hex_to_rgb255(theme['ink'])
    body_c = _hex_to_rgb255(theme['text_body'])
    sec_c = _hex_to_rgb255(theme['text_secondary'])
    accent = _hex_to_rgb255(theme['accent'])
    accent_ink = _hex_to_rgb255(theme['accent_ink'])
    accent_on = _hex_to_rgb255(theme['accent_on'])
    paper_2 = _hex_to_rgb255(theme['paper_2'])
    line_c = _hex_to_rgb255(theme['line'])
    pad = 56 if is_swiss else 68

    _draw_issue_header(
        draw, w, theme,
        left_label=f'{recipe_code} · {"COMPARE" if mode_kind == "compare" else ("THESIS" if mode_kind == "quote" else "LEDGER")}',
        right_label=f'{page_idx:02d} / {total_pages:02d}',
    )

    if mode_kind == 'quote':
        # M04 / M09 Atmospheric Pull Quote / Thesis
        f_kicker = load_font(26)
        draw.text((pad, 150), f'CHAPTER {page_idx:02d} · 核心论点', font=f_kicker, fill=accent_ink)
        draw.line((pad, 196, pad + 180, 196), fill=accent, width=4)
        quote_text = heading if len(heading) >= 12 else (points[0] if points else heading)
        f_big = load_font(62 if len(quote_text) <= 28 else 50)
        y_end = _draw_wrapped(draw, f'「{quote_text}」', pad, 260, w - pad * 2, f_big, ink, line_gap=22, max_lines=6, bold=True)
        sub_notes = points[1:4] if quote_text == (points[0] if points else '') else points[:3]
        y_cur = max(y_end + 56, 760)
        draw.line((pad, y_cur, w - pad, y_cur), fill=line_c, width=1)
        y_cur += 32
        for note in sub_notes:
            if y_cur > h - 180:
                break
            draw.rectangle((pad, y_cur + 10, pad + 8, y_cur + 36), fill=accent)
            y_cur = _draw_wrapped(draw, note, pad + 28, y_cur, w - pad * 2 - 28, load_font(30), body_c, line_gap=12, max_lines=3) + 22
    elif mode_kind == 'compare':
        # S03 / M11 Side-by-side Comparison
        f_h = load_font(52)
        y = _draw_wrapped(draw, heading, pad, 128, w - pad * 2, f_h, ink, line_gap=14, max_lines=2, bold=True) + 28
        col_gap = 28
        col_w = (w - pad * 2 - col_gap) // 2
        left_x, right_x = pad, pad + col_w + col_gap
        box_top, box_bot = y, h - 150
        # Left column (common pitfall / option A)
        draw.rectangle((left_x, box_top, left_x + col_w, box_bot), fill=paper_2, outline=line_c, width=2 if is_swiss else 1)
        draw.rectangle((left_x, box_top, left_x + col_w, box_top + 64), fill=ink if is_swiss else line_c)
        draw.text((left_x + 24, box_top + 16), '容易忽略 / 误区', font=load_font(28), fill=_hex_to_rgb255(theme['paper']) if is_swiss else ink)
        # Right column (recommended / option B)
        draw.rectangle((right_x, box_top, right_x + col_w, box_bot), fill=paper_2, outline=accent, width=2)
        draw.rectangle((right_x, box_top, right_x + col_w, box_top + 64), fill=accent)
        draw.text((right_x + 24, box_top + 16), '正确拆解 / 重点', font=load_font(28), fill=accent_on)

        mid = max(1, len(points) // 2)
        left_pts = points[:mid] or ['只看表面宣传，忽略具体限制条款']
        right_pts = points[mid:] or ['逐项核对目录、额度、比例与触发条件']
        ly = box_top + 92
        for i, pt in enumerate(left_pts[:4], start=1):
            if ly > box_bot - 60:
                break
            draw.text((left_x + 24, ly), f'0{i}', font=load_font(24), fill=sec_c)
            ly = _draw_wrapped(draw, pt, left_x + 24, ly + 34, col_w - 48, load_font(28), body_c, line_gap=10, max_lines=4) + 28
        ry = box_top + 92
        for i, pt in enumerate(right_pts[:4], start=1):
            if ry > box_bot - 60:
                break
            draw.text((right_x + 24, ry), f'0{i}', font=load_font(24), fill=accent_ink)
            ry = _draw_wrapped(draw, pt, right_x + 24, ry + 34, col_w - 48, load_font(28), ink, line_gap=10, max_lines=4) + 28
    else:
        # M05 / M08 Tall Ledger / S02 Grid Breakdown (high vertical fill >= 75%)
        f_h = load_font(54 if len(heading) <= 18 else 46)
        y = _draw_wrapped(draw, heading, pad, 128, w - pad * 2, f_h, ink, line_gap=14, max_lines=2, bold=True) + 24
        if photo_bytes and mode_kind == 'photo':
            _paste_photo_well(img, photo_bytes, (pad, y, w - pad, y + 400), border_rgb=line_c)
            y += 428
        usable_h = (h - 130) - y
        items = points[:5] if points else [heading]
        row_h = max(128, min(210, usable_h // max(1, len(items)) - 14))
        for idx, pt in enumerate(items, start=1):
            if y + 90 > h - 110:
                break
            if is_swiss:
                draw.rectangle((pad, y, w - pad, y + row_h), fill=paper_2, outline=line_c, width=2)
                draw.rectangle((pad, y, pad + 88, y + row_h), fill=accent if idx == 1 else ink)
                num_fill = accent_on if idx == 1 else _hex_to_rgb255(theme['paper'])
                draw.text((pad + 22, y + 26), f'{idx:02d}', font=load_font(36), fill=num_fill)
                _draw_wrapped(draw, pt, pad + 114, y + 24, w - pad * 2 - 138, load_font(30), ink, line_gap=12, max_lines=3)
            else:
                draw.line((pad, y, w - pad, y), fill=line_c, width=1)
                draw.text((pad, y + 20), f'{idx:02d}', font=load_font(34), fill=accent_ink)
                draw.line((pad + 76, y + 18, pad + 76, y + row_h - 18), fill=line_c, width=1)
                _draw_wrapped(draw, pt, pad + 102, y + 20, w - pad * 2 - 106, load_font(30), body_c, line_gap=12, max_lines=3)
            y += row_h + 14

    _draw_footer(draw, w, h, theme, theme.get('name', '归藏排版'), f'PAGE {page_idx:02d}/{total_pages:02d}')
    out = BytesIO()
    img.save(out, format='PNG', optimize=True)
    return out.getvalue()


def _render_wechat_wide_cover(
    title: str,
    subtitle: str,
    theme: dict[str, Any],
    *,
    photo_bytes: bytes | None = None,
) -> bytes:
    """Render Guizang 21:9 (2100x900) WeChat Official Account main cover."""
    w, h = 2100, 900
    img = _make_backdrop(w, h, theme)
    draw = ImageDraw.Draw(img)
    is_swiss = theme.get('family') == 'swiss'
    ink = _hex_to_rgb255(theme['ink'])
    sec_c = _hex_to_rgb255(theme['text_secondary'])
    accent = _hex_to_rgb255(theme['accent'])
    accent_ink = _hex_to_rgb255(theme['accent_ink'])
    accent_on = _hex_to_rgb255(theme['accent_on'])
    line_c = _hex_to_rgb255(theme['line'])
    paper_2 = _hex_to_rgb255(theme['paper_2'])

    _draw_issue_header(
        draw, w, theme,
        left_label='GUIZANG · W02 公众号头条' if is_swiss else 'ISSUE · W01 公众号深度专栏',
        right_label='21:9 COVER',
    )

    text_max_w = 1180 if photo_bytes else 1720
    pad_x = 96
    f_title = load_font(96 if len(title) <= 18 else (82 if len(title) <= 28 else 70))
    if is_swiss:
        draw.rectangle((pad_x, 180, pad_x + 22, 660), fill=accent)
        tx = pad_x + 56
        y_end = _draw_wrapped(draw, title, tx, 186, text_max_w - 56, f_title, ink, line_gap=22, max_lines=3, bold=True)
    else:
        tx = pad_x
        y_end = _draw_wrapped(draw, title, tx, 196, text_max_w, f_title, ink, line_gap=24, max_lines=3, bold=True)

    if subtitle:
        _draw_wrapped(draw, subtitle, tx, y_end + 28, text_max_w - 40, load_font(38), sec_c, line_gap=14, max_lines=2)

    if photo_bytes:
        _paste_photo_well(img, photo_bytes, (1340, 146, w - 84, h - 120), border_rgb=line_c)
    else:
        # Clean right visual accent marker
        rx0, rx1 = w - 340, w - 96
        draw.rectangle((rx0, 186, rx1, h - 146), fill=accent if is_swiss else paper_2, outline=line_c, width=1)
        draw.text((rx0 + 36, 230), '深度', font=load_font(64), fill=accent_on if is_swiss else accent_ink)
        draw.text((rx0 + 36, 316), '拆解', font=load_font(64), fill=accent_on if is_swiss else accent_ink)
        draw.line((rx0 + 36, 420, rx1 - 36, 420), fill=accent_on if is_swiss else accent, width=3)
        draw.text((rx0 + 36, 452), '一图看懂', font=load_font(30), fill=accent_on if is_swiss else sec_c)

    _draw_footer(draw, w, h, theme, theme.get('name', '归藏排版'), 'WECHAT 21:9 · 2100×900')
    out = BytesIO()
    img.save(out, format='PNG', optimize=True)
    return out.getvalue()


def _render_wechat_square_cover(short_title: str, kicker: str, theme: dict[str, Any]) -> bytes:
    """Render Guizang 1:1 (1080x1080) WeChat square share cover (big centered type, no image)."""
    w, h = 1080, 1080
    img = _make_backdrop(w, h, theme)
    draw = ImageDraw.Draw(img)
    is_swiss = theme.get('family') == 'swiss'
    ink = _hex_to_rgb255(theme['ink'])
    accent = _hex_to_rgb255(theme['accent'])
    accent_ink = _hex_to_rgb255(theme['accent_ink'])
    accent_on = _hex_to_rgb255(theme['accent_on'])
    line_c = _hex_to_rgb255(theme['line'])

    _draw_issue_header(
        draw, w, theme,
        left_label=kicker or ('SWISS 1:1' if is_swiss else 'EDITORIAL 1:1'),
        right_label='1:1 SQUARE',
    )

    f_big = load_font(124 if len(short_title) <= 6 else (104 if len(short_title) <= 10 else 86))
    lines = base_cards._wrap_text(short_title, f_big, w - 160, max_lines=3)
    total_h = len(lines) * (f_big.size + 26)
    y = max(220, (h - total_h) // 2 - 20)
    if is_swiss:
        draw.rectangle((80, y - 34, w - 80, y - 22), fill=accent)
    else:
        draw.line((120, y - 36, w - 120, y - 36), fill=accent, width=3)

    for line in lines:
        lw = int(draw.textlength(line, font=f_big))
        x = max(80, (w - lw) // 2)
        base_cards._draw_bold_text(draw, (x, y), line, f_big, ink, stroke=2)
        y += f_big.size + 26

    if is_swiss:
        pill = '点击阅读全文'
        fp = load_font(28)
        pw = int(draw.textlength(pill, font=fp))
        px = (w - pw - 56) // 2
        draw.rectangle((px, y + 40, px + pw + 56, y + 96), fill=accent)
        draw.text((px + 28, y + 52), pill, font=fp, fill=accent_on)
    else:
        draw.line((120, y + 36, w - 120, y + 36), fill=line_c, width=1)
        sub = '深度精排 · 值得收藏'
        fs = load_font(28)
        sw = int(draw.textlength(sub, font=fs))
        draw.text(((w - sw) // 2, y + 60), sub, font=fs, fill=accent_ink)

    _draw_footer(draw, w, h, theme, theme.get('name', '归藏排版'), 'WECHAT 1:1 · 1080×1080')
    out = BytesIO()
    img.save(out, format='PNG', optimize=True)
    return out.getvalue()


def _render_landscape_card(
    title: str,
    points: list[str],
    theme: dict[str, Any],
    *,
    w: int = 1600,
    h: int = 900,
    label: str = '16:9 信息卡',
    photo_bytes: bytes | None = None,
) -> bytes:
    img = _make_backdrop(w, h, theme)
    draw = ImageDraw.Draw(img)
    is_swiss = theme.get('family') == 'swiss'
    ink = _hex_to_rgb255(theme['ink'])
    body_c = _hex_to_rgb255(theme['text_body'])
    accent = _hex_to_rgb255(theme['accent'])
    accent_ink = _hex_to_rgb255(theme['accent_ink'])
    accent_on = _hex_to_rgb255(theme['accent_on'])
    paper_2 = _hex_to_rgb255(theme['paper_2'])
    line_c = _hex_to_rgb255(theme['line'])
    pad = 64

    _draw_issue_header(draw, w, theme, left_label=f'GUIZANG · {label}', right_label=f'{w}×{h}')
    y = _draw_wrapped(draw, title, pad, 122, w - pad * 2, load_font(54 if w >= 1400 else 48), ink, line_gap=14, max_lines=2, bold=True) + 26

    if photo_bytes and len(points) <= 2:
        half = (w - pad * 2 - 36) // 2
        _paste_photo_well(img, photo_bytes, (pad, y, pad + half, h - 110), border_rgb=line_c)
        rx = pad + half + 36
        ry = y
        for idx, pt in enumerate(points[:3], start=1):
            draw.text((rx, ry), f'0{idx}', font=load_font(28), fill=accent_ink)
            ry = _draw_wrapped(draw, pt, rx, ry + 38, half, load_font(30), body_c, line_gap=10, max_lines=4) + 28
    else:
        items = points[:4] or [title]
        cols = 2 if len(items) >= 2 else 1
        rows = math.ceil(len(items) / cols)
        gap = 24
        cw = (w - pad * 2 - gap * (cols - 1)) // cols
        ch = max(160, ((h - 110) - y - gap * (rows - 1)) // rows)
        for idx, pt in enumerate(items):
            r, c = divmod(idx, cols)
            bx = pad + c * (cw + gap)
            by = y + r * (ch + gap)
            draw.rectangle((bx, by, bx + cw, by + ch), fill=paper_2, outline=line_c, width=2 if is_swiss else 1)
            if is_swiss:
                draw.rectangle((bx, by, bx + 64, by + 52), fill=accent)
                draw.text((bx + 15, by + 10), f'{idx + 1:02d}', font=load_font(26), fill=accent_on)
                _draw_wrapped(draw, pt, bx + 24, by + 70, cw - 48, load_font(28), ink, line_gap=10, max_lines=4)
            else:
                draw.rectangle((bx, by, bx + 8, by + ch), fill=accent)
                draw.text((bx + 26, by + 18), f'POINT {idx + 1:02d}', font=load_font(22), fill=accent_ink)
                _draw_wrapped(draw, pt, bx + 26, by + 56, cw - 48, load_font(28), body_c, line_gap=10, max_lines=4)

    _draw_footer(draw, w, h, theme, theme.get('name', '归藏排版'), label)
    out = BytesIO()
    img.save(out, format='PNG', optimize=True)
    return out.getvalue()


def _extract_sections(title: str, body: str) -> tuple[str, list[str], list[dict[str, Any]]]:
    clean_title = base_cards._trim_sentence(title or '核心要点拆解', 36)
    raw_paras = [p.strip() for p in re.split(r'\n\s*\n+|\r?\n', body or '') if len(p.strip()) >= 4]
    clean_paras = [base_cards._clean_text(p) for p in raw_paras if base_cards._clean_text(p)]
    subtitle = base_cards._trim_sentence(clean_paras[0], 46) if clean_paras else ''
    highlights = [base_cards._trim_sentence(p, 40) for p in clean_paras[:5]]
    sections: list[dict[str, Any]] = []
    # Group paragraphs into clean page units
    buf: list[str] = []
    cur_heading = ''
    for p in clean_paras:
        is_heading = len(p) <= 22 and (p.endswith(('。', '：', ':', '？', '?', '！', '!')) or re.match(r'^(?:第[一二三四五六七八九十0-9]+|[0-9]+[、.．]|先说|再说|限制|怎么选|价格)', p))
        if is_heading and buf:
            sections.append({'heading': cur_heading or base_cards._trim_sentence(buf[0], 18), 'points': buf[:4]})
            buf = []
            cur_heading = base_cards._trim_sentence(p, 22)
        elif is_heading and not cur_heading:
            cur_heading = base_cards._trim_sentence(p, 22)
        else:
            buf.append(base_cards._trim_sentence(p, 64))
            if len(buf) >= 3:
                sections.append({'heading': cur_heading or base_cards._trim_sentence(buf[0], 18), 'points': buf[:4]})
                buf = []
                cur_heading = ''
    if buf:
        sections.append({'heading': cur_heading or base_cards._trim_sentence(buf[0], 18), 'points': buf[:4]})
    if not sections:
        sections = [{'heading': clean_title, 'points': highlights or [clean_title]}]
    return clean_title, highlights, sections


def build_guizang_html(title: str, theme: dict[str, Any], cards_meta: list[dict[str, Any]]) -> str:
    """Export a standards-compliant Guizang HTML deck usable with `scripts/render.mjs`."""
    theme_id = theme.get('id') or 'indigo-porcelain'
    css_extra = theme.get('css') or ''
    sections_html = []
    for c in cards_meta:
        ratio = c.get('ratio', '3:4')
        board = 'wide' if ratio == '21:9' else ('square' if ratio == '1:1' else 'xhs')
        pts_html = ''.join(f'<li>{escape(str(p))}</li>' for p in (c.get('points') or [])[:6])
        sections_html.append(
            f'<section class="poster {board}" id="{escape(str(c["id"]))}">'
            f'<header class="gz-head"><span>{escape(str(c.get("recipe", "M01")))}</span><span>{escape(str(c.get("label", "")))}</span></header>'
            f'<h1>{escape(str(c.get("heading", title)))}</h1>'
            f'<ul>{pts_html}</ul>'
            f'</section>'
        )
    return (
        f'<!DOCTYPE html>\n<html lang="zh-CN" data-theme="{escape(theme_id)}">\n<head>\n'
        f'<meta charset="utf-8" />\n<title>{escape(title)} · Guizang Social Card</title>\n'
        f'<style>\n'
        f':root {{ --paper:{theme["paper"]}; --paper-2:{theme["paper_2"]}; --ink:{theme["ink"]}; '
        f'--text-body:{theme["text_body"]}; --line:{theme["line"]}; --accent:{theme["accent"]}; '
        f'--accent-ink:{theme["accent_ink"]}; --accent-on:{theme["accent_on"]}; }}\n'
        f'{css_extra}\n'
        f'body {{ margin:0; background:#e5e7eb; font-family:"PingFang SC","Noto Sans SC",sans-serif; padding:32px; display:flex; flex-direction:column; gap:32px; align-items:center; }}\n'
        f'.poster {{ background:var(--paper); color:var(--ink); padding:64px; box-sizing:border-box; border:1px solid var(--line); }}\n'
        f'.poster.xhs {{ width:1080px; height:1440px; }}\n'
        f'.poster.square {{ width:1080px; height:1080px; }}\n'
        f'.poster.wide {{ width:2100px; height:900px; }}\n'
        f'.gz-head {{ display:flex; justify-content:space-between; font-size:22px; color:var(--accent-ink); border-bottom:1px solid var(--line); padding-bottom:16px; margin-bottom:40px; }}\n'
        f'h1 {{ font-size:64px; line-height:1.25; margin:0 0 36px; }}\n'
        f'ul {{ list-style:none; padding:0; margin:0; display:grid; gap:24px; font-size:30px; line-height:1.6; color:var(--text-body); }}\n'
        f'li {{ padding-left:24px; border-left:4px solid var(--accent); }}\n'
        f'</style>\n</head>\n<body>\n' + '\n'.join(sections_html) + '\n</body>\n</html>\n'
    )


def render_guizang_cards(
    *,
    media_type: str,
    title: str,
    body: str,
    recipe_id: str = '',
    theme_id: str = 'indigo-porcelain',
    family: str = 'magazine',
    brand_hex: str | None = None,
    page_count: int = 5,
    info_count: int = 2,
    cover_title: str = '',
    short_title: str = '',
    cover_photo: bytes | None = None,
    data_dir: Path | None = None,
    llm_config: dict[str, str] | None = None,
    prefer_chromium: bool = True,
    on_progress: Callable[[int, str], None] | None = None,
) -> dict[str, Any]:
    """Generate a complete Guizang Social Card set using official HTML + Chromium WebGL + R1-R9 QA
    (with automatic Pillow fallback only if Chromium runtime is unavailable)."""
    if on_progress:
        on_progress(12, '正在载入归藏设计系统色板与语义拆解版式')

    recipe = next((r for r in GUIZANG_RECIPES if r['id'] == recipe_id), None)
    effective_family = recipe['family'] if recipe else ('swiss' if family == 'swiss' else 'magazine')
    theme = _resolve_theme(theme_id, effective_family, brand_hex)
    # Keep theme's own family when user explicitly picked a preset theme without custom brand
    if not brand_hex and theme_id in GUIZANG_THEMES:
        effective_family = theme['family']
    else:
        theme = {**theme, 'family': effective_family}

    # --- Primary Full Engine: Official Template HTML + Chromium WebGL + R1-R9 QA ---
    rt = guizang_runtime_status(data_dir)
    if prefer_chromium and rt.get('full_ready'):
        try:
            plan = plan_guizang_deck(
                title=title,
                body=body,
                media_type=media_type,
                family=effective_family,
                recipe_id=recipe['id'] if recipe else recipe_id,
                page_count=page_count,
                cover_title=cover_title,
                short_title=short_title,
                llm_config=llm_config,
            )
            if on_progress:
                on_progress(
                    38,
                    'AI 语义编排完成，正在注入官方模板与 WebGL 氛围层' if plan.get('ai_planned') else '正在注入归藏官方模板 HTML 与 WebGL 氛围层',
                )
            with tempfile.TemporaryDirectory(prefix='gz_render_') as tmp:
                tmp_dir = Path(tmp)
                out_dir = tmp_dir / 'output'
                photo_rel = None
                if cover_photo:
                    (tmp_dir / 'photo-01.jpg').write_bytes(cover_photo)
                    photo_rel = 'photo-01.jpg'

                html_source, cards_meta = compose_official_guizang_html(
                    plan=plan,
                    theme=theme,
                    media_type=media_type,
                    recipe_id=recipe['id'] if recipe else recipe_id,
                    info_count=info_count,
                    photo_rel=photo_rel,
                    data_dir=data_dir,
                    compact=False,
                )
                html_path = tmp_dir / 'index.html'
                html_path.write_text(html_source, encoding='utf-8')

                if on_progress:
                    on_progress(62, '正在通过 Chromium 渲染高清画板并执行 R1–R9 视觉质检')
                run_res = render_html_with_chromium(html_path, out_dir, data_dir=data_dir)
                qa = run_res.get('qa') or {'passed': True, 'fails': 0, 'warns': 0, 'posters': []}

                # Auto-heal R1/R8 overflow once with compact spacing pass
                if qa.get('fails', 0) > 0:
                    if on_progress:
                        on_progress(78, '检测到个别卡片偏满，正在自动收紧字距并复检 R1–R9')
                    html_source, cards_meta = compose_official_guizang_html(
                        plan=plan,
                        theme=theme,
                        media_type=media_type,
                        recipe_id=recipe['id'] if recipe else recipe_id,
                        info_count=info_count,
                        photo_rel=photo_rel,
                        data_dir=data_dir,
                        compact=True,
                    )
                    html_path.write_text(html_source, encoding='utf-8')
                    run_res = render_html_with_chromium(html_path, out_dir, data_dir=data_dir)
                    qa = run_res.get('qa') or qa

                rendered_by_id = {item['id']: item for item in (run_res.get('rendered') or []) if item.get('id')}
                official_cards: list[dict[str, Any]] = []
                for meta in cards_meta:
                    r_item = rendered_by_id.get(meta['id'])
                    if not r_item:
                        continue
                    fpath = Path(r_item['path'])
                    if not fpath.is_file():
                        continue
                    official_cards.append({
                        'filename': f'{meta["id"]}.png',
                        'bytes': fpath.read_bytes(),
                        'role': meta['role'],
                        'ratio': meta['ratio'],
                        'dimensions': [int(r_item.get('width') or meta['dimensions'][0]), int(r_item.get('height') or meta['dimensions'][1])],
                        'label': meta['label'],
                        'recipe': meta.get('recipe') or '',
                        'structure_type': meta.get('structure_type') or '干货组图',
                        'media_channel': meta.get('media_channel') or media_type,
                    })

                if official_cards:
                    if on_progress:
                        on_progress(96, '官方 Chromium + WebGL 渲染与 R1–R9 质检完成')
                    return {
                        'theme': theme,
                        'family': effective_family,
                        'recipe_id': recipe['id'] if recipe else '',
                        'cards': official_cards,
                        'html_source': html_source,
                        'render_engine': 'chromium_official',
                        'ai_planned': bool(plan.get('ai_planned')),
                        'qa': qa,
                    }
        except Exception as exc:
            LOG.warning('Guizang official Chromium render failed (%s: %s); falling back to Pillow', type(exc).__name__, exc)

    # --- Emergency Pillow Fallback (only if Chromium runtime unavailable) ---
    clean_title, highlights, sections = _extract_sections(cover_title or title, body)
    subtitle = highlights[0] if highlights else ''
    derived_short = (short_title or '').strip() or base_cards.shorten_title_for_square(cover_title or title)

    cards: list[dict[str, Any]] = []
    html_meta: list[dict[str, Any]] = []

    if media_type == 'wechat' or (recipe and recipe['id'].startswith('wechat_')):
        if on_progress:
            on_progress(35, '正在渲染公众号 21:9 头条宽封面与 1:1 分享方图')
        wide_bytes = _render_wechat_wide_cover(clean_title, subtitle, theme, photo_bytes=cover_photo)
        cards.append({
            'filename': 'gz-wechat-21x9.png',
            'bytes': wide_bytes,
            'role': 'cover',
            'ratio': '21:9',
            'dimensions': [2100, 900],
            'label': '归藏公众号头条封面（21:9 · 2100×900）',
            'recipe': 'W02' if effective_family == 'swiss' else 'W01',
            'structure_type': '封面对',
            'media_channel': 'wechat',
        })
        html_meta.append({'id': 'wechat-21x9', 'ratio': '21:9', 'recipe': 'W01', 'label': '公众号主封面', 'heading': clean_title, 'points': [subtitle]})

        sq_bytes = _render_wechat_square_cover(derived_short, theme.get('name', ''), theme)
        cards.append({
            'filename': 'gz-wechat-1x1.png',
            'bytes': sq_bytes,
            'role': 'cover2',
            'ratio': '1:1',
            'dimensions': [1080, 1080],
            'label': '归藏公众号分享方图（1:1 · 1080×1080）',
            'recipe': 'W02-SQ' if effective_family == 'swiss' else 'W01-SQ',
            'structure_type': '封面对',
            'media_channel': 'wechat',
        })
        html_meta.append({'id': 'wechat-1x1', 'ratio': '1:1', 'recipe': 'W01-SQ', 'label': '1:1 分享方图', 'heading': derived_short, 'points': []})

        n_info = max(0, min(3, int(info_count)))
        for idx in range(n_info):
            if on_progress:
                on_progress(55 + idx * 12, f'正在排版正文信息卡 {idx + 1}/{n_info}')
            sec = sections[idx % len(sections)]
            info_bytes = _render_landscape_card(
                sec['heading'], sec['points'], theme,
                w=1600, h=900, label=f'W03 信息卡 0{idx + 1}',
                photo_bytes=cover_photo if idx == 0 else None,
            )
            cards.append({
                'filename': f'gz-wechat-info-{idx + 1:02d}.png',
                'bytes': info_bytes,
                'role': 'image',
                'ratio': '16:9',
                'dimensions': [1600, 900],
                'label': f'归藏正文信息卡 #{idx + 1}（16:9 · 1600×900）',
                'recipe': 'W03',
                'structure_type': '正文信息卡',
                'media_channel': 'wechat',
            })
            html_meta.append({'id': f'wechat-info-{idx + 1:02d}', 'ratio': '16:9', 'recipe': 'W03', 'label': f'正文信息卡 {idx + 1}', 'heading': sec['heading'], 'points': sec['points']})

    elif media_type == 'video' or (recipe and recipe['id'].startswith('video_')):
        if on_progress:
            on_progress(45, '正在渲染短视频 3:4 竖版与 4:3 横版归藏封面')
        p_bytes = _render_portrait_cover(
            clean_title, subtitle, highlights, theme,
            w=900, h=1200,
            recipe_code='S01' if effective_family == 'swiss' else 'M01',
            photo_bytes=cover_photo, page_tag='01', total_pages=2,
        )
        cards.append({
            'filename': 'gz-video-cover-3x4.png',
            'bytes': p_bytes,
            'role': 'cover',
            'ratio': '3:4',
            'dimensions': [900, 1200],
            'label': '归藏短视频竖版封面（3:4 · 900×1200）',
            'recipe': 'S01' if effective_family == 'swiss' else 'M01',
            'structure_type': '封面主图',
            'media_channel': 'video',
        })
        l_bytes = _render_landscape_card(
            clean_title, highlights[:4], theme,
            w=1200, h=900, label='4:3 横版封面',
            photo_bytes=cover_photo,
        )
        cards.append({
            'filename': 'gz-video-cover-4x3.png',
            'bytes': l_bytes,
            'role': 'cover2',
            'ratio': '4:3',
            'dimensions': [1200, 900],
            'label': '归藏短视频横版封面（4:3 · 1200×900）',
            'recipe': 'S02' if effective_family == 'swiss' else 'M10',
            'structure_type': '封面主图',
            'media_channel': 'video',
        })
        html_meta.append({'id': 'video-cover-3x4', 'ratio': '3:4', 'recipe': 'M01', 'label': '3:4 封面', 'heading': clean_title, 'points': highlights[:3]})

    elif recipe and recipe['id'] == 'moments_quote_single':
        if on_progress:
            on_progress(50, '正在排版朋友圈杂志大字金句单卡（M04/M09）')
        q_bytes = _render_portrait_content_card(
            clean_title, highlights, theme,
            recipe_code='M04', page_idx=1, total_pages=1, mode_kind='quote',
        )
        cards.append({
            'filename': 'gz-moments-quote-01.png',
            'bytes': q_bytes,
            'role': 'image',
            'ratio': '3:4',
            'dimensions': [1080, 1440],
            'label': '归藏金句单卡（M04 · 3:4）',
            'recipe': 'M04',
            'structure_type': '金句观点卡',
            'media_channel': 'moments',
        })
        html_meta.append({'id': 'moments-quote-01', 'ratio': '3:4', 'recipe': 'M04', 'label': '金句单卡', 'heading': clean_title, 'points': highlights})

    else:
        # 3:4 Carousel Deck for 小红书图文 / 朋友圈 (default 5 cards)
        n_pages = max(2, min(8, int(page_count or 5)))
        channel = 'moments' if media_type == 'moments' else 'xhs'
        struct = recipe['structure_type'] if recipe else '干货组图'
        if on_progress:
            on_progress(30, f'正在排版第 1/{n_pages} 张归藏封面卡')
        cover_code = 'S01' if effective_family == 'swiss' else 'M01'
        c_bytes = _render_portrait_cover(
            clean_title, subtitle, highlights, theme,
            w=1080, h=1440, recipe_code=cover_code,
            photo_bytes=cover_photo, page_tag='01', total_pages=n_pages,
        )
        cards.append({
            'filename': 'gz-card-01-cover.png',
            'bytes': c_bytes,
            'role': 'image',
            'ratio': '3:4',
            'dimensions': [1080, 1440],
            'label': f'第 1 张 · 封面卡（{cover_code} · 3:4）',
            'recipe': cover_code,
            'structure_type': struct,
            'media_channel': channel,
        })
        html_meta.append({'id': 'xhs-01', 'ratio': '3:4', 'recipe': cover_code, 'label': '封面卡', 'heading': clean_title, 'points': highlights[:4]})

        for p_idx in range(2, n_pages + 1):
            if on_progress:
                on_progress(30 + int(60 * (p_idx - 1) / max(1, n_pages - 1)), f'正在排版第 {p_idx}/{n_pages} 张归藏内容卡')
            sec = sections[(p_idx - 2) % len(sections)]
            is_last = p_idx == n_pages
            if recipe and recipe['id'] == 'xhs_swiss_compare' and not is_last:
                mode_kind, code = 'compare', 'S03'
            elif recipe and recipe['id'] == 'xhs_editorial_ledger':
                mode_kind, code = 'ledger', ('M07' if is_last else ('M05' if p_idx % 2 == 0 else 'M08'))
            elif is_last:
                mode_kind = 'quote' if len(sec['points']) <= 2 else 'ledger'
                code = 'S12' if effective_family == 'swiss' else 'M07'
            elif p_idx == 2 and any(base_cards._CONTRAST_RE.search(pt) for pt in sec['points']):
                mode_kind = 'compare'
                code = 'S03' if effective_family == 'swiss' else 'M11'
            elif p_idx == 3 and cover_photo and effective_family == 'magazine':
                mode_kind, code = 'photo', 'M10'
            else:
                mode_kind = 'ledger'
                code = ('S02' if p_idx % 2 == 0 else 'S04') if effective_family == 'swiss' else ('M03' if p_idx % 2 == 0 else 'M08')

            p_bytes = _render_portrait_content_card(
                sec['heading'], sec['points'], theme,
                recipe_code=code, page_idx=p_idx, total_pages=n_pages,
                mode_kind=mode_kind, photo_bytes=cover_photo if mode_kind == 'photo' else None,
            )
            role_desc = '结语卡' if is_last else ('对比卡' if mode_kind == 'compare' else ('图文证据卡' if mode_kind == 'photo' else '要点拆解卡'))
            cards.append({
                'filename': f'gz-card-{p_idx:02d}-{code.lower()}.png',
                'bytes': p_bytes,
                'role': 'image',
                'ratio': '3:4',
                'dimensions': [1080, 1440],
                'label': f'第 {p_idx} 张 · {role_desc}（{code} · 3:4）',
                'recipe': code,
                'structure_type': struct,
                'media_channel': channel,
            })
            html_meta.append({'id': f'xhs-{p_idx:02d}', 'ratio': '3:4', 'recipe': code, 'label': role_desc, 'heading': sec['heading'], 'points': sec['points']})

    if on_progress:
        on_progress(95, '正在封装归藏卡片 HTML 源码与预览')
    html_source = build_guizang_html(clean_title, theme, html_meta)
    return {
        'theme': theme,
        'family': effective_family,
        'recipe_id': recipe['id'] if recipe else '',
        'cards': cards,
        'html_source': html_source,
        'render_engine': 'pillow_fallback',
        'ai_planned': False,
        'qa': {'passed': True, 'fails': 0, 'warns': 0, 'posters': [], 'fallback': True},
    }


# ---------------------------------------------------------------------------
# Boss-Manual (`老板说明书`) Visual Query Planner for Scheduled Collection
# ---------------------------------------------------------------------------

_BOSS_PLAN_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}

# Signal-driven visual scenes: ONLY activated when the boss manual actually mentions
# that audience / service / scenario (prevents unrelated senior/retirement shots when
# the boss serves young parents with kids, or vice versa).
_SIGNAL_SCENE_CATALOG: tuple[dict[str, Any], ...] = (
    {
        'key': 'baby_toddler',
        'triggers': ('宝宝', '婴儿', '新生儿', '满月', '幼儿', '少儿', '宝妈', '孕妈', '母婴', '入园', '0到6岁', '0-6岁'),
        'query': '温馨宝宝 亲子家庭 成长陪伴',
        'query_en': 'baby mother family',
        'category_id': 'production-images-boss',
        'media_channel': 'boss',
        'structure_type': '人设场景图',
        'reason': '老板说明书 · 婴幼儿/亲子客群',
    },
    {
        'key': 'young_family',
        'triggers': ('有娃', '一家三口', '孩子', '家庭支柱', '已婚', '子女', '儿童', '亲子', '奶爸', '家长', '家庭全险', '家庭保障'),
        'query': '温馨一家三口 亲子家庭 居家陪伴',
        'query_en': 'happy family child home',
        'category_id': 'production-images-boss',
        'media_channel': 'boss',
        'structure_type': '人设场景图',
        'reason': '老板说明书 · 有娃家庭支柱客群',
    },
    {
        'key': 'advisor_consult',
        'triggers': ('顾问', '经纪人', '保单体检', '方案配置', '保单托管', '咨询', '面谈', '定制规划', '客户沟通', '一对一'),
        'query': '专业顾问 客户沟通 笔记本办公',
        'query_en': 'business meeting laptop coffee',
        'category_id': 'production-images-wechat',
        'media_channel': 'wechat',
        'structure_type': '封面主图',
        'reason': '老板说明书 · 顾问咨询与方案沟通',
    },
    {
        'key': 'medical_checkup',
        'triggers': ('结节', '体检', '百万医疗', '医疗险', '重疾', '带病投保', '健康告知', '住院', '诊室', '医院', '医生', '肿瘤', '癌症', '慢病', '看病'),
        'query': '健康体检 医生问诊 医疗关怀',
        'query_en': 'doctor patient medical clinic',
        'category_id': 'production-images-xhs',
        'media_channel': 'xhs',
        'structure_type': '行业实拍图',
        'reason': '老板说明书 · 健康体检/带病核保高频问题',
    },
    {
        'key': 'policy_desk',
        'triggers': ('保单', '条款', '理赔', '合同', '预算', '清单', '拆账', '对比', '避坑', '返还型', '退保', '停售', '核对'),
        'query': '保单条款整理 桌面笔记 规划清单',
        'query_en': 'writing desk notebook laptop',
        'category_id': 'production-images-cards',
        'media_channel': 'cards',
        'structure_type': '背景素材图',
        'reason': '老板说明书 · 条款拆解与方案核对',
    },
    {
        'key': 'enterprise_team',
        'triggers': ('企业团险', '企业', '团险', '团队', '创业', '公司', '高管', '财税', '法务', '管理', 'SaaS'),
        'query': '现代企业 商务会议 团队协作',
        'query_en': 'team meeting office laptop',
        'category_id': 'production-images-moments',
        'media_channel': 'moments',
        'structure_type': '行业实拍图',
        'reason': '老板说明书 · 企业客户/团险场景',
    },
    {
        'key': 'retirement_senior',
        'triggers': ('老人', '退休', '养老', '年金', '长辈', '高龄', '银发', '爸妈', '父母养老', '空巢'),
        'query': '退休养老 父母陪伴 安心生活',
        'query_en': 'happy senior couple home',
        'category_id': 'production-images-moments',
        'media_channel': 'moments',
        'structure_type': '行业实拍图',
        'reason': '老板说明书 · 养老/父母保障场景',
    },
    {
        'key': 'education_study',
        'triggers': ('教育金', '教育', '升学', '考证', '留学', '学习', '培训', '书房', '阅读'),
        'query': '亲子阅读 学习成长 温馨书房',
        'query_en': 'parent child reading study',
        'category_id': 'production-images-xhs',
        'media_channel': 'xhs',
        'structure_type': '行业实拍图',
        'reason': '老板说明书 · 教育规划场景',
    },
    {
        'key': 'interior_home',
        'triggers': ('装修', '家装', '设计', '全屋定制', '房产', '建筑', '软装', '客厅'),
        'query': '极简原木 客厅装修 室内设计',
        'query_en': 'modern cozy living room interior',
        'category_id': 'production-images-boss',
        'media_channel': 'boss',
        'structure_type': '人设场景图',
        'reason': '老板说明书 · 家居/房产设计场景',
    },
)

_DEFAULT_BOSS_SLOTS: tuple[tuple[str, str, str, str, str], ...] = (
    ('专业顾问 商务沟通 办公笔记本', 'business meeting laptop coffee', 'production-images-boss', 'boss', '人设场景图'),
    ('极简桌面 笔记本 方案规划', 'writing desk notebook laptop', 'production-images-wechat', 'wechat', '封面主图'),
    ('温馨家庭 居家沟通 安心生活', 'happy family home living room', 'production-images-xhs', 'xhs', '行业实拍图'),
    ('现代职场 团队协作 办公会议', 'team meeting office laptop', 'production-images-moments', 'moments', '行业实拍图'),
)


def _extract_boss_manual_core_answers(owner_manual_text: str) -> str:
    """Strip boilerplate system rules from 老板说明书 and keep only the boss's real persona answers."""
    text = (owner_manual_text or '').strip()
    if not text:
        return ''
    # Remove frontmatter and boilerplate ## 死规矩 / ## 语感规则
    text = re.sub(r'^---[\s\S]*?---\s*', '', text)
    sections = re.split(r'(?m)^##\s+', text)
    kept: list[str] = []
    for sec in sections:
        s = sec.strip()
        if not s:
            continue
        first_line = s.splitlines()[0].strip()
        if any(skip in first_line for skip in ('死规矩', '语感规则', '结构与节奏', '评论与需求')):
            continue
        kept.append(s)
    core = '\n'.join(kept).strip() or text
    # Remove question headings so triggers match the boss's actual answers, not prompt templates
    cleaned_lines: list[str] = []
    for line in core.splitlines():
        if re.match(r'^\s*###\s*\d+\.', line):
            continue
        cleaned_lines.append(line)
    return '\n'.join(cleaned_lines).strip()


def _plan_boss_queries_with_llm(
    boss_core_text: str,
    industry: str,
    boss_name: str,
    excluded: list[str],
    *,
    llm_config: dict[str, str],
    max_queries: int,
) -> list[dict[str, Any]] | None:
    """Use configured LLM to synthesize concrete visual scenes tightly bound to 老板说明书."""
    import time
    cache_key = hashlib.sha256(
        json.dumps([boss_core_text[:1500], industry, boss_name, excluded[:8], max_queries], ensure_ascii=False).encode('utf-8')
    ).hexdigest()
    cached = _BOSS_PLAN_CACHE.get(cache_key)
    if cached and (time.monotonic() - cached[0]) < 900:
        return [dict(item) for item in cached[1]]

    endpoint = llm_config['base_url'].rstrip('/') + '/chat/completions'
    prompt = (
        f'你是一位擅长给个人IP品牌匹配摄影实拍图的视觉总监。\n'
        f'请仔细阅读下方老板说明书的真实人设、目标客户、主营业务和高频问题，规划 {max_queries} 组高度贴合的**具体可拍摄摄影画面**搜图方案。\n'
        '硬性规则：\n'
        '1. 严格忠于老板说明书里的真实人群与场景：如果客户是「30-45岁已婚有娃家庭支柱」，就聚焦年轻父母与孩子、顾问面谈、体检问诊、家庭保单整理、企业团险会议，**严禁**出现说明书未提及的无关人群（例如未提养老/老人时绝不出现 senior/elderly）；\n'
        '2. `query_en` 必须是 **2 个最常见的高频摄影标签词**（如 "happy family"、"baby mother"、"parents child"、"business meeting"、"doctor patient"、"writing desk"、"team meeting"），不要使用生僻词；\n'
        '3. 严禁在 `query_en` 中使用抽象金融词（禁止 insurance、financial、finance、policy、claim、protection、building、skyscraper）；\n'
        '4. `media_channel` 从 ["boss","wechat","xhs","moments","cards"] 中选最合适的，`structure_type` 从 ["人设场景图","封面主图","行业实拍图","背景素材图"] 中选；\n'
        '5. 只输出纯 JSON 数组，不要代码围栏：[{"query":"简洁中文场景词","query_en":"2-3 english nouns","media_channel":"boss","structure_type":"人设场景图","reason":"对应说明书里的哪条特征"}]。\n\n'
        f'老板称呼：{boss_name or "主理人"}；行业：{industry or "专业顾问"}\n'
        + (f'排除词：{", ".join(excluded[:8])}\n' if excluded else '')
        + f'老板说明书核心内容：\n{boss_core_text[:1500]}\n'
    )
    from ..credits import post_chat_completions
    try:
        with httpx.Client(timeout=httpx.Timeout(18.0, connect=6.0), follow_redirects=False, trust_env=False) as client:
            resp = post_chat_completions(
                None,
                base_url=llm_config['base_url'],
                api_key=llm_config['api_key'],
                model=llm_config['model'],
                payload={
                    'model': llm_config['model'],
                    'messages': [
                        {'role': 'system', 'content': '只输出合法 JSON 数组，不要输出任何额外说明或代码围栏。'},
                        {'role': 'user', 'content': prompt},
                    ],
                    'max_tokens': 650,
                    'temperature': 0.2,
                },
                client=client,
                action_key='non_billable_wechat_layout',
            )
            if not resp.is_success:
                return None
            content = ((resp.json().get('choices') or [{}])[0].get('message') or {}).get('content') or ''
            text = re.sub(r'^```(?:json)?\s*|\s*```$', '', content.strip(), flags=re.I)
            m = re.search(r'\[[\s\S]*\]', text)
            if not m:
                return None
            arr = json.loads(m.group(0))
            if not isinstance(arr, list):
                return None
            ch_to_cat = {
                'boss': 'production-images-boss',
                'wechat': 'production-images-wechat',
                'xhs': 'production-images-xhs',
                'moments': 'production-images-moments',
                'video': 'production-images-video',
                'cards': 'production-images-cards',
            }
            out: list[dict[str, Any]] = []
            seen_en: set[str] = set()
            for item in arr:
                if not isinstance(item, dict):
                    continue
                q_zh = str(item.get('query') or '').strip()[:60]
                q_en = re.sub(
                    r'\b(?:insurance|financial|finance|policy|banking|skyscraper|building|claim|protection)\b',
                    '',
                    str(item.get('query_en') or ''),
                    flags=re.I,
                )
                q_en = re.sub(r'\s+', ' ', q_en).strip()[:80]
                if not q_zh or not q_en or len(q_en) < 3 or q_en.lower() in seen_en:
                    continue
                seen_en.add(q_en.lower())
                ch = str(item.get('media_channel') or 'boss').strip()
                if ch not in ch_to_cat:
                    ch = 'boss'
                out.append({
                    'query': q_zh,
                    'query_en': q_en,
                    'category_id': ch_to_cat[ch],
                    'media_channel': ch,
                    'structure_type': str(item.get('structure_type') or '人设场景图')[:24],
                    'reason': str(item.get('reason') or f'老板说明书 · {boss_name or industry or "人设匹配"}')[:60],
                })
                if len(out) >= max_queries:
                    break
            if out:
                _BOSS_PLAN_CACHE[cache_key] = (time.monotonic(), [dict(x) for x in out])
                return out
    except Exception:
        return None
    return None


def plan_boss_image_queries(
    persona: dict[str, Any],
    owner_manual_text: str = '',
    *,
    custom_keywords: list[str] | None = None,
    target_category_id: str | None = None,
    max_queries: int = 6,
    llm_config: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Derive tightly aligned visual search plans from 老板说明书 + 老板档案 persona."""
    from . import web_images as _wi

    industry = str(persona.get('industry') or '').strip()
    boss_name = str(persona.get('boss_name') or '').strip()
    excluded = [str(x).strip().lower() for x in (persona.get('excluded_terms') or []) if str(x).strip()]
    core_manual = _extract_boss_manual_core_answers(owner_manual_text)
    # Match signals against the boss's actual written manual first so system default persona terms
    # never pollute a specific boss's audience (e.g., injecting seniors into a young-family boss).
    has_rich_manual = len(core_manual) >= 60 and '待核实，请替换为本人资料' not in core_manual
    corpus = (
        '\n'.join(filter(None, [industry, boss_name, core_manual[:2500]]))
        if has_rich_manual
        else '\n'.join(filter(None, [
            industry,
            boss_name,
            str(persona.get('summary') or ''),
            ' '.join(persona.get('positive_terms') or []),
            core_manual[:2500],
        ]))
    )

    def is_excluded(q: str) -> bool:
        low = q.lower()
        return any(ex and ex in low for ex in excluded)

    plans: list[dict[str, Any]] = []
    seen_q: set[str] = set()
    seen_en: set[str] = set()

    def push(query: str, query_en: str, cat_id: str, media_channel: str, structure_type: str, reason: str) -> None:
        q = str(query or '').strip()
        en = (query_en or '').strip() or _wi.chinese_to_visual_en(q, corpus[:240])
        if not q or q in seen_q or is_excluded(q):
            return
        if en and en.lower() in seen_en and not (custom_keywords and q in custom_keywords):
            return
        seen_q.add(q)
        if en:
            seen_en.add(en.lower())
        final_cat = (target_category_id or '').strip() or cat_id
        final_media = CATEGORY_TO_MEDIA_CHANNEL.get(final_cat, media_channel)
        plans.append({
            'query': q[:60],
            'query_en': en[:80],
            'category_id': final_cat,
            'media_channel': final_media,
            'structure_type': structure_type,
            'reason': reason,
        })

    # 1. User-supplied custom keywords take highest priority (always paired with visual English query)
    for kw in (custom_keywords or []):
        cleaned = str(kw or '').strip()
        if cleaned:
            push(cleaned, _wi.chinese_to_visual_en(cleaned, corpus[:200]), 'production-images-boss', 'boss', '人设场景图', '自定义补充关键词')

    remaining = max(1, min(10, int(max_queries))) - len(plans)

    # 2. LLM-powered persona scene planning when configured & manual text is substantive
    if remaining > 0 and llm_config and len(core_manual) >= 30:
        llm_plans = _plan_boss_queries_with_llm(
            core_manual,
            industry,
            boss_name,
            excluded,
            llm_config=llm_config,
            max_queries=remaining,
        )
        if llm_plans:
            for item in llm_plans:
                push(
                    item['query'],
                    item['query_en'],
                    item['category_id'],
                    item['media_channel'],
                    item['structure_type'],
                    item['reason'],
                )

    # 3. Signal-driven rule matching (activates ONLY scenes explicitly evidenced in the boss manual)
    if len(plans) < max_queries:
        scored_rules: list[tuple[int, int, dict[str, Any]]] = []
        for idx, rule in enumerate(_SIGNAL_SCENE_CATALOG):
            hits = sum(1 for t in rule['triggers'] if t in corpus)
            if hits > 0:
                scored_rules.append((hits, -idx, rule))
        scored_rules.sort(reverse=True)
        for _hits, _neg_idx, rule in scored_rules:
            if len(plans) >= max_queries:
                break
            push(
                rule['query'],
                rule['query_en'],
                rule['category_id'],
                rule['media_channel'],
                rule['structure_type'],
                rule['reason'],
            )

    # 4. Safe visual defaults only if manual had minimal signals
    if len(plans) < min(3, max_queries):
        for q_zh, q_en, cat_id, media_ch, struct_type in _DEFAULT_BOSS_SLOTS:
            if len(plans) >= max_queries:
                break
            push(q_zh, q_en, cat_id, media_ch, struct_type, f'老板人设通用配图 · {industry or "专业服务"}')

    return plans[:max(1, min(10, int(max_queries)))]
