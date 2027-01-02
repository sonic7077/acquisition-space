"""Fixed Skill Demo asset storage, realistic business preset generator, and streaming helper.

Design principles:
1. Demos are static, pre-generated or explicitly pinned example outputs (text / image / video)
   stored under `<data_dir>/workshop-demos/<skill_id>/` and indexed in SQLite
   (`kind="workshop_skill_demos"`).
2. Zero Skill source/prompt leakage: demo records only contain sanitized sample inputs,
   rendered example outputs, and safe recommended style options.
3. Supports:
   - Automatic realistic business preset generation for built-in Pilot Skills and Studio copies
     using the real Pillow / HTML / FFmpeg rendering pipelines (with graceful fallback).
   - Auto-capturing verified test runs in Skill Studio as default Demos (and 1-click overwrite).
   - Manual admin upload / editing / deletion of fixed Demo assets.
   - Pinning a chosen revision's output as a Customer Skill's own fixed Demo upon saving.
"""
from __future__ import annotations

import copy
import importlib.util
import json
import logging
import mimetypes
import re
import shutil
import sys
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from ..db import Record, now, uid
from .demo_storage import (
    DEMO_COMPRESS_DEFAULTS,
    compress_demo_image_bytes,
    compress_demo_video_bytes,
    extract_demo_video_cover_bytes,
    get_demo_storage,
    get_workshop_cos_client,
)
from .skills import (
    PILOT_SKILLS,
    compile_media_video_plan,
    compile_social_card_plan,
    compile_style_clone_plan,
)

LOG = logging.getLogger("acquisition.local_workshop.demos")

DEMO_RECORD_KIND = "workshop_skill_demos"
ALLOWED_DEMO_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".mp4", ".webm", ".mov"})
ALLOWED_COVER_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp"})


def demos_root(data_dir: Path) -> Path:
    root = Path(data_dir).resolve() / "workshop-demos"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _safe_segment(raw: str, fallback: str = "skill") -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "-", str(raw or "").strip()).strip("-.")
    return (cleaned or fallback)[:96]


def _safe_filename(raw: str, default_ext: str = ".png") -> str:
    base = Path(str(raw or "")).name
    stem = re.sub(r"[^a-zA-Z0-9._-]+", "-", Path(base).stem).strip("-.") or f"asset-{uid()[:8]}"
    ext = Path(base).suffix.lower()
    if ext not in ALLOWED_DEMO_EXTS:
        ext = default_ext
    return f"{stem[:64]}{ext}"


def _demo_asset_url(skill_id: str, filename: str) -> str:
    return f"/api/admin/local-workshop/demos/{_safe_segment(skill_id)}/assets/{filename}"


def _demo_record_id(skill_id: str) -> str:
    return f"wsdemo:{skill_id}"


def resolve_demo_asset_path(data_dir: Path, skill_id: str, filename: str) -> Path:
    """Safely resolve a Demo asset file path inside `<data_dir>/workshop-demos/<skill_id>/`."""
    safe_sid = _safe_segment(skill_id, "")
    if not safe_sid or "/" in filename or "\\" in filename or ".." in filename:
        raise HTTPException(400, "非法 Demo 文件路径")
    if Path(filename).name != filename:
        raise HTTPException(400, "非法 Demo 文件名")
    base = demos_root(data_dir)
    target = (base / safe_sid / filename).resolve()
    try:
        target.relative_to((base / safe_sid).resolve())
    except ValueError as exc:
        raise HTTPException(403, "越权访问 Demo 目录") from exc
    if not target.is_file():
        raise HTTPException(404, "固定 Demo 资产文件不存在")
    return target


def _load_local_skill_runner_cls():
    """Import executor/skill_runtime.py lazily so the backend can pre-render real PNG/MP4 demos."""
    repo_root = Path(__file__).resolve().parents[3]
    runtime_path = repo_root / "executor" / "skill_runtime.py"
    if not runtime_path.is_file():
        return None
    mod_name = "_workshop_demo_skill_runtime"
    mod = sys.modules.get(mod_name)
    if mod is None:
        spec = importlib.util.spec_from_file_location(mod_name, str(runtime_path))
        if not spec or not spec.loader:
            return None
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = mod
        spec.loader.exec_module(mod)
    return mod


def _seed_scratch_host_media_pack(pm, scratch_root: Path) -> None:
    """Register host ffmpeg/ffprobe into the temporary scratch PluginManager for preset MP4 demo rendering."""
    ffmpeg_path = shutil.which("ffmpeg")
    if not ffmpeg_path:
        return
    ffprobe_path = shutil.which("ffprobe")
    pack_dir = scratch_root / "plugins" / "pack-media-core" / "1.0.0"
    bin_dir = pack_dir / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)

    def _make_shim(name: str, real_bin: str) -> str:
        dst = bin_dir / name
        dst.write_text(f"#!/bin/sh\nexec '{real_bin}' \"$@\"\n", encoding="utf-8")
        dst.chmod(0o755)
        return f"bin/{name}"

    entries = {"ffmpeg": _make_shim("ffmpeg", str(Path(ffmpeg_path).resolve()))}
    if ffprobe_path:
        entries["ffprobe"] = _make_shim("ffprobe", str(Path(ffprobe_path).resolve()))
    (pack_dir / "manifest.json").write_text(
        json.dumps({"pack_id": "pack-media-core", "version": "1.0.0", "entries": entries}, ensure_ascii=False),
        encoding="utf-8",
    )
    ledger = pm._load_ledger()
    ledger.setdefault("packs", {}).setdefault("pack-media-core", {})["1.0.0"] = {
        "pack_id": "pack-media-core",
        "version": "1.0.0",
        "dir": str(pack_dir),
        "entries": entries,
        "installed_at": now(),
        "last_used_at": now(),
    }
    pm._save_ledger(ledger)


def _render_plan_to_demo_dir(
    data_dir: Path,
    skill_id: str,
    plan: dict[str, Any],
    *,
    prefix: str = "demo",
) -> list[dict[str, Any]]:
    """Run a compiled Execution Plan in an isolated temp workspace and persist outputs into workshop-demos."""
    mod = _load_local_skill_runner_cls()
    if mod is None:
        return []
    safe_sid = _safe_segment(skill_id)
    dest_dir = demos_root(data_dir) / safe_sid
    dest_dir.mkdir(parents=True, exist_ok=True)
    scratch_root = demos_root(data_dir) / "_render_scratch" / f"{safe_sid}-{uid()[:8]}"
    scratch_root.mkdir(parents=True, exist_ok=True)
    try:
        pm = mod.PluginManager(scratch_root)
        assets = mod.LocalAssetRegistry(scratch_root)
        demo_plan = copy.deepcopy(plan)
        pack_reqs = dict(demo_plan.get("pack_requirements") or {})
        if "pack-media-core" in pack_reqs:
            _seed_scratch_host_media_pack(pm, scratch_root)
        # Font & web-render packs fall back cleanly to OS CJK fonts in Pillow demo pre-rendering
        pack_reqs.pop("pack-fonts-cjk", None)
        demo_plan["pack_requirements"] = pack_reqs
        runner = mod.SkillRunner(scratch_root, pm, assets)
        result = runner.run_plan(
            job_id=f"demo-{uid()[:8]}",
            plan=demo_plan,
            ensure_packs=[],
            download_pack_fn=lambda *a, **kw: None,
            progress_cb=lambda *a, **kw: None,
        )
        storage = get_demo_storage(data_dir)
        outputs: list[dict[str, Any]] = []
        for idx, item in enumerate(result.get("outputs") or [], start=1):
            lpath = Path(str(item.get("local_path") or ""))
            mod_type = str(item.get("modality") or "image")
            if mod_type == "text":
                outputs.append({
                    "modality": "text",
                    "title": str(item.get("title") or "文本样片"),
                    "text": str(item.get("text") or ""),
                })
                continue
            if not lpath.is_file():
                continue
            raw_bytes = lpath.read_bytes()
            if mod_type == "video":
                comp = compress_demo_video_bytes(raw_bytes, lpath.name)
            else:
                comp = compress_demo_image_bytes(raw_bytes, lpath.name)
            fname = _safe_filename(f"{prefix}-{idx:02d}{comp['ext']}", default_ext=comp["ext"])
            stored = storage.put_bytes(skill_id, fname, comp["bytes"], content_type=comp["mime_type"])
            # Also cache local disk copy so local fallback remains instant
            if storage.storage_mode == "oss":
                try:
                    (dest_dir / fname).write_bytes(comp["bytes"])
                except OSError:
                    pass
            outputs.append({
                "modality": mod_type,
                "title": str(item.get("title") or lpath.stem),
                "filename": fname,
                "object_key": stored["object_key"],
                "storage_mode": stored["storage_mode"],
                "asset_url": stored["asset_url"],
                "mime_type": comp["mime_type"],
                "width": comp.get("width") or item.get("width"),
                "height": comp.get("height") or item.get("height"),
                "duration_sec": comp.get("duration_sec") or item.get("duration_sec"),
                "size_bytes": comp["size_bytes"],
                "original_size_bytes": comp["original_size_bytes"],
                "saved_percent": comp["saved_percent"],
            })
        return outputs
    except Exception as exc:
        LOG.warning("Pre-rendering fixed demo for %s skipped/fallback: %s", skill_id, exc)
        return []
    finally:
        shutil.rmtree(scratch_root, ignore_errors=True)


# ---------- Realistic Business Scenarios for Built-in & Legacy Skills ----------

REALISTIC_TEXT_KB_DEMO = {
    "title": "家庭重疾险保额规划 · 知识库精准补全样片",
    "summary": "输入 120 字口语化草稿，云端自动检索已核验产品与理赔知识库，输出带引用标注、可直接投放小红书/口播的完整干货稿。",
    "input_sample": {
        "modality": "text",
        "title": "35岁家庭经济支柱，重疾险保额买30万够不够？",
        "text": (
            "很多客户来咨询重疾险，第一句话就问：我预算有限，买30万保额够不够？\n"
            "其实重疾险赔的不是看病钱，而是生病之后三到五年不能上班的收入损失。\n"
            "如果家里还有房贷和孩子教育支出，保额买太低真出事根本扛不住。"
        ),
    },
    "output_text": (
        "【核心结论】35岁家庭经济支柱，重疾险保额建议按「年收入 3–5 倍 + 3 年刚性负债」测算，30 万通常只够兜底基础康复，一线/新一线有房贷家庭建议 50 万起步。\n\n"
        "一、为什么说重疾险补的是「收入中断」而不是「医药费」？\n"
        "• 住院手术与靶向药主要由百万医疗险报销（扣减 1 万免赔额后 100% 报销住院及外购药）[kb-medical-2026]。\n"
        "• 真正压垮家庭的是术后 3–5 年康复期无法全职工作的收入断档，以及每月刚性的房贷、车贷与子女教育开支 [kb-ci-coverage-rule]。\n\n"
        "二、真实理赔案例拆解（已核验）\n"
        "• 客户画像：34 岁互联网产品经理，家庭年收入 28 万，房贷月供 8500 元。\n"
        "• 保障组合：50 万保额重疾险（含 60 岁前额外赔 80%）+ 保证续保 20 年百万医疗险。\n"
        "• 理赔结果：确诊甲状腺恶性肿瘤伴淋巴结转移后，医疗险覆盖住院花费 11.4 万，重疾险一次性给付 90 万，直接覆盖 3 年收入与康复期家庭开支，避免家庭资产被迫折价变现 [kb-claim-case-01]。\n\n"
        "三、预算有限时的实操配法\n"
        "1. 优先把保额做足（保额 > 保障期限），预算紧可先保至 70 岁把保额拉到 50 万；\n"
        "2. 夫妻互保搭配豁免责任，避免一方出险影响全家保单续费；\n"
        "3. 如实做好健康告知，体检异常优先走智能核保留痕 [kb-underwriting-guide]。"
    ),
    "recommended_options": {
        "target_channel": "xiaohongshu",
        "enrich_goal": "事实与数据补全",
    },
}

REALISTIC_CARD_DEMOS = [
    {
        "title": "小红书 3:4 · 暖白朱红杂志风（4 页知识组图）",
        "summary": "输入家庭重疾险保额规划文字，本机直接排版输出 4 页 1080×1440 高清杂志风图文卡片，适合小红书/朋友圈发布。",
        "prefix": "card-bone",
        "input_title": "35岁家庭支柱，重疾险保额规划四步法",
        "input_text": (
            "重疾险不是报销看病钱，而是兜底术后3至5年不能上班的收入断档。\n"
            "第一步先算刚性负债：把未来3年房贷、车贷与老人赡养支出加总，这是保额绝对底线。\n"
            "第二步按年收入3到5倍配置：年入25万家庭建议50万起步，确保安心康复不降生活品质。\n"
            "第三步搭配保证续保百万医疗险：医疗险管医院账单，重疾险管家庭现金流，两者互补。\n"
            "第四步预算有限先保额后期限：优先把当下家庭责任最重阶段的保额做足，再逐步加保终身。"
        ),
        "options": {"deck_format": "xhs_3x4", "theme": "bone_vermilion", "max_cards": 4},
    },
    {
        "title": "小红书 3:4 · 暗夜鎏金干货风（3 页避坑卡）",
        "summary": "同一图文卡片 Skill 切换暗夜鎏金高对比配色，适合理赔避坑、对比拆解类高点击率干货内容。",
        "prefix": "card-gold",
        "input_title": "百万医疗险理赔避坑 3 条铁律",
        "input_text": (
            "只看保额不看续保条款是最大坑，必须认准白纸黑字写进合同的保证续保20年。\n"
            "外购药和质子重离子责任要核对清单，高发抗癌特药不在院内药房时能否直接报销很关键。\n"
            "投保前两年体检报告务必对照健康告知逐条核对，有结节优先走智能核保避免理赔纠纷。"
        ),
        "options": {"deck_format": "xhs_3x4", "theme": "midnight_gold", "max_cards": 3},
    },
]

REALISTIC_VIDEO_DEMO = {
    "title": "抖音/视频号 9:16 竖屏 · 家庭保障配置口播分镜短片",
    "summary": "输入 3 段家庭保障口播要点，本机自动渲染分镜画面并调用 FFmpeg 合成 9:16 H.264 竖屏成品 MP4 与封面图。",
    "prefix": "video-9x16",
    "input_title": "家庭买保险记住这 3 个顺序，少花一半冤枉钱",
    "input_text": (
        "先大人后小孩：家庭经济支柱才是孩子最大的保单，先把赚钱的人保障配齐。\n"
        "先保障后理财：医疗险加意外险加重疾险打好底，有余钱再考虑养老储蓄与教育金。\n"
        "先保额后期限：预算有限时优先把关键十年的保额做足，别为了保终身把保额买太低。"
    ),
    "options": {"aspect_ratio": "9:16", "theme": "editorial", "seconds_per_slide": 2.5},
}


def _build_realistic_cloud_writer_demo(skill: dict[str, Any]) -> dict[str, Any]:
    """Build a realistic business Demo for any cloud_only Skill (including the 8 legacy AI writers)."""
    sid = str(skill.get("id") or "")
    name = str(skill.get("name") or sid)
    channels = (skill.get("tags") or {}).get("target_channels") or ["xiaohongshu"]
    primary_ch = str(channels[0]) if channels else "xiaohongshu"

    if "douyin" in sid or primary_ch == "douyin":
        in_title = "客户总说「我有社保了不用买商业险」，口播怎么回应？"
        in_text = "很多30多岁的上班族觉得公司交了五险一金就够了，不需要再花钱买百万医疗和重疾险，怎么用60秒短视频讲明白差距？"
        out_text = (
            f"【{name} · 业务口播成稿样片】\n\n"
            "【0-3秒 黄金钩子】\n"
            "「有社保就不用买商业险？」真进一次三甲医院肿瘤科，你就知道这句话有多贵！\n\n"
            "【4-25秒 痛点拆解】\n"
            "社保确实是国家给咱兜底的好福利，但它有三道硬门槛：第一有起付线，第二有封顶线，最关键的是第三点——院外靶向药、进口器材和自费目录，社保一分钱不报！\n\n"
            "【26-48秒 方案对比】\n"
            "一年三四百块的保证续保百万医疗险，专补社保不报的大额住院和外购药；再配一份重疾险，解决生病三年不能上班的房贷和生活费。\n\n"
            "【49-60秒 行动引导】\n"
            "想知道自己现有的社保+商保有没有缺口？评论区打「家庭年龄+预算」，我按你家实际情况给你画一张保障体检表。"
        )
    elif "wechat" in sid or "article" in sid or primary_ch == "wechat_mp":
        in_title = "40岁中年家庭资产防御：为什么越来越多人开始锁长期确定利率？"
        in_text = "银行定期存款利率一降再降，手里有50万给孩子存教育金和自己养老的钱，既怕股市亏本又怕跑不赢通胀，写一篇公众号深度拆解。"
        out_text = (
            f"【{name} · 公众号长文样片】\n\n"
            "# 利率下行时代，40岁家庭手里的50万该如何安放？\n\n"
            "过去五年，不少中产家庭经历了一次深刻的认知纠偏：真正让人焦虑的，不是少赚 2% 的弹性收益，而是需要用钱的那一年，本金恰好回撤了 30%。\n\n"
            "## 一、先给家庭资金分好「三笔账」\n"
            "1. **短期应急钱（6–12 个月开支）**：留在高流动性货币工具里，随时可取；\n"
            "2. **刚性专款（教育金 / 养老底仓）**：核心诉求不是暴富，而是「到期一定在、写进合同的确定性」；\n"
            "3. **长期弹性钱**：用 5 年以上不用的闲钱去博取权益市场波动收益。\n\n"
            "## 二、锁定长期现金流的 3 个核查标准\n"
            "- 看写进合同的现金价值表，不听口头演示的高档收益；\n"
            "- 看资金使用灵活性（减保规则、领取节点是否匹配孩子升学与退休时间）；\n"
            "- 看与家庭基础健康保障的搭配比例，先守住风险底线再谈长期复利。"
        )
    else:
        in_title = "给父母买保险，60岁以上还能买什么？真实避坑清单"
        in_text = "父母62岁，有轻度高血压，想给他们配一套看病能报销的保险，预算每人每年2000元左右，整理一篇小红书实用笔记。"
        out_text = (
            f"【{name} · 小红书干货样片】\n\n"
            "📌 标题：父母60+有高血压，花2000块这样配保险不踩坑！\n\n"
            "很多朋友想尽孝心给爸妈买重疾险，结果保费倒挂（交的比赔的多）还卡健康告知。60岁以上给父母配保障，直接抄这份极简作业👇\n\n"
            "1️⃣ **第一顺位：防癌医疗险（保大病住院）**\n"
            "高血压、糖尿病、冠心病也能买！专注报销癌症住院及院外特药，优先选保证续保 6 年或终身的条款，解决最烧钱的肿瘤治疗风险。\n\n"
            "2️⃣ **第二顺位：中老年意外险（保摔伤骨折）**\n"
            "一年一两百块，重点看「意外医疗不限社保 + 0免赔 + 含骨折津贴」，父母出门买菜滑倒、浴室摔伤都能直接用上。\n\n"
            "3️⃣ **兜底补充：当地惠民保**\n"
            "完全不限健康状况，作为大额自费住院的最后一道防线。\n\n"
            "💡 避坑提醒：60 岁以上慎买高保费储蓄型重疾，先把「医疗 + 意外」配齐，把省下的钱留作专属应急医疗金更实在！"
        )

    ts = now()
    return {
        "demo_id": f"demo-{uid()[:10]}",
        "title": f"{name} · 真实业务样片",
        "summary": f"模拟真实保险顾问业务场景生成的标准参考效果（适配 {primary_ch}）。",
        "source_type": "preset",
        "is_default": True,
        "input_sample": {
            "modality": "text",
            "title": in_title,
            "text": in_text,
        },
        "outputs": [
            {
                "modality": "text",
                "title": f"{in_title}（样片成稿）",
                "text": out_text,
            }
        ],
        "recommended_options": {"target_channel": primary_ch},
        "created_at": ts,
        "updated_at": ts,
    }


def _generate_preset_demos_for_skill(data_dir: Path, skill: dict[str, Any]) -> list[dict[str, Any]]:
    """Generate genuine business fixed Demos for a Pilot Skill or Studio Skill copy."""
    sid = str(skill.get("id") or "")
    ck = str(skill.get("compiler_kind") or "")
    mode = str(skill.get("execution_mode") or "cloud_only")
    ts = now()

    # 1. Built-in Text + KB Enrich Pilot Skill
    if sid == "workshop-text-kb-enrich":
        d = REALISTIC_TEXT_KB_DEMO
        return [
            {
                "demo_id": "demo-preset-kb-enrich",
                "title": d["title"],
                "summary": d["summary"],
                "source_type": "preset",
                "is_default": True,
                "input_sample": copy.deepcopy(d["input_sample"]),
                "outputs": [
                    {
                        "modality": "text",
                        "title": "知识库精准补全成稿（含已核验引用标注）",
                        "text": d["output_text"],
                    }
                ],
                "recommended_options": copy.deepcopy(d["recommended_options"]),
                "created_at": ts,
                "updated_at": ts,
            }
        ]

    # 2. Built-in Local Social Cards Pilot Skill (2 genuine rendered style sets!)
    if sid == "workshop-social-card-local":
        built: list[dict[str, Any]] = []
        for idx, cfg in enumerate(REALISTIC_CARD_DEMOS):
            plan = compile_social_card_plan(
                job_id=f"demo-{cfg['prefix']}",
                title=cfg["input_title"],
                source_text=cfg["input_text"],
                options=cfg["options"],
                render_tier="demo",
            )
            outs = _render_plan_to_demo_dir(data_dir, sid, plan, prefix=cfg["prefix"])
            if outs:
                built.append({
                    "demo_id": f"demo-preset-{cfg['prefix']}",
                    "title": cfg["title"],
                    "summary": cfg["summary"],
                    "source_type": "preset",
                    "is_default": idx == 0,
                    "render_spec": plan.get("render_spec"),
                    "input_sample": {
                        "modality": "text",
                        "title": cfg["input_title"],
                        "text": cfg["input_text"],
                    },
                    "outputs": outs,
                    "recommended_options": copy.deepcopy(cfg["options"]),
                    "created_at": ts,
                    "updated_at": ts,
                })
        return built

    # 3. Built-in Local Media/Video Pilot Skill (real FFmpeg MP4 + cover PNG when FFmpeg available)
    if sid == "workshop-media-video-local":
        cfg = REALISTIC_VIDEO_DEMO
        plan = compile_media_video_plan(
            job_id="demo-video-9x16",
            title=cfg["input_title"],
            source_text=cfg["input_text"],
            options=cfg["options"],
            render_tier="demo",
        )
        outs = _render_plan_to_demo_dir(data_dir, sid, plan, prefix=cfg["prefix"])
        if not outs:
            # Fallback to rendered storyboard cards if host lacks ffmpeg
            fallback_plan = compile_social_card_plan(
                job_id="demo-video-frames",
                title=cfg["input_title"],
                source_text=cfg["input_text"],
                options={"deck_format": "xhs_3x4", "theme": "bone_vermilion", "max_cards": 3},
                render_tier="demo",
            )
            outs = _render_plan_to_demo_dir(data_dir, sid, fallback_plan, prefix="video-frame")
        if outs:
            return [
                {
                    "demo_id": "demo-preset-video-9x16",
                    "title": cfg["title"],
                    "summary": cfg["summary"],
                    "source_type": "preset",
                    "is_default": True,
                    "render_spec": plan.get("render_spec"),
                    "input_sample": {
                        "modality": "text",
                        "title": cfg["input_title"],
                        "text": cfg["input_text"],
                    },
                    "outputs": outs,
                    "recommended_options": copy.deepcopy(cfg["options"]),
                    "created_at": ts,
                    "updated_at": ts,
                }
            ]
        return []

    # 3b. Built-in Style Clone Pilot Skill (realistic split-header brand-blue clone demo!)
    if sid == "workshop-style-clone-local":
        clone_title = "40岁家庭财务体检：必须守住的 3 条安全底线"
        clone_text = (
            "先留足 6 至 12 个月家庭应急活钱，确保突发波动不被迫割肉变现。\n"
            "把医疗险、重疾险与定期寿险配齐，防止一场大病击穿十年储蓄。\n"
            "教育金与养老底仓优先锁定写进合同的长期确定现金流，闲钱再博弹性收益。"
        )
        clone_opts = {
            "primary_color": "#22509E",
            "tone_mode": "light",
            "layout_archetype": "split_header",
            "deck_format": "xhs_3x4",
            "max_cards": 3,
        }
        plan = compile_style_clone_plan(
            job_id="demo-style-clone-split",
            title=clone_title,
            source_text=clone_text,
            style_profile={"decorations": ["上下撞色分栏", "商务靛蓝主色"], "border_radius": 28},
            options=clone_opts,
            use_html_render=False,
            render_tier="demo",
        )
        outs = _render_plan_to_demo_dir(data_dir, sid, plan, prefix="clone-split")
        if outs:
            return [
                {
                    "demo_id": "demo-preset-style-clone",
                    "title": "参考图仿版 · 上下撞色分栏商务蓝（3 页样片）",
                    "summary": "上传爆款上下分栏参考图并输入新文案，云端自动解析主色与骨架，本机按统一 Demo 档快速出图。",
                    "source_type": "preset",
                    "is_default": True,
                    "render_spec": plan.get("render_spec"),
                    "input_sample": {
                        "modality": "text",
                        "title": clone_title,
                        "text": clone_text,
                    },
                    "outputs": outs,
                    "recommended_options": clone_opts,
                    "created_at": ts,
                    "updated_at": ts,
                }
            ]
        return []

    # 4. Studio Hybrid Skills
    if mode == "client_hybrid":
        if ck == "local_media_transcribe":
            return [
                {
                    "demo_id": f"demo-preset-{_safe_segment(sid)}",
                    "title": "本机音视频抽轨与转写 · 顾问口播转写样片",
                    "summary": "选取本机 1 分钟顾问答疑视频，本机完成 FFmpeg 抽轨与转写，原始视频零上传服务器。",
                    "source_type": "preset",
                    "is_default": True,
                    "input_sample": {
                        "modality": "video",
                        "title": "顾问客户答疑实录_重疾险与医疗险搭配.mp4（62 秒 · 本机文件）",
                        "text": "（本机视频输入，无需上传服务器，直接在本机提取 16kHz 音频并转写）",
                    },
                    "outputs": [
                        {
                            "modality": "text",
                            "title": "本机转写逐字稿（带时间轴分段）",
                            "text": (
                                "[00:00 - 00:18] 很多客户问我，已经买了单位补充医疗和百万医疗，是不是重疾险就可以省掉了？\n"
                                "[00:18 - 00:41] 其实这两个险种解决的是完全不同的账单：医疗险是拿发票报销医院的住院和特药费用，花多少报多少；\n"
                                "[00:41 - 01:02] 而重疾险是确诊合同约定疾病直接给付一笔现金，用来弥补三到五年康复期不能上班的收入损失和房贷开销。"
                            ),
                        }
                    ],
                    "recommended_options": {},
                    "created_at": ts,
                    "updated_at": ts,
                }
            ]

        if ck in ("guizang_html_card", "social_card"):
            # Render real high-contrast editorial cards via Pillow (fast & always deterministic)
            cfg = REALISTIC_CARD_DEMOS[0]
            plan = compile_social_card_plan(
                job_id=f"demo-{_safe_segment(sid)}",
                title="中产家庭保障清单：4 类刚需险种速查",
                source_text=(
                    "百万医疗险：解决大病住院与院外特药高额支出，优先选保证续保20年。\n"
                    "重疾险：弥补康复期收入中断与房贷刚性支出，保额建议覆盖3至5年年收入。\n"
                    "意外险：覆盖日常跌倒骨折与交通意外，关注不限社保与0免赔条款。\n"
                    "定期寿险：守护家庭经济支柱责任期，保障房贷与子女成长不受意外冲击。"
                ),
                options={"deck_format": "xhs_3x4", "theme": "slate_indigo", "max_cards": 4},
                render_tier="demo",
            )
            outs = _render_plan_to_demo_dir(data_dir, sid, plan, prefix="studio-card")
            if outs:
                return [
                    {
                        "demo_id": f"demo-preset-{_safe_segment(sid)}",
                        "title": f"{skill.get('name')} · 业务卡片样片",
                        "summary": "基于真实保险科普内容渲染的固定图文样片，所见即所得。",
                        "source_type": "preset",
                        "is_default": True,
                        "input_sample": {
                            "modality": "text",
                            "title": "中产家庭保障清单：4 类刚需险种速查",
                            "text": "百万医疗险、重疾险、意外险、定期寿险四大刚需险种的定位与挑选要点。",
                        },
                        "outputs": outs,
                        "recommended_options": {"deck_format": "xhs_3x4", "theme": "slate_indigo", "max_cards": 4},
                        "created_at": ts,
                        "updated_at": ts,
                    }
                ]

        if ck in ("pixel_jaycen", "pixel_video", "timeline_flat", "timeline_markmap", "timeline_lanshu", "framevideo_polish"):
            v_theme = "arcade" if ck in ("pixel_jaycen", "pixel_video") else ("console" if ck == "framevideo_polish" else "editorial")
            v_ratio = "16:9" if ck in ("pixel_jaycen", "timeline_flat", "timeline_markmap", "timeline_lanshu") else "9:16"
            plan = compile_media_video_plan(
                job_id=f"demo-{_safe_segment(sid)}",
                title="养老规划早知道：35岁与45岁起步差距有多大",
                source_text=(
                    "复利最大的杠杆不是高收益，而是足够长的时间周期。\n"
                    "35岁每月定存3000元至60岁，与45岁才开始相比，总投入差一倍而退休储备差距更大。\n"
                    "越早建立专款专用的养老底仓，中年阶段的现金流压力就越小。"
                ),
                options={"aspect_ratio": v_ratio, "theme": v_theme, "seconds_per_slide": 2.5},
                render_tier="demo",
            )
            outs = _render_plan_to_demo_dir(data_dir, sid, plan, prefix="studio-video")
            if outs:
                return [
                    {
                        "demo_id": f"demo-preset-{_safe_segment(sid)}",
                        "title": f"{skill.get('name')} · {v_ratio} 业务视频样片",
                        "summary": f"使用本机渲染与 FFmpeg 合成的 {v_ratio} 真实业务演示样片。",
                        "source_type": "preset",
                        "is_default": True,
                        "input_sample": {
                            "modality": "text",
                            "title": "养老规划早知道：35岁与45岁起步差距有多大",
                            "text": "复利时间杠杆对比：35岁与45岁开启养老专款储备的现金流差异解析。",
                        },
                        "outputs": outs,
                        "recommended_options": {"aspect_ratio": v_ratio, "theme": v_theme, "seconds_per_slide": 2.5},
                        "created_at": ts,
                        "updated_at": ts,
                    }
                ]

    # 5. Cloud-only writer / custom skill
    return [_build_realistic_cloud_writer_demo(skill)]


def _build_cover_dict(
    stored: dict[str, Any],
    comp: dict[str, Any],
    *,
    source: str,
) -> dict[str, Any]:
    return {
        "modality": "image",
        "filename": stored["filename"],
        "object_key": stored["object_key"],
        "storage_mode": stored["storage_mode"],
        "asset_url": stored["asset_url"],
        "mime_type": comp["mime_type"],
        "width": comp.get("width"),
        "height": comp.get("height"),
        "size_bytes": comp["size_bytes"],
        "source": source,
    }


def _store_demo_cover_bytes(
    data_dir: Path,
    skill_id: str,
    cover_stem: str,
    image_bytes: bytes,
    orig_name: str = "cover.png",
    *,
    source: str = "manual_cover",
) -> dict[str, Any]:
    comp = compress_demo_image_bytes(image_bytes, orig_name)
    fname = _safe_filename(f"{cover_stem}{comp['ext']}", default_ext=comp["ext"])
    storage = get_demo_storage(data_dir)
    stored = storage.put_bytes(skill_id, fname, comp["bytes"], content_type=comp["mime_type"])
    if storage.storage_mode == "oss":
        try:
            dest_dir = demos_root(data_dir) / _safe_segment(skill_id)
            dest_dir.mkdir(parents=True, exist_ok=True)
            (dest_dir / fname).write_bytes(comp["bytes"])
        except OSError:
            pass
    return _build_cover_dict(stored, comp, source=source)


def _cover_from_image_output(img_out: dict[str, Any], *, source: str = "first_image_output") -> dict[str, Any]:
    return {
        "modality": "image",
        "filename": str(img_out.get("filename") or ""),
        "object_key": str(img_out.get("object_key") or ""),
        "storage_mode": str(img_out.get("storage_mode") or "local_server"),
        "asset_url": str(img_out.get("asset_url") or ""),
        "mime_type": str(img_out.get("mime_type") or "image/webp"),
        "width": img_out.get("width"),
        "height": img_out.get("height"),
        "size_bytes": img_out.get("size_bytes"),
        "source": source,
    }


def _normalize_cover_object(
    storage: Any,
    skill_id: str,
    cover_obj: dict[str, Any] | None,
    *,
    default_source: str = "manual_cover",
) -> dict[str, Any] | None:
    if not isinstance(cover_obj, dict):
        return None
    raw_url = str(cover_obj.get("asset_url") or "").strip()
    raw_fname = str(cover_obj.get("filename") or "").strip()
    raw_key = str(cover_obj.get("object_key") or "").strip()
    if not raw_url and not raw_fname and not raw_key:
        return None
    fname = Path(raw_fname or raw_key or "cover.webp").name
    obj_key = raw_key or storage.make_object_key(skill_id, fname)
    storage_mode = str(cover_obj.get("storage_mode") or storage.storage_mode)
    asset_url = raw_url or storage.get_read_url(skill_id, fname, object_key=obj_key)
    return {
        "modality": "image",
        "filename": fname,
        "object_key": obj_key,
        "storage_mode": storage_mode,
        "asset_url": asset_url,
        "mime_type": str(cover_obj.get("mime_type") or "image/webp"),
        "width": cover_obj.get("width"),
        "height": cover_obj.get("height"),
        "size_bytes": cover_obj.get("size_bytes"),
        "source": str(cover_obj.get("source") or default_source),
    }


def _sync_video_poster_from_cover(demo_entry: dict[str, Any]) -> None:
    cover = demo_entry.get("cover")
    cover_url = str(cover.get("asset_url") or "").strip() if isinstance(cover, dict) else ""
    if not cover_url:
        return
    for o in demo_entry.get("outputs") or []:
        if isinstance(o, dict) and o.get("modality") == "video":
            o["poster_url"] = cover_url


def _has_valid_demo_cover(data_dir: Path, skill_id: str, demo_entry: dict[str, Any]) -> bool:
    cover = demo_entry.get("cover")
    if not isinstance(cover, dict):
        return False
    if not str(cover.get("asset_url") or "").strip():
        return False
    if cover.get("storage_mode") == "oss" and cover.get("object_key"):
        return True
    fname = str(cover.get("filename") or "").strip()
    if fname:
        return (demos_root(data_dir) / _safe_segment(skill_id) / fname).is_file()
    return True


def ensure_demo_entry_cover(
    data_dir: Path,
    skill_id: str,
    demo_entry: dict[str, Any],
    *,
    video_bytes_by_filename: dict[str, bytes] | None = None,
    allow_remote_cos_fetch: bool = False,
) -> bool:
    """Guarantee a static image `cover` for any video/image Demo entry (write-time / 1-time backfill)."""
    if _has_valid_demo_cover(data_dir, skill_id, demo_entry):
        _sync_video_poster_from_cover(demo_entry)
        return False

    outputs = [o for o in (demo_entry.get("outputs") or []) if isinstance(o, dict)]
    vid = next((o for o in outputs if o.get("modality") == "video" and o.get("asset_url")), None)
    img = next((o for o in outputs if o.get("modality") == "image" and o.get("asset_url")), None)

    if vid is not None:
        v_fname = str(vid.get("filename") or "").strip()
        v_bytes: bytes | None = None
        if video_bytes_by_filename and v_fname and v_fname in video_bytes_by_filename:
            v_bytes = video_bytes_by_filename[v_fname]
        if v_bytes is None and v_fname:
            local_v = demos_root(data_dir) / _safe_segment(skill_id) / v_fname
            if local_v.is_file():
                try:
                    v_bytes = local_v.read_bytes()
                except OSError:
                    v_bytes = None
        if v_bytes is None and allow_remote_cos_fetch and vid.get("storage_mode") == "oss" and vid.get("object_key"):
            cos = get_workshop_cos_client(data_dir)
            if cos is not None:
                try:
                    import urllib.request

                    req_url = cos.presign_get_url(str(vid["object_key"]), expires_in=300)
                    with urllib.request.urlopen(req_url, timeout=20) as resp:
                        v_bytes = resp.read()
                except Exception as exc:
                    LOG.debug("Remote COS video fetch for cover backfill failed (%s): %s", skill_id, exc)
        if v_bytes:
            comp = extract_demo_video_cover_bytes(v_bytes, v_fname or "demo.mp4")
            if comp is not None:
                stem_base = _safe_segment(str(demo_entry.get("demo_id") or Path(v_fname or "demo").stem), "demo")
                cover_fname = _safe_filename(f"{stem_base}-cover{comp['ext']}", default_ext=comp["ext"])
                storage = get_demo_storage(data_dir)
                stored = storage.put_bytes(skill_id, cover_fname, comp["bytes"], content_type=comp["mime_type"])
                if storage.storage_mode == "oss":
                    try:
                        dest_dir = demos_root(data_dir) / _safe_segment(skill_id)
                        dest_dir.mkdir(parents=True, exist_ok=True)
                        (dest_dir / cover_fname).write_bytes(comp["bytes"])
                    except OSError:
                        pass
                demo_entry["cover"] = _build_cover_dict(stored, comp, source="auto_video_frame")
                _sync_video_poster_from_cover(demo_entry)
                return True
        if img is not None:
            demo_entry["cover"] = _cover_from_image_output(img, source="first_image_output")
            _sync_video_poster_from_cover(demo_entry)
            return True
        return False

    if img is not None:
        demo_entry["cover"] = _cover_from_image_output(img, source="first_image_output")
        return True
    return False


def ensure_skill_demos_covers(
    data_dir: Path,
    db,
    owner_id: str,
    skill_id: str,
    *,
    allow_remote_cos_fetch: bool = False,
) -> list[dict[str, Any]]:
    """Backfill missing static covers for a single skill's Demos once and return hydrated list."""
    row = db.get(Record, _demo_record_id(skill_id))
    if not row or row.kind != DEMO_RECORD_KIND:
        return []
    raw_demos = copy.deepcopy(list((row.payload or {}).get("demos") or []))
    changed = False
    for d in raw_demos:
        if isinstance(d, dict) and ensure_demo_entry_cover(
            data_dir, skill_id, d, allow_remote_cos_fetch=allow_remote_cos_fetch
        ):
            changed = True
    if changed:
        saved = _save_skill_demos_record(db, owner_id, skill_id, raw_demos)
        return _hydrate_demo_urls(saved, data_dir=data_dir)
    return _hydrate_demo_urls(raw_demos, data_dir=data_dir)


def backfill_missing_demo_covers(
    data_dir: Path,
    db,
    *,
    allow_remote_cos_fetch: bool = False,
) -> dict[str, int]:
    """Backfill persistent static `cover` thumbnails onto all existing DB video/image Demo records."""
    rows = db.scalars(select(Record).where(Record.kind == DEMO_RECORD_KIND)).all()
    updated_demos = 0
    updated_skills = 0
    for row in rows:
        payload = copy.deepcopy(row.payload or {})
        sid = str(payload.get("skill_id") or "")
        if not sid:
            continue
        demos = list(payload.get("demos") or [])
        changed = False
        for d in demos:
            if isinstance(d, dict) and ensure_demo_entry_cover(
                data_dir, sid, d, allow_remote_cos_fetch=allow_remote_cos_fetch
            ):
                updated_demos += 1
                changed = True
        if changed:
            payload["demos"] = demos
            payload["updated_at"] = now()
            row.payload = payload
            flag_modified(row, "payload")
            row.updated_at = payload["updated_at"]
            updated_skills += 1
    if updated_skills > 0:
        db.commit()
    return {"updated_skills": updated_skills, "updated_demos": updated_demos}


def _hydrate_demo_urls(demos: list[dict[str, Any]], *, data_dir: Path | None = None) -> list[dict[str, Any]]:
    """Refresh short-lived COS Presigned GET URLs for Demo cover & outputs so browsers load directly from COS."""
    cos = get_workshop_cos_client(data_dir)
    hydrated: list[dict[str, Any]] = []
    for d in demos:
        d_copy = copy.deepcopy(d)
        outs = []
        for o in d_copy.get("outputs") or []:
            o_copy = dict(o)
            obj_key = str(o_copy.get("object_key") or "").strip()
            if cos is not None and o_copy.get("storage_mode") == "oss" and obj_key:
                o_copy["asset_url"] = cos.presign_get_url(obj_key, expires_in=3600)
            outs.append(o_copy)
        d_copy["outputs"] = outs

        cover = d_copy.get("cover")
        if isinstance(cover, dict):
            c_copy = dict(cover)
            c_key = str(c_copy.get("object_key") or "").strip()
            if cos is not None and c_copy.get("storage_mode") == "oss" and c_key:
                c_copy["asset_url"] = cos.presign_get_url(c_key, expires_in=3600)
            d_copy["cover"] = c_copy
        else:
            first_img = next((o for o in outs if o.get("modality") == "image" and o.get("asset_url")), None)
            if first_img is not None:
                d_copy["cover"] = _cover_from_image_output(first_img, source="first_image_output")

        _sync_video_poster_from_cover(d_copy)
        hydrated.append(d_copy)
    return hydrated


def get_skill_demos(db, skill_id: str, *, data_dir: Path | None = None) -> list[dict[str, Any]]:
    row = db.get(Record, _demo_record_id(skill_id))
    if not row or row.kind != DEMO_RECORD_KIND:
        return []
    demos = list((row.payload or {}).get("demos") or [])
    return _hydrate_demo_urls(demos, data_dir=data_dir)


def sync_demos_to_cos(data_dir: Path, db) -> dict[str, Any]:
    """Backfill missing covers and upload local-disk Demo media & covers to Tencent COS."""
    cos = get_workshop_cos_client(data_dir)
    if cos is None:
        return {"ok": False, "cos_enabled": False, "uploaded": 0, "skipped": 0, "covers_backfilled": 0}
    bf = backfill_missing_demo_covers(data_dir, db, allow_remote_cos_fetch=True)
    rows = db.scalars(select(Record).where(Record.kind == DEMO_RECORD_KIND)).all()
    uploaded = 0
    skipped = 0

    def _upload_item_if_local(sid: str, item: dict[str, Any]) -> bool:
        nonlocal uploaded, skipped
        fname = str(item.get("filename") or "").strip()
        if not fname:
            return False
        if item.get("storage_mode") == "oss" and item.get("object_key"):
            skipped += 1
            return False
        local_file = demos_root(data_dir) / _safe_segment(sid) / fname
        if not local_file.is_file():
            return False
        raw = local_file.read_bytes()
        ct = str(item.get("mime_type") or mimetypes.guess_type(fname)[0] or "application/octet-stream")
        key = cos.make_object_key(sid, fname)
        existing_meta = cos.head_object(key)
        if existing_meta and existing_meta.get("size_bytes") == len(raw):
            stored_key = key
            skipped += 1
        else:
            res = cos.put_bytes(sid, fname, raw, content_type=ct)
            stored_key = res["object_key"]
            uploaded += 1
        item["object_key"] = stored_key
        item["storage_mode"] = "oss"
        item["asset_url"] = cos.presign_get_url(stored_key, expires_in=3600)
        return True

    for row in rows:
        payload = copy.deepcopy(row.payload or {})
        sid = str(payload.get("skill_id") or "")
        demos = list(payload.get("demos") or [])
        changed = False
        for d in demos:
            uploaded_by_fname: dict[str, dict[str, Any]] = {}
            for o in d.get("outputs") or []:
                if o.get("modality") == "text":
                    continue
                if _upload_item_if_local(sid, o):
                    changed = True
                if o.get("filename") and o.get("storage_mode") == "oss":
                    uploaded_by_fname[str(o["filename"])] = o
            cover = d.get("cover")
            if isinstance(cover, dict) and cover.get("filename"):
                cfn = str(cover["filename"])
                if cfn in uploaded_by_fname:
                    src_o = uploaded_by_fname[cfn]
                    if cover.get("storage_mode") != "oss" or cover.get("object_key") != src_o.get("object_key"):
                        cover["object_key"] = src_o["object_key"]
                        cover["storage_mode"] = "oss"
                        cover["asset_url"] = src_o["asset_url"]
                        changed = True
                elif _upload_item_if_local(sid, cover):
                    changed = True
            _sync_video_poster_from_cover(d)
        if changed:
            payload["demos"] = demos
            payload["updated_at"] = now()
            row.payload = payload
            flag_modified(row, "payload")
            row.updated_at = payload["updated_at"]
    db.commit()
    return {
        "ok": True,
        "cos_enabled": True,
        "uploaded": uploaded,
        "skipped": skipped,
        "covers_backfilled": bf["updated_demos"],
    }


def get_default_demo(db, skill_id: str) -> dict[str, Any] | None:
    demos = get_skill_demos(db, skill_id)
    if not demos:
        return None
    return next((d for d in demos if d.get("is_default")), demos[0])


def _save_skill_demos_record(db, owner_id: str, skill_id: str, demos: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # Guarantee exactly one default if list is non-empty
    if demos and not any(d.get("is_default") for d in demos):
        demos[0]["is_default"] = True
    rid = _demo_record_id(skill_id)
    ts = now()
    payload = {"skill_id": skill_id, "demos": demos, "updated_at": ts}
    row = db.get(Record, rid)
    if row and row.kind == DEMO_RECORD_KIND:
        row.payload = payload
        flag_modified(row, "payload")
        row.updated_at = ts
    else:
        db.add(Record(id=rid, kind=DEMO_RECORD_KIND, owner_id=owner_id, payload=payload, created_at=ts, updated_at=ts))
    db.commit()
    return demos


def ensure_default_demos(
    data_dir: Path,
    db,
    owner_id: str,
    skills: list[dict[str, Any]],
    *,
    force: bool = False,
) -> dict[str, list[dict[str, Any]]]:
    """Ensure every provided Skill has at least one realistic fixed Demo ready for instant preview."""
    result: dict[str, list[dict[str, Any]]] = {}
    for sk in skills:
        sid = str(sk.get("id") or "")
        if not sid:
            continue
        existing = get_skill_demos(db, sid, data_dir=data_dir)
        # Verify existing asset demos are present (either in COS or on local disk)
        files_ok = True
        for d in existing:
            for o in d.get("outputs") or []:
                if o.get("storage_mode") == "oss" and o.get("object_key"):
                    continue
                fname = o.get("filename")
                if fname and not (demos_root(data_dir) / _safe_segment(sid) / fname).is_file():
                    files_ok = False
                    break
        if existing and files_ok and not force:
            # One-time persistent cover backfill for legacy DB video/image demos
            result[sid] = ensure_skill_demos_covers(data_dir, db, owner_id, sid)
            continue
        generated = _generate_preset_demos_for_skill(data_dir, sk)
        if generated:
            for d in generated:
                if isinstance(d, dict):
                    ensure_demo_entry_cover(data_dir, sid, d)
            saved = _save_skill_demos_record(db, owner_id, sid, generated)
            result[sid] = _hydrate_demo_urls(saved, data_dir=data_dir)
        else:
            result[sid] = existing
    return result


def snapshot_job_as_demo(
    data_dir: Path,
    db,
    owner_id: str,
    *,
    skill_id: str,
    job_payload: dict[str, Any],
    input_sample: dict[str, Any] | None = None,
    title: str = "",
    summary: str = "",
    source_type: str = "studio_verify",
    recommended_options: dict[str, Any] | None = None,
    replace_existing: bool = False,
    only_if_missing_or_preset: bool = False,
) -> dict[str, Any] | None:
    """Persist a completed job's outputs into `<data_dir>/workshop-demos/<skill_id>/` as a fixed Demo.

    Works seamlessly for:
    - Studio verification auto-demo ("后续可以使用测试信息默认做demo")
    - Studio 1-click "设为官方 Demo"
    - Customer Skill "另存时固化当前轮次效果为专属 Demo"
    """
    existing = get_skill_demos(db, skill_id)
    if only_if_missing_or_preset and existing:
        if any(d.get("source_type") not in ("preset", None) for d in existing):
            return None

    raw_outputs = list(job_payload.get("outputs") or [])
    if not raw_outputs:
        return None

    safe_sid = _safe_segment(skill_id)
    dest_dir = demos_root(data_dir) / safe_sid
    dest_dir.mkdir(parents=True, exist_ok=True)
    demo_id = f"demo-{uid()[:10]}"
    demo_outputs: list[dict[str, Any]] = []
    video_bytes_map: dict[str, bytes] = {}
    missing_local_files = 0

    for idx, out in enumerate(raw_outputs, start=1):
        mod = str(out.get("modality") or "text")
        if mod == "text":
            demo_outputs.append({
                "modality": "text",
                "title": str(out.get("title") or "文本产物样片"),
                "text": str(out.get("text") or ""),
            })
            continue
        lpath_str = str(out.get("local_path") or "").strip()
        lpath = Path(lpath_str) if lpath_str else None
        if lpath and lpath.is_file():
            raw_bytes = lpath.read_bytes()
            storage = get_demo_storage(data_dir)
            if mod == "video":
                comp = compress_demo_video_bytes(raw_bytes, lpath.name)
            else:
                comp = compress_demo_image_bytes(raw_bytes, lpath.name)
            fname = _safe_filename(f"{demo_id}-{idx:02d}{comp['ext']}", default_ext=comp["ext"])
            stored = storage.put_bytes(skill_id, fname, comp["bytes"], content_type=comp["mime_type"]) if hasattr(storage, "put_bytes") else None
            if storage.storage_mode == "oss":
                try:
                    (dest_dir / fname).write_bytes(comp["bytes"])
                except OSError:
                    pass
            if mod == "video":
                video_bytes_map[fname] = comp["bytes"]
            asset_url = stored["asset_url"] if stored else storage.get_read_url(skill_id, fname)
            demo_outputs.append({
                "modality": mod,
                "title": str(out.get("title") or out.get("filename") or f"样片 {idx}"),
                "filename": fname,
                "object_key": stored["object_key"] if stored else storage.make_object_key(skill_id, fname),
                "storage_mode": storage.storage_mode,
                "asset_url": asset_url,
                "mime_type": comp["mime_type"],
                "width": comp.get("width") or out.get("width"),
                "height": comp.get("height") or out.get("height"),
                "duration_sec": comp.get("duration_sec") or out.get("duration_sec"),
                "size_bytes": comp["size_bytes"],
                "original_size_bytes": comp["original_size_bytes"],
                "saved_percent": comp["saved_percent"],
            })
        else:
            missing_local_files += 1
            # Keep metadata placeholder so remote browser client can upload the local blob right away
            demo_outputs.append({
                "modality": mod,
                "title": str(out.get("title") or out.get("filename") or f"样片 {idx}"),
                "filename": "",
                "asset_url": "",
                "local_asset_id": str(out.get("local_asset_id") or ""),
                "node_id": str(out.get("node_id") or job_payload.get("node_id") or ""),
                "pending_client_upload": True,
                "width": out.get("width"),
                "height": out.get("height"),
                "duration_sec": out.get("duration_sec"),
            })

    in_sample = input_sample or {}
    clean_input = {
        "modality": str(in_sample.get("modality") or ("media" if in_sample.get("media_ref_id") or in_sample.get("local_file_path") else "text")),
        "title": str(in_sample.get("title") or job_payload.get("title") or ""),
        "text": str(in_sample.get("text") or in_sample.get("source_text") or "")[:3000],
        "media_note": str(in_sample.get("media_note") or in_sample.get("media_ref_id") or ""),
    }

    ts = now()
    entry = {
        "demo_id": demo_id,
        "title": (title or f"{job_payload.get('skill_name') or skill_id} · 实测效果样片").strip()[:90],
        "summary": (summary or f"来自真实执行任务 {job_payload.get('job_id') or ''} 的固定展示样片。").strip()[:240],
        "source_type": source_type,
        "source_job_id": str(job_payload.get("job_id") or ""),
        "is_default": True,
        "input_sample": clean_input,
        "outputs": demo_outputs,
        "recommended_options": dict(recommended_options or (job_payload.get("applied_overlay") or {}).get("style_overrides") or {}),
        "needs_client_asset_upload": missing_local_files > 0,
        "created_at": ts,
        "updated_at": ts,
    }
    ensure_demo_entry_cover(data_dir, skill_id, entry, video_bytes_by_filename=video_bytes_map)

    if replace_existing:
        demos = [entry]
    else:
        demos = [copy.deepcopy(d) for d in existing]
        for d in demos:
            d["is_default"] = False
        demos.insert(0, entry)
        demos = demos[:8]

    _save_skill_demos_record(db, owner_id, skill_id, demos)
    return entry


def upsert_manual_demo(
    data_dir: Path,
    db,
    owner_id: str,
    *,
    skill_id: str,
    title: str,
    summary: str = "",
    input_title: str = "",
    input_text: str = "",
    input_modality: str = "text",
    output_text: str = "",
    uploaded_files: list[tuple[str, bytes, str]] | None = None,
    cover_file: tuple[str, bytes, str] | None = None,
    recommended_options: dict[str, Any] | None = None,
    replace_existing: bool = False,
    demo_id: str | None = None,
    source_type: str = "manual_upload",
) -> dict[str, Any]:
    """Create or update a fixed Demo manually via admin upload (images/videos) and/or text."""
    clean_title = str(title or "").strip()[:90]
    if not clean_title:
        raise HTTPException(422, "请填写 Demo 标题")

    safe_sid = _safe_segment(skill_id)
    dest_dir = demos_root(data_dir) / safe_sid
    dest_dir.mkdir(parents=True, exist_ok=True)

    target_demo_id = demo_id or f"demo-{uid()[:10]}"
    outputs: list[dict[str, Any]] = []
    video_bytes_map: dict[str, bytes] = {}

    if str(output_text or "").strip():
        outputs.append({
            "modality": "text",
            "title": f"{clean_title}（文本效果）",
            "text": str(output_text).strip(),
        })

    storage = get_demo_storage(data_dir)
    for idx, (orig_name, content, content_type) in enumerate(uploaded_files or [], start=1):
        if not content:
            continue
        ext = Path(orig_name or "").suffix.lower()
        if ext not in ALLOWED_DEMO_EXTS:
            raise HTTPException(422, f"不支持的 Demo 文件格式: {orig_name}（支持 PNG/JPG/WEBP/MP4/WEBM）")
        mod = "video" if ext in (".mp4", ".webm", ".mov") else "image"
        # Automatically apply showcase-grade Demo compression (WebP 480px / Video 360p 12fps)
        comp = (
            compress_demo_video_bytes(content, orig_name)
            if mod == "video"
            else compress_demo_image_bytes(content, orig_name)
        )
        fname = _safe_filename(f"{target_demo_id}-{idx:02d}{comp['ext']}", default_ext=comp["ext"])
        stored = storage.put_bytes(skill_id, fname, comp["bytes"], content_type=comp["mime_type"]) if hasattr(storage, "put_bytes") else None
        if storage.storage_mode == "oss":
            try:
                (dest_dir / fname).write_bytes(comp["bytes"])
            except OSError:
                pass
        if mod == "video":
            video_bytes_map[fname] = comp["bytes"]
        asset_url = stored["asset_url"] if stored else storage.get_read_url(skill_id, fname)
        outputs.append({
            "modality": mod,
            "title": Path(orig_name).stem[:60] or f"样片 {idx}",
            "filename": fname,
            "object_key": stored["object_key"] if stored else storage.make_object_key(skill_id, fname),
            "storage_mode": storage.storage_mode,
            "asset_url": asset_url,
            "mime_type": comp["mime_type"],
            "width": comp.get("width"),
            "height": comp.get("height"),
            "duration_sec": comp.get("duration_sec"),
            "size_bytes": comp["size_bytes"],
            "original_size_bytes": comp["original_size_bytes"],
            "saved_percent": comp["saved_percent"],
        })

    if not outputs:
        raise HTTPException(422, "请至少提供输出样片文本，或上传至少一张样图 / 一段样片视频")

    explicit_cover: dict[str, Any] | None = None
    if cover_file is not None:
        c_name, c_bytes, _ = cover_file
        if c_bytes:
            c_ext = Path(c_name or "cover.png").suffix.lower()
            if c_ext not in ALLOWED_COVER_EXTS:
                raise HTTPException(422, f"列表封面小图仅支持 PNG/JPG/WEBP 格式: {c_name}")
            explicit_cover = _store_demo_cover_bytes(
                data_dir,
                skill_id,
                f"{target_demo_id}-cover",
                c_bytes,
                c_name or "cover.png",
                source="manual_cover",
            )

    ts = now()
    existing = [copy.deepcopy(d) for d in get_skill_demos(db, skill_id)]

    # If updating an existing demo_id (e.g. remote client uploading blobs for a customer skill demo)
    if demo_id:
        idx_found = next((i for i, d in enumerate(existing) if d.get("demo_id") == demo_id), None)
        if idx_found is not None:
            old = existing[idx_found]
            old["title"] = clean_title
            if summary:
                old["summary"] = summary.strip()[:240]
            if input_title or input_text:
                old["input_sample"] = {
                    "modality": input_modality or old.get("input_sample", {}).get("modality", "text"),
                    "title": input_title or old.get("input_sample", {}).get("title", ""),
                    "text": input_text or old.get("input_sample", {}).get("text", ""),
                }
            old["outputs"] = outputs
            if explicit_cover is not None:
                old["cover"] = explicit_cover
                _sync_video_poster_from_cover(old)
            else:
                old.pop("cover", None)
                ensure_demo_entry_cover(data_dir, skill_id, old, video_bytes_by_filename=video_bytes_map)
            old["needs_client_asset_upload"] = False
            if recommended_options is not None:
                old["recommended_options"] = dict(recommended_options)
            old["updated_at"] = ts
            _save_skill_demos_record(db, owner_id, skill_id, existing)
            return old

    entry = {
        "demo_id": target_demo_id,
        "title": clean_title,
        "summary": str(summary or "管理员手动维护的固定效果样片。").strip()[:240],
        "source_type": source_type,
        "is_default": True,
        "input_sample": {
            "modality": input_modality or "text",
            "title": str(input_title or clean_title).strip()[:160],
            "text": str(input_text or "").strip()[:3000],
        },
        "outputs": outputs,
        "recommended_options": dict(recommended_options or {}),
        "created_at": ts,
        "updated_at": ts,
    }
    if explicit_cover is not None:
        entry["cover"] = explicit_cover
        _sync_video_poster_from_cover(entry)
    else:
        ensure_demo_entry_cover(data_dir, skill_id, entry, video_bytes_by_filename=video_bytes_map)

    if replace_existing:
        demos = [entry]
    else:
        for d in existing:
            d["is_default"] = False
        existing.insert(0, entry)
        demos = existing[:8]

    _save_skill_demos_record(db, owner_id, skill_id, demos)
    return entry


def commit_presigned_demo(
    data_dir: Path,
    db,
    owner_id: str,
    *,
    skill_id: str,
    title: str,
    summary: str = "",
    input_title: str = "",
    input_text: str = "",
    input_modality: str = "text",
    output_text: str = "",
    uploaded_objects: list[dict[str, Any]] | None = None,
    cover_object: dict[str, Any] | None = None,
    recommended_options: dict[str, Any] | None = None,
    replace_existing: bool = False,
    demo_id: str | None = None,
    source_type: str = "manual_upload",
) -> dict[str, Any]:
    """Commit objects uploaded via the unified `presign -> PUT -> commit` protocol (local_server or OSS)."""
    clean_title = str(title or "").strip()[:90]
    if not clean_title:
        raise HTTPException(422, "请填写 Demo 标题")
    storage = get_demo_storage(data_dir)
    outputs: list[dict[str, Any]] = []
    auto_extracted_cover: dict[str, Any] | None = None
    if str(output_text or "").strip():
        outputs.append({
            "modality": "text",
            "title": f"{clean_title}（文本效果）",
            "text": str(output_text).strip(),
        })
    for idx, obj in enumerate(uploaded_objects or [], start=1):
        fname = Path(str(obj.get("filename") or obj.get("object_key") or f"demo-{idx}")).name
        obj_key = str(obj.get("object_key") or storage.make_object_key(skill_id, fname))
        mod = str(obj.get("modality") or ("video" if Path(fname).suffix.lower() in (".mp4", ".webm", ".mov") else "image"))
        out_item: dict[str, Any] = {
            "modality": mod,
            "title": str(obj.get("title") or Path(fname).stem[:60] or f"样片 {idx}"),
            "filename": fname,
            "object_key": obj_key,
            "storage_mode": str(obj.get("storage_mode") or storage.storage_mode),
            "asset_url": str(obj.get("asset_url") or storage.get_read_url(skill_id, fname, object_key=obj_key)),
            "mime_type": str(obj.get("mime_type") or ("video/mp4" if mod == "video" else "image/webp")),
            "width": obj.get("width"),
            "height": obj.get("height"),
            "duration_sec": obj.get("duration_sec"),
            "size_bytes": obj.get("size_bytes"),
            "original_size_bytes": obj.get("original_size_bytes"),
            "saved_percent": obj.get("saved_percent"),
        }
        if obj.get("poster_url"):
            out_item["poster_url"] = str(obj["poster_url"])
        if auto_extracted_cover is None and isinstance(obj.get("cover"), dict):
            auto_extracted_cover = _normalize_cover_object(
                storage, skill_id, obj.get("cover"), default_source="auto_video_frame"
            )
        outputs.append(out_item)
    if not outputs:
        raise HTTPException(422, "提交 Demo 需要至少包含一个已上传媒体对象或文本效果")

    resolved_cover = (
        _normalize_cover_object(storage, skill_id, cover_object, default_source="manual_cover")
        or auto_extracted_cover
    )

    ts = now()
    existing = [copy.deepcopy(d) for d in get_skill_demos(db, skill_id)]
    if demo_id:
        idx_found = next((i for i, d in enumerate(existing) if d.get("demo_id") == demo_id), None)
        if idx_found is not None:
            old = existing[idx_found]
            old["title"] = clean_title
            if summary:
                old["summary"] = summary.strip()[:240]
            old["outputs"] = outputs
            if resolved_cover is not None:
                old["cover"] = resolved_cover
                _sync_video_poster_from_cover(old)
            else:
                old.pop("cover", None)
                ensure_demo_entry_cover(data_dir, skill_id, old)
            old["needs_client_asset_upload"] = False
            old["updated_at"] = ts
            _save_skill_demos_record(db, owner_id, skill_id, existing)
            return old

    entry = {
        "demo_id": demo_id or f"demo-{uid()[:10]}",
        "title": clean_title,
        "summary": str(summary or "通过统一预签名协议上传并压缩的固定 Demo 样片。").strip()[:240],
        "source_type": source_type,
        "is_default": True,
        "input_sample": {
            "modality": input_modality or "text",
            "title": str(input_title or clean_title).strip()[:160],
            "text": str(input_text or "").strip()[:3000],
        },
        "outputs": outputs,
        "recommended_options": dict(recommended_options or {}),
        "created_at": ts,
        "updated_at": ts,
    }
    if resolved_cover is not None:
        entry["cover"] = resolved_cover
        _sync_video_poster_from_cover(entry)
    else:
        ensure_demo_entry_cover(data_dir, skill_id, entry)
    if replace_existing:
        demos = [entry]
    else:
        for d in existing:
            d["is_default"] = False
        existing.insert(0, entry)
        demos = existing[:8]
    _save_skill_demos_record(db, owner_id, skill_id, demos)
    return entry


def set_default_demo(db, owner_id: str, skill_id: str, demo_id: str) -> list[dict[str, Any]]:
    demos = [copy.deepcopy(d) for d in get_skill_demos(db, skill_id)]
    if not any(d.get("demo_id") == demo_id for d in demos):
        raise HTTPException(404, "指定的固定 Demo 不存在")
    for d in demos:
        d["is_default"] = d.get("demo_id") == demo_id
    return _save_skill_demos_record(db, owner_id, skill_id, demos)


def delete_skill_demo(data_dir: Path, db, owner_id: str, skill_id: str, demo_id: str) -> list[dict[str, Any]]:
    demos = [copy.deepcopy(d) for d in get_skill_demos(db, skill_id)]
    target = next((d for d in demos if d.get("demo_id") == demo_id), None)
    if not target:
        raise HTTPException(404, "指定的固定 Demo 不存在")
    remaining = [d for d in demos if d.get("demo_id") != demo_id]
    # Remove orphaned files on disk (outputs + dedicated cover image)
    still_used = {
        o.get("filename")
        for d in remaining
        for o in (d.get("outputs") or [])
        if o.get("filename")
    }
    for d in remaining:
        cov = d.get("cover")
        if isinstance(cov, dict) and cov.get("filename"):
            still_used.add(cov["filename"])
    safe_sid = _safe_segment(skill_id)
    storage = get_demo_storage(data_dir)
    to_remove: list[tuple[str, str | None]] = [
        (str(o.get("filename")), o.get("object_key"))
        for o in (target.get("outputs") or [])
        if o.get("filename")
    ]
    t_cov = target.get("cover")
    if isinstance(t_cov, dict) and t_cov.get("filename"):
        to_remove.append((str(t_cov.get("filename")), t_cov.get("object_key")))
    removed_fnames: set[str] = set()
    for fname, obj_key in to_remove:
        if fname and fname not in still_used and fname not in removed_fnames:
            removed_fnames.add(fname)
            try:
                storage.delete_object(skill_id, fname, object_key=obj_key)
            except Exception:
                pass
            fpath = demos_root(data_dir) / safe_sid / fname
            if fpath.is_file():
                try:
                    fpath.unlink()
                except OSError:
                    pass
    return _save_skill_demos_record(db, owner_id, skill_id, remaining)
