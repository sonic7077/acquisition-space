"""Lightweight DB registry for thick-client tool capabilities (Table 1) and Skill tool demands (Table 2).

Serves as the shared data foundation for AI-assisted Skill onboarding (`skills/skill-onboarding-importer/SKILL.md`)
and thick-client tool-stack standardization decisions.
"""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from ..db import Record, User, now
from .demo_storage import get_workshop_cos_client, workshop_cos_prefix
from .packs import DEFAULT_CLIENT_PLATFORMS, STANDARD_PACK_SPECS, hydrate_catalog_from_cos, load_pack_catalog

CLIENT_TOOL_KIND = "workshop_client_tool_capabilities"
SKILL_TOOL_DEMAND_KIND = "workshop_skill_tool_demands"
TOOL_COS_ARTIFACT_KIND = "workshop_tool_cos_artifacts"
RUNTIME_POLICY_KIND = "workshop_runtime_policy"

DEFAULT_RUNTIME_POLICY: dict[str, Any] = {
    "auto_hot_upgrade": True,
    "idle_upgrade_seconds": 60,
    "client_preprocess_enabled": True,
    "extra_browser_paths": [],
    "extra_font_paths": [],
    "cos_download_timeout_sec": 180.0,
    "cos_download_retries": 3,
    "ffmpeg_threads": 0,
    "cdp_max_chunks": 0,
    "job_timeout_sec": 1800,
    "presenter_enhanced_default": True,
    "segmented_director_enabled": True,
    "segmented_director_threshold_sec": 60,
    "segmented_director_max_workers": 3,
}

PACK_TO_TOOL_ID: dict[str, str] = {
    "pack-media-core": "media.ffmpeg",
    "pack-web-render": "browser.chromium_cdp",
    "pack-browser-shell": "browser.chromium_cdp",
    "pack-fonts-cjk": "fonts.cjk",
    "pack-fonts-web": "fonts.web",
    "pack-audio-assets": "audio.bgm_assets",
    "pack-pixel-jaycen": "runtime.python_pixel_jaycen",
    "pack-asr-local": "asr.whisper_cpp",
}


DEFAULT_CLIENT_TOOLS: list[dict[str, Any]] = [
    {
        "tool_id": "media.ffmpeg",
        "name": "FFmpeg / FFprobe 多媒体引擎",
        "domain": "media_processing",
        "pack_id": "pack-media-core",
        "size_mb_estimate": 38.0,
        "supported_os": ["darwin-arm64", "darwin-x86_64", "win32-x64"],
        "min_agent_version": "3.1.0",
        "replaces_aliases": ["ffmpeg", "ffprobe", "moviepy", "pyav", "avconv"],
        "invocation_contract": "media.video_polish / render.timeline_video / render.pixel_video",
        "status": "active",
        "notes": "厚客户端标准音视频封装、抽帧、混音、字幕烧录与编码底座。",
    },
    {
        "tool_id": "browser.chromium_cdp",
        "name": "本机 Chromium / Edge CDP 渲染壳",
        "domain": "browser_rendering",
        "pack_id": "pack-browser-shell",
        "size_mb_estimate": 0.0,
        "supported_os": ["darwin-arm64", "darwin-x86_64", "win32-x64"],
        "min_agent_version": "3.6.0",
        "replaces_aliases": [
            "playwright",
            "puppeteer",
            "chromium",
            "chrome",
            "hyperframes-browser",
            "html2image",
            "selenium",
        ],
        "invocation_contract": "render.html_snapshot / render.timeline_video (CDP Page.captureScreenshot)",
        "status": "active",
        "notes": "优先零体积复用本机已装 Chrome/Edge，经统一 CDP 通道输出矢量/SVG/Canvas/HTML 帧与多页卡片。",
    },
    {
        "tool_id": "asr.whisper_cpp",
        "name": "Whisper.cpp 本地语音识别与高精度对齐",
        "domain": "speech_asr",
        "pack_id": "pack-asr-local",
        "size_mb_estimate": 95.0,
        "supported_os": ["darwin-arm64", "darwin-x86_64", "win32-x64"],
        "min_agent_version": "3.4.0",
        "replaces_aliases": ["whisper", "faster-whisper", "whisper.cpp", "openai-whisper"],
        "invocation_contract": "asr.whisper_transcribe / render.timeline_video (client_preprocess)",
        "status": "active",
        "notes": "用于本地音视频转写与平涂/导图/蓝书客户端高精度逐字时间戳增强。",
    },
    {
        "tool_id": "fonts.cjk",
        "name": "中文字体标准包（思源黑体/Noto Sans SC）",
        "domain": "typography",
        "pack_id": "pack-fonts-cjk",
        "size_mb_estimate": 22.0,
        "supported_os": ["noarch"],
        "min_agent_version": "3.1.0",
        "replaces_aliases": ["noto-sans-sc", "source-han-sans", "cjk-fonts"],
        "invocation_contract": "render.html_snapshot / render.timeline_video / render.pixel_video",
        "status": "active",
        "notes": "保证 macOS / Windows 跨平台中文字形一致，防止豆腐块与换行漂移。",
    },
    {
        "tool_id": "fonts.web",
        "name": "Web / 导图 / 信息图扩展字体包",
        "domain": "typography",
        "pack_id": "pack-fonts-web",
        "size_mb_estimate": 18.0,
        "supported_os": ["noarch"],
        "min_agent_version": "3.7.0",
        "replaces_aliases": ["web-fonts", "markmap-fonts", "katex-fonts"],
        "invocation_contract": "render.timeline_video",
        "status": "active",
        "notes": "供 Flat / Markmap / Lanshu 本地 HTML/SVG 舞台使用。",
    },
    {
        "tool_id": "image.pillow",
        "name": "Pillow 图像合成与封面处理",
        "domain": "image_composition",
        "pack_id": "builtin-desktop",
        "size_mb_estimate": 0.0,
        "supported_os": ["darwin-arm64", "darwin-x86_64", "win32-x64"],
        "min_agent_version": "3.1.0",
        "replaces_aliases": ["pillow", "pil", "sharp", "imagemagick"],
        "invocation_contract": "image.compose / render.pixel_video",
        "status": "active",
        "notes": "桌面执行端内置标准图像处理库，无需额外安装。",
    },
    {
        "tool_id": "audio.bgm_assets",
        "name": "内置免版权 BGM 音频资产包",
        "domain": "audio_assets",
        "pack_id": "pack-audio-assets",
        "size_mb_estimate": 4.0,
        "supported_os": ["noarch"],
        "min_agent_version": "3.7.0",
        "replaces_aliases": ["bgm", "royalty-free-bgm"],
        "invocation_contract": "render.timeline_video / media.video_polish",
        "status": "active",
        "notes": "客户端混音直读本地 BGM 资产，减少云端传输体积。",
    },
    {
        "tool_id": "runtime.python_pixel_jaycen",
        "name": "Jaycen v5 像素精灵渲染灵魂包（noarch）",
        "domain": "pixel_art_engine",
        "pack_id": "pack-pixel-jaycen",
        "size_mb_estimate": 8.0,
        "supported_os": ["noarch"],
        "min_agent_version": "3.10.0",
        "replaces_aliases": ["jaycen-v5", "pixel-video", "zpix-pixel-renderer"],
        "invocation_contract": "render.pixel_video",
        "status": "active",
        "notes": "封装 scripts/jaycen_upstream（含 Zpix.ttf 像素字与像素舞台套件），纯 Python + Pillow + FFmpeg 跨平台渲染，不降低像素风画质。",
    },
]


DEFAULT_SKILL_TOOL_DEMANDS: list[dict[str, Any]] = [
    {
        "skill_id": "workshop-timeline-flat",
        "skill_name": "平涂矢量科普动画（Flat）",
        "source_path": "scripts/flat_video.py",
        "execution_mode": "client_hybrid",
        "modality": "video",
        "required_tools": [
            {"tool_id": "browser.chromium_cdp", "domain": "browser_rendering", "purpose": "SVG/Canvas 矢量舞台逐帧截图", "mandatory": True},
            {"tool_id": "media.ffmpeg", "domain": "media_processing", "purpose": "混音、字幕封装与 MP4 编码", "mandatory": True},
            {"tool_id": "fonts.cjk", "domain": "typography", "purpose": "中文字体渲染", "mandatory": True},
            {"tool_id": "fonts.web", "domain": "typography", "purpose": "舞台扩展字体", "mandatory": False},
            {"tool_id": "asr.whisper_cpp", "domain": "speech_asr", "purpose": "高精度逐字时间戳增强", "mandatory": False},
            {"tool_id": "audio.bgm_assets", "domain": "audio_assets", "purpose": "本地 BGM 混音", "mandatory": False},
        ],
        "notes": "云端负责 TTS 与 AI 导演分镜，厚客户端完成逐字增强与 100% 画面/编码渲染。",
    },
    {
        "skill_id": "workshop-timeline-markmap",
        "skill_name": "思维导图动画（Markmap）",
        "source_path": "scripts/markmap_video.py",
        "execution_mode": "client_hybrid",
        "modality": "video",
        "required_tools": [
            {"tool_id": "browser.chromium_cdp", "domain": "browser_rendering", "purpose": "Markmap 白板/手绘动画逐帧渲染", "mandatory": True},
            {"tool_id": "media.ffmpeg", "domain": "media_processing", "purpose": "视频编码与音画封装", "mandatory": True},
            {"tool_id": "fonts.cjk", "domain": "typography", "purpose": "导图节点与三行名牌中文字体", "mandatory": True},
            {"tool_id": "fonts.web", "domain": "typography", "purpose": "手绘与信息图字体", "mandatory": False},
            {"tool_id": "asr.whisper_cpp", "domain": "speech_asr", "purpose": "高精度逐字对齐", "mandatory": False},
        ],
        "notes": "已与上游同步 clean 白板极简模式和三行专家名牌，双端单一真源。",
    },
    {
        "skill_id": "workshop-timeline-lanshu",
        "skill_name": "蓝书信息图动画（Lanshu / HyperFrames）",
        "source_path": "scripts/lanshu_video.py",
        "execution_mode": "client_hybrid",
        "modality": "video",
        "required_tools": [
            {"tool_id": "browser.chromium_cdp", "domain": "browser_rendering", "purpose": "HyperFrames HTML/GSAP 舞台逐帧渲染", "mandatory": True},
            {"tool_id": "media.ffmpeg", "domain": "media_processing", "purpose": "音画合流与多分辨率导出", "mandatory": True},
            {"tool_id": "fonts.cjk", "domain": "typography", "purpose": "信息图中文排版", "mandatory": True},
            {"tool_id": "fonts.web", "domain": "typography", "purpose": "信息图扩展字体", "mandatory": False},
            {"tool_id": "asr.whisper_cpp", "domain": "speech_asr", "purpose": "高精度逐字增强", "mandatory": False},
            {"tool_id": "audio.bgm_assets", "domain": "audio_assets", "purpose": "本地 BGM 混音", "mandatory": False},
        ],
        "notes": "支持全部 10 款蓝书主题与 ai/refined 双档画质。",
    },
    {
        "skill_id": "copy-pixel-explainer",
        "skill_name": "像素科普动画（Jaycen v5）",
        "source_path": "scripts/pixel_video.py",
        "execution_mode": "client_hybrid",
        "modality": "video",
        "required_tools": [
            {"tool_id": "runtime.python_pixel_jaycen", "domain": "pixel_art_engine", "purpose": "Jaycen v5 像素精灵/场景/转场核心渲染引擎", "mandatory": True},
            {"tool_id": "image.pillow", "domain": "image_composition", "purpose": "像素画布与精灵帧绘制", "mandatory": True},
            {"tool_id": "media.ffmpeg", "domain": "media_processing", "purpose": "原始帧流编码与配音/BGM 混音", "mandatory": True},
            {"tool_id": "fonts.cjk", "domain": "typography", "purpose": "中文兜底字体", "mandatory": False},
        ],
        "notes": "通过 pack-pixel-jaycen 完整保留原版像素动画灵魂，废除早期静态滑块降级。",
    },
    {
        "skill_id": "copy-guizang-social-card",
        "skill_name": "归藏多页小红书卡片（Guizang Card）",
        "source_path": "skills_upstream/guizang-social-card/SKILL.md",
        "execution_mode": "client_hybrid",
        "modality": "image",
        "required_tools": [
            {"tool_id": "browser.chromium_cdp", "domain": "browser_rendering", "purpose": "多页 3:4 HTML 卡片高清截图", "mandatory": True},
            {"tool_id": "fonts.cjk", "domain": "typography", "purpose": "中文字体渲染", "mandatory": True},
        ],
        "notes": "已升级为封面 + 多页信息卡片组图编译，非单张硬编码。",
    },
    {
        "skill_id": "copy-framevideo-compositor",
        "skill_name": "数字人成片二次加工（FrameVideo Polish）",
        "source_path": "backend/app/framevideo.py",
        "execution_mode": "client_hybrid",
        "modality": "video",
        "required_tools": [
            {"tool_id": "media.ffmpeg", "domain": "media_processing", "purpose": "已有数字人成片本机烧字、BGM 混音与多端转码", "mandatory": True},
            {"tool_id": "fonts.cjk", "domain": "typography", "purpose": "字幕与封面中文渲染", "mandatory": True},
            {"tool_id": "image.pillow", "domain": "image_composition", "purpose": "封面合成", "mandatory": False},
        ],
        "notes": "云端数字人接口出底片，厚客户端做二次加工；无视频输入时明确提示，不做假静态图替代。",
    },
    {
        "skill_id": "copy-baoyu-xhs-images",
        "skill_name": "宝玉小红书系列图文（Baoyu XHS Images）",
        "source_path": "skills_upstream/baoyu-xhs-images/SKILL.md",
        "execution_mode": "cloud_only",
        "modality": "image",
        "required_tools": [],
        "notes": "复用 backend/app/baoyu_skill.py，云端 AI 生图直出，零本机工具依赖。",
    },
    {
        "skill_id": "copy-baoyu-infographic",
        "skill_name": "宝玉专业信息图（Baoyu Infographic）",
        "source_path": "skills_upstream/baoyu-infographic/SKILL.md",
        "execution_mode": "cloud_only",
        "modality": "image",
        "required_tools": [],
        "notes": "复用 backend/app/baoyu_skill.py，云端 21 布局 × 20 风格生图，零本机工具依赖。",
    },
    {
        "skill_id": "copy-baoyu-cover-image",
        "skill_name": "宝玉文章封面图（Baoyu Cover Image）",
        "source_path": "skills_upstream/baoyu-cover-image/SKILL.md",
        "execution_mode": "cloud_only",
        "modality": "image",
        "required_tools": [],
        "notes": "复用 backend/app/baoyu_skill.py，云端 5 维封面生成，零本机工具依赖。",
    },
    {
        "skill_id": "copy-42-mofang",
        "skill_name": "42魔方公众号排版（42-Mofang）",
        "source_path": "skills_upstream/42-mofang/SKILL.md",
        "execution_mode": "cloud_only",
        "modality": "text",
        "required_tools": [],
        "notes": "复用 backend/app/mofang_skill.py，纯文本与公众号 HTML 主题编译，零本机工具依赖。",
    },
    {
        "skill_id": "copy-gameworld-science-koubo",
        "skill_name": "游戏世界观科普口播（Gameworld Science）",
        "source_path": "skills/gameworld-science-koubo/SKILL.md",
        "execution_mode": "cloud_only",
        "modality": "text",
        "required_tools": [],
        "notes": "复用 backend/app/integrations/writing_skills.py，纯云端文本写作 Skill。",
    },
    {
        "skill_id": "copy-kepu-caption-formula",
        "skill_name": "科普信息图解说文案（Kepu Caption）",
        "source_path": "skills/kepu-caption-formula/SKILL.md",
        "execution_mode": "cloud_only",
        "modality": "text",
        "required_tools": [],
        "notes": "复用 backend/app/integrations/writing_skills.py，纯云端文本写作 Skill。",
    },
    {
        "skill_id": "copy-writing-agent-pro",
        "skill_name": "爆款公众号写作专家（Writing Agent Pro）",
        "source_path": "skills/writing-agent-pro/SKILL.md",
        "execution_mode": "cloud_only",
        "modality": "text",
        "required_tools": [],
        "notes": "复用 backend/app/integrations/writing_skills.py，纯云端文本写作 Skill。",
    },
]


def _tool_record_id(tool_id: str) -> str:
    return f"toolcap:{tool_id.strip()}"


def _skill_demand_record_id(skill_id: str) -> str:
    return f"skilltool:{skill_id.strip()}"


def list_client_tools(db) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {t["tool_id"]: deepcopy(t) for t in DEFAULT_CLIENT_TOOLS}
    rows = db.scalars(select(Record).where(Record.kind == CLIENT_TOOL_KIND)).all()
    for r in rows:
        p = dict(r.payload or {})
        tid = str(p.get("tool_id") or "").strip()
        if not tid:
            continue
        base = merged.get(tid, {})
        merged[tid] = {**base, **p, "tool_id": tid, "persisted": True}
    return sorted(merged.values(), key=lambda x: (str(x.get("domain") or ""), str(x.get("tool_id") or "")))


def upsert_client_tool(db, user: User, tool_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    clean_id = str(tool_id or "").strip()
    if not clean_id:
        raise ValueError("tool_id 不能为空")
    rec_id = _tool_record_id(clean_id)
    row = db.get(Record, rec_id)
    default_base = next((deepcopy(t) for t in DEFAULT_CLIENT_TOOLS if t["tool_id"] == clean_id), {})
    existing = dict(row.payload or {}) if row else default_base
    ts = now()
    merged = {
        **existing,
        **{k: v for k, v in payload.items() if v is not None},
        "tool_id": clean_id,
        "updated_by": user.id,
        "updated_at": ts,
    }
    if not merged.get("created_at"):
        merged["created_at"] = ts
    if row is None:
        row = Record(
            id=rec_id,
            kind=CLIENT_TOOL_KIND,
            owner_id=user.id,
            payload=merged,
            created_at=ts,
            updated_at=ts,
        )
        db.add(row)
    else:
        row.payload = merged
        flag_modified(row, "payload")
        row.updated_at = ts
    db.commit()
    return {**merged, "persisted": True}


def list_skill_tool_demands(db) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {s["skill_id"]: deepcopy(s) for s in DEFAULT_SKILL_TOOL_DEMANDS}
    rows = db.scalars(select(Record).where(Record.kind == SKILL_TOOL_DEMAND_KIND)).all()
    for r in rows:
        p = dict(r.payload or {})
        sid = str(p.get("skill_id") or "").strip()
        if not sid:
            continue
        base = merged.get(sid, {})
        merged[sid] = {**base, **p, "skill_id": sid, "persisted": True}

    # Merge full catalog metadata (tags, input_modalities, output_modalities, studio status) from LEGACY_SKILL_CATALOG,
    # PILOT_SKILLS, and DB studio skills so EVERY onboarded Skill appears with rich metadata.
    from .skills import PILOT_SKILLS
    from .studio import LEGACY_SKILL_CATALOG, STUDIO_SKILL_KIND

    tool_name_map = {t["tool_id"]: t["name"] for t in DEFAULT_CLIENT_TOOLS}
    pack_to_tool_meta = {
        "pack-media-core": {"tool_id": "media.ffmpeg", "domain": "media_processing", "purpose": "本地音视频封装与转码"},
        "pack-web-render": {"tool_id": "browser.chromium_cdp", "domain": "browser_rendering", "purpose": "本地无头浏览器渲染"},
        "pack-browser-shell": {"tool_id": "browser.chromium_cdp", "domain": "browser_rendering", "purpose": "裸机便携无头浏览器兜底"},
        "pack-fonts-cjk": {"tool_id": "fonts.cjk", "domain": "typography", "purpose": "中文字体渲染"},
        "pack-fonts-web": {"tool_id": "fonts.web", "domain": "typography", "purpose": "Web/导图/信息图扩展字体"},
        "pack-audio-assets": {"tool_id": "audio.bgm_assets", "domain": "audio_assets", "purpose": "本地 BGM 与音效素材"},
        "pack-pixel-jaycen": {"tool_id": "runtime.python_pixel_jaycen", "domain": "pixel_art_engine", "purpose": "Jaycen v5 像素渲染灵魂包"},
        "pack-asr-local": {"tool_id": "asr.whisper_cpp", "domain": "speech_asr", "purpose": "本地语音转写与高精度逐字对齐"},
    }
    alias_canonical = {
        "copy-flat-vector-video": "workshop-timeline-flat",
        "copy-markmap-mindmap-video": "workshop-timeline-markmap",
        "copy-lanshu-explainer": "workshop-timeline-lanshu",
    }

    def _derive_tools_from_packs(req_packs: list[str], opt_packs: list[str]) -> list[dict[str, Any]]:
        seen: set[str] = set()
        out: list[dict[str, Any]] = []
        for is_req, plist in ((True, req_packs), (False, opt_packs)):
            for pid in plist or []:
                meta = pack_to_tool_meta.get(str(pid))
                if not meta or meta["tool_id"] in seen:
                    continue
                seen.add(meta["tool_id"])
                out.append({**meta, "mandatory": is_req})
        return out

    catalog_meta_by_id: dict[str, dict[str, Any]] = {}
    for item in PILOT_SKILLS:
        sid = str(item.get("id") or "").strip()
        if not sid:
            continue
        catalog_meta_by_id[sid] = {
            "skill_id": sid,
            "skill_name": str(item.get("name") or sid),
            "family": "video" if "video" in sid or "timeline" in sid else ("image" if "card" in sid else "text"),
            "execution_mode": str(item.get("execution_mode") or "client_hybrid"),
            "tags": dict(item.get("tags") or {}),
            "required_packs": list(item.get("required_packs") or []),
            "optional_packs": list(item.get("optional_packs") or []),
            "source_path": "backend/app/local_workshop/skills.py",
            "status": "pilot_published",
        }
    for item in LEGACY_SKILL_CATALOG:
        raw_sid = str(item.get("skill_id") or "").strip()
        if not raw_sid:
            continue
        sid = alias_canonical.get(raw_sid, raw_sid)
        tags = dict(item.get("default_tags") or {})
        prev = catalog_meta_by_id.get(sid, {})
        catalog_meta_by_id[sid] = {
            **prev,
            "skill_id": sid,
            "skill_name": str(merged.get(sid, {}).get("skill_name") or item.get("name") or prev.get("skill_name") or sid),
            "family": str(item.get("family") or prev.get("family") or "text"),
            "execution_mode": str(item.get("execution_mode") or prev.get("execution_mode") or "cloud_only"),
            "tags": {**(prev.get("tags") or {}), **tags},
            "required_packs": list(item.get("required_packs") or prev.get("required_packs") or []),
            "optional_packs": list(item.get("optional_packs") or prev.get("optional_packs") or []),
            "source_path": str((item.get("source_files") or [""])[0] or prev.get("source_path") or ""),
            "status": prev.get("status") or "catalog",
        }
    studio_rows = db.scalars(select(Record).where(Record.kind == STUDIO_SKILL_KIND)).all()
    for sr_row in studio_rows:
        sp = dict(sr_row.payload or {})
        raw_sid = str(sp.get("id") or sr_row.id or "").strip()
        if not raw_sid:
            continue
        sid = alias_canonical.get(raw_sid, raw_sid)
        prev = catalog_meta_by_id.get(sid, {})
        catalog_meta_by_id[sid] = {
            **prev,
            "skill_id": sid,
            "skill_name": str(merged.get(sid, {}).get("skill_name") or sp.get("name") or prev.get("skill_name") or sid),
            "family": str(sp.get("family") or prev.get("family") or "text"),
            "execution_mode": str(sp.get("execution_mode") or prev.get("execution_mode") or "cloud_only"),
            "tags": {**(prev.get("tags") or {}), **(sp.get("tags") or {})},
            "required_packs": list(sp.get("required_packs") or prev.get("required_packs") or []),
            "optional_packs": list(sp.get("optional_packs") or prev.get("optional_packs") or []),
            "source_path": str(prev.get("source_path") or ""),
            "status": str(sp.get("status") or prev.get("status") or "draft"),
        }

    for sid, cmeta in catalog_meta_by_id.items():
        cur = merged.get(sid)
        if cur is None:
            inferred_tools = _derive_tools_from_packs(cmeta.get("required_packs") or [], cmeta.get("optional_packs") or [])
            cur = {
                "skill_id": sid,
                "skill_name": cmeta["skill_name"],
                "source_path": cmeta.get("source_path") or "",
                "execution_mode": cmeta["execution_mode"],
                "modality": cmeta.get("family") or "text",
                "required_tools": inferred_tools,
                "notes": "",
            }
            merged[sid] = cur
        tags_obj = dict(cmeta.get("tags") or {})
        cur["family"] = str(cur.get("family") or cmeta.get("family") or cur.get("modality") or "text")
        cur["status"] = str(cmeta.get("status") or cur.get("status") or "catalog")
        cur["input_modalities"] = list(cur.get("input_modalities") or tags_obj.get("input_modalities") or ["text"])
        cur["output_modalities"] = list(cur.get("output_modalities") or tags_obj.get("output_modalities") or [])
        cur["target_channels"] = list(cur.get("target_channels") or tags_obj.get("target_channels") or [])
        cur["content_scenarios"] = list(cur.get("content_scenarios") or tags_obj.get("content_scenarios") or [])
        cur["tags"] = {
            "target_channels": cur["target_channels"],
            "content_scenarios": cur["content_scenarios"],
        }

    for cur in merged.values():
        mode = str(cur.get("execution_mode") or "cloud_only")
        cur["supports_thick_client"] = mode == "client_hybrid"
        cur.setdefault("input_modalities", ["text"])
        cur.setdefault("output_modalities", [])
        cur.setdefault("target_channels", [])
        cur.setdefault("content_scenarios", [])
        cur.setdefault("tags", {"target_channels": cur["target_channels"], "content_scenarios": cur["content_scenarios"]})
        enriched_reqs: list[dict[str, Any]] = []
        for req in cur.get("required_tools") or []:
            if isinstance(req, dict):
                tid = str(req.get("tool_id") or "")
                enriched_reqs.append({**req, "tool_name": str(req.get("tool_name") or tool_name_map.get(tid) or tid)})
        cur["required_tools"] = enriched_reqs

    return sorted(
        merged.values(),
        key=lambda x: (not bool(x.get("supports_thick_client")), str(x.get("family") or ""), str(x.get("skill_id") or "")),
    )


def upsert_skill_tool_demand(db, user: User, skill_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    clean_id = str(skill_id or "").strip()
    if not clean_id:
        raise ValueError("skill_id 不能为空")
    rec_id = _skill_demand_record_id(clean_id)
    row = db.get(Record, rec_id)
    default_base = next((deepcopy(s) for s in DEFAULT_SKILL_TOOL_DEMANDS if s["skill_id"] == clean_id), {})
    existing = dict(row.payload or {}) if row else default_base
    ts = now()
    merged = {
        **existing,
        **{k: v for k, v in payload.items() if v is not None},
        "skill_id": clean_id,
        "updated_by": user.id,
        "updated_at": ts,
    }
    if not merged.get("created_at"):
        merged["created_at"] = ts
    if row is None:
        row = Record(
            id=rec_id,
            kind=SKILL_TOOL_DEMAND_KIND,
            owner_id=user.id,
            payload=merged,
            created_at=ts,
            updated_at=ts,
        )
        db.add(row)
    else:
        row.payload = merged
        flag_modified(row, "payload")
        row.updated_at = ts
    db.commit()
    return {**merged, "persisted": True}


def _cos_artifact_record_id(artifact_key: str) -> str:
    return f"toolcos:{artifact_key.strip()}"


def _expected_platforms_for_pack(spec: dict[str, Any]) -> list[str]:
    if not spec.get("arch_scoped", True):
        return ["noarch"]
    return list(DEFAULT_CLIENT_PLATFORMS)


def _build_cos_url(bucket: str, region: str, cos_object_key: str) -> str:
    b = str(bucket or "").strip()
    r = str(region or "ap-beijing").strip() or "ap-beijing"
    k = str(cos_object_key or "").strip().lstrip("/")
    if not (b and k):
        return ""
    return f"https://{b}.cos.{r}.myqcloud.com/{k}"


def list_tool_cos_artifacts(db, *, data_dir: Path | None = None) -> list[dict[str, Any]]:
    """Table 3: Concrete COS/OSS artifact matrix across every standard pack × target platform."""
    cos = get_workshop_cos_client(data_dir) if data_dir is not None else None
    bucket = str(getattr(cos, "bucket", "") or "").strip()
    region = str(getattr(cos, "region", "") or "ap-beijing").strip()
    prefix = workshop_cos_prefix("plugin-packs")
    catalog = load_pack_catalog(data_dir) if data_dir is not None else {"packs": {}}
    cat_packs = catalog.get("packs") if isinstance(catalog, dict) else {}

    merged: dict[str, dict[str, Any]] = {}
    for pack_id, spec in STANDARD_PACK_SPECS.items():
        expected_ver = str(spec.get("default_version") or "1.0.0")
        tool_id = PACK_TO_TOOL_ID.get(pack_id, pack_id)
        opt_only = bool(spec.get("optional_only", False))
        cat_arts = ((cat_packs or {}).get(pack_id) or {}).get("artifacts") or {}
        plats = list(dict.fromkeys([*_expected_platforms_for_pack(spec), *list(cat_arts.keys())]))
        for plat in plats:
            art = cat_arts.get(plat) if isinstance(cat_arts.get(plat), dict) else None
            actual_ver = str((art or {}).get("version") or expected_ver)
            cos_key = str((art or {}).get("cos_object_key") or "").strip()
            expected_key = f"{prefix}/{pack_id}/{expected_ver}/{plat}/{pack_id}-{expected_ver}-{plat}.tar.gz"
            size_bytes = int((art or {}).get("size_bytes") or 0)
            sha256 = str((art or {}).get("sha256") or "")
            storage_mode = str((art or {}).get("storage_mode") or ("missing" if not art else "local_server"))
            if cos_key and size_bytes > 0 and sha256:
                status = "ready" if actual_ver == expected_ver else "outdated"
            elif art and size_bytes > 0:
                status = "local_only"
            else:
                status = "missing"
            key = f"{pack_id}:{expected_ver}:{plat}"
            merged[key] = {
                "artifact_key": key,
                "tool_id": tool_id,
                "pack_id": pack_id,
                "pack_name": str(spec.get("name") or pack_id),
                "expected_version": expected_ver,
                "version": actual_ver if art else "",
                "platform": plat,
                "optional_only": opt_only,
                "browser_fallback_only": bool(spec.get("browser_fallback_only", False)),
                "storage_mode": storage_mode,
                "bucket": bucket,
                "region": region if bucket else "",
                "cos_object_key": cos_key or expected_key,
                "cos_url": _build_cos_url(bucket, region, cos_key) if cos_key else "",
                "sha256": sha256,
                "size_bytes": size_bytes,
                "size_mb": round(size_bytes / (1024 * 1024), 2) if size_bytes > 0 else 0.0,
                "status": status,
                "source_mirror": str((art or {}).get("built_from") or ""),
                "uploaded_at": str((art or {}).get("cos_synced_at") or ""),
                "verified_at": str((art or {}).get("cos_synced_at") or ""),
                "persisted": False,
            }

    rows = db.scalars(select(Record).where(Record.kind == TOOL_COS_ARTIFACT_KIND)).all()
    for r in rows:
        p = dict(r.payload or {})
        akey = str(p.get("artifact_key") or "").strip()
        if not akey:
            continue
        base = merged.get(akey, {})
        # Live COS catalog status takes precedence if base already verified live COS object, else overlay persisted DB row
        if base and base.get("status") == "ready":
            combined = {
                **p,
                **base,
                "source_mirror": base.get("source_mirror") or p.get("source_mirror") or "",
                "persisted": True,
            }
        else:
            combined = {**base, **p, "artifact_key": akey, "persisted": True}
        merged[akey] = combined

    return sorted(
        merged.values(),
        key=lambda x: (
            bool(x.get("optional_only", False)),
            str(x.get("pack_id") or ""),
            str(x.get("platform") or ""),
        ),
    )


def upsert_tool_cos_artifact(db, user: User, artifact_key: str, payload: dict[str, Any]) -> dict[str, Any]:
    clean_key = str(artifact_key or "").strip()
    if not clean_key:
        raise ValueError("artifact_key 不能为空")
    rec_id = _cos_artifact_record_id(clean_key)
    row = db.get(Record, rec_id)
    existing = dict(row.payload or {}) if row else {}
    ts = now()
    merged = {
        **existing,
        **{k: v for k, v in payload.items() if v is not None},
        "artifact_key": clean_key,
        "updated_by": user.id,
        "updated_at": ts,
    }
    if merged.get("size_bytes") is not None:
        merged["size_mb"] = round(int(merged["size_bytes"]) / (1024 * 1024), 2)
    if merged.get("bucket") and merged.get("cos_object_key") and not merged.get("cos_url"):
        merged["cos_url"] = _build_cos_url(
            str(merged.get("bucket") or ""),
            str(merged.get("region") or "ap-beijing"),
            str(merged.get("cos_object_key") or ""),
        )
    if not merged.get("created_at"):
        merged["created_at"] = ts
    if row is None:
        row = Record(
            id=rec_id,
            kind=TOOL_COS_ARTIFACT_KIND,
            owner_id=user.id,
            payload=merged,
            created_at=ts,
            updated_at=ts,
        )
        db.add(row)
    else:
        row.payload = merged
        flag_modified(row, "payload")
        row.updated_at = ts
    db.commit()
    return {**merged, "persisted": True}


def sync_tool_cos_artifacts_from_catalog(
    db,
    user: User,
    data_dir: Path,
    *,
    hydrate_cos: bool = True,
) -> dict[str, Any]:
    """Metadata-only sync from COS `catalog.json` into Table 3 (`workshop_tool_cos_artifacts`)."""
    if hydrate_cos:
        hydrate_catalog_from_cos(data_dir)
    artifacts = list_tool_cos_artifacts(db, data_dir=data_dir)
    synced = 0
    for art in artifacts:
        upsert_tool_cos_artifact(
            db,
            user,
            art["artifact_key"],
            {
                "tool_id": art["tool_id"],
                "pack_id": art["pack_id"],
                "pack_name": art.get("pack_name"),
                "expected_version": art["expected_version"],
                "version": art["version"],
                "platform": art["platform"],
                "optional_only": art["optional_only"],
                "storage_mode": art["storage_mode"],
                "bucket": art["bucket"],
                "region": art["region"],
                "cos_object_key": art["cos_object_key"],
                "cos_url": art["cos_url"],
                "sha256": art["sha256"],
                "size_bytes": art["size_bytes"],
                "status": art["status"],
                "source_mirror": art.get("source_mirror") or "",
                "uploaded_at": art.get("uploaded_at") or "",
                "verified_at": now() if art["status"] == "ready" else (art.get("verified_at") or ""),
            },
        )
        synced += 1
    return {
        "ok": True,
        "synced_count": synced,
        "ready_count": sum(1 for a in artifacts if a["status"] == "ready"),
        "missing_count": sum(1 for a in artifacts if a["status"] != "ready"),
        "tool_cos_artifacts": list_tool_cos_artifacts(db, data_dir=data_dir),
    }


def get_tool_landscape_snapshot(db, *, data_dir: Path | None = None) -> dict[str, Any]:
    """Return Table 1 (client tools), Table 2 (skill tool demands), Table 3 (tool COS artifacts), and summaries."""
    tools = list_client_tools(db)
    demands = list_skill_tool_demands(db)
    cos_artifacts = list_tool_cos_artifacts(db, data_dir=data_dir)

    active_tool_ids = {t["tool_id"] for t in tools if str(t.get("status") or "active") == "active"}
    tools_by_domain: dict[str, list[dict[str, Any]]] = {}
    for t in tools:
        dom = str(t.get("domain") or "other")
        tools_by_domain.setdefault(dom, []).append(t)

    domain_usage: dict[str, dict[str, Any]] = {}
    for dom, dom_tools in tools_by_domain.items():
        domain_usage[dom] = {
            "domain": dom,
            "supported_tools": [t["tool_id"] for t in dom_tools if str(t.get("status") or "active") == "active"],
            "skill_ids": [],
            "tool_demand_counts": {},
            "uncovered_tools": [],
        }

    for sk in demands:
        sid = sk["skill_id"]
        for req in sk.get("required_tools") or []:
            if not isinstance(req, dict):
                continue
            tid = str(req.get("tool_id") or "").strip()
            dom = str(req.get("domain") or "other").strip() or "other"
            if not tid:
                continue
            bucket = domain_usage.setdefault(
                dom,
                {
                    "domain": dom,
                    "supported_tools": [],
                    "skill_ids": [],
                    "tool_demand_counts": {},
                    "uncovered_tools": [],
                },
            )
            if sid not in bucket["skill_ids"]:
                bucket["skill_ids"].append(sid)
            bucket["tool_demand_counts"][tid] = int(bucket["tool_demand_counts"].get(tid, 0)) + 1
            if tid not in active_tool_ids and tid not in bucket["uncovered_tools"]:
                bucket["uncovered_tools"].append(tid)

    summary = sorted(
        [
            {
                **v,
                "skill_count": len(v["skill_ids"]),
            }
            for v in domain_usage.values()
        ],
        key=lambda x: (-int(x["skill_count"]), str(x["domain"])),
    )

    # Summarize Table 3 COS coverage per pack
    cos_by_pack: dict[str, dict[str, Any]] = {}
    for a in cos_artifacts:
        pid = str(a.get("pack_id") or "")
        entry = cos_by_pack.setdefault(
            pid,
            {
                "pack_id": pid,
                "tool_id": str(a.get("tool_id") or ""),
                "expected_version": str(a.get("expected_version") or ""),
                "optional_only": bool(a.get("optional_only", False)),
                "ready_platforms": [],
                "missing_platforms": [],
                "outdated_platforms": [],
                "local_only_platforms": [],
                "total_size_mb": 0.0,
            },
        )
        plat = str(a.get("platform") or "")
        st = str(a.get("status") or "missing")
        if st == "ready":
            entry["ready_platforms"].append(plat)
            entry["total_size_mb"] = round(entry["total_size_mb"] + float(a.get("size_mb") or 0.0), 2)
        elif st == "outdated":
            entry["outdated_platforms"].append(plat)
        elif st == "local_only":
            entry["local_only_platforms"].append(plat)
        else:
            entry["missing_platforms"].append(plat)

    cos_coverage_summary = [
        {
            **v,
            "all_ready": len(v["missing_platforms"]) == 0 and len(v["outdated_platforms"]) == 0 and len(v["local_only_platforms"]) == 0,
        }
        for v in sorted(cos_by_pack.values(), key=lambda x: (bool(x["optional_only"]), x["pack_id"]))
    ]

    # Attach Table 3 COS artifacts & Table 2 Skill reverse-references directly onto each Table 1 client tool
    artifacts_by_tool: dict[str, list[dict[str, Any]]] = {}
    for a in cos_artifacts:
        artifacts_by_tool.setdefault(str(a.get("tool_id") or ""), []).append(a)
    skills_by_tool: dict[str, list[dict[str, Any]]] = {}
    for sk in demands:
        for req in sk.get("required_tools") or []:
            if not isinstance(req, dict):
                continue
            tid = str(req.get("tool_id") or "").strip()
            if tid:
                skills_by_tool.setdefault(tid, []).append(
                    {
                        "skill_id": sk["skill_id"],
                        "skill_name": sk.get("skill_name") or sk["skill_id"],
                        "mandatory": bool(req.get("mandatory", True)),
                        "purpose": str(req.get("purpose") or ""),
                    }
                )
    for t in tools:
        tid = str(t.get("tool_id") or "")
        t_arts = artifacts_by_tool.get(tid, [])
        t["cos_artifacts"] = t_arts
        t["used_by_skills"] = skills_by_tool.get(tid, [])
        t["cos_ready_count"] = sum(1 for a in t_arts if a.get("status") == "ready")
        t["cos_total_count"] = len(t_arts)

    return {
        "client_tools": tools,
        "skill_demands": demands,
        "tool_cos_artifacts": cos_artifacts,
        "domain_summary": summary,
        "cos_coverage_summary": cos_coverage_summary,
        "runtime_policy": get_runtime_policy(db),
        "stats": {
            "active_client_tool_count": len(active_tool_ids),
            "total_skill_count": len(demands),
            "client_hybrid_skill_count": sum(1 for s in demands if s.get("execution_mode") == "client_hybrid"),
            "cloud_only_skill_count": sum(1 for s in demands if s.get("execution_mode") == "cloud_only"),
            "uncovered_tool_count": sum(len(d["uncovered_tools"]) for d in summary),
            "cos_artifacts_total": len(cos_artifacts),
            "cos_artifacts_ready": sum(1 for a in cos_artifacts if a["status"] == "ready"),
            "cos_artifacts_missing": sum(1 for a in cos_artifacts if a["status"] != "ready"),
            "cos_required_missing": sum(
                1 for a in cos_artifacts if (not a.get("optional_only")) and a["status"] != "ready"
            ),
        },
    }


def _compute_runtime_policy_version(policy_body: dict[str, Any]) -> str:
    import hashlib
    import json

    canonical = {k: policy_body.get(k, v) for k, v in DEFAULT_RUNTIME_POLICY.items()}
    raw = json.dumps(canonical, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:12]


def _normalize_runtime_policy_fields(raw: dict[str, Any] | None) -> dict[str, Any]:
    src = raw if isinstance(raw, dict) else {}
    out: dict[str, Any] = {}
    for k, default_val in DEFAULT_RUNTIME_POLICY.items():
        if k not in src or src[k] is None:
            out[k] = deepcopy(default_val)
            continue
        val = src[k]
        if isinstance(default_val, bool):
            out[k] = bool(val)
        elif isinstance(default_val, int):
            try:
                out[k] = max(0, int(val))
            except (TypeError, ValueError):
                out[k] = default_val
        elif isinstance(default_val, float):
            try:
                out[k] = max(5.0, float(val))
            except (TypeError, ValueError):
                out[k] = default_val
        elif isinstance(default_val, list):
            if isinstance(val, list):
                out[k] = [str(x).strip() for x in val if str(x).strip()][:32]
            else:
                out[k] = deepcopy(default_val)
        else:
            out[k] = str(val).strip() or default_val
    # Guard minimum idle seconds to avoid thrashing restarts
    out["idle_upgrade_seconds"] = max(10, min(3600, int(out.get("idle_upgrade_seconds", 60))))
    out["segmented_director_threshold_sec"] = max(30, min(300, int(out.get("segmented_director_threshold_sec", 60))))
    out["segmented_director_max_workers"] = max(1, min(5, int(out.get("segmented_director_max_workers", 3))))
    out["policy_version"] = _compute_runtime_policy_version(out)
    return out


def get_runtime_policy(db) -> dict[str, Any]:
    row = db.get(Record, "default_runtime_policy")
    if row and row.kind == RUNTIME_POLICY_KIND and isinstance(row.payload, dict):
        norm = _normalize_runtime_policy_fields(row.payload)
        norm["updated_at"] = row.updated_at or row.payload.get("updated_at") or ""
        norm["updated_by"] = str(row.payload.get("updated_by") or "")
        return norm
    norm = _normalize_runtime_policy_fields(DEFAULT_RUNTIME_POLICY)
    norm["updated_at"] = ""
    norm["updated_by"] = "system_default"
    return norm


def update_runtime_policy(db, user: User | None, patch: dict[str, Any]) -> dict[str, Any]:
    current = get_runtime_policy(db)
    merged = {k: current.get(k, v) for k, v in DEFAULT_RUNTIME_POLICY.items()}
    for k in DEFAULT_RUNTIME_POLICY:
        if k in patch and patch[k] is not None:
            merged[k] = patch[k]
    norm = _normalize_runtime_policy_fields(merged)
    ts = now()
    payload = {
        **norm,
        "updated_at": ts,
        "updated_by": getattr(user, "username", None) or getattr(user, "id", None) or "admin",
    }
    row = db.get(Record, "default_runtime_policy")
    if row is None:
        db.add(
            Record(
                id="default_runtime_policy",
                kind=RUNTIME_POLICY_KIND,
                owner_id=getattr(user, "id", None) or "system",
                payload=payload,
                created_at=ts,
                updated_at=ts,
            )
        )
    else:
        row.kind = RUNTIME_POLICY_KIND
        row.payload = payload
        row.updated_at = ts
        flag_modified(row, "payload")
    db.commit()
    return payload
