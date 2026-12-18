"""WeChat Official Account typography & reference-skeleton layout engine (42-魔方 × 宝玉融合版).

Decouples article structural rhythm (20 WeChat-safe inline-styled HTML components,
including comparison tables and compliance footnotes) from color skin (all 50 calibrated
themes from 42-魔方排版, custom brand-color derivation, or reference-article palette
extraction), combined with Baoyu-inspired zero-dependency CJK typography preprocessing
and SSRF-safe reference article skeleton extraction with 4-dimension feasibility scoring.
"""
from __future__ import annotations

import colorsys
from collections import Counter
import html
import re
from typing import Any
from urllib.parse import urljoin

import httpx

from ..integrations.link_import import _is_safe_public_url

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
HEX_COLOR_RE = re.compile(r"#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})\b")
RGB_COLOR_RE = re.compile(r"rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*(?:,\s*[\d.]+\s*)?\)")

COMPONENT_LABELS: dict[str, str] = {
    "section_heading": "章节标题（编号方块+渐变线）",
    "subheading": "小节标题（左竖线）",
    "paragraph": "正文段落",
    "intro_card": "引言/摘要卡片（深色底）",
    "blockquote": "引用框（浅底+左边框）",
    "info_box": "核心要点信息框",
    "two_column": "对比双栏",
    "steps_card": "步骤卡片",
    "numbered_list": "带编号列表",
    "accent_paragraph": "左边框重点段落",
    "centered_quote": "居中金句卡片",
    "divider": "虚线分割线",
    "bullet_list": "小圆环无序列表",
    "data_grid": "多列数据卡片网格",
    "comparison_table": "多维度对比表格",
    "info_grid": "结构化信息网格",
    "verdict_card": "结尾深色判断卡片",
    "qa_block": "FAQ 问答块",
    "footnotes_card": "条款与来源脚注",
    "image": "配图",
    "video": "视频积木",
    "mplink": "往期文章内链",
    "miniprogram": "小程序转化组件",
    "myth_fact": "误区/真相判断卡",
    "verdict": "核心结论判断卡",
    "checklist": "行动核对清单",
    "faq": "常见问答卡",
    "swipe_gallery": "微信横滑图集",
    "image_chart": "图表/SVG（自动降级）",
}

# 12 calibrated WeChat themes (repaired mobile body-text contrast + complete 10-token palettes)
MOFANG_THEMES: list[dict[str, Any]] = [
    {
        "id": "elegant-gold",
        "name": "雅致·古铜金",
        "category": "金融商务",
        "industries": ["保险", "金融", "财税", "咨询", "法律"],
        "description": "沉稳古铜金与暖白底，适合保险规划、专业科普与高客单咨询长文",
        "palette": {
            "primary": "#B68944",
            "accent": "#7A5B2B",
            "bg_main": "#FFFFFF",
            "bg_outer": "#E8DFD1",
            "text_main": "#333333",
            "text_dark_bg": "#FFFFFF",
            "card_bg": "#FAF7F2",
            "quote_bg": "#2B2824",
            "highlight_bg": "rgba(182, 137, 68, 0.14)",
            "divider": "#DDD2C0",
        },
    },
    {
        "id": "yuelu-zaowu",
        "name": "月鹿造物·编辑暖调",
        "category": "杂志专栏",
        "industries": ["综合", "保险", "教育", "商业", "专栏"],
        "description": "莫兰迪绿灰外框 + 橘棕强调 + 暖米白纸感，极佳长文阅读质感",
        "palette": {
            "primary": "#B8623A",
            "accent": "#C27840",
            "bg_main": "#F4EFE6",
            "bg_outer": "#8A9A88",
            "text_main": "#3E3830",
            "text_dark_bg": "#F4EFE6",
            "card_bg": "#EEE8DC",
            "quote_bg": "#3E3830",
            "highlight_bg": "rgba(194, 120, 64, 0.16)",
            "divider": "#C8B89C",
        },
    },
    {
        "id": "minimal-navy",
        "name": "简约·深海蓝",
        "category": "金融商务",
        "industries": ["保险", "金融", "企业服务", "B2B"],
        "description": "深海蓝主色搭配炭黑正文，理性专业、建立高信任感",
        "palette": {
            "primary": "#1F4F8A",
            "accent": "#2E6BB5",
            "bg_main": "#FFFFFF",
            "bg_outer": "#D9E4F0",
            "text_main": "#1F2937",
            "text_dark_bg": "#FFFFFF",
            "card_bg": "#F4F7FB",
            "quote_bg": "#1A2B42",
            "highlight_bg": "rgba(31, 79, 138, 0.12)",
            "divider": "#C4D4E6",
        },
    },
    {
        "id": "focus-navy",
        "name": "聚焦·青蓝报告",
        "category": "深度长文",
        "industries": ["行业研究", "政策解读", "保险", "投研"],
        "description": "强层次聚焦阅读体验，适合深度报告与产品对比拆解",
        "palette": {
            "primary": "#1D4ED8",
            "accent": "#3B82F6",
            "bg_main": "#FFFFFF",
            "bg_outer": "#DCE7FA",
            "text_main": "#1E293B",
            "text_dark_bg": "#FFFFFF",
            "card_bg": "#F8FAFC",
            "quote_bg": "#0F172A",
            "highlight_bg": "rgba(37, 99, 235, 0.12)",
            "divider": "#CBD5E1",
        },
    },
    {
        "id": "nyt-classic",
        "name": "纽约时报经典",
        "category": "深度观点",
        "industries": ["观点", "财经", "新闻", "深度"],
        "description": "克制权威的灰蓝报刊调性，适合观点输出与避坑指南",
        "palette": {
            "primary": "#326891",
            "accent": "#567B95",
            "bg_main": "#FFFFFF",
            "bg_outer": "#E2E8EE",
            "text_main": "#222222",
            "text_dark_bg": "#FFFFFF",
            "card_bg": "#F7F9FB",
            "quote_bg": "#1F2A33",
            "highlight_bg": "rgba(50, 104, 145, 0.13)",
            "divider": "#CBD5DF",
        },
    },
    {
        "id": "sspai-red",
        "name": "少数派红",
        "category": "效率测评",
        "industries": ["测评", "工具", "干货", "教程"],
        "description": "鲜明朱红点缀搭配纯净白底，干货重点一目了然",
        "palette": {
            "primary": "#D71A1B",
            "accent": "#E64A4B",
            "bg_main": "#FFFFFF",
            "bg_outer": "#F2DADA",
            "text_main": "#262626",
            "text_dark_bg": "#FFFFFF",
            "card_bg": "#FDF7F7",
            "quote_bg": "#2B1E1E",
            "highlight_bg": "rgba(215, 26, 27, 0.11)",
            "divider": "#E8CFCF",
        },
    },
    {
        "id": "chinese",
        "name": "国风朱砂",
        "category": "文化品牌",
        "industries": ["品牌", "文化", "国学", "大健康"],
        "description": "故宫朱砂红与宣纸米白，温润典雅、适合人物故事与品牌宣言",
        "palette": {
            "primary": "#8B1E22",
            "accent": "#B34B3E",
            "bg_main": "#FAF7F2",
            "bg_outer": "#D9CCC0",
            "text_main": "#2F2724",
            "text_dark_bg": "#FAF7F2",
            "card_bg": "#F3ECE3",
            "quote_bg": "#3A1E1F",
            "highlight_bg": "rgba(139, 30, 34, 0.12)",
            "divider": "#D6C5B8",
        },
    },
    {
        "id": "apple",
        "name": "苹果极简蓝",
        "category": "科技产品",
        "industries": ["科技", "AI", "互联网", "产品"],
        "description": "克制现代的蓝白留白体系，适合科技产品介绍与 AI 工具解读",
        "palette": {
            "primary": "#0071E3",
            "accent": "#2997FF",
            "bg_main": "#FFFFFF",
            "bg_outer": "#E5E5EA",
            "text_main": "#1D1D1F",
            "text_dark_bg": "#FFFFFF",
            "card_bg": "#F5F5F7",
            "quote_bg": "#1D1D1F",
            "highlight_bg": "rgba(0, 113, 227, 0.11)",
            "divider": "#D2D2D7",
        },
    },
    {
        "id": "mint-fresh",
        "name": "薄荷清新",
        "category": "健康生活",
        "industries": ["健康", "医疗", "母婴", "生活"],
        "description": "温和翡翠薄荷绿，清爽减压，适合医疗科普与生活方式内容",
        "palette": {
            "primary": "#1A7A5A",
            "accent": "#2BAE85",
            "bg_main": "#FFFFFF",
            "bg_outer": "#D4ECE3",
            "text_main": "#26332E",
            "text_dark_bg": "#FFFFFF",
            "card_bg": "#F3FAF7",
            "quote_bg": "#17382D",
            "highlight_bg": "rgba(26, 122, 90, 0.12)",
            "divider": "#C1DFD4",
        },
    },
    {
        "id": "coffee-house",
        "name": "暖棕咖啡屋",
        "category": "故事案例",
        "industries": ["案例", "情感", "育儿", "成长"],
        "description": "焦糖暖棕与奶油底色，亲切温和，适合真实客户故事与复盘",
        "palette": {
            "primary": "#6F4E37",
            "accent": "#A67B5B",
            "bg_main": "#FCF9F5",
            "bg_outer": "#DDD0C2",
            "text_main": "#382C25",
            "text_dark_bg": "#FCF9F5",
            "card_bg": "#F4ECE4",
            "quote_bg": "#3A2A20",
            "highlight_bg": "rgba(111, 78, 55, 0.13)",
            "divider": "#D4C2B2",
        },
    },
    {
        "id": "monochrome",
        "name": "黑白极简",
        "category": "极简美学",
        "industries": ["设计", "思考", "极简", "管理"],
        "description": "深炭灰 + 纯净灰阶，零色彩干扰，突出文字本身力量",
        "palette": {
            "primary": "#2C2C2C",
            "accent": "#666666",
            "bg_main": "#FFFFFF",
            "bg_outer": "#E5E7EB",
            "text_main": "#1F2937",
            "text_dark_bg": "#FFFFFF",
            "card_bg": "#F5F5F5",
            "quote_bg": "#1F1F1F",
            "highlight_bg": "rgba(44, 44, 44, 0.10)",
            "divider": "#D4D4D8",
        },
    },
    {
        "id": "wechat-native",
        "name": "微信原生绿",
        "category": "清爽通用",
        "industries": ["通用", "社群", "通知", "运营"],
        "description": "贴近微信原生视觉体系，轻量无负担，适合高频日更账号",
        "palette": {
            "primary": "#07C160",
            "accent": "#06964B",
            "bg_main": "#FFFFFF",
            "bg_outer": "#D9F2E4",
            "text_main": "#222222",
            "text_dark_bg": "#FFFFFF",
            "card_bg": "#F4FBF7",
            "quote_bg": "#163324",
            "highlight_bg": "rgba(7, 193, 96, 0.13)",
            "divider": "#C8E6D5",
        },
    },
]

# Mark the 12 flagship hand-calibrated themes and assign UI theme groups
_FLAGSHIP_GROUPS: dict[str, str] = {
    "elegant-gold": "雅致系列",
    "yuelu-zaowu": "品牌与创意",
    "minimal-navy": "简约系列",
    "focus-navy": "聚焦系列",
    "nyt-classic": "品牌与创意",
    "sspai-red": "品牌与创意",
    "chinese": "品牌与创意",
    "apple": "科技极简",
    "mint-fresh": "品牌与创意",
    "coffee-house": "品牌与创意",
    "monochrome": "科技极简",
    "wechat-native": "品牌与创意",
}
for _t in MOFANG_THEMES:
    _t["featured"] = True
    _t["group"] = _FLAGSHIP_GROUPS.get(_t["id"], "品牌与创意")


def _build_calibrated_extra_theme(
    tid: str,
    name: str,
    category: str,
    group: str,
    description: str,
    primary: str,
    accent: str,
    card_bg: str,
    quote_bg: str,
    divider: str,
    *,
    bg_main: str = "#FFFFFF",
    text_main: str = "#24292F",
    industries: list[str] | None = None,
) -> dict[str, Any]:
    h_str = primary.lstrip("#")
    r, g, b = int(h_str[:2], 16), int(h_str[2:4], 16), int(h_str[4:], 16)
    # Soft outer frame tinted 14% toward primary so cards stand out cleanly on WeChat canvas
    or_, og, ob = int(255 * 0.86 + r * 0.14), int(255 * 0.86 + g * 0.14), int(255 * 0.86 + b * 0.14)
    bg_outer = f"#{or_:02X}{og:02X}{ob:02X}"
    return {
        "id": tid,
        "name": name,
        "category": category,
        "group": group,
        "featured": False,
        "industries": industries or ["综合", "科普", "专栏"],
        "description": description,
        "palette": {
            "primary": primary,
            "accent": accent,
            "bg_main": bg_main,
            "bg_outer": bg_outer,
            "text_main": text_main,
            "text_dark_bg": bg_main if bg_main != "#FFFFFF" else "#FFFFFF",
            "card_bg": card_bg,
            "quote_bg": quote_bg,
            "highlight_bg": f"rgba({r}, {g}, {b}, 0.12)",
            "divider": divider,
        },
    }


# Remaining 38 calibrated themes from 42-魔方排版 (50 themes total, syntax & contrast calibrated)
_EXTRA_MOFANG_SPECS: list[tuple[Any, ...]] = [
    # 雅致系列 (7 more + elegant-gold = 8)
    ("elegant-navy", "雅致·深海蓝", "雅致商务", "雅致系列", "层次丰富的深海蓝商务调，适合金融与深度解析", "#1F4F8A", "#163A68", "#F4F6F9", "#1E293B", "#B7C7DA"),
    ("elegant-blue", "雅致·宝石蓝", "雅致商务", "雅致系列", "明澈宝石蓝与柔和底卡，兼顾理性与高级感", "#4B6EF5", "#3751B4", "#F6F8FF", "#1E293B", "#C5D0FA"),
    ("elegant-sky", "雅致·天空蓝", "雅致清爽", "雅致系列", "柔和天空蓝调，轻盈清晰、适合方案讲解", "#3A7FD5", "#295A96", "#F5F9FD", "#1F2937", "#BFD3ED"),
    ("elegant-green", "雅致·翡翠绿", "雅致健康", "雅致系列", "沉静翡翠绿与浅绿底卡，适合医疗与健康规划", "#2BAE85", "#19644D", "#F4FBF9", "#17332A", "#B8D8CE"),
    ("elegant-orange", "雅致·暖阳橙", "雅致活力", "雅致系列", "温润琥珀橙调，提升重点卡片辨识度", "#D97724", "#7E4E1E", "#FFFAF5", "#2F241A", "#E3CFBA"),
    ("elegant-red", "雅致·中国红", "雅致醒目", "雅致系列", "端庄正红点缀，适合避坑警示与政策要点", "#DC4A42", "#983A35", "#FEF7F6", "#2D1E1E", "#EEC6C4"),
    ("elegant-gray", "雅致·紫灰调", "雅致人文", "雅致系列", "克制灰紫调性，适合深度思考与管理专栏", "#7D3C98", "#5B2C6F", "#F7F5FA", "#26222B", "#D2C4DC"),
    # 简约系列 (7 more + minimal-navy = 8)
    ("minimal-gold", "简约·古铜金", "简约商务", "简约系列", "低调奢华古铜金搭配极简浅灰底卡", "#B88C4A", "#6B5534", "#F9FAFB", "#272522", "#DBD2C4"),
    ("minimal-blue", "简约·宝石蓝", "简约科技", "简约系列", "干净利落的科技蓝调，减少视觉干扰", "#4B6EF5", "#3751B4", "#F9FAFB", "#1F2430", "#C5D0FA"),
    ("minimal-sky", "简约·天空蓝", "简约清爽", "简约系列", "轻盈通透蓝调，适合高频日更科普", "#3A7FD5", "#295A96", "#F9FAFB", "#1E293B", "#BFD3ED"),
    ("minimal-green", "简约·翡翠绿", "简约健康", "简约系列", "自然清新翡翠绿，阅读舒适不刺眼", "#2BAE85", "#19644D", "#F9FAFB", "#1A2E27", "#B8D8CE"),
    ("minimal-orange", "简约·暖阳橙", "简约干货", "简约系列", "明快活力橙搭配纯净白底，干货利落", "#D97724", "#7E4E1E", "#F9FAFB", "#2C241D", "#E3CFBA"),
    ("minimal-red", "简约·中国红", "简约观点", "简约系列", "大气红黑对比，直奔核心结论", "#DC4A42", "#983A35", "#F9FAFB", "#2B2020", "#EEC6C4"),
    ("minimal-gray", "简约·高级灰紫", "简约克制", "简约系列", "中性克制色调，聚焦内容结构本身", "#7D3C98", "#5B2C6F", "#F9FAFB", "#25232A", "#CFC7D6"),
    # 聚焦系列 (7 more + focus-navy = 8)
    ("focus-gold", "聚焦·古铜金", "聚焦长文", "聚焦系列", "左侧金色视觉锚点，引导逐段深度阅读", "#B88C4A", "#6B5534", "#FCFAF7", "#2B2722", "#DBD2C4"),
    ("focus-blue", "聚焦·宝石蓝", "聚焦报告", "聚焦系列", "左侧色条聚焦阅读，适合拆解测评与对比", "#4B6EF5", "#3751B4", "#F6F8FF", "#1E2538", "#C5D0FA"),
    ("focus-sky", "聚焦·天空蓝", "聚焦科普", "聚焦系列", "清亮天蓝聚焦排版，适合问答与流程指南", "#3A7FD5", "#295A96", "#F5F9FD", "#1B2838", "#BFD3ED"),
    ("focus-green", "聚焦·翡翠绿", "聚焦医疗", "聚焦系列", "翡翠绿聚焦卡片，适合医疗与理赔解读", "#2BAE85", "#19644D", "#F4FBF9", "#173128", "#B8D8CE"),
    ("focus-orange", "聚焦·暖阳橙", "聚焦干货", "聚焦系列", "暖橙色聚焦提示，强化关键数据与动作", "#D97724", "#7E4E1E", "#FFFAF5", "#2E2318", "#E3CFBA"),
    ("focus-red", "聚焦·中国红", "聚焦避坑", "聚焦系列", "红条聚焦警示，突出限制条件与避坑提醒", "#DC4A42", "#983A35", "#FEF7F6", "#2E1D1D", "#EEC6C4"),
    ("focus-gray", "聚焦·灰紫专栏", "聚焦思考", "聚焦系列", "沉稳紫灰聚焦线，适合方法论长文", "#7D3C98", "#5B2C6F", "#F7F5FA", "#26212C", "#D0C4DA"),
    # 醒目系列 (8)
    ("bold-navy", "醒目·深海蓝", "醒目强对比", "醒目系列", "高辨识度深海蓝，适合重磅产品横评", "#1F4F8A", "#2E6BB5", "#F4F6F9", "#16263A", "#B7C7DA"),
    ("bold-gold", "醒目·古铜金", "醒目高端", "醒目系列", "视觉冲击古铜金调，适合高端财富与保障专题", "#B88C4A", "#8F7246", "#FCFAF7", "#29241D", "#DBD2C4"),
    ("bold-blue", "醒目·宝石蓝", "醒目科技", "醒目系列", "亮眼宝石蓝主色，适合教程与工具合集", "#4B6EF5", "#3B5BDB", "#F6F8FF", "#1A2238", "#C5D0FA"),
    ("bold-sky", "醒目·天空蓝", "醒目清新", "醒目系列", "明快天空蓝调，结构区块边界分明", "#3A7FD5", "#2563EB", "#F5F9FD", "#1A283A", "#BFD3ED"),
    ("bold-green", "醒目·翡翠绿", "醒目活力", "醒目系列", "高饱和翡翠绿，重点数据一目了然", "#1E9E75", "#2BAE85", "#F4FBF9", "#153027", "#B8D8CE"),
    ("bold-orange", "醒目·暖阳橙", "醒目爆款", "醒目系列", "高转化暖阳橙，适合清单汇总与活动指南", "#E07A1F", "#B45D14", "#FFFAF5", "#2F2217", "#E3CFBA"),
    ("bold-red", "醒目·中国红", "醒目警示", "醒目系列", "强视觉冲击中国红，适合爆款辟谣与避坑", "#E04840", "#B8322C", "#FEF7F6", "#2E1B1B", "#EEC6C4"),
    ("bold-gray", "醒目·高级紫灰", "醒目创意", "醒目系列", "质感紫灰主色，兼顾辨识度与品味", "#7D3C98", "#6C3483", "#F6F7F8", "#27212C", "#C6CACF"),
    # 科技极简 & 品牌创意 (9 more -> total 50!)
    ("bytedance", "字节跳动风格", "科技文档", "科技极简", "科技大厂文档蓝白体系，清晰干练、适合方案拆解", "#1571F1", "#3385FF", "#F2F3F5", "#1D2129", "#B4D2FB"),
    ("github-readme", "GitHub 文档风", "技术专栏", "科技极简", "开源技术文档风格，清爽理性、适合参数对照", "#0969DA", "#218BFF", "#F6F8FA", "#1F2328", "#B0CFF3"),
    ("ink-minimal", "水墨极简", "东方意境", "科技极简", "水墨留白配沉雅紫墨点缀，适合叙事与个人随笔", "#5B3A70", "#7D5A94", "#FAFAFA", "#18181B", "#CFCFD4"),
    ("default", "经典砖红默认", "经典通用", "品牌与创意", "42-魔方经典温暖砖红与米白卡，百搭各类公众号", "#B3593B", "#C87D62", "#FAF9F5", "#2D261F", "#E3C6B9"),
    ("sunset-amber", "日落琥珀", "温暖叙事", "品牌与创意", "温暖日落琥珀色调，适合家庭案例与走心长文", "#A45A33", "#7F452A", "#FDF6EE", "#3D2C1E", "#E7C2AF"),
    ("lavender-dream", "薰衣草梦境", "温柔美学", "品牌与创意", "柔和薰衣草紫与浅紫底卡，适合女性与家庭赛道", "#6B4C9A", "#5E4587", "#F5F0FF", "#2A2136", "#C9BCDF"),
    ("bauhaus-primary", "包豪斯三原色", "现代设计", "品牌与创意", "经典包豪斯蓝主色与克制几何留白", "#004D9F", "#1A66B8", "#F6F9FC", "#1A1A1A", "#ADC6E0"),
    ("sports", "活力运动绿", "健康运动", "品牌与创意", "活力翠绿主调，适合健康管理与生活方式", "#00995E", "#05875F", "#F5FAF7", "#1B2B24", "#AFD9CC"),
    ("cyber", "赛博霓虹紫", "前沿科技", "品牌与创意", "前沿科技电光紫，适合 AI 工具与数码趋势", "#7C4DFF", "#6534E0", "#F8F5FF", "#1F1B2E", "#D8CAF9"),
]

for _spec in _EXTRA_MOFANG_SPECS:
    MOFANG_THEMES.append(_build_calibrated_extra_theme(*_spec))

THEMES_BY_ID: dict[str, dict[str, Any]] = {t["id"]: t for t in MOFANG_THEMES}
DEFAULT_THEME_ID = "elegant-gold"

# 6 curated high-contrast themes covering 95% of WeChat Official Account scenarios
CURATED_WECHAT_THEMES: list[dict[str, str]] = [
    {"id": "elegant-gold", "short_name": "金融古铜金", "scene": "保险规划 · 深度测评"},
    {"id": "elegant-navy", "short_name": "商务深海蓝", "scene": "方案对比 · 专业报告"},
    {"id": "yuelu-zaowu", "short_name": "杂志暖调", "scene": "专栏叙事 · 案例拆解"},
    {"id": "sspai-red", "short_name": "测评避坑红", "scene": "理赔避坑 · 条款红线"},
    {"id": "mint-fresh", "short_name": "健康翡翠绿", "scene": "医疗科普 · 家庭保障"},
    {"id": "monochrome", "short_name": "极简黑白", "scene": "纯净长文 · 观点随笔"},
]
_CURATED_MAP: dict[str, dict[str, str]] = {item["id"]: item for item in CURATED_WECHAT_THEMES}


def list_mofang_themes() -> list[dict[str, Any]]:
    return [
        {
            "id": t["id"],
            "name": t["name"],
            "category": t["category"],
            "group": t.get("group") or "品牌与创意",
            "featured": bool(t.get("featured")),
            "curated": t["id"] in _CURATED_MAP,
            "short_name": _CURATED_MAP[t["id"]]["short_name"] if t["id"] in _CURATED_MAP else t["name"],
            "scene_label": _CURATED_MAP[t["id"]]["scene"] if t["id"] in _CURATED_MAP else t["category"],
            "industries": list(t["industries"]),
            "description": t["description"],
            "palette": dict(t["palette"]),
        }
        for t in MOFANG_THEMES
    ]


def _hex_to_rgb(hex_str: str) -> tuple[int, int, int]:
    h = hex_str.strip().lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if len(h) != 6:
        raise ValueError(f"Invalid hex color: {hex_str}")
    return int(h[:2], 16), int(h[2:4], 16), int(h[4:], 16)


def _rgb_to_hex(r: int, g: int, b: int) -> str:
    return f"#{max(0, min(255, r)):02X}{max(0, min(255, g)):02X}{max(0, min(255, b)):02X}"


def _brightness(rgb: tuple[int, int, int]) -> float:
    return (rgb[0] * 299 + rgb[1] * 587 + rgb[2] * 114) / 1000.0


def _saturation(rgb: tuple[int, int, int]) -> float:
    _, _, s = colorsys.rgb_to_hls(rgb[0] / 255.0, rgb[1] / 255.0, rgb[2] / 255.0)
    return s


def _sanitize_color(val: Any, fallback: str) -> str:
    s = str(val or "").strip()
    if s and SAFE_COLOR_RE.match(s):
        return s
    return fallback


def derive_palette(
    primary_hex: str,
    text_hex: str | None = None,
    bg_hex: str | None = None,
) -> dict[str, str]:
    """Derive a complete 10-token WeChat-safe palette from 1-3 brand hex colors."""
    try:
        pr = _hex_to_rgb(primary_hex)
    except ValueError:
        return dict(THEMES_BY_ID[DEFAULT_THEME_ID]["palette"])

    h, l, s = colorsys.rgb_to_hls(pr[0] / 255.0, pr[1] / 255.0, pr[2] / 255.0)
    accent_rgb = colorsys.hls_to_rgb(h, min(0.82, max(0.22, l + (0.08 if l < 0.5 else -0.08))), min(1.0, s))
    accent = _rgb_to_hex(int(accent_rgb[0] * 255), int(accent_rgb[1] * 255), int(accent_rgb[2] * 255))

    outer_rgb = colorsys.hls_to_rgb(h, 0.88, min(0.28, s * 0.45))
    bg_outer = _rgb_to_hex(int(outer_rgb[0] * 255), int(outer_rgb[1] * 255), int(outer_rgb[2] * 255))

    card_rgb = colorsys.hls_to_rgb(h, 0.96, min(0.25, s * 0.35))
    card_bg = _rgb_to_hex(int(card_rgb[0] * 255), int(card_rgb[1] * 255), int(card_rgb[2] * 255))

    div_rgb = colorsys.hls_to_rgb(h, 0.80, min(0.32, s * 0.45))
    divider = _rgb_to_hex(int(div_rgb[0] * 255), int(div_rgb[1] * 255), int(div_rgb[2] * 255))

    quote_rgb = colorsys.hls_to_rgb(h, 0.18, min(0.35, s * 0.55))
    quote_bg = _rgb_to_hex(int(quote_rgb[0] * 255), int(quote_rgb[1] * 255), int(quote_rgb[2] * 255))

    clean_primary = _rgb_to_hex(*pr)
    bg_main = _sanitize_color(bg_hex, "#FFFFFF")
    text_main = _sanitize_color(text_hex, "#2B2D33")
    text_dark_bg = bg_main if bg_main.startswith("#") and _brightness(_hex_to_rgb(bg_main)) > 190 else "#FFFFFF"

    return {
        "primary": clean_primary,
        "accent": accent,
        "bg_main": bg_main,
        "bg_outer": bg_outer,
        "text_main": text_main,
        "text_dark_bg": text_dark_bg,
        "card_bg": card_bg,
        "quote_bg": quote_bg,
        "highlight_bg": f"rgba({pr[0]}, {pr[1]}, {pr[2]}, 0.13)",
        "divider": divider,
    }


def resolve_palette(
    theme_id: str | None = None,
    custom_primary: str | None = None,
    custom_palette: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Resolve effective theme metadata + sanitized 10-token palette."""
    theme = THEMES_BY_ID.get((theme_id or "").strip()) or THEMES_BY_ID[DEFAULT_THEME_ID]
    if custom_primary and str(custom_primary).strip():
        base = derive_palette(str(custom_primary).strip())
    else:
        base = dict(theme["palette"])
    if isinstance(custom_palette, dict):
        for k in PALETTE_KEYS:
            if custom_palette.get(k):
                base[k] = _sanitize_color(custom_palette[k], base[k])
    return theme, base


def _strip_tags(raw_html: str) -> str:
    txt = re.sub(r"<script[\s\S]*?</script>", "", raw_html, flags=re.IGNORECASE)
    txt = re.sub(r"<style[\s\S]*?</style>", "", txt, flags=re.IGNORECASE)
    txt = re.sub(r"<[^>]+>", "", txt)
    return html.unescape(txt).strip()


def _extract_js_content(full_html: str) -> str:
    if "js_content" not in full_html:
        return full_html
    patterns = (
        r'<div[^>]*id="js_content"[^>]*>([\s\S]*?)</div>\s*<div[^>]*class="(?:ct_mpda_wrp|qr_code|rich_media_area_extra)',
        r'id="js_content"[^>]*>([\s\S]*?)<div[^>]*class="rich_media_area_extra"',
        r'<div[^>]*id="js_content"[^>]*>([\s\S]*?)</div>\s*(?:<script|$)',
    )
    for pat in patterns:
        m = re.search(pat, full_html, flags=re.IGNORECASE)
        if m:
            return m.group(1)
    return full_html


def _extract_html_title(full_html: str) -> str:
    for pat in (
        r'id="activity-name"[^>]*>([\s\S]*?)</h\d>',
        r'property="og:title"\s+content="([^"]+)"',
        r"<title[^>]*>([\s\S]*?)</title>",
    ):
        m = re.search(pat, full_html, flags=re.IGNORECASE)
        if m:
            t = _strip_tags(m.group(1)).strip()
            if t:
                return t[:120]
    return ""


def _split_top_level(body_html: str, tags_pattern: str = "section|div|p|h1|h2|h3|h4|h5|h6|hr|img|svg|blockquote|table|ul|ol") -> list[str]:
    blocks: list[str] = []
    i = 0
    n = len(body_html)
    tag_re = re.compile(rf"<(/?)({tags_pattern})(\s[^>]*)?>", flags=re.IGNORECASE)
    while i < n:
        m = tag_re.search(body_html, i)
        if not m:
            break
        is_close = m.group(1) == "/"
        tag = m.group(2).lower()
        if is_close:
            i = m.end()
            continue
        if tag in ("hr", "img"):
            blocks.append(body_html[m.start():m.end()])
            i = m.end()
            continue
        depth = 1
        search_from = m.end()
        close_re = re.compile(rf"<(/?){tag}(\s[^>]*)?>", flags=re.IGNORECASE)
        end_pos = m.end()
        while depth > 0:
            cm = close_re.search(body_html, search_from)
            if not cm:
                end_pos = n
                break
            if cm.group(1) == "/":
                depth -= 1
                end_pos = cm.end()
                search_from = cm.end()
            else:
                depth += 1
                search_from = cm.end()
        blocks.append(body_html[m.start():end_pos])
        i = end_pos
    return blocks


def _peel_wrappers(body_html: str, max_depth: int = 8, threshold: int = 4) -> str:
    for _ in range(max_depth):
        body_html = body_html.strip()
        blocks = _split_top_level(body_html)
        if not blocks:
            return body_html
        biggest = max(blocks, key=len)
        ratio = len(biggest) / max(len(body_html), 1)
        if len(blocks) >= threshold and ratio < 0.72:
            return body_html
        m = re.match(r"^<(section|div)(\s[^>]*)?>([\s\S]*)</\1>\s*$", biggest.strip(), flags=re.IGNORECASE)
        if m:
            body_html = m.group(3).strip()
            continue
        break
    return body_html


def _classify_html_component(tag_html: str, inner_text: str) -> str:
    s = tag_html.lower()
    text_len = len(inner_text.strip())

    if "<h2" in s or ("display:table" in s.replace(" ", "") and re.search(r">\s*0?\d+\s*<", tag_html) and text_len < 60):
        return "section_heading"
    if "<h3" in s:
        return "subheading"
    if "<blockquote" in s:
        return "blockquote"

    bg_match = re.search(r"background(?:-color)?:\s*#([0-9a-fA-F]{6}|[0-9a-fA-F]{3})", tag_html)
    if bg_match:
        try:
            br = _brightness(_hex_to_rgb("#" + bg_match.group(1)))
        except ValueError:
            br = 255.0
        is_centered = "text-align:center" in s.replace(" ", "")
        if br < 100:
            return "centered_quote" if (is_centered or text_len < 24) else "intro_card"
        if br < 175 and (is_centered or text_len < 45):
            return "centered_quote"

    if re.search(r"(?:^|\n|\s)(?:Q[:：]|问[:：])[\s\S]{2,120}(?:A[:：]|答[:：])", inner_text):
        return "qa_block"
    if re.search(r"第[一二三四五六七八九十\d]+步|step\s*\d", inner_text, flags=re.IGNORECASE):
        return "steps_card"

    cell_cnt = s.count("table-cell") + s.count("<td")
    if cell_cnt >= 3 and re.search(r"\d+(?:\.\d+)?[%万亿元岁倍]", inner_text):
        return "data_grid"
    if cell_cnt == 2 and "width" in s:
        return "two_column"
    if cell_cnt >= 2 and re.search(r"(?:背景|参数|年龄|公司|产品|费用|周期)", inner_text):
        return "info_grid"

    if "border-left" in s and ("background" in s or "rgba" in s) and text_len < 220:
        return "blockquote"
    if "border-left" in s and "background" not in s and text_len < 220:
        return "accent_paragraph"

    p_count = len(re.findall(r"<p\b", tag_html, flags=re.IGNORECASE))
    if "background" in s and "border" in s and p_count >= 2:
        return "info_box"
    if "<ol" in s or re.search(r"<(?:span|strong)[^>]*>\s*\d+[\.、]", tag_html):
        return "numbered_list"
    if "<ul" in s or (p_count >= 2 and (re.search(r"border-radius:\s*50%", s) or re.search(r"[•●▪]", inner_text))):
        return "bullet_list"
    if "<svg" in s:
        return "image_chart"
    if "<img" in s:
        return "image"
    if ("border-top" in s or "<hr" in s) and text_len < 5:
        return "divider"
    return "paragraph"


def extract_palette_from_html(body_html: str) -> dict[str, str]:
    """Extract a complete 10-token palette from reference article HTML."""
    counter: Counter[tuple[int, int, int]] = Counter()
    for m in HEX_COLOR_RE.finditer(body_html):
        try:
            counter[_hex_to_rgb(m.group(0))] += 1
        except ValueError:
            pass
    for m in RGB_COLOR_RE.finditer(body_html):
        try:
            r, g, b = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if r <= 255 and g <= 255 and b <= 255:
                counter[(r, g, b)] += 1
        except ValueError:
            pass

    non_extreme = [(rgb, cnt) for rgb, cnt in counter.most_common() if rgb not in ((255, 255, 255), (0, 0, 0))]
    if not non_extreme:
        return dict(THEMES_BY_ID[DEFAULT_THEME_ID]["palette"])

    saturated = sorted(non_extreme, key=lambda x: (-_saturation(x[0]), -x[1]))
    primary_rgb = next((rgb for rgb, _ in saturated if _saturation(rgb) > 0.25 and 45 < _brightness(rgb) < 210), saturated[0][0])
    primary_hex = _rgb_to_hex(*primary_rgb)

    bright = sorted(non_extreme, key=lambda x: (-_brightness(x[0]), -x[1]))
    bg_rgb = next((rgb for rgb, _ in bright if _brightness(rgb) > 225), None)
    bg_hex = _rgb_to_hex(*bg_rgb) if bg_rgb else "#FFFFFF"

    dark = sorted(non_extreme, key=lambda x: (_brightness(x[0]), -x[1]))
    text_rgb = next((rgb for rgb, _ in dark if _brightness(rgb) < 85), None)
    text_hex = _rgb_to_hex(*text_rgb) if text_rgb else "#2B2D33"

    derived = derive_palette(primary_hex, text_hex=text_hex, bg_hex=bg_hex)
    accent_rgb = next(
        (
            rgb
            for rgb, _ in saturated
            if _rgb_to_hex(*rgb) != primary_hex and _saturation(rgb) > 0.22 and 45 < _brightness(rgb) < 210
        ),
        None,
    )
    if accent_rgb:
        derived["accent"] = _rgb_to_hex(*accent_rgb)
    return derived


def extract_wechat_skeleton(full_html: str, max_components: int = 40) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Extract component skeleton + 4-dimension feasibility assessment from reference HTML."""
    body_html = _extract_js_content(full_html)
    peeled = _peel_wrappers(body_html)
    blocks = _split_top_level(peeled)

    raw_items: list[dict[str, str]] = []
    for blk in blocks:
        txt = _strip_tags(blk)
        if not txt and "<img" not in blk.lower() and "<svg" not in blk.lower() and "<hr" not in blk.lower():
            continue
        comp = _classify_html_component(blk, txt)
        preview = (txt[:36] + ("…" if len(txt) > 36 else "")) if txt else COMPONENT_LABELS.get(comp, comp)
        raw_items.append({"type": comp, "label": COMPONENT_LABELS.get(comp, comp), "preview": preview})

    # Convert trailing intro_card into verdict_card if positioned at article end
    if raw_items and raw_items[-1]["type"] == "intro_card" and len(raw_items) >= 3:
        raw_items[-1]["type"] = "verdict_card"
        raw_items[-1]["label"] = COMPONENT_LABELS["verdict_card"]

    merged: list[dict[str, Any]] = []
    for item in raw_items:
        if merged and merged[-1]["type"] == "paragraph" and item["type"] == "paragraph":
            if "（多段）" not in merged[-1]["preview"]:
                merged[-1]["preview"] = merged[-1]["preview"][:28] + "…（多段）"
            continue
        merged.append({**item, "index": len(merged) + 1})
    skeleton = merged[:max_components]

    # 4-dimension feasibility self-assessment (from 42-魔方排版 SKILL.md)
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

    # Style consistency: detect repetitive section headings vs chaotic mixed inline styles
    svg_count = len(re.findall(r"<svg\b", body_html, flags=re.IGNORECASE))
    has_foreign_obj = bool(re.search(r"foreignobject|<filter\b", body_html, flags=re.IGNORECASE))
    has_hscroll = bool(re.search(r"overflow-x:\s*(?:auto|scroll)", body_html, flags=re.IGNORECASE))
    flex_count = len(re.findall(r"display:\s*flex", body_html, flags=re.IGNORECASE))

    if svg_count >= 8 or has_foreign_obj or has_hscroll or flex_count >= 12:
        dim_svg = 1
    elif svg_count >= 3 or flex_count >= 5:
        dim_svg = 3
    else:
        dim_svg = 5

    # Unique chromatic colors
    color_counter: Counter[tuple[int, int, int]] = Counter()
    for m in HEX_COLOR_RE.finditer(body_html):
        try:
            rgb = _hex_to_rgb(m.group(0))
            if _saturation(rgb) > 0.22 and 35 < _brightness(rgb) < 230:
                color_counter[(rgb[0] // 24, rgb[1] // 24, rgb[2] // 24)] += 1
        except ValueError:
            pass
    major_colors = len([k for k, v in color_counter.items() if v >= 2]) or len(color_counter)
    if major_colors <= 3:
        dim_colors = 5
    elif major_colors <= 6:
        dim_colors = 3
    else:
        dim_colors = 2

    if dim_svg == 1 and dim_colors <= 3:
        dim_consistency = 1
    elif variety_count >= 7 or major_colors >= 6:
        dim_consistency = 3
    else:
        dim_consistency = 5

    avg_score = (dim_variety + dim_consistency + dim_svg + dim_colors) / 4.0
    similarity_pct = int(round(avg_score * 20))
    # Hard red-light gate per 42-魔方排版 SKILL.md: SVG-dense, foreignObject, horizontal scroll, or heavy custom flex
    if dim_svg == 1:
        similarity_pct = min(similarity_pct, 36)

    risks: list[str] = []
    if svg_count >= 3:
        risks.append(f"原文章含 {svg_count} 处 SVG 元素，微信草稿箱会清理滤镜与外部引用，已自动降级为文字/配图块")
    if has_hscroll:
        risks.append("原文章含横向滑动容器，已降级为稳定纵向卡片流")
    if flex_count >= 5:
        risks.append(f"原文章含 {flex_count} 处复杂 Flex 布局，已映射为微信稳定的 Table 网格组件")
    if major_colors > 4:
        risks.append(f"原文章主色偏多（约 {major_colors} 种），建议套用系统精选校准主题保持阅读克制")
    if not skeleton:
        risks.append("未能识别有效正文骨架，可能触发了微信页面验证，建议直接复制网页 HTML 源码粘贴解析")

    if similarity_pct >= 70 and skeleton:
        level = "green"
        recommendation = "结构规整，非常适合模仿此骨架节奏，可直接套用并配合选定主题色一键排版。"
    elif similarity_pct >= 45 and skeleton:
        level = "yellow"
        recommendation = "可模仿主体节奏，但部分定制样式会自动降级为微信安全组件；也可直接使用系统内置主题。"
    else:
        level = "red"
        recommendation = "该文章属于高复杂度/SVG 密集型或正文受限，建议换一篇结构规整的文章，或直接选用系统精选主题。"

    feasibility = {
        "similarity_pct": similarity_pct if skeleton else 0,
        "level": level,
        "component_types": len(non_para_types),
        "component_total": len(skeleton),
        "svg_count": svg_count,
        "major_colors": major_colors,
        "dimensions": {
            "variety": dim_variety,
            "consistency": dim_consistency,
            "svg_safety": dim_svg,
            "color_discipline": dim_colors,
        },
        "risks": risks,
        "recommendation": recommendation,
    }
    return skeleton, feasibility


def fetch_reference_html_safe(url: str) -> tuple[str, str]:
    """Fetch public HTML safely with SSRF validation on every redirect hop."""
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
            try:
                from ..credits import record_provider_call
                record_provider_call(
                    None,
                    provider="wechat_fetch",
                    endpoint="/mp_article",
                    http_status=resp.status_code,
                    action_key="non_billable_wechat_layout",
                )
            except Exception:
                pass
            if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("location"):
                current = urljoin(current, resp.headers["location"])
                continue
            resp.raise_for_status()
            text = resp.text[:1_500_000]
            if any(marker in text for marker in ("环境异常", "完成验证后即可继续访问", "请在微信客户端打开链接")):
                return "", "微信网页触发了安全验证（环境异常），请在浏览器打开原文章后右键「查看网页源代码」或从编辑器复制 HTML 粘贴到下方源码框解析。"
            return text, ""
    raise ValueError("文章链接重定向次数过多")


def analyze_reference_article(*, url: str = "", html_source: str = "") -> dict[str, Any]:
    """Analyze a reference WeChat article (by URL or pasted HTML) for skeleton + palette + feasibility."""
    raw_html = (html_source or "").strip()
    notice = ""
    if not raw_html:
        raw_html, notice = fetch_reference_html_safe(url)
    if not raw_html:
        return {
            "ok": False,
            "title": "",
            "skeleton": [],
            "feasibility": {
                "similarity_pct": 0,
                "level": "red",
                "component_types": 0,
                "component_total": 0,
                "svg_count": 0,
                "major_colors": 0,
                "risks": [notice or "未获取到文章正文内容"],
                "recommendation": notice or "请粘贴参考文章 HTML 源码后重试。",
            },
            "extracted_palette": dict(THEMES_BY_ID[DEFAULT_THEME_ID]["palette"]),
            "notice": notice or "未获取到文章正文内容",
        }

    title = _extract_html_title(raw_html)
    body_html = _extract_js_content(raw_html)
    skeleton, feasibility = extract_wechat_skeleton(raw_html)
    extracted_palette = extract_palette_from_html(body_html)
    return {
        "ok": bool(skeleton),
        "title": title,
        "skeleton": skeleton,
        "feasibility": feasibility,
        "extracted_palette": extracted_palette,
        "notice": notice,
    }


_CJK_RANGE = r"\u4e00-\u9fff"
_PROTECT_TOKEN_RE = re.compile(
    r"(https?://[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+|`[^`\n]+`|<[^<>\n]{1,120}>|\[\^[^\]]+\]|\[[^\]]+\]\([^)]+\))"
)


def format_baoyu_cjk_text(text: str) -> tuple[str, dict[str, int]]:
    """Baoyu-inspired pure-Python CJK typography preprocessor (0 dependencies).

    Normalizes:
    1. CJK <-> Latin/Digit spacing (e.g. '康乐一生2026' -> '康乐一生 2026', '按30%' -> '按 30%')
    2. Chinese-context half-width punctuation (, ; ? !) -> fullwidth (， ； ？ ！)
    3. Straight double quotes around CJK text -> Chinese fullwidth quotes (“...”)
    4. CJK-friendly Markdown **bold** boundaries so inner punctuation/spaces never break rendering
    Protects URLs, inline code, HTML/tag snippets, Markdown links, and table delimiter rows.
    """
    stats = {"spaces_added": 0, "punct_normalized": 0, "quotes_converted": 0, "bold_fixed": 0}
    if not text:
        return "", stats

    out_lines: list[str] = []
    in_code_fence = False

    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if stripped.startswith("```"):
            in_code_fence = not in_code_fence
            out_lines.append(raw_line)
            continue
        if in_code_fence or re.match(r"^\|[\s:|\-]+\|$", stripped) or re.match(r"^[-_*]{3,}$", stripped):
            out_lines.append(raw_line)
            continue

        # Protect URLs, inline code, HTML-like tags, footnote markers, Markdown links
        saved: list[str] = []

        def _stash(m: re.Match[str]) -> str:
            idx = len(saved)
            saved.append(m.group(0))
            return f"\x00P{idx}\x00"

        line = _PROTECT_TOKEN_RE.sub(_stash, raw_line)

        # 1) Fix accidental spaces inside ** bold ** markers (remark-cjk-friendly)
        line, n_b1 = re.subn(r"\*\*[ \t]+([^*\n]+?)[ \t]*\*\*", r"**\1**", line)
        line, n_b2 = re.subn(r"\*\*([^*\n]+?)[ \t]+\*\*", r"**\1**", line)
        stats["bold_fixed"] += n_b1 + n_b2

        # 2) Convert straight ASCII quotes wrapping CJK text -> “...”
        def _conv_quote(m: re.Match[str]) -> str:
            stats["quotes_converted"] += 1
            return f"“{m.group(1)}”"

        line = re.sub(rf'"([^"\n]*[{_CJK_RANGE}][^"\n]*)"', _conv_quote, line)

        # 3) Normalize half-width punctuation in Chinese context (preserve 3,993 digits, 16:9 ratios, Q:/A:)
        line, n_p1 = re.subn(rf"(?<=[{_CJK_RANGE}%％\)）\]】」”])\s*,\s*(?=[{_CJK_RANGE}\dA-Za-z“（\(])", "，", line)
        line, n_p2 = re.subn(rf"(?<=\d)\s*,\s*(?=[{_CJK_RANGE}])", "，", line)
        line, n_p3 = re.subn(rf"(?<=[{_CJK_RANGE}])\s*;\s*", "；", line)
        line, n_p4 = re.subn(rf"(?<=[{_CJK_RANGE}])\s*\?(?!\s*$|\S)", "？", line)
        line, n_p5 = re.subn(rf"(?<=[{_CJK_RANGE}])\?(?=\s|$|[{_CJK_RANGE}”」）])", "？", line)
        line, n_p6 = re.subn(rf"(?<=[{_CJK_RANGE}])!(?=\s|$|[{_CJK_RANGE}”」）])", "！", line)
        stats["punct_normalized"] += n_p1 + n_p2 + n_p3 + n_p4 + n_p5 + n_p6

        # Strip stray ASCII space directly adjacent to fullwidth CJK punctuation
        line = re.sub(r"[ \t]+([，。；！？、：）】」”])", r"\1", line)
        line = re.sub(r"([（【「“])[ \t]+", r"\1", line)

        # 4) CJK <-> Latin/Digit spacing (baoyu autocorrect rule)
        line, n_s1 = re.subn(rf"([{_CJK_RANGE}])([A-Za-z0-9])", r"\1 \2", line)
        line, n_s2 = re.subn(rf"([A-Za-z0-9%％])([{_CJK_RANGE}])", r"\1 \2", line)
        # Keep 'Q：' / 'A：' / '第 1 步' tidy without breaking existing Q： prefix
        stats["spaces_added"] += n_s1 + n_s2

        # Restore protected tokens (and add clean spacing around URLs adjacent to CJK)
        for idx, tok in enumerate(saved):
            placeholder = f"\x00P{idx}\x00"
            if tok.startswith(("http://", "https://")):
                line = re.sub(rf"([{_CJK_RANGE}])" + re.escape(placeholder), rf"\1 {placeholder}", line)
                line = re.sub(re.escape(placeholder) + rf"([{_CJK_RANGE}])", rf"{placeholder} \1", line)
            line = line.replace(placeholder, tok)

        out_lines.append(line)

    return "\n".join(out_lines), stats


def _render_inline_rich(text: str, pal: dict[str, str], footnote_map: dict[str, int] | None = None) -> str:
    """Apply HTML-escaped inline emphasis: ==highlight==, **bold-primary**, __underline__, `code`, [^fn]."""
    esc = html.escape(text)
    esc = re.sub(
        r"`([^`\n]{1,60})`",
        lambda m: f'<code style="background-color:{pal["card_bg"]};color:{pal["primary"]};padding:1px 5px;border-radius:3px;font-size:13px;font-family:Menlo,Consolas,monospace;">{m.group(1)}</code>',
        esc,
    )
    esc = re.sub(
        r"==([^=\n]{1,80})==",
        lambda m: f'<span style="background-color:{pal["highlight_bg"]};padding:1px 5px;border-radius:3px;">{m.group(1)}</span>',
        esc,
    )
    esc = re.sub(
        r"\*\*([^*\n]{1,100})\*\*",
        lambda m: f'<strong style="color:{pal["primary"]};font-weight:700;">{m.group(1)}</strong>',
        esc,
    )
    esc = re.sub(
        r"__([^_\n]{1,100})__",
        lambda m: f'<span style="border-bottom:2px solid {pal["accent"]};padding-bottom:1px;">{m.group(1)}</span>',
        esc,
    )
    if footnote_map:
        def _fn_sub(m: re.Match[str]) -> str:
            key = m.group(1).strip()
            num = footnote_map.get(key)
            if num is None:
                return m.group(0)
            return f'<sup style="color:{pal["primary"]};font-weight:700;font-size:11px;margin-left:1px;">[{num}]</sup>'

        esc = re.sub(r"\[\^([^\]]{1,24})\]", _fn_sub, esc)
    return esc


def _render_inline_on_dark(text: str, pal: dict[str, str], footnote_map: dict[str, int] | None = None) -> str:
    esc = html.escape(text)
    esc = re.sub(
        r"\*\*([^*\n]{1,100})\*\*",
        lambda m: f'<strong style="color:{pal["accent"]};font-weight:700;">{m.group(1)}</strong>',
        esc,
    )
    esc = re.sub(
        r"==([^=\n]{1,80})==",
        lambda m: f'<strong style="color:{pal["accent"]};font-weight:700;">{m.group(1)}</strong>',
        esc,
    )
    if footnote_map:
        def _fn_sub(m: re.Match[str]) -> str:
            num = footnote_map.get(m.group(1).strip())
            if num is None:
                return m.group(0)
            return f'<sup style="color:{pal["accent"]};font-weight:700;font-size:11px;margin-left:1px;">[{num}]</sup>'

        esc = re.sub(r"\[\^([^\]]{1,24})\]", _fn_sub, esc)
    return esc


_CN_ORDINAL_ITEM_RE = re.compile(r"^(第[一二三四五六七八九十\d]+(?:点|条|项)?)[，,、:：]\s*(.+)$")
_DISCLAIMER_RE = re.compile(
    r"^(?:以上为|免责声明|风险提示|条款提示|温馨提示|特别提示|注[：:])|(?:具体以保险条款|合同特约为准|以实际合同为准)"
)
_TABLE_DIM_HEADERS = ("维度", "对比", "项目", "指标", "保障", "条款", "内容", "特点", "产品", "类别")
_PLAIN_SECTION_CUES_RE = re.compile(
    r"^(先说[^。！？]{1,12}|先看[^。！？]{1,12}|限制有[^。！？]{1,10}|再和[^。！？]{1,16}|再对比[^。！？]{1,14}|"
    r"怎么选[^。！？]{0,12}|如何选[^。！？]{0,12}|价格上|保费上|核心区别[^。！？]{0,10}|两款[^。！？]{1,10})([。！？，：])(.*)$"
)


def _is_comparison_table(headers: list[str], rows: list[list[str]]) -> bool:
    if len(headers) < 3 or not rows:
        return False
    if len(rows) >= 3:
        return True
    first_h = (headers[0] or "").strip()
    if any(tok in first_h for tok in _TABLE_DIM_HEADERS):
        return True
    # Longer descriptive cells look much better as a comparison table than a narrow stat card grid
    avg_len = sum(len(c) for r in rows for c in r) / max(1, sum(len(r) for r in rows))
    return avg_len > 10


def _parse_markdown_blocks(body: str) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Parse structured/Markdown or natural-prose WeChat copy into typed blocks + footnote index."""
    # Pre-scan Markdown footnote definitions: [^id]: text
    footnote_defs: list[tuple[str, str]] = []
    footnote_map: dict[str, int] = {}
    cleaned_lines: list[str] = []
    for raw_l in (body or "").splitlines():
        m_fn = re.match(r"^\[\^([^\]]{1,24})\]:\s*(.+)$", raw_l.strip())
        if m_fn:
            fid = m_fn.group(1).strip()
            if fid not in footnote_map:
                footnote_map[fid] = len(footnote_defs) + 1
                footnote_defs.append((fid, m_fn.group(2).strip()))
            continue
        cleaned_lines.append(raw_l)

    raw_lines = cleaned_lines
    has_explicit_headings = any(
        re.match(r"^(?:#{1,3}\s|[一二三四五六七八九十]+[、.．])", l.strip())
        for l in raw_lines
    )

    blocks: list[dict[str, Any]] = []
    trailing_disclaimers: list[str] = []
    i = 0
    n = len(raw_lines)

    while i < n:
        line = raw_lines[i].strip()
        if not line:
            i += 1
            continue

        # Divider ---
        if re.match(r"^[-_*]{3,}$", line):
            blocks.append({"type": "divider"})
            i += 1
            continue

        # Markdown table -> two_column (2 cols) / comparison_table / data_grid
        if line.startswith("|") and line.endswith("|") and i + 1 < n and re.match(r"^\|[\s:|\-]+\|$", raw_lines[i + 1].strip()):
            headers = [c.strip() for c in line.strip("|").split("|")]
            i += 2
            rows: list[list[str]] = []
            while i < n and raw_lines[i].strip().startswith("|") and raw_lines[i].strip().endswith("|"):
                rows.append([c.strip() for c in raw_lines[i].strip().strip("|").split("|")])
                i += 1
            if len(headers) == 2 and rows:
                blocks.append({"type": "two_column", "headers": headers, "rows": rows})
            elif len(headers) >= 3 and rows:
                if _is_comparison_table(headers, rows):
                    blocks.append({"type": "comparison_table", "headers": headers, "rows": rows})
                else:
                    blocks.append({"type": "data_grid", "headers": headers, "rows": rows})
            else:
                blocks.append({"type": "paragraph", "text": " | ".join(headers)})
            continue

        # Explicit tagged blocks: 【导语】/导语：, 【要点】/要点：, 【金句】/金句：, 【结论】/结论：
        m_tag = re.match(r"^(?:【(导语|摘要|引言|要点|核心要点|提示|金句|结论|总结|判断)】[:：]?|(导语|摘要|引言|要点|核心要点|提示|金句|结论|总结|判断)[:：])\s*(.*)$", line)
        if m_tag:
            tag = m_tag.group(1) or m_tag.group(2)
            rest = (m_tag.group(3) or "").strip()
            collected = [rest] if rest else []
            i += 1
            while i < n and raw_lines[i].strip() and not re.match(r"^(?:#{1,3}\s|【|---|[-*•]\s|\d+[\.、]\s)", raw_lines[i].strip()):
                collected.append(raw_lines[i].strip())
                i += 1
            joined = " ".join(collected).strip()
            if tag in ("导语", "摘要", "引言"):
                blocks.append({"type": "intro_card", "text": joined})
            elif tag == "金句":
                blocks.append({"type": "centered_quote", "text": joined})
            elif tag in ("结论", "总结", "判断"):
                blocks.append({"type": "verdict_card", "text": joined})
            else:
                blocks.append({"type": "info_box", "title": tag, "items": collected or [joined]})
            continue

        # Headings: ### -> subheading, ## / # / 一、 -> section_heading
        if line.startswith("### "):
            blocks.append({"type": "subheading", "text": line[4:].strip()})
            i += 1
            continue
        if line.startswith("## "):
            blocks.append({"type": "section_heading", "text": line[3:].strip()})
            i += 1
            continue
        if line.startswith("# "):
            blocks.append({"type": "section_heading", "text": line[2:].strip()})
            i += 1
            continue
        if re.match(r"^(?:[一二三四五六七八九十]+[、.．]|0?[1-9][、.．]\s*[^\d])", line) and len(line) <= 32 and not re.match(r"^\d+[\.、]\s+", line):
            clean_h = re.sub(r"^(?:[一二三四五六七八九十]+|0?[1-9])[、.．]\s*", "", line).strip()
            blocks.append({"type": "section_heading", "text": clean_h or line})
            i += 1
            continue

        # Steps card: consecutive 第X步 / Step X
        if re.match(r"^(?:第[一二三四五六七八九十\d]+步|Step\s*\d+)[:：]?\s*", line, flags=re.IGNORECASE):
            steps: list[tuple[str, str]] = []
            while i < n:
                cur = raw_lines[i].strip()
                ms = re.match(r"^(第[一二三四五六七八九十\d]+步|Step\s*\d+)[:：]?\s*(.*)$", cur, flags=re.IGNORECASE)
                if not ms:
                    break
                steps.append((ms.group(1), ms.group(2).strip()))
                i += 1
            if len(steps) >= 2:
                blocks.append({"type": "steps_card", "steps": steps})
            else:
                blocks.append({"type": "section_heading", "text": f"{steps[0][0]} {steps[0][1]}".strip()})
            continue

        # Consecutive Chinese ordinal items: 第一，... / 第二，... / 第三，...
        if _CN_ORDINAL_ITEM_RE.match(line):
            ord_items: list[tuple[str, str]] = []
            j = i
            while j < n:
                cur = raw_lines[j].strip()
                if not cur:
                    j += 1
                    continue
                mo = _CN_ORDINAL_ITEM_RE.match(cur)
                if not mo:
                    break
                content = mo.group(2).strip()
                if "，" in content and len(content.split("，", 1)[0]) <= 16:
                    k, v = content.split("，", 1)
                    ord_items.append((k.strip(), v.strip()))
                elif "：" in content and len(content.split("：", 1)[0]) <= 16:
                    k, v = content.split("：", 1)
                    ord_items.append((k.strip(), v.strip()))
                else:
                    ord_items.append((content, ""))
                j += 1
            if len(ord_items) >= 2:
                blocks.append({"type": "numbered_list", "items": ord_items})
                i = j
                continue

        # Q&A block: Q:/问： followed by A:/答：
        mq = re.match(r"^(?:Q|问)\s*[:：]\s*(.+)$", line, flags=re.IGNORECASE)
        if mq and i + 1 < n:
            ma = re.match(r"^(?:A|答)\s*[:：]\s*(.+)$", raw_lines[i + 1].strip(), flags=re.IGNORECASE)
            if ma:
                blocks.append({"type": "qa_block", "question": mq.group(1).strip(), "answer": ma.group(1).strip()})
                i += 2
                continue

        # Blockquote > ...
        if line.startswith("> "):
            q_lines = []
            while i < n and raw_lines[i].strip().startswith("> "):
                q_lines.append(raw_lines[i].strip()[2:].strip())
                i += 1
            joined_q = " ".join(q_lines)
            if not blocks and len(joined_q) >= 24:
                blocks.append({"type": "intro_card", "text": joined_q})
            else:
                blocks.append({"type": "blockquote", "text": joined_q})
            continue

        # Numbered list: 1. ... / 2. ...
        if re.match(r"^\d+[\.、]\s+", line):
            items: list[tuple[str, str]] = []
            while i < n and re.match(r"^\d+[\.、]\s+", raw_lines[i].strip()):
                cur = re.sub(r"^\d+[\.、]\s+", "", raw_lines[i].strip())
                if "：" in cur and len(cur.split("：", 1)[0]) <= 18:
                    k, v = cur.split("：", 1)
                    items.append((k.strip(), v.strip()))
                else:
                    items.append((cur, ""))
                i += 1
            blocks.append({"type": "numbered_list", "items": items})
            continue

        # Bullet list: - / * / •
        if re.match(r"^[-*•·]\s+", line):
            b_items: list[str] = []
            while i < n and re.match(r"^[-*•·]\s+", raw_lines[i].strip()):
                b_items.append(re.sub(r"^[-*•·]\s+", "", raw_lines[i].strip()))
                i += 1
            blocks.append({"type": "bullet_list", "items": b_items})
            continue

        # Structured key: value info_grid (2+ consecutive short-label lines)
        mkv = re.match(r"^([^：:]{2,10})[:：]\s*(.{4,})$", line)
        if mkv and not line.startswith(("http://", "https://")) and not _DISCLAIMER_RE.search(line):
            kv_rows: list[tuple[str, str]] = []
            j = i
            while j < n:
                cur = raw_lines[j].strip()
                m2 = re.match(r"^([^：:]{2,10})[:：]\s*(.{2,})$", cur)
                if not m2 or cur.startswith(("http://", "https://")) or _DISCLAIMER_RE.search(cur):
                    break
                kv_rows.append((m2.group(1).strip(), m2.group(2).strip()))
                j += 1
            if len(kv_rows) >= 2:
                blocks.append({"type": "info_grid", "rows": kv_rows})
                i = j
                continue

        # Trailing insurance compliance / disclaimer line -> footnote card
        remaining_nonempty = [l.strip() for l in raw_lines[i + 1:] if l.strip()]
        if not remaining_nonempty and len(line) <= 120 and _DISCLAIMER_RE.search(line):
            trailing_disclaimers.append(line)
            i += 1
            continue

        # Natural Chinese plain-prose structure detection (only when copy lacks explicit Markdown headings)
        if not has_explicit_headings and blocks:
            m_cue = _PLAIN_SECTION_CUES_RE.match(line)
            if m_cue:
                cue_head = m_cue.group(1).strip()
                cue_punct = m_cue.group(2)
                cue_rest = m_cue.group(3).strip()
                if cue_head in ("价格上", "保费上") and cue_rest:
                    blocks.append({"type": "info_box", "title": "价格与投保条件核对", "items": [f"{cue_head}{cue_punct}{cue_rest}"]})
                    i += 1
                    continue
                if cue_head.startswith("两款") and cue_rest:
                    blocks.append({"type": "accent_paragraph", "text": line})
                    i += 1
                    continue
                if cue_punct in ("。", "！", "？", "："):
                    blocks.append({"type": "section_heading", "text": cue_head})
                    if cue_rest:
                        blocks.append({"type": "paragraph", "text": cue_rest})
                    i += 1
                    continue
            if line.startswith(("所以它", "所以，", "总结来说", "一句话总结")) and len(line) <= 72:
                blocks.append({"type": "blockquote", "text": line})
                i += 1
                continue

        # Default paragraph
        blocks.append({"type": "paragraph", "text": line})
        i += 1

    # Auto-promote first short lead paragraph to intro_card if no intro_card exists and article is multi-block
    if blocks and len(blocks) >= 4 and blocks[0]["type"] == "paragraph" and not any(b["type"] == "intro_card" for b in blocks):
        if 20 <= len(blocks[0]["text"]) <= 160:
            blocks[0] = {"type": "intro_card", "text": blocks[0]["text"]}

    # Append unified footnotes / compliance disclaimer card at the bottom
    if footnote_defs or trailing_disclaimers:
        blocks.append({
            "type": "footnotes_card",
            "footnotes": [(footnote_map[fid], txt) for fid, txt in footnote_defs],
            "notes": trailing_disclaimers,
        })

    return blocks, footnote_map


def _apply_skeleton_cadence(blocks: list[dict[str, Any]], skeleton: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Map user's parsed draft blocks to echo a reference article's structural cadence."""
    if not blocks or not skeleton:
        return blocks
    skel_types = [str(s.get("type") or "") for s in skeleton if isinstance(s, dict)]
    if not skel_types:
        return blocks

    out = [dict(b) for b in blocks]
    # Collect accent/rhythm slots from skeleton (excluding basic paragraph/heading/image)
    rhythm_accents = [
        t for t in skel_types
        if t in ("blockquote", "accent_paragraph", "centered_quote", "info_box")
    ]
    wants_verdict = "verdict_card" in skel_types or (len(skel_types) >= 4 and skel_types[-1] in ("intro_card", "centered_quote"))
    wants_dividers = "divider" in skel_types

    # Promote selected mid-article short paragraphs into the reference article's signature rhythm components
    para_indices = [idx for idx, b in enumerate(out) if b["type"] == "paragraph" and 16 <= len(b.get("text", "")) <= 140]
    if rhythm_accents and para_indices:
        stride = max(2, len(para_indices) // min(len(rhythm_accents), 4))
        used_accent = 0
        for p_pos in range(stride - 1, len(para_indices), stride):
            if used_accent >= len(rhythm_accents) or used_accent >= 4:
                break
            b_idx = para_indices[p_pos]
            if b_idx == len(out) - 1 and wants_verdict:
                continue
            target_t = rhythm_accents[used_accent]
            txt = out[b_idx]["text"]
            if target_t == "info_box":
                out[b_idx] = {"type": "info_box", "title": "关键要点", "items": [txt]}
            else:
                out[b_idx] = {"type": target_t, "text": txt}
            used_accent += 1

    # Promote final summary paragraph to verdict_card if skeleton closes with a dark card
    if wants_verdict and len(out) >= 3 and out[-1]["type"] == "paragraph" and 15 <= len(out[-1].get("text", "")) <= 220:
        out[-1] = {"type": "verdict_card", "text": out[-1]["text"]}

    # Insert dividers before section headings (except first) if reference uses dividers
    if wants_dividers:
        with_div: list[dict[str, Any]] = []
        seen_heading = False
        for b in out:
            if b["type"] == "section_heading":
                if seen_heading and (not with_div or with_div[-1]["type"] != "divider"):
                    with_div.append({"type": "divider"})
                seen_heading = True
            with_div.append(b)
        out = with_div

    return out


def _render_block_html(
    block: dict[str, Any],
    pal: dict[str, str],
    *,
    section_num: int,
    is_first: bool,
    is_last: bool,
    footnote_map: dict[str, int] | None = None,
) -> str:
    btype = block["type"]

    if btype == "section_heading":
        txt = _render_inline_rich(block["text"], pal, footnote_map)
        return (
            '<section style="margin:34px 0 18px 0;box-sizing:border-box;">'
            '<section style="display:table;width:100%;box-sizing:border-box;">'
            '<section style="display:table-cell;width:38px;vertical-align:middle;">'
            f'<span style="display:inline-block;width:28px;height:28px;background-color:{pal["primary"]};'
            f'color:{pal["text_dark_bg"]};text-align:center;line-height:28px;font-weight:700;border-radius:4px;font-size:14px;">{section_num}</span>'
            "</section>"
            '<section style="display:table-cell;padding-left:10px;vertical-align:middle;">'
            f'<h2 style="font-size:18px;color:{pal["text_main"]};margin:0;font-weight:700;line-height:1.4;">{txt}</h2>'
            "</section>"
            "</section>"
            f'<section style="height:2px;background:linear-gradient(to right,{pal["accent"]} 0%,{pal["divider"]} 65%,transparent 100%);margin-top:10px;"></section>'
            "</section>"
        )

    if btype == "subheading":
        txt = _render_inline_rich(block["text"], pal, footnote_map)
        return (
            f'<section style="margin:24px 0 14px 0;border-left:4px solid {pal["accent"]};padding-left:12px;box-sizing:border-box;">'
            f'<h3 style="font-size:16px;color:{pal["primary"]};margin:0;font-weight:700;line-height:1.45;">{txt}</h3>'
            "</section>"
        )

    if btype == "intro_card":
        margin = "0 0 24px 0" if is_first else "24px 0"
        txt = _render_inline_on_dark(block["text"], pal, footnote_map)
        return (
            f'<section style="background-color:{pal["quote_bg"]};padding:20px 18px;margin:{margin};border-radius:6px;box-sizing:border-box;">'
            f'<p style="font-size:15px;color:{pal["text_dark_bg"]};line-height:1.85;margin:0;letter-spacing:0.3px;">{txt}</p>'
            "</section>"
        )

    if btype == "verdict_card":
        margin = "28px 0 0 0" if is_last else "24px 0"
        txt = _render_inline_on_dark(block["text"], pal, footnote_map)
        return (
            f'<section style="background-color:{pal["quote_bg"]};padding:20px 18px;margin:{margin};border-radius:6px;box-sizing:border-box;">'
            f'<p style="font-size:15px;color:{pal["text_dark_bg"]};line-height:1.85;margin:0;letter-spacing:0.4px;">{txt}</p>'
            "</section>"
        )

    if btype == "blockquote":
        txt = _render_inline_rich(block["text"], pal, footnote_map)
        return (
            f'<section style="background-color:{pal["highlight_bg"]};border-left:4px solid {pal["accent"]};'
            f'padding:14px 16px;margin:20px 0;border-radius:0 6px 6px 0;box-sizing:border-box;">'
            f'<p style="font-size:14.5px;color:{pal["text_main"]};line-height:1.8;margin:0;">{txt}</p>'
            "</section>"
        )

    if btype == "accent_paragraph":
        txt = _render_inline_rich(block["text"], pal, footnote_map)
        return (
            f'<p style="font-size:14.5px;color:{pal["text_main"]};line-height:1.8;margin:16px 0;'
            f'padding-left:14px;border-left:3px solid {pal["accent"]};box-sizing:border-box;">{txt}</p>'
        )

    if btype == "centered_quote":
        txt = _render_inline_on_dark(block["text"], pal, footnote_map)
        return (
            f'<section style="background-color:{pal["primary"]};padding:22px 18px;margin:28px 0;border-radius:6px;text-align:center;box-sizing:border-box;">'
            f'<p style="font-size:16px;color:{pal["text_dark_bg"]};line-height:1.75;margin:0;letter-spacing:0.8px;"><strong>{txt}</strong></p>'
            "</section>"
        )

    if btype == "info_box":
        title_txt = html.escape(block.get("title") or "核心要点")
        items_html = "".join(
            f'<p style="font-size:14px;color:{pal["text_main"]};line-height:1.8;margin:0 0 8px 0;">{_render_inline_rich(it, pal, footnote_map)}</p>'
            for it in (block.get("items") or [])
        )
        return (
            f'<section style="background-color:{pal["card_bg"]};padding:18px;margin:24px 0;border:1px solid {pal["divider"]};border-radius:6px;box-sizing:border-box;">'
            f'<p style="font-size:15px;color:{pal["primary"]};margin:0 0 10px 0;"><strong>{title_txt}</strong></p>'
            f"{items_html}"
            "</section>"
        )

    if btype == "comparison_table":
        headers = block.get("headers") or []
        rows = block.get("rows") or []
        col_count = max(len(headers), max((len(r) for r in rows), default=0))
        th_cells = "".join(
            f'<th style="padding:10px 8px;text-align:left;font-size:13px;font-weight:700;color:{pal["text_dark_bg"]};'
            f'background-color:{pal["primary"]};border-bottom:1px solid {pal["divider"]};line-height:1.45;">'
            f'{_render_inline_on_dark(headers[c] if c < len(headers) else "", pal, footnote_map)}</th>'
            for c in range(col_count)
        )
        tr_rows = []
        for r_idx, row in enumerate(rows):
            row_bg = pal["bg_main"] if r_idx % 2 == 0 else pal["card_bg"]
            td_cells = []
            for c in range(col_count):
                val = row[c] if c < len(row) else ""
                is_dim = c == 0
                cell_style = (
                    f'padding:9px 8px;font-size:13px;line-height:1.6;vertical-align:top;'
                    f'background-color:{row_bg};border-top:1px solid {pal["divider"]};'
                    + (f'color:{pal["primary"]};font-weight:700;width:24%;' if is_dim else f'color:{pal["text_main"]};')
                )
                td_cells.append(f'<td style="{cell_style}">{_render_inline_rich(val, pal, footnote_map)}</td>')
            tr_rows.append(f'<tr>{"".join(td_cells)}</tr>')
        return (
            f'<section style="margin:22px 0;border:1px solid {pal["divider"]};border-radius:8px;overflow:hidden;box-sizing:border-box;">'
            f'<table style="width:100%;border-collapse:collapse;table-layout:fixed;margin:0;">'
            f'<thead><tr>{th_cells}</tr></thead>'
            f'<tbody>{"".join(tr_rows)}</tbody>'
            "</table>"
            "</section>"
        )

    if btype == "footnotes_card":
        fn_items = block.get("footnotes") or []
        notes = block.get("notes") or []
        parts = []
        if fn_items:
            parts.append(
                f'<p style="font-size:12.5px;color:{pal["accent"]};font-weight:700;margin:0 0 8px 0;letter-spacing:0.4px;">参考说明与条款注脚</p>'
            )
            for num, fn_txt in fn_items:
                parts.append(
                    f'<p style="font-size:12.5px;color:{pal["text_main"]};opacity:0.82;line-height:1.65;margin:0 0 6px 0;">'
                    f'<span style="color:{pal["primary"]};font-weight:700;">[{num}]</span> {_render_inline_rich(fn_txt, pal)}</p>'
                )
        for note in notes:
            parts.append(
                f'<p style="font-size:12.5px;color:{pal["text_main"]};opacity:0.78;line-height:1.7;margin:0;">{_render_inline_rich(note, pal)}</p>'
            )
        return (
            f'<section style="margin:26px 0 0 0;padding:14px 16px;background-color:{pal["card_bg"]};'
            f'border-top:2px solid {pal["divider"]};border-radius:6px;box-sizing:border-box;">'
            f'{"".join(parts)}'
            "</section>"
        )

    if btype == "two_column":
        headers = block.get("headers") or ["对比 A", "对比 B"]
        rows = block.get("rows") or []
        left_body = "<br/>".join(_render_inline_rich(r[0], pal, footnote_map) for r in rows if len(r) > 0)
        right_body = "<br/>".join(_render_inline_rich(r[1], pal, footnote_map) for r in rows if len(r) > 1)
        return (
            '<section style="display:table;width:100%;border-spacing:8px;margin:24px 0;box-sizing:border-box;">'
            f'<section style="display:table-cell;width:48%;background-color:{pal["card_bg"]};padding:14px;border-left:4px solid {pal["primary"]};vertical-align:top;border-radius:0 6px 6px 0;box-sizing:border-box;">'
            f'<p style="font-size:13.5px;color:{pal["primary"]};margin:0 0 8px 0;"><strong>{html.escape(headers[0])}</strong></p>'
            f'<p style="font-size:13.5px;color:{pal["text_main"]};line-height:1.75;margin:0;">{left_body}</p>'
            "</section>"
            f'<section style="display:table-cell;width:48%;background-color:{pal["card_bg"]};padding:14px;border-left:4px solid {pal["accent"]};vertical-align:top;border-radius:0 6px 6px 0;box-sizing:border-box;">'
            f'<p style="font-size:13.5px;color:{pal["accent"]};margin:0 0 8px 0;"><strong>{html.escape(headers[1])}</strong></p>'
            f'<p style="font-size:13.5px;color:{pal["text_main"]};line-height:1.75;margin:0;">{right_body}</p>'
            "</section>"
            "</section>"
        )

    if btype == "data_grid":
        headers = block.get("headers") or []
        rows = block.get("rows") or []
        cells = []
        for idx, h_lbl in enumerate(headers[:4]):
            val = rows[0][idx] if rows and idx < len(rows[0]) else ""
            sub = "<br/>".join(html.escape(r[idx]) for r in rows[1:3] if idx < len(r))
            cells.append(
                f'<section style="display:table-cell;background-color:{pal["bg_main"]};border:1px solid {pal["divider"]};border-radius:8px;padding:12px 8px;text-align:center;vertical-align:top;box-sizing:border-box;">'
                f'<p style="font-size:12.5px;color:{pal["accent"]};margin:0 0 4px 0;">{html.escape(h_lbl)}</p>'
                f'<p style="font-size:16px;color:{pal["primary"]};font-weight:700;margin:0 0 4px 0;">{html.escape(val)}</p>'
                + (f'<p style="font-size:12px;color:{pal["text_main"]};opacity:0.78;line-height:1.45;margin:0;">{sub}</p>' if sub else "")
                + "</section>"
            )
        return (
            '<section style="display:table;width:100%;table-layout:fixed;border-spacing:6px;margin:20px 0;box-sizing:border-box;">'
            f'<section style="display:table-row;">{"".join(cells)}</section>'
            "</section>"
        )

    if btype == "steps_card":
        steps = block.get("steps") or []
        parts = []
        for idx, (label, desc) in enumerate(steps):
            border_css = f"margin-bottom:14px;padding-bottom:14px;border-bottom:1px solid {pal['divider']};" if idx < len(steps) - 1 else ""
            parts.append(
                f'<section style="{border_css}">'
                f'<p style="font-size:12.5px;color:{pal["text_dark_bg"]};background-color:{pal["primary"]};display:inline-block;padding:2px 10px;margin:0 0 8px 0;border-radius:3px;font-weight:600;">{html.escape(label)}</p>'
                f'<p style="font-size:14px;color:{pal["text_main"]};line-height:1.8;margin:0;">{_render_inline_rich(desc, pal, footnote_map)}</p>'
                "</section>"
            )
        return (
            f'<section style="background-color:{pal["card_bg"]};border:1px solid {pal["divider"]};padding:18px;margin:24px 0;border-radius:6px;box-sizing:border-box;">'
            f"{''.join(parts)}"
            "</section>"
        )

    if btype == "numbered_list":
        items = block.get("items") or []
        parts = []
        for idx, (head, desc) in enumerate(items, start=1):
            parts.append(
                f'<p style="font-size:14.5px;color:{pal["text_main"]};line-height:1.8;margin:0 0 {6 if desc else 10}px 0;">'
                f'<span style="color:{pal["primary"]};font-weight:700;">{idx}.</span> '
                + (f'<strong style="color:{pal["text_main"]};font-weight:600;">{_render_inline_rich(head, pal, footnote_map)}</strong>' if desc else _render_inline_rich(head, pal, footnote_map))
                + "</p>"
            )
            if desc:
                parts.append(
                    f'<p style="font-size:14px;color:{pal["text_main"]};line-height:1.75;margin:0 0 12px 0;padding-left:18px;">{_render_inline_rich(desc, pal, footnote_map)}</p>'
                )
        return (
            f'<section style="background-color:{pal["card_bg"]};padding:16px 18px;border-radius:6px;margin:20px 0;box-sizing:border-box;">'
            f"{''.join(parts)}"
            "</section>"
        )

    if btype == "bullet_list":
        items = block.get("items") or []
        parts = [
            f'<p style="font-size:14.5px;color:{pal["text_main"]};line-height:1.8;margin:0 0 10px 0;padding-left:6px;">'
            f'<span style="display:inline-block;width:7px;height:7px;border:2px solid {pal["primary"]};border-radius:50%;margin-right:8px;vertical-align:middle;"></span>'
            f"{_render_inline_rich(it, pal, footnote_map)}</p>"
            for it in items
        ]
        return f'<section style="margin:16px 0;box-sizing:border-box;">{"".join(parts)}</section>'

    if btype == "info_grid":
        rows = block.get("rows") or []
        parts = [
            '<section style="display:table;width:100%;margin:0 0 9px 0;">'
            f'<section style="display:table-cell;width:96px;font-size:13.5px;color:{pal["accent"]};font-weight:600;vertical-align:top;padding-top:2px;">{html.escape(k)}</section>'
            f'<section style="display:table-cell;font-size:14px;color:{pal["text_main"]};line-height:1.75;vertical-align:top;">{_render_inline_rich(v, pal, footnote_map)}</section>'
            "</section>"
            for k, v in rows
        ]
        return (
            f'<section style="background-color:{pal["card_bg"]};padding:14px 16px;border-radius:6px;margin:18px 0;box-sizing:border-box;">'
            f"{''.join(parts)}"
            "</section>"
        )

    if btype == "qa_block":
        return (
            f'<section style="background-color:{pal["card_bg"]};padding:16px 18px;margin:18px 0;border-radius:6px;border-left:3px solid {pal["primary"]};box-sizing:border-box;">'
            f'<p style="font-size:15px;color:{pal["primary"]};font-weight:700;line-height:1.7;margin:0 0 8px 0;">Q：{html.escape(block["question"])}</p>'
            f'<p style="font-size:14.5px;color:{pal["text_main"]};line-height:1.8;margin:0;">{_render_inline_rich(block["answer"], pal, footnote_map)}</p>'
            "</section>"
        )

    if btype == "divider":
        return f'<section style="border-top:2px dashed {pal["divider"]};margin:26px 0;"></section>'

    # Default paragraph
    txt = _render_inline_rich(block.get("text", ""), pal, footnote_map)
    return f'<p style="font-size:15px;color:{pal["text_main"]};line-height:1.85;margin:0 0 18px 0;letter-spacing:0.3px;">{txt}</p>'


_TENCENT_VID_RE = re.compile(r'^[A-Za-z0-9_-]{6,32}$')
_TENCENT_URL_VID_RE = re.compile(r'(?:[?&]vid=|/page/|/cover/[^/]+/)([A-Za-z0-9_-]{6,32})(?:\.html|[&#]|$)')


def extract_tencent_vid(raw: str) -> str:
    s = (raw or '').strip()
    if not s:
        return ''
    if _TENCENT_VID_RE.match(s):
        return s
    m = _TENCENT_URL_VID_RE.search(s)
    return m.group(1) if m else ''


def sanitize_orchestration_blocks(raw_blocks: Any) -> list[dict[str, Any]]:
    """Validate & normalize WeChat content orchestration blocks (image / video / mplink / miniprogram)."""
    if not isinstance(raw_blocks, list):
        return []
    out: list[dict[str, Any]] = []
    valid_positions = {'after_intro', 'middle', 'end'}
    for idx, item in enumerate(raw_blocks[:30]):
        if not isinstance(item, dict):
            continue
        btype = str(item.get('type') or '').strip().lower()
        pos = str(item.get('position') or 'middle').strip()
        if pos not in valid_positions and not re.match(r'^after_section:[1-9]\d?$', pos):
            pos = 'middle'
        bid = str(item.get('id') or f'blk-{idx + 1}')[:48]
        if btype == 'image':
            asset_id = str(item.get('asset_id') or '').strip()[:64]
            url = str(item.get('url') or '').strip()[:1000]
            if not asset_id and not url.startswith(('http://', 'https://', '/api/')):
                continue
            out.append({
                'id': bid,
                'type': 'image',
                'asset_id': asset_id,
                'url': url,
                'filename': str(item.get('filename') or '')[:120],
                'caption': str(item.get('caption') or '').strip()[:120],
                'position': pos,
            })
        elif btype == 'video':
            source = str(item.get('source') or 'tencent').strip().lower()
            if source not in ('tencent', 'asset'):
                source = 'tencent'
            vid = extract_tencent_vid(str(item.get('vid') or '')) if source == 'tencent' else ''
            asset_id = str(item.get('asset_id') or '').strip()[:64] if source == 'asset' else ''
            if source == 'tencent' and not vid:
                continue
            if source == 'asset' and not asset_id and not item.get('video_media_id'):
                continue
            out.append({
                'id': bid,
                'type': 'video',
                'source': source,
                'vid': vid,
                'asset_id': asset_id,
                'video_media_id': str(item.get('video_media_id') or '').strip()[:128],
                'title': str(item.get('title') or '').strip()[:80],
                'position': pos,
            })
        elif btype == 'mplink':
            url = str(item.get('url') or '').strip()[:800]
            if not url.startswith(('https://mp.weixin.qq.com/s/', 'http://mp.weixin.qq.com/s/')):
                continue
            title = str(item.get('title') or '').strip()[:100] or '往期精选文章'
            out.append({
                'id': bid,
                'type': 'mplink',
                'url': url,
                'title': title,
                'summary': str(item.get('summary') or '').strip()[:140],
                'position': pos,
            })
        elif btype == 'miniprogram':
            app_id = str(item.get('app_id') or '').strip()[:64]
            if not app_id.startswith('wx') or len(app_id) < 8:
                continue
            mode = str(item.get('mode') or 'text').strip().lower()
            if mode not in ('card', 'text'):
                mode = 'text'
            out.append({
                'id': bid,
                'type': 'miniprogram',
                'app_id': app_id,
                'nickname': str(item.get('nickname') or app_id).strip()[:60],
                'path': str(item.get('path') or 'pages/index/index').strip()[:200],
                'title': str(item.get('title') or '').strip()[:80] or '点击进入小程序',
                'mode': mode,
                'asset_id': str(item.get('asset_id') or '').strip()[:64],
                'image_url': str(item.get('image_url') or '').strip()[:1000],
                'position': pos,
            })
        elif btype == 'myth_fact':
            myth = str(item.get('myth') or '').strip()[:240]
            fact = str(item.get('fact') or '').strip()[:360]
            if not myth and not fact:
                continue
            out.append({
                'id': bid,
                'type': 'myth_fact',
                'title': str(item.get('title') or '常见误区 vs 条款真相').strip()[:60],
                'myth': myth or '很多人以为只要确诊就能全额报销',
                'fact': fact or '需逐项核对约定保障范围、比例限制与特药清单',
                'position': pos,
            })
        elif btype == 'verdict':
            conclusion = str(item.get('conclusion') or '').strip()[:260]
            if not conclusion:
                continue
            out.append({
                'id': bid,
                'type': 'verdict',
                'badge': str(item.get('badge') or '一句话结论').strip()[:24],
                'conclusion': conclusion,
                'detail': str(item.get('detail') or '').strip()[:280],
                'position': pos,
            })
        elif btype == 'checklist':
            raw_items = item.get('items')
            if isinstance(raw_items, str):
                items_list = [ln.strip(' -•·\t') for ln in raw_items.splitlines() if ln.strip(' -•·\t')]
            elif isinstance(raw_items, list):
                items_list = [str(x or '').strip()[:140] for x in raw_items if str(x or '').strip()]
            else:
                items_list = []
            items_list = items_list[:10]
            if not items_list:
                continue
            out.append({
                'id': bid,
                'type': 'checklist',
                'title': str(item.get('title') or '行动核对清单').strip()[:60],
                'items': items_list,
                'position': pos,
            })
        elif btype == 'faq':
            raw_qa = item.get('qa_items')
            qa_clean: list[dict[str, str]] = []
            if isinstance(raw_qa, list):
                for entry in raw_qa[:6]:
                    if not isinstance(entry, dict):
                        continue
                    q = str(entry.get('q') or '').strip()[:140]
                    a = str(entry.get('a') or '').strip()[:300]
                    if q or a:
                        qa_clean.append({'q': q or '常见问题', 'a': a})
            if not qa_clean:
                continue
            out.append({
                'id': bid,
                'type': 'faq',
                'title': str(item.get('title') or '高频疑问快答').strip()[:60],
                'qa_items': qa_clean,
                'position': pos,
            })
        elif btype == 'swipe_gallery':
            raw_aids = item.get('asset_ids')
            asset_ids = [
                str(x).strip()[:64]
                for x in (raw_aids if isinstance(raw_aids, list) else [])
                if str(x or '').strip()
            ][:8]
            raw_urls = item.get('urls')
            urls_list = [
                str(x).strip()[:1000]
                for x in (raw_urls if isinstance(raw_urls, list) else [])
                if str(x or '').strip().startswith(('http://', 'https://', '/api/'))
            ][:8]
            if not asset_ids and not urls_list:
                continue
            out.append({
                'id': bid,
                'type': 'swipe_gallery',
                'title': str(item.get('title') or '左右滑动查看对比图集').strip()[:60],
                'asset_ids': asset_ids,
                'urls': urls_list,
                'caption': str(item.get('caption') or '').strip()[:120],
                'position': pos,
            })
    return out


def _render_orchestration_block_html(
    blk: dict[str, Any],
    pal: dict[str, str],
    *,
    preview_mode: bool = False,
) -> tuple[str, str | None]:
    btype = blk.get('type')
    if btype == 'image':
        u = str(blk.get('url') or '').strip()
        if not u or not u.startswith(('http://', 'https://', '/api/')):
            return '', None
        safe_u = html.escape(u, quote=True)
        caption = str(blk.get('caption') or '').strip()
        cap_html = (
            f'<p style="font-size:12px;color:#6b7280;text-align:center;margin:6px 0 0 0;line-height:1.5;">{html.escape(caption)}</p>'
            if caption
            else ''
        )
        return (
            '<section style="margin:22px 0;text-align:center;">'
            f'<img src="{safe_u}" style="max-width:100%;height:auto;border-radius:8px;display:block;margin:0 auto;" />'
            f'{cap_html}</section>'
        ), 'image'

    if btype == 'video':
        source = blk.get('source') or 'tencent'
        title = html.escape(str(blk.get('title') or '精选讲解视频'))
        if source == 'tencent' and blk.get('vid'):
            safe_vid = html.escape(str(blk['vid']), quote=True)
            if preview_mode:
                return (
                    f'<section style="margin:20px 0;padding:16px;border-radius:10px;background-color:{pal["card_bg"]};'
                    f'border:1px solid {pal["divider"]};text-align:center;">'
                    f'<p style="margin:0 0 6px 0;font-size:14px;font-weight:700;color:{pal["primary"]};">▶ 腾讯视频：{title}</p>'
                    f'<p style="margin:0;font-size:12px;color:#6b7280;">VID：{safe_vid} · 推送公众号草稿箱时自动写入合规 video_iframe</p>'
                    '</section>'
                ), 'video'
            return (
                '<p style="text-align:center;margin:20px 0;">'
                f'<iframe class="video_iframe" src="https://v.qq.com/txp/iframe/player.html?vid={safe_vid}" '
                'frameborder="0" allowfullscreen="true" style="width:100%;min-height:220px;border-radius:8px;"></iframe>'
                '</p>'
            ), 'video'
        if source == 'asset':
            mid = str(blk.get('video_media_id') or '').strip()
            if not preview_mode and mid:
                safe_mid = html.escape(mid, quote=True)
                return (
                    f'<p style="text-align:center;margin:20px 0;"><mpvideo data-media-id="{safe_mid}"></mpvideo></p>'
                ), 'video'
            return (
                f'<section style="margin:20px 0;padding:16px;border-radius:10px;background-color:{pal["card_bg"]};'
                f'border:1px solid {pal["divider"]};text-align:center;">'
                f'<p style="margin:0 0 6px 0;font-size:14px;font-weight:700;color:{pal["primary"]};">▶ 短视频素材：{title}</p>'
                '<p style="margin:0;font-size:12px;color:#6b7280;">推送公众号草稿箱时自动上传永久视频素材并嵌入 mpvideo</p>'
                '</section>'
            ), 'video'
        return '', None

    if btype == 'mplink':
        safe_url = html.escape(str(blk.get('url') or ''), quote=True)
        safe_title = html.escape(str(blk.get('title') or '往期精选文章'))
        summary = str(blk.get('summary') or '').strip()
        sum_html = (
            f'<p style="margin:4px 0 0 0;font-size:13px;color:#6b7280;line-height:1.6;">{html.escape(summary)}</p>'
            if summary
            else ''
        )
        return (
            f'<section style="margin:20px 0;padding:14px 16px;border-radius:8px;background-color:{pal["card_bg"]};'
            f'border-left:4px solid {pal["primary"]};">'
            f'<p style="margin:0 0 4px 0;font-size:12px;color:{pal["accent"]};font-weight:700;">延伸阅读</p>'
            f'<p style="margin:0;font-size:15px;line-height:1.6;">'
            f'<a href="{safe_url}" style="color:{pal["primary"]};font-weight:700;text-decoration:underline;">{safe_title}</a>'
            f'</p>{sum_html}</section>'
        ), 'mplink'

    if btype == 'miniprogram':
        aid = html.escape(str(blk.get('app_id') or ''), quote=True)
        path = html.escape(str(blk.get('path') or 'pages/index/index'), quote=True)
        nick = html.escape(str(blk.get('nickname') or aid), quote=True)
        title = html.escape(str(blk.get('title') or '点击进入小程序'), quote=True)
        img_url = str(blk.get('image_url') or '').strip()
        mode = blk.get('mode') or 'text'
        if preview_mode:
            img_preview = (
                f'<img src="{html.escape(img_url, quote=True)}" style="width:100%;max-height:160px;object-fit:cover;border-radius:6px;margin-bottom:8px;display:block;" />'
                if mode == 'card' and img_url.startswith(('http://', 'https://', '/api/'))
                else ''
            )
            return (
                f'<section style="margin:20px 0;padding:14px 16px;border-radius:10px;background-color:{pal["card_bg"]};'
                f'border:1px solid {pal["divider"]};">'
                f'{img_preview}'
                f'<p style="margin:0 0 4px 0;font-size:11px;color:{pal["accent"]};font-weight:700;">小程序{("卡片" if mode == "card" else "文字链")} · {nick}</p>'
                f'<p style="margin:0;font-size:15px;font-weight:700;color:{pal["primary"]};">{title} →</p>'
                f'<p style="margin:4px 0 0 0;font-size:11px;color:#6b7280;">路径：{path}</p>'
                '</section>'
            ), 'miniprogram'
        if mode == 'card' and img_url.startswith(('http://', 'https://')):
            safe_img = html.escape(img_url, quote=True)
            return (
                '<p style="margin:20px 0;">'
                f'<mp-miniprogram data-miniprogram-appid="{aid}" data-miniprogram-path="{path}" '
                f'data-miniprogram-nickname="{nick}" data-miniprogram-title="{title}" '
                f'data-miniprogram-imageurl="{safe_img}"></mp-miniprogram>'
                '</p>'
            ), 'miniprogram'
        return (
            f'<p style="margin:18px 0;padding:12px 14px;background-color:{pal["card_bg"]};border-radius:8px;border:1px solid {pal["divider"]};">'
            f'<a href="https://mp.weixin.qq.com" data-miniprogram-appid="{aid}" data-miniprogram-path="{path}" '
            f'data-miniprogram-nickname="{nick}" data-miniprogram-type="text" '
            f'style="color:{pal["primary"]};font-weight:700;text-decoration:none;">{title} →</a>'
            '</p>'
        ), 'miniprogram'

    if btype == 'myth_fact':
        title = html.escape(str(blk.get('title') or '常见误区 vs 条款真相'))
        myth = html.escape(str(blk.get('myth') or ''))
        fact = html.escape(str(blk.get('fact') or ''))
        return (
            f'<section style="margin:22px 0;border-radius:10px;border:1px solid {pal["divider"]};overflow:hidden;background-color:{pal["bg_main"]};">'
            f'<section style="padding:10px 14px;background-color:{pal["card_bg"]};border-bottom:1px solid {pal["divider"]};">'
            f'<p style="margin:0;font-size:13px;font-weight:700;color:{pal["primary"]};letter-spacing:0.5px;">{title}</p>'
            '</section>'
            '<section style="padding:12px 14px;background-color:#FEF2F2;border-bottom:1px dashed #FECACA;">'
            '<p style="margin:0 0 4px 0;font-size:12px;font-weight:700;color:#B91C1C;">✕ 常见误区</p>'
            f'<p style="margin:0;font-size:14px;line-height:1.7;color:#7F1D1D;">{myth}</p>'
            '</section>'
            '<section style="padding:12px 14px;background-color:#F0FDF4;">'
            '<p style="margin:0 0 4px 0;font-size:12px;font-weight:700;color:#15803D;">✓ 真实口径</p>'
            f'<p style="margin:0;font-size:14px;line-height:1.7;color:#14532D;">{fact}</p>'
            '</section>'
            '</section>'
        ), 'myth_fact'

    if btype == 'verdict':
        badge = html.escape(str(blk.get('badge') or '一句话结论'))
        conclusion = html.escape(str(blk.get('conclusion') or ''))
        detail = str(blk.get('detail') or '').strip()
        detail_html = (
            f'<p style="margin:8px 0 0 0;font-size:13px;line-height:1.7;color:{pal["text_dark_bg"]};opacity:0.88;">{html.escape(detail)}</p>'
            if detail
            else ''
        )
        return (
            f'<section style="margin:22px 0;padding:16px 18px;border-radius:10px;background-color:{pal["quote_bg"]};'
            f'border-left:4px solid {pal["primary"]};">'
            f'<p style="margin:0 0 8px 0;"><span style="display:inline-block;padding:2px 9px;border-radius:4px;'
            f'background-color:{pal["primary"]};color:#FFFFFF;font-size:11px;font-weight:700;letter-spacing:0.6px;">{badge}</span></p>'
            f'<p style="margin:0;font-size:16px;font-weight:700;line-height:1.65;color:{pal["text_dark_bg"]};">{conclusion}</p>'
            f'{detail_html}'
            '</section>'
        ), 'verdict'

    if btype == 'checklist':
        title = html.escape(str(blk.get('title') or '行动核对清单'))
        items_html = []
        for idx, it in enumerate(blk.get('items') or [], start=1):
            items_html.append(
                f'<section style="display:flex;align-items:flex-start;margin:{("0" if idx == 1 else "8px 0 0 0")};">'
                f'<span style="display:inline-block;min-width:20px;height:20px;line-height:20px;text-align:center;'
                f'border-radius:50%;background-color:{pal["primary"]};color:#FFFFFF;font-size:11px;font-weight:700;margin-right:9px;flex-shrink:0;">{idx}</span>'
                f'<p style="margin:0;font-size:14px;line-height:1.7;color:{pal["text_main"]};">{html.escape(str(it))}</p>'
                '</section>'
            )
        return (
            f'<section style="margin:22px 0;padding:15px 16px;border-radius:10px;background-color:{pal["card_bg"]};'
            f'border:1px solid {pal["divider"]};">'
            f'<p style="margin:0 0 10px 0;font-size:14px;font-weight:700;color:{pal["primary"]};">☑ {title}</p>'
            f'{"".join(items_html)}'
            '</section>'
        ), 'checklist'

    if btype == 'faq':
        title = html.escape(str(blk.get('title') or '高频疑问快答'))
        qa_rows = []
        for idx, pair in enumerate(blk.get('qa_items') or []):
            q = html.escape(str(pair.get('q') or ''))
            a = html.escape(str(pair.get('a') or ''))
            border_top = f'border-top:1px dashed {pal["divider"]};padding-top:10px;margin-top:10px;' if idx > 0 else ''
            qa_rows.append(
                f'<section style="{border_top}">'
                f'<p style="margin:0 0 4px 0;font-size:14px;font-weight:700;color:{pal["primary"]};">Q：{q}</p>'
                f'<p style="margin:0;font-size:14px;line-height:1.72;color:{pal["text_main"]};">A：{a}</p>'
                '</section>'
            )
        return (
            f'<section style="margin:22px 0;padding:15px 16px;border-radius:10px;background-color:{pal["card_bg"]};'
            f'border:1px solid {pal["divider"]};">'
            f'<p style="margin:0 0 10px 0;font-size:14px;font-weight:700;color:{pal["accent"]};">{title}</p>'
            f'{"".join(qa_rows)}'
            '</section>'
        ), 'faq'

    if btype == 'swipe_gallery':
        urls = [str(u).strip() for u in (blk.get('urls') or []) if str(u or '').strip().startswith(('http://', 'https://', '/api/'))]
        if not urls:
            return '', None
        title = html.escape(str(blk.get('title') or '左右滑动查看图集'))
        caption = str(blk.get('caption') or '').strip()
        slides = []
        for i, u in enumerate(urls, start=1):
            safe_u = html.escape(u, quote=True)
            slides.append(
                '<section style="display:inline-block;width:86%;vertical-align:top;margin-right:10px;white-space:normal;">'
                f'<img src="{safe_u}" style="width:100%;height:auto;border-radius:8px;display:block;border:1px solid {pal["divider"]};" />'
                f'<p style="margin:5px 0 0 0;font-size:11px;color:#6b7280;text-align:center;">{i} / {len(urls)}</p>'
                '</section>'
            )
        cap_html = (
            f'<p style="margin:8px 0 0 0;font-size:12px;color:#6b7280;text-align:center;">{html.escape(caption)}</p>'
            if caption
            else ''
        )
        return (
            f'<section style="margin:22px 0;padding:12px;border-radius:10px;background-color:{pal["card_bg"]};border:1px solid {pal["divider"]};">'
            f'<p style="margin:0 0 8px 0;font-size:13px;font-weight:700;color:{pal["primary"]};text-align:center;">{title}（← 左右滑动 {len(urls)} 张 →）</p>'
            f'<section style="overflow-x:auto;white-space:nowrap;-webkit-overflow-scrolling:touch;padding-bottom:4px;">{"".join(slides)}</section>'
            f'{cap_html}'
            '</section>'
        ), 'swipe_gallery'
    return '', None


def render_mofang_wechat_html(
    body: str,
    image_urls: list[str] | None = None,
    *,
    theme_id: str | None = None,
    custom_primary: str | None = None,
    custom_palette: dict[str, Any] | None = None,
    skeleton: list[dict[str, Any]] | None = None,
    baoyu_cjk_format: bool = True,
    blocks: list[dict[str, Any]] | None = None,
    preview_mode: bool = False,
) -> dict[str, Any]:
    """Render Markdown/plain WeChat copy into Mofang x Baoyu 20-component inline HTML with optional explicit media/interactive blocks."""
    theme, pal = resolve_palette(theme_id=theme_id, custom_primary=custom_primary, custom_palette=custom_palette)
    if baoyu_cjk_format:
        effective_body, format_stats = format_baoyu_cjk_text(body or "")
    else:
        effective_body = body or ""
        format_stats = {"spaces_added": 0, "punct_normalized": 0, "quotes_converted": 0, "bold_fixed": 0}
    parsed, footnote_map = _parse_markdown_blocks(effective_body)
    skeleton_applied = False
    if skeleton:
        parsed = _apply_skeleton_cadence(parsed, skeleton)
        skeleton_applied = True

    rendered: list[str] = []
    section_indices: list[int] = []
    components_used: list[str] = []
    sec_num = 0
    total = len(parsed)
    for idx, blk in enumerate(parsed):
        if blk["type"] == "section_heading":
            sec_num += 1
            section_indices.append(idx)
        if blk["type"] not in components_used:
            components_used.append(blk["type"])
        rendered.append(
            _render_block_html(
                blk,
                pal,
                section_num=max(1, sec_num),
                is_first=(idx == 0),
                is_last=(idx == total - 1),
                footnote_map=footnote_map,
            )
        )

    if not rendered:
        rendered.append(f'<p style="font-size:15px;color:{pal["text_main"]};margin:0;"></p>')

    clean_blocks = sanitize_orchestration_blocks(blocks)
    explicit_img_blocks = [b for b in clean_blocks if b.get('type') in ('image', 'swipe_gallery')]

    # Only run legacy uniform interleaving when user has NOT explicitly positioned image blocks
    urls = (
        []
        if explicit_img_blocks
        else [u for u in (image_urls or []) if isinstance(u, str) and (u.startswith(("http://", "https://", "/api/")))]
    )
    if urls:
        n_blocks = len(rendered)
        n_imgs = len(urls)
        step = max(1, n_blocks // (n_imgs + 1))
        merged: list[str] = []
        img_idx = 0
        for idx, blk_html in enumerate(rendered, start=1):
            merged.append(blk_html)
            if img_idx < n_imgs and idx % step == 0 and idx < n_blocks:
                safe_u = html.escape(urls[img_idx], quote=True)
                merged.append(
                    '<p style="text-align:center;margin:22px 0;">'
                    f'<img src="{safe_u}" style="max-width:100%;height:auto;border-radius:8px;display:block;margin:0 auto;" />'
                    "</p>"
                )
                img_idx += 1
        while img_idx < n_imgs:
            safe_u = html.escape(urls[img_idx], quote=True)
            merged.append(
                '<p style="text-align:center;margin:22px 0;">'
                f'<img src="{safe_u}" style="max-width:100%;height:auto;border-radius:8px;display:block;margin:0 auto;" />'
                "</p>"
            )
            img_idx += 1
        rendered = merged
        if "image" not in components_used:
            components_used.append("image")

    # Insert explicit orchestration blocks at exact requested slots
    if clean_blocks:
        slot_inserts: dict[int, list[str]] = {}
        tail_inserts: list[str] = []
        last_idx = max(0, len(rendered) - 1)
        mid_idx = max(0, (len(rendered) - 1) // 2)
        for blk in clean_blocks:
            snippet, comp_tag = _render_orchestration_block_html(blk, pal, preview_mode=preview_mode)
            if not snippet:
                continue
            if comp_tag and comp_tag not in components_used:
                components_used.append(comp_tag)
            pos = str(blk.get('position') or 'middle')
            if pos == 'after_intro':
                slot_inserts.setdefault(0, []).append(snippet)
            elif pos == 'middle':
                slot_inserts.setdefault(mid_idx, []).append(snippet)
            elif pos.startswith('after_section:'):
                try:
                    sec_n = int(pos.split(':', 1)[1])
                except ValueError:
                    sec_n = 1
                target_idx = section_indices[sec_n - 1] if 1 <= sec_n <= len(section_indices) else mid_idx
                target_idx = min(target_idx, last_idx)
                slot_inserts.setdefault(target_idx, []).append(snippet)
            else:
                tail_inserts.append(snippet)
        assembled: list[str] = []
        for idx, blk_html in enumerate(rendered):
            assembled.append(blk_html)
            if idx in slot_inserts:
                assembled.extend(slot_inserts[idx])
        assembled.extend(tail_inserts)
        rendered = assembled

    inner = "".join(rendered)
    outer_html = (
        f'<section style="background-color:{pal["bg_outer"]};padding:6px;border-radius:12px;box-sizing:border-box;'
        'font-family:-apple-system,BlinkMacSystemFont,\'PingFang SC\',\'Helvetica Neue\',sans-serif;">'
        f'<section style="background-color:{pal["bg_main"]};border-radius:10px;padding:22px 16px;max-width:780px;margin:0 auto;box-sizing:border-box;">'
        f"{inner}"
        "</section>"
        "</section>"
    )
    return {
        "html": outer_html,
        "theme_id": theme["id"],
        "theme_name": theme["name"],
        "palette": pal,
        "components_used": components_used,
        "component_labels": [COMPONENT_LABELS.get(c, c) for c in components_used],
        "block_count": len(parsed),
        "skeleton_applied": skeleton_applied,
        "baoyu_cjk_format": baoyu_cjk_format,
        "format_stats": format_stats,
        "formatted_body": effective_body,
    }


_EXT_URL_RE = re.compile(r'https?://[^\s\)\]>\"\'<>]+', re.IGNORECASE)


def inspect_wechat_readiness(
    *,
    title: str,
    body: str,
    article_type: str = "news",
    has_cover: bool = False,
    cover_is_local: bool = False,
    server_image_count: int = 0,
    local_image_count: int = 0,
    oversized_image_count: int = 0,
    blocks: list[dict[str, Any]] | None = None,
    layout_saved: bool = False,
) -> dict[str, Any]:
    """Deterministic pre-publish WeChat Official Account compliance inspection (inspired by md2wechat inspect)."""
    art_type = "newspic" if str(article_type or "").strip().lower() == "newspic" else "news"
    clean_title = (title or "").strip()
    clean_body = (body or "").strip()
    checks: list[dict[str, Any]] = []
    blockers: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    def _add(cid: str, label: str, status: str, detail: str, action: str = "") -> None:
        entry = {"id": cid, "label": label, "status": status, "detail": detail}
        if action:
            entry["action"] = action
        checks.append(entry)
        if status == "blocker":
            blockers.append(entry)
        elif status == "warning":
            warnings.append(entry)

    # 1. Title check (WeChat max 64 bytes / recommended <= 28 chars)
    title_bytes = len(clean_title.encode("utf-8"))
    if not clean_title:
        _add("title", "文章标题", "blocker", "标题为空，无法推送草稿箱", action="optimize_title")
    elif title_bytes > 64:
        _add("title", "文章标题", "warning", f"标题偏长（{len(clean_title)} 字 / {title_bytes} 字节），推送时会被微信截断，建议 ≤ 21 字", action="optimize_title")
    elif len(clean_title) > 28:
        _add("title", "文章标题", "warning", f"标题 {len(clean_title)} 字，手机端折叠较长，建议优化至 16～26 字", action="optimize_title")
    else:
        _add("title", "文章标题", "pass", f"标题 {len(clean_title)} 字，符合公众号展示规范")

    # 2. Cover / image readiness by article_type
    if art_type == "newspic":
        if local_image_count > 0:
            _add("newspic_local", "小绿书图集", "blocker", f"有 {local_image_count} 张本机路径图片，公众号接口仅支持服务端托管图片", action="open_media")
        if server_image_count == 0:
            _add("newspic_images", "小绿书图集", "blocker", "小绿书多图至少需要 1 张服务端配图（首图自动作封面）", action="open_media")
        elif server_image_count > 20:
            _add("newspic_images", "小绿书图集", "warning", f"已关联 {server_image_count} 张图，超出 20 张上限部分推送时将自动截断", action="open_media")
        else:
            _add("newspic_images", "小绿书图集", "pass", f"已就绪 {server_image_count} 张横滑图（首图自动作封面）")
        if len(clean_body) > 1000:
            _add("newspic_text", "纯文本配文", "warning", f"正文 {len(clean_body)} 字，小绿书纯文本上限 1000 字，推送时将自动截断")
    else:
        if cover_is_local:
            _add("cover", "头条封面", "blocker", "封面图为本机路径模式，公众号接口需上传至服务端托管", action="open_media")
        elif not has_cover and server_image_count == 0:
            _add("cover", "头条封面", "warning", "尚未关联公众号封面（2.35:1），推送草稿箱需要至少 1 张封面或配图", action="open_media")
        elif not has_cover:
            _add("cover", "头条封面", "pass", f"未单独上传封面，推送时将自动使用第 1 张配图并按 2.35:1 / 1:1 裁切")
        else:
            _add("cover", "头条封面", "pass", "已关联服务端封面，推送时自动按 2.35:1 与 1:1 精确裁切")
        if local_image_count > 0:
            _add("local_images", "正文插图", "blocker", f"检测到 {local_image_count} 张本机路径图片，请改用服务端上传或 AI/归藏配图", action="open_media")

    # 3. External non-WeChat links/images warning
    ext_urls = [
        u for u in _EXT_URL_RE.findall(clean_body)
        if not u.lower().startswith(("https://mp.weixin.qq.com/", "http://mp.weixin.qq.com/", "https://v.qq.com/", "http://v.qq.com/"))
    ]
    if ext_urls:
        _add("external_links", "外链合规提示", "warning", f"正文含 {len(ext_urls)} 处外部网址，微信草稿箱 API 会静默剥离非公众号域名链接")
    else:
        _add("external_links", "外链合规", "pass", "无会被微信剥离的外部链接")

    # 4. Large image auto-compress note
    if oversized_image_count > 0:
        _add("image_size", "图片体积", "pass", f"检测到 {oversized_image_count} 张大图（>950 KB），推送时将自动无损缩放压缩")

    # 5. Blocks & saved status
    blk_count = len(blocks or [])
    if layout_saved:
        _add("layout_saved", "排版方案", "pass", f"已保存排版方案（含 {blk_count} 个编排模块）")
    else:
        _add("layout_saved", "排版方案", "warning", "当前修改尚未保存到稿件，点击「保存排版方案」后推送即生效")

    ready = len(blockers) == 0
    if blockers:
        summary = f"发现 {len(blockers)} 项发布阻断项，请先处理后再推送草稿箱"
    elif warnings:
        summary = f"无阻断项 · 有 {len(warnings)} 项优化提醒"
    else:
        summary = "微信合规体检全部通过 · 可直接发送到发布任务"
    return {
        "ready": ready,
        "article_type": art_type,
        "summary": summary,
        "blockers": blockers,
        "warnings": warnings,
        "checks": checks,
    }


def suggest_wechat_titles_fallback(title: str, body: str, hook_level: int = 2) -> list[dict[str, Any]]:
    """Deterministic fallback WeChat title candidates when LLM is unavailable (3 hook levels)."""
    base = re.sub(r'[？?！!。，,、：:；;【】\[\]（）()《》“”"\']+', ' ', (title or '').strip())
    base = re.sub(r'\s+', '', base)[:18] or "家庭保障配置"
    nums = re.findall(r'\d+(?:\.\d+)?(?:万|元|岁|%|年|项|点|个|步)', body or '')
    num_hint = nums[0] if nums else "3处"

    if hook_level == 1:
        raw = [
            (f"{base}：逐项核对这几处关键条款", "条款拆解"),
            (f"看懂{base}，先理清这几个核心边界", "理性科普"),
            (f"{base}怎么选？按家庭情况对照来看", "实用决策"),
            (f"关于{base}，看测评前先确认这几点", "专业提醒"),
        ]
    elif hook_level == 3:
        raw = [
            (f"{base}必查{num_hint}关键点，漏看一条都吃亏", "数字清单"),
            (f"别急着签字！{base}这 4 处限制最容易踩坑", "避坑清单"),
            (f"收藏对照：{base}完整核对清单（附判断标准）", "收藏导向"),
            (f"{num_hint}差在哪？一文拆透{base}核心差别", "数据对比"),
        ]
    else:
        raw = [
            (f"{base}，为什么很多人买完才发现漏了这几处？", "痛点反差"),
            (f"以为买对了{base}？这几项限制测评常一笔带过", "打破误区"),
            (f"{base}怎么选不踩坑？先看清这{num_hint}关键边界", "避坑对比"),
            (f"同样看{base}，懂行的人都会先查这几条", "内行视角"),
        ]

    out: list[dict[str, Any]] = []
    for cand, angle in raw:
        clean = cand.strip()[:28]
        out.append({"title": clean, "angle": angle, "chars": len(clean)})
    return out


def build_wechat_title_suggest_prompts(title: str, body: str, hook_level: int = 2) -> tuple[str, str]:
    level_desc = {
        1: "1 档 · 克制专业（稳重理性、像资深顾问客观拆解，绝不标题党）",
        2: "2 档 · 痛点反差（直击读者常见误区与真实顾虑，有点击欲但不夸张）",
        3: "3 档 · 数字清单（突出数字锚点、步骤或核对清单，适合收藏转发）",
    }.get(hook_level, "2 档 · 痛点反差")
    sys_p = (
        "你是资深微信公众号主编，擅长为专业科普与金融/保险类长文打磨高打开率且合规的微信标题。"
        "严格遵守：1) 每条标题不超过 26 个汉字（绝不超 28 字）；2) 严禁编造原稿没有的数字、赔付承诺或绝对化夸大词（如必赔/全额报销/稳赚）；"
        "3) 输出严格纯 JSON 对象，禁止 Markdown 代码块或多余文字。"
    )
    usr_p = (
        f"【期望钩子档位】{level_desc}\n"
        f"【原标题】{(title or '').strip()}\n"
        f"【正文摘要】{(body or '').strip()[:1500]}\n\n"
        "请给出 4 条不同切入角度的公众号备选标题，严格按以下 JSON 格式输出：\n"
        '{"candidates": [{"title": "标题文本", "angle": "2-4字切入角度"}]}'
    )
    return sys_p, usr_p
