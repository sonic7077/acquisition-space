"""Admin Skill Studio (Stage 2): Copy-isolated Skill ingestion, static tool audit & normalization,
refactored cloud/client split, real dry-run verification, 6-dimension tagging, and lifecycle control.

IRON RULE: Never modifies any original repository Skill files under `docs/`, `skills/`, or `scripts/`.
All legacy and uploaded Skills are copied into `<data_dir>/workshop-skills/<skill_id>/<version>/`.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
from typing import Any
import zipfile

from fastapi import HTTPException
from sqlalchemy import select

from ..db import Record, User, now, uid
from .skills import (
    ALLOWED_ATOMIC_OPS,
    CARD_THEMES,
    VIDEO_THEMES,
    audit_execution_plan,
    compile_media_video_plan,
    compile_social_card_plan,
    resolve_effective_card_theme,
    resolve_effective_video_theme,
)

STUDIO_SKILL_KIND = "workshop_studio_skills"
REPO_ROOT = Path(__file__).resolve().parents[3]

# Tool normalization rules: maps legacy/third-party tools found in raw Skills -> platform standard atomic ops & packs
TOOL_AUDIT_RULES: list[dict[str, Any]] = [
    {
        "pattern": r"\b(imageio[_-]ffmpeg|import\s+av\b|pyav|PYAV_FFPROBE_SHIM)\b",
        "detected": "PyAV / imageio-ffmpeg / ffprobe-shim",
        "severity": "normalized",
        "target_op": "media.probe / media.assemble_video / media.video_polish",
        "target_pack": "pack-media-core",
        "reason": "同类音视频工具归一为唯一静态 FFmpeg/FFprobe 插件包（零画质损耗）",
    },
    {
        "pattern": r"\b(ffmpeg|ffprobe)\b",
        "detected": "ffmpeg / ffprobe",
        "severity": "compatible",
        "target_op": "media.probe / media.assemble_video / media.extract_audio",
        "target_pack": "pack-media-core",
        "reason": "已对齐标准静态音视频插件包 pack-media-core",
    },
    {
        "pattern": r"\b(PIL|Pillow|ImageDraw|ImageFont)\b",
        "detected": "Pillow (PIL)",
        "severity": "compatible",
        "target_op": "image.render_social_cards / image.render_storyboard_frames",
        "target_pack": "core-agent (内置)",
        "reason": "客户端基础壳已内置 Pillow，零额外下载体积",
    },
    {
        "pattern": r"\bsharp\b",
        "detected": "Node sharp (C++ N-API)",
        "severity": "normalized",
        "target_op": "image.render_social_cards (Pillow)",
        "target_pack": "core-agent (内置)",
        "reason": "剔除跨平台 ABI 易崩溃的 sharp 原生插件，由内置 Pillow 承担位图缩放合成（画质零损耗）",
    },
    {
        "pattern": r"\b(playwright|hyperframes|@framevideo/cli|@markmap/cli|stagekit|chromium|google-chrome)\b",
        "detected": "Playwright / HyperFrames / Markmap / StageKit / Chromium",
        "severity": "normalized",
        "target_op": "render.timeline_video / render.html_snapshot / render.html_frames",
        "target_pack": "pack-web-render",
        "reason": "多份无头浏览器与时间轴视频引擎归一为统一 pack-web-render + pack-fonts-web（优先复用宿主机 >=120 Chrome/Edge，省 800MB+ 且保留原版矢量/信息图画质）",
    },
    {
        "pattern": r"\b(faster[_-]whisper|openai[_-]whisper|ctranslate2)\b",
        "detected": "faster-whisper / Python Whisper",
        "severity": "normalized",
        "target_op": "asr.transcribe",
        "target_pack": "pack-asr-local",
        "reason": "重型 Python 推理栈归一为轻量 whisper.cpp 静态二进制 + 锁定保真量化模型 + Silero VAD",
    },
    {
        "pattern": r"\b(kokoro|torch|pytorch)\b",
        "detected": "PyTorch / Kokoro 本地重模型",
        "severity": "normalized",
        "target_op": "云端 TTS 音频回传 / 可选 sherpa-onnx 同权重包",
        "target_pack": "cloud_tts / pack-tts-local",
        "reason": "避免向客户机塞入 3GB+ PyTorch；保留云端高质感小音频回传或同权重 ONNX 轻量化推理",
    },
    {
        "pattern": r"\b(swift|add-livephoto|osascript|/Applications/)\b",
        "detected": "macOS 专属脚本/硬编码路径 (swift / osascript / /Applications)",
        "severity": "os_warning",
        "target_op": "声明 os_constraints 并提供跨平台替代分支",
        "target_pack": "os-scoped",
        "reason": "Windows 不支持 macOS Swift/硬编码路径，须显式声明 OS 约束或改写为跨平台能力",
    },
    {
        "pattern": r"\bfcntl\b",
        "detected": "Unix 专属 fcntl 文件锁",
        "severity": "os_warning",
        "target_op": "跨平台文件锁抽象",
        "target_pack": "core-agent",
        "reason": "Windows 无 fcntl 模块，改造后统一使用端侧线程/跨平台锁",
    },
    {
        "pattern": r"(curl\s+[^|\n]+\|\s*(sh|bash)|rm\s+-rf\s+/|os\.system\s*\()",
        "detected": "高危任意 Shell 执行 / 远程脚本管道",
        "severity": "blocked",
        "target_op": "严禁下发任意 Shell，必须改写为声明式白名单原子操作",
        "target_pack": "BLOCKED",
        "reason": "安全红线：端侧绝不允许执行任意 Shell 或远程管道脚本",
    },
]

# All existing legacy Skills in the platform cataloged for 1-click read-only copy import
LEGACY_SKILL_CATALOG: list[dict[str, Any]] = [
    {
        "legacy_id": "short-video-writer",
        "skill_id": "copy-short-video-writer",
        "name": "原创口播写手（副本）",
        "family": "writer",
        "source_files": ["docs/AI写手进化_可分享包/short-video-writer/SKILL.md"],
        "execution_mode": "cloud_only",
        "compiler_kind": "cloud_writer",
        "required_packs": [],
        "knowledge_policy": {"enabled": True, "mode": "hybrid", "preferred_categories": ["needs", "product", "cases"], "verified_only": True},
        "default_tags": {
            "input_modalities": ["text"],
            "output_modalities": ["copywriting"],
            "target_channels": ["douyin", "channels", "xiaohongshu"],
            "content_scenarios": ["talking_head", "knowledge_explainer"],
        },
    },
    {
        "legacy_id": "viral-rewrite-writer",
        "skill_id": "copy-viral-rewrite-writer",
        "name": "爆款复刻口播写手（副本）",
        "family": "writer",
        "source_files": ["docs/AI写手进化_可分享包/viral-rewrite-writer/SKILL.md"],
        "execution_mode": "cloud_only",
        "compiler_kind": "cloud_writer",
        "required_packs": [],
        "knowledge_policy": {"enabled": True, "mode": "hybrid", "preferred_categories": ["production", "methods", "cases"], "verified_only": True},
        "default_tags": {
            "input_modalities": ["text"],
            "output_modalities": ["copywriting"],
            "target_channels": ["douyin", "channels"],
            "content_scenarios": ["talking_head", "storytelling"],
        },
    },
    {
        "legacy_id": "tietu-writer",
        "skill_id": "copy-tietu-writer",
        "name": "图文贴写手（副本）",
        "family": "writer",
        "source_files": ["docs/AI写手进化_可分享包/tietu-writer/SKILL.md"],
        "execution_mode": "cloud_only",
        "compiler_kind": "cloud_writer",
        "required_packs": [],
        "knowledge_policy": {"enabled": True, "mode": "hybrid", "preferred_categories": ["methods", "product", "production"], "verified_only": True},
        "default_tags": {
            "input_modalities": ["text"],
            "output_modalities": ["copywriting"],
            "target_channels": ["xiaohongshu", "moments"],
            "content_scenarios": ["knowledge_explainer", "comparison"],
        },
    },
    {
        "legacy_id": "gzh-article-writer",
        "skill_id": "copy-gzh-article-writer",
        "name": "公众号长文写手（副本）",
        "family": "writer",
        "source_files": ["docs/AI写手进化_可分享包/gzh-article-writer/SKILL.md"],
        "execution_mode": "cloud_only",
        "compiler_kind": "cloud_writer",
        "required_packs": [],
        "knowledge_policy": {"enabled": True, "mode": "hybrid", "preferred_categories": ["product", "methods", "needs"], "verified_only": True},
        "default_tags": {
            "input_modalities": ["text"],
            "output_modalities": ["copywriting"],
            "target_channels": ["wechat_mp"],
            "content_scenarios": ["knowledge_explainer", "case_review"],
        },
    },
    {
        "legacy_id": "moments-writer",
        "skill_id": "copy-moments-writer",
        "name": "朋友圈文案写手（副本）",
        "family": "writer",
        "source_files": ["docs/AI写手进化_可分享包/moments-writer/SKILL.md"],
        "execution_mode": "cloud_only",
        "compiler_kind": "cloud_writer",
        "required_packs": [],
        "knowledge_policy": {"enabled": True, "mode": "hybrid", "preferred_categories": ["owner", "cases", "production"], "verified_only": True},
        "default_tags": {
            "input_modalities": ["text"],
            "output_modalities": ["copywriting"],
            "target_channels": ["moments"],
            "content_scenarios": ["storytelling", "quote_card"],
        },
    },
    {
        "legacy_id": "customer-needs-miner",
        "skill_id": "copy-customer-needs-miner",
        "name": "客户需求挖掘分析（副本）",
        "family": "assistant",
        "source_files": ["docs/AI写手进化_可分享包/customer-needs-miner/SKILL.md"],
        "execution_mode": "cloud_only",
        "compiler_kind": "cloud_writer",
        "required_packs": [],
        "knowledge_policy": {"enabled": True, "mode": "auto_prefetch", "preferred_categories": ["needs", "product"], "verified_only": True},
        "default_tags": {
            "input_modalities": ["text"],
            "output_modalities": ["copywriting"],
            "target_channels": ["universal"],
            "content_scenarios": ["case_review"],
        },
    },
    {
        "legacy_id": "ip-writer-skill-builder",
        "skill_id": "copy-ip-writer-skill-builder",
        "name": "12问 IP 写手构建（副本）",
        "family": "assistant",
        "source_files": ["docs/AI写手进化_可分享包/ip-writer-skill-builder/SKILL.md"],
        "execution_mode": "cloud_only",
        "compiler_kind": "cloud_writer",
        "required_packs": [],
        "knowledge_policy": {"enabled": True, "mode": "auto_prefetch", "preferred_categories": ["owner", "methods", "production"], "verified_only": True},
        "default_tags": {
            "input_modalities": ["text"],
            "output_modalities": ["copywriting"],
            "target_channels": ["universal"],
            "content_scenarios": ["case_review"],
        },
    },
    {
        "legacy_id": "writer-self-evolve",
        "skill_id": "copy-writer-self-evolve",
        "name": "写手自进化规律提炼（副本）",
        "family": "assistant",
        "source_files": ["docs/AI写手进化_可分享包/writer-self-evolve/SKILL.md"],
        "execution_mode": "cloud_only",
        "compiler_kind": "cloud_writer",
        "required_packs": [],
        "knowledge_policy": {"enabled": True, "mode": "auto_prefetch", "preferred_categories": ["production", "methods", "owner"], "verified_only": True},
        "default_tags": {
            "input_modalities": ["text"],
            "output_modalities": ["copywriting"],
            "target_channels": ["universal"],
            "content_scenarios": ["case_review"],
        },
    },
    {
        "legacy_id": "pixel-explainer-video",
        "skill_id": "copy-pixel-explainer",
        "name": "像素科普动画（Jaycen v5 · 本机真引擎）",
        "family": "video",
        "source_files": ["scripts/video_schemes.py", "scripts/pixel_video.py", "scripts/jaycen_bridge.py"],
        "execution_mode": "client_hybrid",
        "compiler_kind": "pixel_jaycen",
        "required_packs": ["pack-media-core", "pack-pixel-jaycen", "pack-fonts-cjk"],
        "knowledge_policy": {"enabled": False, "mode": "none", "preferred_categories": [], "verified_only": True},
        "default_tags": {
            "input_modalities": ["text", "image"],
            "output_modalities": ["video_landscape", "video_portrait", "cover_image"],
            "target_channels": ["channels", "douyin", "xiaohongshu"],
            "content_scenarios": ["knowledge_explainer"],
        },
    },
    {
        "legacy_id": "flat-vector-video",
        "skill_id": "copy-flat-vector-video",
        "name": "平涂矢量信息动画（副本 · 本机时间轴渲染）",
        "family": "video",
        "source_files": ["scripts/flat_video.py", "scripts/flat_runtime.py"],
        "execution_mode": "client_hybrid",
        "compiler_kind": "timeline_flat",
        "required_packs": ["pack-media-core", "pack-web-render"],
        "optional_packs": ["pack-fonts-web", "pack-fonts-cjk"],
        "knowledge_policy": {"enabled": False, "mode": "none", "preferred_categories": [], "verified_only": True},
        "default_tags": {
            "input_modalities": ["text"],
            "output_modalities": ["video_landscape", "cover_image"],
            "target_channels": ["channels", "douyin", "xiaohongshu"],
            "content_scenarios": ["knowledge_explainer", "storytelling", "comparison"],
        },
    },
    {
        "legacy_id": "markmap-mindmap-video",
        "skill_id": "copy-markmap-mindmap-video",
        "name": "思维导图动态讲解（副本 · 本机时间轴渲染）",
        "family": "video",
        "source_files": ["scripts/markmap_video.py", "scripts/markmap_runtime.py"],
        "execution_mode": "client_hybrid",
        "compiler_kind": "timeline_markmap",
        "required_packs": ["pack-media-core", "pack-web-render"],
        "optional_packs": ["pack-fonts-web", "pack-fonts-cjk"],
        "knowledge_policy": {"enabled": False, "mode": "none", "preferred_categories": [], "verified_only": True},
        "default_tags": {
            "input_modalities": ["text"],
            "output_modalities": ["video_landscape", "cover_image"],
            "target_channels": ["channels", "douyin", "xiaohongshu"],
            "content_scenarios": ["knowledge_explainer", "comparison"],
        },
    },
    {
        "legacy_id": "lanshu-explainer-video",
        "skill_id": "copy-lanshu-explainer",
        "name": "蓝书信息图 10 套风格（副本 · 本机时间轴渲染）",
        "family": "video",
        "source_files": ["scripts/lanshu_runtime.py", "scripts/lanshu_video.py"],
        "execution_mode": "client_hybrid",
        "compiler_kind": "timeline_lanshu",
        "required_packs": ["pack-media-core", "pack-web-render"],
        "optional_packs": ["pack-fonts-web", "pack-fonts-cjk"],
        "knowledge_policy": {"enabled": False, "mode": "none", "preferred_categories": [], "verified_only": True},
        "default_tags": {
            "input_modalities": ["text"],
            "output_modalities": ["video_landscape", "cover_image"],
            "target_channels": ["channels", "douyin", "wechat_mp"],
            "content_scenarios": ["knowledge_explainer", "case_review", "comparison"],
        },
    },
    {
        "legacy_id": "framevideo-presenter",
        "skill_id": "copy-framevideo-compositor",
        "name": "蝉镜数字人 · FrameVideo 合成（副本 · 本机执行）",
        "family": "video",
        "source_files": ["docs/vendor/framevideo-creator/SKILL.md", "scripts/framevideo_compositor.py"],
        "execution_mode": "client_hybrid",
        "compiler_kind": "framevideo_polish",
        "required_packs": ["pack-media-core", "pack-fonts-cjk"],
        "knowledge_policy": {"enabled": False, "mode": "none", "preferred_categories": [], "verified_only": True},
        "default_tags": {
            "input_modalities": ["video", "text"],
            "output_modalities": ["video_portrait", "cover_image"],
            "target_channels": ["douyin", "channels", "xiaohongshu"],
            "content_scenarios": ["talking_head"],
        },
    },
    {
        "legacy_id": "guizang-social-card",
        "skill_id": "copy-guizang-social-card",
        "name": "歸藏杂志图文卡片（副本 · 本机无头高保真渲染）",
        "family": "image",
        "source_files": ["backend/app/integrations/guizang_social_card.py", "scripts/social_cards.py"],
        "execution_mode": "client_hybrid",
        "compiler_kind": "guizang_html_card",
        "required_packs": ["pack-web-render", "pack-fonts-cjk"],
        "knowledge_policy": {"enabled": False, "mode": "none", "preferred_categories": [], "verified_only": True},
        "default_tags": {
            "input_modalities": ["text", "image"],
            "output_modalities": ["card_images", "cover_image"],
            "target_channels": ["xiaohongshu", "wechat_mp", "moments"],
            "content_scenarios": ["knowledge_explainer", "quote_card", "comparison"],
        },
    },
    {
        "legacy_id": "local-media-transcribe",
        "skill_id": "copy-local-media-transcribe",
        "name": "本机音视频抽轨与转写（副本 · 零上传）",
        "family": "audio",
        "source_files": ["backend/app/integrations/transcript.py", "backend/app/integrations/faster_whisper_worker.py"],
        "execution_mode": "client_hybrid",
        "compiler_kind": "local_media_transcribe",
        "required_packs": ["pack-media-core"],
        "optional_packs": ["pack-asr-local"],
        "knowledge_policy": {"enabled": False, "mode": "none", "preferred_categories": [], "verified_only": True},
        "default_tags": {
            "input_modalities": ["video", "audio"],
            "output_modalities": ["copywriting"],
            "target_channels": ["universal", "douyin", "xiaohongshu"],
            "content_scenarios": ["case_review"],
        },
    },
    {
        "legacy_id": "baoyu-xhs-images",
        "skill_id": "copy-baoyu-xhs-images",
        "name": "宝玉小红书系列图文（云端 AI 生图 · 零本地依赖）",
        "family": "image",
        "source_files": ["skills_upstream/baoyu-xhs-images/SKILL.md", "backend/app/baoyu_skill.py"],
        "execution_mode": "cloud_only",
        "compiler_kind": "baoyu_xhs",
        "required_packs": [],
        "knowledge_policy": {"enabled": False, "mode": "none", "preferred_categories": [], "verified_only": True},
        "default_tags": {
            "input_modalities": ["text"],
            "output_modalities": ["card_images", "cover_image"],
            "target_channels": ["xiaohongshu"],
            "content_scenarios": ["knowledge_explainer", "comparison"],
        },
    },
    {
        "legacy_id": "baoyu-infographic",
        "skill_id": "copy-baoyu-infographic",
        "name": "宝玉专业信息图（21 布局 × 20 风格 · 云端直出）",
        "family": "image",
        "source_files": ["skills_upstream/baoyu-infographic/SKILL.md", "backend/app/baoyu_skill.py"],
        "execution_mode": "cloud_only",
        "compiler_kind": "baoyu_infographic",
        "required_packs": [],
        "knowledge_policy": {"enabled": False, "mode": "none", "preferred_categories": [], "verified_only": True},
        "default_tags": {
            "input_modalities": ["text"],
            "output_modalities": ["card_images"],
            "target_channels": ["xiaohongshu", "wechat_mp"],
            "content_scenarios": ["knowledge_explainer", "comparison"],
        },
    },
    {
        "legacy_id": "baoyu-cover-image",
        "skill_id": "copy-baoyu-cover-image",
        "name": "宝玉文章封面图（5 维封面定制 · 云端直出）",
        "family": "image",
        "source_files": ["skills_upstream/baoyu-cover-image/SKILL.md", "backend/app/baoyu_skill.py"],
        "execution_mode": "cloud_only",
        "compiler_kind": "baoyu_cover",
        "required_packs": [],
        "knowledge_policy": {"enabled": False, "mode": "none", "preferred_categories": [], "verified_only": True},
        "default_tags": {
            "input_modalities": ["text"],
            "output_modalities": ["cover_image"],
            "target_channels": ["wechat_mp", "xiaohongshu", "channels"],
            "content_scenarios": ["knowledge_explainer"],
        },
    },
    {
        "legacy_id": "42-mofang",
        "skill_id": "copy-42-mofang",
        "name": "42魔方公众号精排版（云端主题编译 · 零本地依赖）",
        "family": "text",
        "source_files": ["skills_upstream/42-mofang/SKILL.md", "backend/app/mofang_skill.py"],
        "execution_mode": "cloud_only",
        "compiler_kind": "mofang_wechat",
        "required_packs": [],
        "knowledge_policy": {"enabled": False, "mode": "none", "preferred_categories": [], "verified_only": True},
        "default_tags": {
            "input_modalities": ["text"],
            "output_modalities": ["copywriting"],
            "target_channels": ["wechat_mp"],
            "content_scenarios": ["knowledge_explainer", "case_review"],
        },
    },
    {
        "legacy_id": "gameworld-science-koubo",
        "skill_id": "copy-gameworld-science-koubo",
        "name": "游戏世界观科普口播写手（云端写作）",
        "family": "text",
        "source_files": ["skills/gameworld-science-koubo/SKILL.md", "backend/app/integrations/writing_skills.py"],
        "execution_mode": "cloud_only",
        "compiler_kind": "cloud_writer",
        "required_packs": [],
        "knowledge_policy": {"enabled": True, "mode": "auto_prefetch", "preferred_categories": ["product", "methods", "owner"], "verified_only": True},
        "default_tags": {
            "input_modalities": ["text"],
            "output_modalities": ["copywriting"],
            "target_channels": ["douyin", "channels"],
            "content_scenarios": ["knowledge_explainer", "storytelling"],
        },
    },
    {
        "legacy_id": "kepu-caption-formula",
        "skill_id": "copy-kepu-caption-formula",
        "name": "科普信息图解说文案（云端写作）",
        "family": "text",
        "source_files": ["skills/kepu-caption-formula/SKILL.md", "backend/app/integrations/writing_skills.py"],
        "execution_mode": "cloud_only",
        "compiler_kind": "cloud_writer",
        "required_packs": [],
        "knowledge_policy": {"enabled": True, "mode": "auto_prefetch", "preferred_categories": ["product", "methods", "owner"], "verified_only": True},
        "default_tags": {
            "input_modalities": ["text"],
            "output_modalities": ["copywriting"],
            "target_channels": ["douyin", "channels", "xiaohongshu"],
            "content_scenarios": ["knowledge_explainer"],
        },
    },
    {
        "legacy_id": "writing-agent-pro",
        "skill_id": "copy-writing-agent-pro",
        "name": "爆款公众号写作专家（Writing Agent Pro · 云端写作）",
        "family": "text",
        "source_files": ["skills/writing-agent-pro/SKILL.md", "backend/app/integrations/writing_skills.py"],
        "execution_mode": "cloud_only",
        "compiler_kind": "cloud_writer",
        "required_packs": [],
        "knowledge_policy": {"enabled": True, "mode": "auto_prefetch", "preferred_categories": ["product", "methods", "owner"], "verified_only": True},
        "default_tags": {
            "input_modalities": ["text"],
            "output_modalities": ["copywriting"],
            "target_channels": ["wechat_mp"],
            "content_scenarios": ["knowledge_explainer", "case_review"],
        },
    },
]

LEGACY_BY_ID: dict[str, dict[str, Any]] = {x["legacy_id"]: x for x in LEGACY_SKILL_CATALOG}


def studio_skills_root(data_dir: Path) -> Path:
    root = Path(data_dir).resolve() / "workshop-skills"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _safe_skill_id(raw: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(raw or "").strip().lower()).strip("-")
    if not cleaned:
        cleaned = f"skill-{uid()[:8]}"
    return cleaned[:64]


def _extract_skill_summary(markdown_text: str, fallback: str) -> str:
    for ln in str(markdown_text or "").splitlines():
        s = ln.strip()
        if not s or s.startswith("#") or s.startswith("---") or s.startswith("```"):
            continue
        if len(s) >= 8:
            return s[:160]
    return fallback


def scan_copy_directory(copy_dir: Path) -> dict[str, Any]:
    """Static audit of a copied Skill directory: scans files, detects tools, flags OS & security issues."""
    files_meta: list[dict[str, Any]] = []
    combined_text_chunks: list[str] = []
    markdown_prompt = ""

    for f in sorted(copy_dir.rglob("*")):
        if not f.is_file():
            continue
        rel = f.relative_to(copy_dir).as_posix()
        size = f.stat().st_size
        files_meta.append({"path": rel, "size_bytes": size})
        if f.suffix.lower() in (".md", ".txt", ".py", ".js", ".mjs", ".ts", ".json", ".yaml", ".yml", ".sh", ".swift"):
            try:
                content = f.read_text(encoding="utf-8", errors="ignore")[:80000]
                combined_text_chunks.append(f"\n# FILE: {rel}\n{content}")
                if f.name.lower() == "skill.md" and not markdown_prompt:
                    markdown_prompt = content
            except OSError:
                pass

    corpus = "\n".join(combined_text_chunks)
    findings: list[dict[str, Any]] = []
    recommended_packs: list[str] = []
    os_constraints: list[str] = ["windows", "macos"]
    has_blocker = False

    for rule in TOOL_AUDIT_RULES:
        m = re.search(rule["pattern"], corpus, re.IGNORECASE)
        if not m:
            continue
        sev = rule["severity"]
        if sev == "blocked":
            has_blocker = True
        if rule["target_pack"] in ("pack-media-core", "pack-fonts-cjk", "pack-web-render", "pack-asr-local"):
            if rule["target_pack"] not in recommended_packs:
                recommended_packs.append(rule["target_pack"])
        findings.append({
            "detected": rule["detected"],
            "matched_token": m.group(0),
            "severity": sev,
            "target_op": rule["target_op"],
            "target_pack": rule["target_pack"],
            "reason": rule["reason"],
        })

    if "pack-web-render" in recommended_packs and "pack-fonts-cjk" not in recommended_packs:
        recommended_packs.append("pack-fonts-cjk")
    if "pack-media-core" in recommended_packs and "pack-fonts-cjk" not in recommended_packs:
        recommended_packs.append("pack-fonts-cjk")

    return {
        "scanned_at": datetime.now(timezone.utc).isoformat(),
        "file_count": len(files_meta),
        "files": files_meta[:50],
        "has_skill_md": bool(markdown_prompt),
        "prompt_chars": len(markdown_prompt),
        "findings": findings,
        "recommended_packs": recommended_packs,
        "os_constraints": os_constraints,
        "blocked": has_blocker,
        "verdict": "blocked" if has_blocker else ("needs_refactor" if any(f["severity"] in ("normalized", "os_warning") for f in findings) else "clean"),
    }


def _build_full_tags(
    *,
    default_tags: dict[str, Any],
    execution_mode: str,
    required_packs: list[str],
    os_constraints: list[str] | None = None,
) -> dict[str, Any]:
    in_mods = list(default_tags.get("input_modalities") or ["text"])
    out_mods = list(default_tags.get("output_modalities") or ["copywriting"])
    channels = list(default_tags.get("target_channels") or ["universal"])
    scenarios = list(default_tags.get("content_scenarios") or ["knowledge_explainer"])
    return {
        "input_modalities": in_mods,
        "output_modalities": out_mods,
        "target_channels": channels,
        "content_scenarios": scenarios,
        "execution_profile": {
            "modes": [execution_mode],
            "required_packs": list(required_packs),
            "supported_os": list(os_constraints or ["windows", "macos"]),
            "duration_tier": "fast_<15s" if execution_mode == "cloud_only" or not required_packs else "medium_1-3m",
            "external_cost": "可选消耗文字模型 Token" if execution_mode == "cloud_only" else "零外部付费（本机算力）",
        },
        "creation_hints": {
            "best_length_range": "100 – 2000 字",
            "recommended_aspect": (
                "16:9 横屏"
                if "video_landscape" in out_mods and "video_portrait" not in out_mods
                else ("9:16 竖屏" if "video_portrait" in out_mods else ("3:4 图文卡片" if "card_images" in out_mods else "纯文本"))
            ),
            "channel_weight": {ch: 5 for ch in channels[:3]},
        },
    }


def import_legacy_skill_copy(data_dir: Path, db, user: User, legacy_id: str) -> dict[str, Any]:
    """Create an isolated copy of a legacy platform Skill (NEVER mutates original repo files)."""
    spec = LEGACY_BY_ID.get(legacy_id)
    if not spec:
        raise HTTPException(404, f"未找到存量 Skill 模板: {legacy_id}")

    skill_id = spec["skill_id"]
    version = "1.0.0"
    skill_dir = studio_skills_root(data_dir) / skill_id / version
    copy_dir = skill_dir / "source_copy"
    if copy_dir.exists():
        shutil.rmtree(copy_dir, ignore_errors=True)
    copy_dir.mkdir(parents=True, exist_ok=True)

    copied_files: list[str] = []
    skill_md_text = ""
    for rel_src in spec["source_files"]:
        src_path = (REPO_ROOT / rel_src).resolve()
        if not src_path.is_file():
            continue
        dst_path = copy_dir / Path(rel_src).name
        shutil.copy2(src_path, dst_path)
        copied_files.append(rel_src)
        if dst_path.name.lower() == "skill.md":
            skill_md_text = dst_path.read_text(encoding="utf-8", errors="ignore")

    # Also copy an isolated skill_origin.json snapshot so the copy is completely self-contained
    (copy_dir / "skill_origin.json").write_text(
        json.dumps({"legacy_id": legacy_id, "copied_from_readonly": copied_files, "copied_at": now()}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    audit_report = scan_copy_directory(copy_dir)
    (skill_dir / "audit_report.json").write_text(json.dumps(audit_report, ensure_ascii=False, indent=2), encoding="utf-8")

    summary = _extract_skill_summary(skill_md_text, f"由存量 {legacy_id} 复制创建的端云协同调试副本（原 Skill 未修改）")
    tags = _build_full_tags(
        default_tags=spec["default_tags"],
        execution_mode=spec["execution_mode"],
        required_packs=spec["required_packs"],
    )

    ts = now()
    payload = {
        "id": skill_id,
        "legacy_id": legacy_id,
        "name": spec["name"],
        "version": version,
        "family": spec["family"],
        "summary": summary,
        "status": "draft",
        "execution_mode": spec["execution_mode"],
        "compiler_kind": spec["compiler_kind"],
        "required_packs": list(spec["required_packs"]),
        "optional_packs": list(spec.get("optional_packs") or []),
        "knowledge_policy": dict(spec["knowledge_policy"]),
        "tags": tags,
        "copy_dir": str(copy_dir),
        "copied_from_readonly": copied_files,
        "cloud_prompt_excerpt": skill_md_text[:600],
        "cloud_prompt_sha256": hashlib.sha256(skill_md_text.encode("utf-8")).hexdigest()[:16] if skill_md_text else "",
        "audit_report": audit_report,
        "refactor_manifest": None,
        "verification_report": None,
        "created_by": user.id,
        "created_at": ts,
        "updated_at": ts,
    }

    existing = db.get(Record, skill_id)
    if existing and existing.kind == STUDIO_SKILL_KIND:
        existing.payload = payload
        existing.updated_at = ts
    else:
        db.add(Record(id=skill_id, kind=STUDIO_SKILL_KIND, owner_id=user.id, payload=payload, created_at=ts, updated_at=ts))
    db.commit()
    return payload


def import_uploaded_skill_copy(
    data_dir: Path,
    db,
    user: User,
    *,
    name: str,
    skill_id: str | None = None,
    markdown_text: str = "",
    zip_bytes: bytes | None = None,
    execution_mode: str = "cloud_only",
    compiler_kind: str = "cloud_writer",
) -> dict[str, Any]:
    """Import an uploaded SKILL.md or ZIP archive into an isolated copy for audit & refactoring."""
    sid = _safe_skill_id(skill_id or name)
    version = "1.0.0"
    skill_dir = studio_skills_root(data_dir) / sid / version
    copy_dir = skill_dir / "source_copy"
    if copy_dir.exists():
        shutil.rmtree(copy_dir, ignore_errors=True)
    copy_dir.mkdir(parents=True, exist_ok=True)

    if zip_bytes:
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                rel = Path(info.filename)
                if rel.is_absolute() or ".." in rel.parts:
                    raise HTTPException(422, f"ZIP 包含越界路径: {info.filename}")
                target = (copy_dir / rel).resolve()
                if not str(target).startswith(str(copy_dir.resolve())):
                    raise HTTPException(422, f"ZIP 目标路径越界: {info.filename}")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(zf.read(info.filename))
    if markdown_text.strip():
        (copy_dir / "SKILL.md").write_text(markdown_text.strip(), encoding="utf-8")

    audit_report = scan_copy_directory(copy_dir)
    md_path = copy_dir / "SKILL.md"
    raw_md = md_path.read_text(encoding="utf-8", errors="ignore") if md_path.is_file() else markdown_text

    req_packs = list(audit_report.get("recommended_packs") or []) if execution_mode == "client_hybrid" else []
    tags = _build_full_tags(
        default_tags={"input_modalities": ["text"], "output_modalities": ["copywriting"], "target_channels": ["universal"]},
        execution_mode=execution_mode,
        required_packs=req_packs,
    )
    ts = now()
    payload = {
        "id": sid,
        "legacy_id": "",
        "name": name.strip() or sid,
        "version": version,
        "family": "custom",
        "summary": _extract_skill_summary(raw_md, f"管理员导入的新 Skill 副本：{name}"),
        "status": "draft",
        "execution_mode": execution_mode,
        "compiler_kind": compiler_kind,
        "required_packs": req_packs,
        "optional_packs": [],
        "knowledge_policy": {"enabled": execution_mode == "cloud_only", "mode": "hybrid" if execution_mode == "cloud_only" else "none", "preferred_categories": [], "verified_only": True},
        "tags": tags,
        "copy_dir": str(copy_dir),
        "copied_from_readonly": [],
        "cloud_prompt_excerpt": raw_md[:600],
        "cloud_prompt_sha256": hashlib.sha256(raw_md.encode("utf-8")).hexdigest()[:16] if raw_md else "",
        "audit_report": audit_report,
        "refactor_manifest": None,
        "verification_report": None,
        "created_by": user.id,
        "created_at": ts,
        "updated_at": ts,
    }
    existing = db.get(Record, sid)
    if existing and existing.kind == STUDIO_SKILL_KIND:
        existing.payload = payload
        existing.updated_at = ts
    else:
        db.add(Record(id=sid, kind=STUDIO_SKILL_KIND, owner_id=user.id, payload=payload, created_at=ts, updated_at=ts))
    db.commit()
    return payload


def refactor_studio_skill(
    data_dir: Path,
    db,
    skill_id: str,
    *,
    execution_mode: str | None = None,
    compiler_kind: str | None = None,
    required_packs: list[str] | None = None,
    knowledge_policy: dict[str, Any] | None = None,
    override_blockers: bool = False,
) -> dict[str, Any]:
    row = db.get(Record, skill_id)
    if not row or row.kind != STUDIO_SKILL_KIND:
        raise HTTPException(404, f"未找到准入 Skill 副本: {skill_id}")
    p = dict(row.payload or {})
    copy_dir = Path(str(p.get("copy_dir") or ""))
    audit_report = scan_copy_directory(copy_dir) if copy_dir.is_dir() else (p.get("audit_report") or {})

    if audit_report.get("blocked") and not override_blockers:
        raise HTTPException(422, "静态审查发现高危 Shell 阻断项，必须改写剥离或确认移除后方可改造")

    eff_mode = execution_mode or p.get("execution_mode") or "cloud_only"
    eff_compiler = compiler_kind or p.get("compiler_kind") or "cloud_writer"
    eff_packs = list(required_packs) if required_packs is not None else list(p.get("required_packs") or [])
    eff_kp = dict(knowledge_policy) if isinstance(knowledge_policy, dict) else dict(p.get("knowledge_policy") or {})

    manifest = {
        "schema_version": 1,
        "skill_id": skill_id,
        "version": p.get("version") or "1.0.0",
        "execution_mode": eff_mode,
        "compiler_kind": eff_compiler,
        "cloud_assets_protected": True,
        "required_packs": eff_packs,
        "optional_packs": list(p.get("optional_packs") or []),
        "knowledge_policy": eff_kp,
        "normalized_tool_mappings": [
            {"from": f["detected"], "to": f["target_op"], "pack": f["target_pack"]}
            for f in (audit_report.get("findings") or [])
            if f.get("severity") in ("normalized", "compatible")
        ],
        "refactored_at": now(),
    }
    ref_dir = copy_dir.parent / "refactored"
    ref_dir.mkdir(parents=True, exist_ok=True)
    (ref_dir / "skill_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    p["execution_mode"] = eff_mode
    p["compiler_kind"] = eff_compiler
    p["required_packs"] = eff_packs
    p["knowledge_policy"] = eff_kp
    p["audit_report"] = audit_report
    p["refactor_manifest"] = manifest
    p["status"] = "audited"
    p["updated_at"] = now()
    if isinstance(p.get("tags"), dict) and isinstance(p["tags"].get("execution_profile"), dict):
        p["tags"]["execution_profile"]["modes"] = [eff_mode]
        p["tags"]["execution_profile"]["required_packs"] = eff_packs
    row.payload = p
    row.updated_at = p["updated_at"]
    db.commit()
    return p


def _escape_html(text: str) -> str:
    return (
        str(text or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def compile_guizang_html_card_plan(
    *,
    job_id: str,
    skill_id: str,
    title: str,
    source_text: str,
    options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Cloud-side compilation for Guizang multi-page 3:4 high-fidelity HTML/CSS carousel cards."""
    opts = options or {}
    theme = resolve_effective_card_theme(opts)
    render_tier = str(opts.get("render_tier") or "final").strip().lower()
    is_demo = render_tier == "demo"
    width = int(opts.get("width") or (540 if is_demo else 1080))
    height = int(opts.get("height") or (720 if is_demo else 1440))
    scale = round(width / 1080.0, 3)

    raw_lines = [ln.strip() for ln in str(source_text or "").splitlines() if ln.strip()]
    heading = (title or (raw_lines[0] if raw_lines else "杂志图文卡片"))[:36]
    # Split body into cover + 2..5 content pages (multi-page Xiaohongshu carousel)
    body_units: list[str] = []
    for ln in (raw_lines[1:] if len(raw_lines) > 1 and raw_lines[0] == heading else raw_lines):
        if len(ln) <= 68:
            body_units.append(ln)
        else:
            segs = [s.strip() for s in re.split(r"(?<=[。！？!?；;])", ln) if s.strip()]
            body_units.extend(segs or [ln])
    if not body_units:
        body_units = [heading]

    pages: list[dict[str, Any]] = [
        {
            "kind": "cover",
            "eyebrow": "EDITORIAL · 深度拆解",
            "heading": heading,
            "bullets": body_units[:2],
        }
    ]
    chunk_size = 2 if len(body_units) <= 6 else 3
    for i in range(0, len(body_units), chunk_size):
        chunk = body_units[i : i + chunk_size]
        if not chunk:
            continue
        p_idx = len(pages)
        if p_idx >= 6:
            break
        pages.append(
            {
                "kind": "detail",
                "eyebrow": f"PART {p_idx:02d} · 核心要点",
                "heading": chunk[0][:24] if len(chunk) > 1 else heading,
                "bullets": chunk,
            }
        )
    if len(pages) == 1:
        pages.append(
            {
                "kind": "detail",
                "eyebrow": "PART 01 · 核心结论",
                "heading": heading,
                "bullets": body_units[:3],
            }
        )

    total_pages = len(pages)
    steps: list[dict[str, Any]] = []
    for idx, pg in enumerate(pages, start=1):
        li_html = "".join(f"<li>{_escape_html(b)}</li>" for b in pg["bullets"])
        is_cover = pg["kind"] == "cover"
        h1_size = int(round((72 if is_cover else 56) * scale))
        li_size = int(round((38 if is_cover else 34) * scale))
        pad = int(round(64 * scale))
        card_pad = int(round(72 * scale))
        tag_size = int(round(26 * scale))
        foot_size = int(round(24 * scale))
        html_doc = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><style>
*{{box-sizing:border-box;margin:0;padding:0}}
body{{width:{width}px;height:{height}px;background:{theme['bg']};color:{theme['ink']};font-family:"PingFang SC","Noto Sans SC","Microsoft YaHei",sans-serif;display:flex;align-items:center;justify-content:center;padding:{pad}px}}
.card{{width:100%;height:100%;background:{theme['surface']};border:3px solid {theme['line']};border-radius:{int(round(32*scale))}px;padding:{card_pad}px;display:flex;flex-direction:column;justify-content:space-between;box-shadow:0 20px 48px rgba(0,0,0,0.08)}}
.tag{{display:inline-block;background:{theme['accent']};color:#fff;font-size:{tag_size}px;font-weight:700;padding:{int(round(10*scale))}px {int(round(24*scale))}px;border-radius:999px;letter-spacing:2px;margin-bottom:{int(round(36*scale))}px}}
h1{{font-size:{h1_size}px;line-height:1.28;font-weight:800;margin-bottom:{int(round(36*scale))}px;border-left:{int(round(10*scale))}px solid {theme['accent']};padding-left:{int(round(24*scale))}px}}
ul{{list-style:none;display:grid;gap:{int(round(24*scale))}px}}
li{{font-size:{li_size}px;line-height:1.55;padding:{int(round(22*scale))}px {int(round(26*scale))}px;background:{theme['bg']};border-radius:{int(round(18*scale))}px;border-left:{int(round(6*scale))}px solid {theme['accent']}}}
footer{{border-top:2px solid {theme['line']};padding-top:{int(round(24*scale))}px;display:flex;justify-content:space-between;color:{theme['muted']};font-size:{foot_size}px}}
</style></head><body><div class="card"><div><div class="tag">{_escape_html(pg['eyebrow'])}</div><h1>{_escape_html(pg['heading'])}</h1><ul>{li_html}</ul></div><footer><span>获客空间 · 歸藏多页卡片</span><span>{idx:02d} / {total_pages:02d}</span></footer></div></body></html>"""
        steps.append(
            {
                "step_id": f"render_editorial_html_{idx:02d}",
                "op": "render.html_snapshot",
                "params": {
                    "html": html_doc,
                    "width": width,
                    "height": height,
                    "output_name": f"guizang-card-{idx:02d}.png",
                    "title": f"{heading}（杂志卡片 {idx}/{total_pages}）",
                },
            }
        )

    plan = {
        "protocol_version": "v1",
        "job_id": job_id,
        "skill_id": skill_id,
        "pack_requirements": {"pack-web-render": "^1.0.0", "pack-fonts-cjk": "^1.0.0"},
        "steps": steps,
    }
    audit_execution_plan(plan)
    return plan


def compile_local_transcribe_plan(
    *,
    job_id: str,
    skill_id: str,
    media_token: str,
) -> dict[str, Any]:
    plan = {
        "protocol_version": "v1",
        "job_id": job_id,
        "skill_id": skill_id,
        "pack_requirements": {"pack-media-core": "^1.0.0"},
        "optional_packs": ["pack-asr-local"],
        "steps": [
            {
                "step_id": "probe_media",
                "op": "media.probe",
                "params": {"input_file": media_token},
            },
            {
                "step_id": "extract_audio",
                "op": "media.extract_audio",
                "params": {"input_file": media_token, "sample_rate": 16000},
            },
            {
                "step_id": "transcribe_audio",
                "op": "asr.transcribe",
                "params": {"audio_file": "@step:extract_audio.audio_path", "language": "zh"},
            },
        ],
    }
    audit_execution_plan(plan)
    return plan


def compile_studio_skill_plan(
    skill_payload: dict[str, Any],
    *,
    job_id: str,
    title: str,
    source_text: str,
    image_token: str | None = None,
    video_token: str | None = None,
    options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Dispatch plan compilation for any refactored Studio Skill copy."""
    sid = str(skill_payload.get("id") or "")
    ck = str(skill_payload.get("compiler_kind") or "")
    if ck in ("pixel_jaycen", "pixel_video"):
        raise HTTPException(
            422,
            "像素科普动画需通过 Jaycen v5 时间轴打包通道编译（render.pixel_video），严禁降级为静态滑块视频",
        )
    if ck == "framevideo_polish":
        if not video_token:
            raise HTTPException(
                422,
                "数字人成片二次加工（FrameVideo）需要先选择或生成一段数字人视频底片，严禁无视频时降级为静态文字 PPT",
            )
        from .presenter_pipeline import normalize_enhance_options, normalize_packaging_mode
        from .signed_plugins.web_engine_rules import extract_keypoint_callouts

        opts_in = dict(options or {})
        pmode = normalize_packaging_mode(opts_in.get("packaging_mode"), default="enhanced")
        enh_opts = normalize_enhance_options(
            pmode,
            keypoint_callouts=opts_in.get("enable_keypoint_callouts"),
            loudnorm_lufs16=opts_in.get("enable_loudnorm_lufs16"),
            contact_sheet_9=opts_in.get("enable_contact_sheet_9"),
        )
        accent = str(opts_in.get("brand_color") or opts_in.get("accent_color") or "#226448").strip() or "#226448"
        aspect = str(opts_in.get("aspect_ratio") or "9:16").strip()
        dur_est = max(6.0, min(180.0, len(str(source_text or "")) / 4.2))
        callouts = extract_keypoint_callouts(source_text, dur_est) if enh_opts.get("keypoint_callouts") else []
        plan = {
            "protocol_version": "v1",
            "plan_version": "v2",
            "job_id": job_id,
            "skill_id": sid or "copy-framevideo-compositor",
            "packaging_mode": pmode,
            "pack_requirements": {
                "pack-media-core": "^1.0.0",
                "pack-fonts-cjk": "^1.0.0",
            },
            "steps": [
                {
                    "step_id": "presenter_pkg",
                    "op": "media.presenter_package",
                    "params": {
                        "input_file": video_token,
                        "packaging_mode": pmode,
                        "enhance_options": enh_opts,
                        "title": str(title or "").strip()[:42],
                        "body": str(source_text or "").strip(),
                        "aspect_ratio": aspect,
                        "accent_color": accent,
                        "duration_sec": round(dur_est, 2),
                        "callouts": callouts,
                    },
                },
                {
                    "step_id": "probe_output",
                    "op": "media.probe",
                    "params": {"input_file": "@step:presenter_pkg.video_path"},
                },
            ],
        }
        audit_execution_plan(plan)
        return plan
    if ck == "guizang_html_card":
        return compile_guizang_html_card_plan(
            job_id=job_id, skill_id=sid, title=title, source_text=source_text, options=options
        )
    if ck == "local_media_transcribe":
        token = video_token or image_token
        if not token:
            raise HTTPException(422, "本机音视频转写需要先选择一个视频或音频入参")
        return compile_local_transcribe_plan(job_id=job_id, skill_id=sid, media_token=token)
    # Default fallback for image card custom skills
    return compile_social_card_plan(
        job_id=job_id, title=title, source_text=source_text, image_token=image_token, options=options
    )


OFFICIAL_BASELINE_VIDEO_SKILL_IDS: tuple[str, ...] = (
    "copy-pixel-explainer",
    "copy-framevideo-compositor",
)


def _materialize_baseline_studio_skill(entry: dict[str, Any]) -> dict[str, Any]:
    """Synthesize a published-equivalent studio skill dict from LEGACY_SKILLS without requiring DB onboarding."""
    sid = str(entry["skill_id"])
    return {
        "id": sid,
        "legacy_id": str(entry.get("legacy_id") or ""),
        "name": str(entry.get("name") or sid),
        "summary": str(entry.get("summary") or entry.get("name") or ""),
        "description": str(entry.get("description") or entry.get("summary") or entry.get("name") or ""),
        "family": str(entry.get("family") or "video"),
        "execution_mode": str(entry.get("execution_mode") or "client_hybrid"),
        "compiler_kind": str(entry.get("compiler_kind") or ""),
        "required_packs": list(entry.get("required_packs") or []),
        "optional_packs": list(entry.get("optional_packs") or []),
        "tags": dict(entry.get("default_tags") or {}),
        "status": "lab_published",
        "builtin_baseline": True,
    }


def list_official_baseline_video_skills() -> list[dict[str, Any]]:
    """Return official baseline video skills (pixel + digital human) so main video catalog never drops them."""
    by_sid = {str(item.get("skill_id") or ""): item for item in LEGACY_SKILL_CATALOG}
    out: list[dict[str, Any]] = []
    for sid in OFFICIAL_BASELINE_VIDEO_SKILL_IDS:
        entry = by_sid.get(sid)
        if entry:
            out.append(_materialize_baseline_studio_skill(entry))
    return out


def get_official_baseline_studio_skill(skill_id: str) -> dict[str, Any] | None:
    sid = str(skill_id or "").strip()
    if sid not in OFFICIAL_BASELINE_VIDEO_SKILL_IDS:
        return None
    for item in LEGACY_SKILL_CATALOG:
        if str(item.get("skill_id") or "") == sid:
            return _materialize_baseline_studio_skill(item)
    return None


def list_studio_skills(db, *, only_published: bool = False) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(Record).where(Record.kind == STUDIO_SKILL_KIND).order_by(Record.updated_at.desc())
    ).all()
    items = [dict(r.payload or {}) for r in rows]
    if only_published:
        items = [x for x in items if x.get("status") == "lab_published"]
    return items
