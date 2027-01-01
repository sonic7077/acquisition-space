"""AI Escort (AI 保驾护航) for Skill Studio admission, normalization, and self-healing verification.

Design guarantees:
1. Strict Copy Isolation: ONLY mutates the Studio Skill copy record & its `refactored/` manifest.
   NEVER modifies original repository Skill files (`docs/`, `scripts/`, `skills/`).
2. Whitelist & Security Redline Guardrails:
   - Every proposed patch (mode, compiler, required_packs, safe verify options) is checked against
     platform whitelists and re-audited via `scan_copy_directory` + `audit_execution_plan`.
   - Hard environment / security blockers (offline node, COS/network outage, corrupt media,
     shell redline) stop immediately with an actionable manual checklist instead of blind retries.
3. Cloud LLM + Deterministic Fallback:
   - Uses the platform's configured LLM (`_resolve_model_config` + `_call_platform_llm`) when available.
   - Gracefully falls back to deterministic diagnostic rules when offline or unconfigured.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from ..db import Record, User, now

from .service import _call_platform_llm, _resolve_model_config
from .skills import audit_execution_plan
from .studio import (
    STUDIO_SKILL_KIND,
    compile_studio_skill_plan,
    refactor_studio_skill,
    scan_copy_directory,
)

MAX_AUTO_ESCORT_ROUNDS = 3

ALLOWED_PACKS = {
    "pack-media-core",
    "pack-fonts-cjk",
    "pack-fonts-web",
    "pack-audio-assets",
    "pack-web-render",
    "pack-browser-shell",
    "pack-asr-local",
    "pack-pixel-jaycen",
}
REQUIRED_ALLOWED_PACKS = {"pack-media-core", "pack-fonts-cjk", "pack-web-render", "pack-pixel-jaycen"}
ALLOWED_MODES = {"cloud_only", "client_hybrid"}
ALLOWED_COMPILERS = {
    "cloud_writer",
    "baoyu_xhs",
    "baoyu_infographic",
    "baoyu_cover",
    "mofang_wechat",
    "social_card",
    "pixel_jaycen",
    "pixel_video",
    "timeline_flat",
    "timeline_markmap",
    "timeline_lanshu",
    "framevideo_polish",
    "guizang_html_card",
    "local_media_transcribe",
}
SAFE_VERIFY_OPTION_KEYS = {
    "primary_color",
    "tone_mode",
    "deck_format",
    "layout_archetype",
    "seconds_per_slide",
    "prefer_hw_encode",
    "width",
    "height",
    "fps",
    "aspect_ratio",
    "prompt_guardrail",
}

HARD_BLOCK_PATTERNS: list[tuple[str, str, list[str]]] = [
    (
        "node_offline",
        r"离线|offline|unreachable|connection\s+refused|connect\s+error|节点不在线|未能连接|无法连接本机|未找到在线节点|timed\s*out",
        [
            "检查目标管理员本机电脑是否已启动 AcquisitionAgent 客户端",
            "在「Skill 准入中心 → 节点、插件包与 COS 分发」刷新确认节点状态为在线就绪",
            "若本机网络切换过，重启客户端或重新配对后再试跑",
        ],
    ),
    (
        "security_redline",
        r"高危\s*Shell\s*阻断|contains_skill_source|非法操作|越权|禁止下发|path\s+traversal|redline",
        [
            "检查副本目录内是否残留任意 shell 执行语句（subprocess / os.system / eval）",
            "将原始脚本调用替换为白名单归一化算子（media.* / render.* / asr.*），不要绕过安全红线",
        ],
    ),
    (
        "cos_network",
        r"cos\.ap-|myqcloud|presign|dns|ssl\s+error|502\s+bad\s+gateway|503\s+service",
        [
            "检查腾讯云 COS 存储桶连通性与子账号权限配置",
            "核对本机代理或防火墙是否拦截了 *.myqcloud.com 访问",
        ],
    ),
    (
        "corrupt_media",
        r"invalid\s+data\s+found|moov\s+atom\s+not\s+found|no\s+such\s+file|corrupt|文件不存在|损坏",
        [
            "确认试跑选用的本地媒体/素材文件真实存在且未损坏",
            "在步骤 3 切换另一条可用素材后重新试跑",
        ],
    ),
    (
        "server_pack_missing",
        r"服务端尚未构建适配|服务端暂未就绪适配",
        [
            "当前服务端尚未构建该平台对应的插件包压缩包",
            "请切换到「Skill 准入中心 → 节点、插件包与 COS 分发」点击「准备服务端插件包」后再试跑",
        ],
    ),
]


def default_escort_state() -> dict[str, Any]:
    return {
        "enabled": True,
        "max_rounds": MAX_AUTO_ESCORT_ROUNDS,
        "status": "idle",  # idle | monitoring | auto_retrying | healed | passed | hard_blocked | exhausted
        "auto_rounds_used": 0,
        "total_rounds": 0,
        "last_error": "",
        "last_category": "",
        "manual_checklist": [],
        "rounds": [],
        "updated_at": now(),
    }


def _extract_json_block(raw: str) -> dict[str, Any] | None:
    text = str(raw or "").strip()
    if not text:
        return None
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.S)
    candidate = fenced.group(1) if fenced else text
    start = candidate.find("{")
    end = candidate.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        parsed = json.loads(candidate[start : end + 1])
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def classify_verify_failure(error_text: str, skill_payload: dict[str, Any], job_payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Classify failure into hard_blocked (stop immediately) vs auto_fixable categories."""
    err = str(error_text or "").strip()
    low = err.lower()
    for cat, pat, checklist in HARD_BLOCK_PATTERNS:
        if re.search(pat, err, flags=re.I):
            return {
                "category": cat,
                "hard_blocked": True,
                "manual_checklist": checklist,
            }

    # Check media/render param errors BEFORE missing_pack so "FFmpeg error: height not divisible by 2" isn't misclassified!
    if re.search(r"not\s+divisible\s+by\s+2|videotoolbox|hw_encode|h264|codec|resolution|fps|overflow|render\s+timeout|pillow|width|height", low):
        return {"category": "media_param_invalid", "hard_blocked": False, "manual_checklist": []}

    # Check missing pack / binary / font declarations
    if re.search(r"pack-media-core|pack-fonts-cjk|pack-web-render|pack-asr-local|未安装插件|missing\s+pack|command\s+not\s+found|未找到\s*(ffmpeg|chrome|chromium|whisper)|font|乱码", low):
        return {"category": "missing_pack", "hard_blocked": False, "manual_checklist": []}

    if re.search(r"需要先选择一个视频或音频|media_token|compiler|未完成.*改造|execution_mode|未知算子|unsupported\s+op", low):
        return {"category": "compiler_or_mode_mismatch", "hard_blocked": False, "manual_checklist": []}

    if re.search(r"空输出|empty|output|json|格式|入参|source_text|title", low):
        return {"category": "input_or_schema_gap", "hard_blocked": False, "manual_checklist": []}

    # Fallback: check if audit_report has blockers
    if (skill_payload.get("audit_report") or {}).get("blocked"):
        return {
            "category": "security_redline",
            "hard_blocked": True,
            "manual_checklist": HARD_BLOCK_PATTERNS[1][2],
        }

    return {"category": "runtime_unknown", "hard_blocked": False, "manual_checklist": []}


def _deterministic_repair_proposal(
    *,
    category: str,
    error_text: str,
    skill_payload: dict[str, Any],
    verify_inputs: dict[str, Any],
    job_payload: dict[str, Any] | None,
    admin_hint: str = "",
) -> dict[str, Any]:
    """Deterministic safe patch generator (also serves as rock-solid fallback when LLM is unconfigured)."""
    low = f"{error_text} {admin_hint}".lower()
    cur_mode = str(skill_payload.get("execution_mode") or "cloud_only")
    cur_compiler = str(skill_payload.get("compiler_kind") or "cloud_writer")
    cur_packs = list(skill_payload.get("required_packs") or [])
    cur_opts = dict(verify_inputs.get("options") or {})

    patch: dict[str, Any] = {}
    changes: list[str] = []
    diagnosis = f"检测到试跑失败（{category}）：{error_text or '未知错误'}"
    rationale = "按平台安全自愈规则生成最小副本修复补丁"

    if category == "missing_pack":
        new_packs = list(cur_packs)
        if re.search(r"ffmpeg|ffprobe|pack-media-core|video|audio", low) and "pack-media-core" not in new_packs:
            new_packs.append("pack-media-core")
            changes.append("补齐依赖插件包 pack-media-core（静态 FFmpeg/FFprobe）")
        if re.search(r"chrome|chromium|playwright|html|pack-web-render", low) and "pack-web-render" not in new_packs:
            new_packs.append("pack-web-render")
            changes.append("补齐依赖插件包 pack-web-render（无头渲染引擎）")
        if re.search(r"font|cjk|中文|乱码|pack-fonts-cjk", low) and "pack-fonts-cjk" not in new_packs:
            new_packs.append("pack-fonts-cjk")
            changes.append("补齐依赖插件包 pack-fonts-cjk（中文字体包）")
        if re.search(r"whisper|asr|转写|pack-asr-local", low) and "pack-media-core" not in new_packs:
            new_packs.append("pack-media-core")
            changes.append("补齐抽轨基础依赖包 pack-media-core（pack-asr-local 为可选增强，缺失时自动降级保留纯音轨）")
        if not new_packs and cur_mode == "client_hybrid":
            new_packs.append("pack-fonts-cjk")
            changes.append("补齐默认字体插件包 pack-fonts-cjk 并开启自动补装")
        patch["required_packs"] = new_packs
        patch["auto_install_packs"] = True
        diagnosis = "试跑缺少必需的本机归一化插件包声明或本机尚未预装对应插件包。"
        rationale = "自动补齐副本 required_packs 声明并启用 auto_install_packs 自动拉取 COS 插件包后重跑。"

    elif category == "compiler_or_mode_mismatch":
        if cur_compiler == "local_media_transcribe" and not verify_inputs.get("media_ref_id") and not verify_inputs.get("local_file_path"):
            # Fallback to cloud_writer or social_card only if user didn't provide media? Better: keep transcribe if it's transcribe skill, or suggest media; if it's a custom uploaded text skill mistakenly marked transcribe, fix compiler!
            if str(skill_payload.get("source_type") or "") == "uploaded_custom":
                patch["execution_mode"] = "cloud_only"
                patch["compiler_kind"] = "cloud_writer"
                patch["required_packs"] = []
                changes.append("将自定义纯文本 Skill 从 local_media_transcribe 修正为 cloud_only + cloud_writer")
                diagnosis = "上传的自定义 Skill 未绑定视频/音频入参，但编译器误设为音视频转写。"
                rationale = "切换为纯云端文案编译器，避免空媒体入参阻断。"
            else:
                diagnosis = "音视频转写 Skill 试跑缺少视频/音频入参，无法编译抽轨计划。"
                rationale = "尝试自动从平台媒体池匹配可用样本或需在步骤 3 选择一条视频素材。"
                patch["auto_pick_media"] = True
                changes.append("自动从平台已有媒体素材库匹配试跑音视频样本")
        else:
            if cur_mode == "client_hybrid" and cur_compiler == "cloud_writer":
                patch["compiler_kind"] = "social_card"
                if "pack-fonts-cjk" not in cur_packs:
                    patch["required_packs"] = [*cur_packs, "pack-fonts-cjk"]
                changes.append("端云协同模式编译器从 cloud_writer 修正为 social_card 并补齐字体包")
                diagnosis = "端云协同 Skill 误配置了纯云端编译器 cloud_writer。"
                rationale = "改为标准图文渲染编译器 social_card 并重跑。"
            else:
                patch["ensure_audited"] = True
                changes.append("重新固化归一化改造清单 skill_manifest.json")
                diagnosis = "副本改造清单状态与当前执行模式存在偏差。"
                rationale = "自动重新确认工具归一清单后发起复测。"

    elif category == "media_param_invalid":
        new_opts = dict(cur_opts)
        # Ensure even dimensions for H.264/FFmpeg compatibility
        for k in ("width", "height"):
            if k in new_opts:
                try:
                    v = int(new_opts[k])
                    if v % 2 != 0:
                        new_opts[k] = v + 1
                        changes.append(f"将奇数分辨率 {k}={v} 规整为偶数 {v + 1}（满足 H.264 编码要求）")
                except Exception:
                    new_opts.pop(k, None)
        if re.search(r"videotoolbox|hw_encode|codec|encoder|h264", low) or new_opts.get("prefer_hw_encode", True):
            new_opts["prefer_hw_encode"] = False
            changes.append("关闭硬件加速编码（prefer_hw_encode=false），切换为通用高兼容 libx264 软编兜底")
        if "seconds_per_slide" in new_opts:
            try:
                sec = float(new_opts["seconds_per_slide"])
                clamped = max(1.5, min(5.0, sec))
                if clamped != sec:
                    new_opts["seconds_per_slide"] = clamped
                    changes.append(f"单页时长 {sec}s 超出安全范围，调整为 {clamped}s")
            except Exception:
                new_opts["seconds_per_slide"] = 2.5
                changes.append("重置异常单页时长参数为 2.5s")
        if not changes:
            new_opts["prefer_hw_encode"] = False
            new_opts["tone_mode"] = new_opts.get("tone_mode") or "light"
            changes.append("启用高兼容软件编码兜底与标准安全渲染参数")
        patch["verify_options"] = new_opts
        diagnosis = "本机渲染或 FFmpeg 编码参数不兼容当前设备/分辨率约束。"
        rationale = "规整偶数分辨率并切换为高兼容软件编码参数后自动重跑。"

    elif category == "input_or_schema_gap":
        patch["fallback_source_text"] = (
            "35岁家庭经济支柱重疾险保额规划三步法：\n"
            "1. 先算3到5年家庭刚性支出与房贷缺口。\n"
            "2. 搭配百万医疗险覆盖大额住院费用。\n"
            "3. 预算有限时先做足保额再拉长保障期限。"
        )
        new_opts = dict(cur_opts)
        new_opts["prompt_guardrail"] = "必须输出结构清晰、分段明确的中文业务内容，至少包含标题与3条要点。"
        patch["verify_options"] = new_opts
        changes.append("补全标准业务试跑样本文本，并收紧云端输出结构约束")
        diagnosis = "试跑输入文本过短或云端产出未达到结构化输出要求。"
        rationale = "注入标准结构化业务测试样本与格式约束后重新验证。"

    else:
        # Generic safe self-heal step
        new_opts = dict(cur_opts)
        new_opts["prefer_hw_encode"] = False
        patch["verify_options"] = new_opts
        patch["auto_install_packs"] = True
        if cur_mode == "client_hybrid" and "pack-fonts-cjk" not in cur_packs:
            patch["required_packs"] = [*cur_packs, "pack-fonts-cjk"]
            changes.append("补齐基础字体包 pack-fonts-cjk")
        if admin_hint.strip():
            new_opts["prompt_guardrail"] = admin_hint.strip()[:240]
            changes.append(f"注入管理员排障指令：{admin_hint.strip()[:60]}")
        changes.append("开启自动补装插件包与高兼容软件渲染兜底")
        diagnosis = f"试跑发生运行期异常：{error_text[:180] or '执行未返回有效产物'}。"
        rationale = "采用高兼容渲染参数与自动插件校验重跑验证。"

    return {
        "engine": "rule_engine",
        "category": category,
        "hard_blocked": False,
        "diagnosis": diagnosis,
        "rationale": rationale,
        "changes": changes,
        "patch": patch,
        "manual_checklist": [],
    }


def diagnose_and_propose_repair(
    app,
    db,
    *,
    skill_payload: dict[str, Any],
    error_text: str,
    verify_inputs: dict[str, Any],
    job_payload: dict[str, Any] | None = None,
    prior_rounds: list[dict[str, Any]] | None = None,
    admin_hint: str = "",
) -> dict[str, Any]:
    """Diagnose a verification failure using platform LLM (with deterministic fallback) and produce a whitelisted patch."""
    cls = classify_verify_failure(error_text, skill_payload, job_payload)
    if cls["hard_blocked"]:
        return {
            "engine": "security_and_env_guard",
            "category": cls["category"],
            "hard_blocked": True,
            "diagnosis": f"命中硬阻塞项（{cls['category']}），自动修复已安全停止：{error_text[:220]}",
            "rationale": "此类问题属于运行环境、网络连通性或安全红线问题，禁止通过修改副本配置强行绕过。",
            "changes": [],
            "patch": {},
            "manual_checklist": cls["manual_checklist"],
        }

    # Build deterministic baseline first (guarantees non-empty safe fallback)
    proposal = _deterministic_repair_proposal(
        category=cls["category"],
        error_text=error_text,
        skill_payload=skill_payload,
        verify_inputs=verify_inputs,
        job_payload=job_payload,
        admin_hint=admin_hint,
    )

    # Attempt cloud LLM enhancement when platform model is configured
    model_cfg = _resolve_model_config(db)
    if model_cfg:
        sys_prompt = (
            "你是获客空间「Skill 准入中心」的 AI 保驾护航排障专家。\n"
            "你的职责是分析 Skill 副本在试跑时的报错日志，输出严格 JSON 格式的根因诊断与安全修复补丁。\n"
            "红线规则：\n"
            "1. 只能调整白名单内的字段：execution_mode(cloud_only/client_hybrid)、compiler_kind("
            + "/".join(sorted(ALLOWED_COMPILERS))
            + ")、required_packs("
            + "/".join(sorted(ALLOWED_PACKS))
            + ")、verify_options(width/height/fps/prefer_hw_encode/seconds_per_slide/tone_mode/prompt_guardrail)、auto_install_packs(bool)。\n"
            "2. 严禁输出任何 shell 命令、系统路径或绕过安全审核的指令。\n"
            "3. 若判断属于节点离线/网络故障/素材损坏/安全红线，设置 hard_blocked=true 并给出 manual_checklist。\n"
            "4. 只返回一个 JSON 对象，字段：hard_blocked(bool), category(str), diagnosis(str), rationale(str), "
            "changes(list[str]), patch(dict), manual_checklist(list[str])。"
        )
        context_obj = {
            "skill_id": skill_payload.get("id"),
            "skill_name": skill_payload.get("name"),
            "execution_mode": skill_payload.get("execution_mode"),
            "compiler_kind": skill_payload.get("compiler_kind"),
            "required_packs": skill_payload.get("required_packs") or [],
            "error_text": error_text[:600],
            "job_stage": (job_payload or {}).get("stage"),
            "job_detail": (job_payload or {}).get("detail"),
            "verify_options": verify_inputs.get("options") or {},
            "prior_rounds": [
                {"round": r.get("round"), "category": r.get("category"), "changes": r.get("changes")}
                for r in (prior_rounds or [])[-3:]
            ],
            "admin_hint": admin_hint[:300],
        }
        llm_raw = _call_platform_llm(app, model_cfg, sys_prompt, json.dumps(context_obj, ensure_ascii=False))
        llm_json = _extract_json_block(llm_raw or "")
        if llm_json:
            if llm_json.get("hard_blocked"):
                return {
                    "engine": "platform_llm",
                    "category": str(llm_json.get("category") or cls["category"]),
                    "hard_blocked": True,
                    "diagnosis": str(llm_json.get("diagnosis") or proposal["diagnosis"])[:320],
                    "rationale": str(llm_json.get("rationale") or "AI 判定为硬阻塞，停止自动重试")[:320],
                    "changes": [],
                    "patch": {},
                    "manual_checklist": [str(x)[:160] for x in (llm_json.get("manual_checklist") or [])[:5]]
                    or ["请根据报错日志检查本机环境与输入素材后重试"],
                }
            # Merge validated LLM patch over deterministic baseline
            sanitized_patch = sanitize_escort_patch(llm_json.get("patch") if isinstance(llm_json.get("patch"), dict) else {})
            if sanitized_patch:
                merged_patch = dict(proposal["patch"])
                merged_patch.update(sanitized_patch)
                proposal = {
                    "engine": "platform_llm",
                    "category": str(llm_json.get("category") or cls["category"]),
                    "hard_blocked": False,
                    "diagnosis": str(llm_json.get("diagnosis") or proposal["diagnosis"])[:320],
                    "rationale": str(llm_json.get("rationale") or proposal["rationale"])[:320],
                    "changes": [str(x)[:160] for x in (llm_json.get("changes") or proposal["changes"])[:6]],
                    "patch": merged_patch,
                    "manual_checklist": [],
                }
            else:
                proposal["engine"] = "platform_llm+rule"
                if llm_json.get("diagnosis"):
                    proposal["diagnosis"] = str(llm_json["diagnosis"])[:320]
                if llm_json.get("rationale"):
                    proposal["rationale"] = str(llm_json["rationale"])[:320]

    return proposal


def sanitize_escort_patch(raw_patch: dict[str, Any]) -> dict[str, Any]:
    """Strictly enforce whitelist boundaries on any AI-proposed repair patch."""
    clean: dict[str, Any] = {}
    if raw_patch.get("execution_mode") in ALLOWED_MODES:
        clean["execution_mode"] = str(raw_patch["execution_mode"])
    if raw_patch.get("compiler_kind") in ALLOWED_COMPILERS:
        clean["compiler_kind"] = str(raw_patch["compiler_kind"])
    if isinstance(raw_patch.get("required_packs"), list):
        packs = [str(pk) for pk in raw_patch["required_packs"] if str(pk) in REQUIRED_ALLOWED_PACKS]
        clean["required_packs"] = list(dict.fromkeys(packs))
    if isinstance(raw_patch.get("auto_install_packs"), bool):
        clean["auto_install_packs"] = raw_patch["auto_install_packs"]
    if isinstance(raw_patch.get("ensure_audited"), bool):
        clean["ensure_audited"] = raw_patch["ensure_audited"]
    if isinstance(raw_patch.get("auto_pick_media"), bool):
        clean["auto_pick_media"] = raw_patch["auto_pick_media"]
    if isinstance(raw_patch.get("fallback_source_text"), str) and raw_patch["fallback_source_text"].strip():
        clean["fallback_source_text"] = raw_patch["fallback_source_text"].strip()[:2000]
    if isinstance(raw_patch.get("verify_options"), dict):
        safe_opts: dict[str, Any] = {}
        for k, v in raw_patch["verify_options"].items():
            if k not in SAFE_VERIFY_OPTION_KEYS:
                continue
            if k in ("width", "height"):
                try:
                    iv = max(240, min(3840, int(v)))
                    safe_opts[k] = iv if iv % 2 == 0 else iv + 1
                except Exception:
                    continue
            elif k == "fps":
                try:
                    safe_opts[k] = max(12, min(60, int(v)))
                except Exception:
                    continue
            elif k == "seconds_per_slide":
                try:
                    safe_opts[k] = max(1.5, min(6.0, float(v)))
                except Exception:
                    continue
            elif k == "prefer_hw_encode":
                safe_opts[k] = bool(v)
            elif isinstance(v, (str, int, float, bool)):
                safe_opts[k] = v
        if safe_opts:
            clean["verify_options"] = safe_opts
    return clean


def apply_safe_patch_to_copy(
    data_dir: Path,
    db,
    skill_id: str,
    *,
    patch: dict[str, Any],
    verify_inputs: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Apply a whitelisted patch ONLY to the Studio Skill copy and re-run security redline checks."""
    clean = sanitize_escort_patch(patch)
    row = db.get(Record, skill_id)
    if not row or row.kind != STUDIO_SKILL_KIND:
        raise HTTPException(404, f"未找到准入 Skill 副本: {skill_id}")
    p = dict(row.payload or {})

    # 1. Re-verify static security redlines on copy directory
    copy_dir = Path(str(p.get("copy_dir") or ""))
    audit_report = scan_copy_directory(copy_dir) if copy_dir.is_dir() else (p.get("audit_report") or {})
    if audit_report.get("blocked"):
        return (
            p,
            verify_inputs,
            {"passed": False, "reason": "副本目录仍存在高危 Shell 安全阻断项，拒绝自动放行"},
        )

    # 2. Apply copy-level config updates via refactor_studio_skill so skill_manifest.json stays authoritative
    need_refactor = any(k in clean for k in ("execution_mode", "compiler_kind", "required_packs", "ensure_audited"))
    if need_refactor or p.get("status") not in ("audited", "verified", "lab_published"):
        p = refactor_studio_skill(
            data_dir,
            db,
            skill_id,
            execution_mode=clean.get("execution_mode"),
            compiler_kind=clean.get("compiler_kind"),
            required_packs=clean.get("required_packs"),
        )

    # 3. Prepare updated verify_inputs (only in-memory + stored on copy's last_verify_inputs)
    next_inputs = dict(verify_inputs or {})
    next_opts = dict(next_inputs.get("options") or {})
    if isinstance(clean.get("verify_options"), dict):
        next_opts.update(clean["verify_options"])
    next_inputs["options"] = next_opts
    if clean.get("fallback_source_text") and len(str(next_inputs.get("source_text") or "").strip()) < 16:
        next_inputs["source_text"] = clean["fallback_source_text"]
    if clean.get("auto_install_packs") is not None:
        next_inputs["auto_install_packs"] = bool(clean["auto_install_packs"])

    # 4. Dry-run Execution Plan security audit for client_hybrid skills
    plan_audit_ok = True
    plan_audit_note = "纯云端模式，无本机命令下发"
    if p.get("execution_mode") == "client_hybrid":
        try:
            dummy_token = "local_media_probe_token" if p.get("compiler_kind") == "local_media_transcribe" else None
            sample_plan = compile_studio_skill_plan(
                p,
                job_id="escort-dryrun-check",
                title=str(next_inputs.get("title") or p.get("name") or skill_id),
                source_text=str(next_inputs.get("source_text") or "测试样本文案"),
                video_token=dummy_token,
                options=next_opts,
            )
            pa = audit_execution_plan(sample_plan)
            if pa.get("contains_skill_source"):
                plan_audit_ok = False
                plan_audit_note = "编译后的执行计划疑似包含 Skill 源码片段，已被安全红线拦截"
            else:
                plan_audit_note = f"白名单算子校验通过（{len(sample_plan.get('steps') or [])} 步，零源码泄露）"
        except HTTPException as exc:
            plan_audit_note = f"计划预检提示：{exc.detail}"
        except Exception as exc:
            plan_audit_ok = False
            plan_audit_note = f"执行计划安全复核失败：{exc}"

    # 5. Persist patch audit file inside copy's refactored/ directory (never touching original repo!)
    if copy_dir.is_dir():
        ref_dir = copy_dir.parent / "refactored"
        ref_dir.mkdir(parents=True, exist_ok=True)
        patch_log_path = ref_dir / "ai_escort_patches.json"
        history: list[dict[str, Any]] = []
        if patch_log_path.is_file():
            try:
                loaded = json.loads(patch_log_path.read_text(encoding="utf-8"))
                if isinstance(loaded, list):
                    history = loaded
            except Exception:
                history = []
        history.append({"applied_at": now(), "patch": clean, "plan_audit_note": plan_audit_note})
        patch_log_path.write_text(json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")

    return p, next_inputs, {"passed": plan_audit_ok, "reason": plan_audit_note}


def ai_normalize_studio_skill(
    app,
    data_dir: Path,
    db,
    skill_id: str,
    *,
    admin_hint: str = "",
) -> dict[str, Any]:
    """AI-assisted normalization for imported/external Skills: infer mode, compiler, packs & tags cleanly."""
    row = db.get(Record, skill_id)
    if not row or row.kind != STUDIO_SKILL_KIND:
        raise HTTPException(404, f"未找到准入 Skill 副本: {skill_id}")
    p = dict(row.payload or {})
    copy_dir = Path(str(p.get("copy_dir") or ""))
    md_text = ""
    if copy_dir.is_dir():
        for name in ("SKILL.md", "README.md"):
            fp = copy_dir / name
            if fp.is_file():
                md_text = fp.read_text(encoding="utf-8", errors="ignore")[:3000]
                break

    low = f"{p.get('name', '')} {p.get('description', '')} {md_text} {admin_hint}".lower()
    audit_findings = list((p.get("audit_report") or {}).get("findings") or [])
    has_local_tool_finding = len(audit_findings) > 0
    is_pure_writer = bool(re.search(r"写手|文案|口播|脚本|长文|需求挖掘|ip\s*写手|公众号文章|朋友圈文案", str(p.get("name") or "").lower()))
    inferred_mode = str(p.get("execution_mode") or "cloud_only")
    inferred_compiler = str(p.get("compiler_kind") or "cloud_writer")
    inferred_packs = list(p.get("required_packs") or [])
    notes: list[str] = []

    if is_pure_writer and not has_local_tool_finding and not re.search(r"ffmpeg|playwright|chromium|pillow|whisper|抽轨|网页截图", low):
        inferred_mode = "cloud_only"
        inferred_compiler = "cloud_writer"
        inferred_packs = []
        notes.append("识别为纯文本/知识库写作 Skill（无本机二进制依赖），映射至 cloud_only + cloud_writer")
    elif re.search(r"ffmpeg|ffprobe|framevideo|像素.*视频|蓝书|转写|抽轨|whisper|合成视频|mp4", low):
        inferred_mode = "client_hybrid"
        if re.search(r"html|蓝书|slides|幻灯片|chromium|playwright", low):
            inferred_compiler = "timeline_lanshu"
            inferred_packs = list(dict.fromkeys([*inferred_packs, "pack-web-render", "pack-media-core", "pack-fonts-cjk"]))
            notes.append("识别为信息图时间轴视频型 Skill，映射至 timeline_lanshu 并声明渲染+音视频+字体插件包")
        elif re.search(r"转写|字幕提取|whisper|抽轨|音频转文字", low):
            inferred_compiler = "local_media_transcribe"
            inferred_packs = list(dict.fromkeys([*inferred_packs, "pack-media-core"]))
            notes.append("识别为本机音视频抽轨转写型 Skill，映射至 local_media_transcribe（零视频上传）")
        else:
            inferred_compiler = "pixel_jaycen"
            inferred_packs = list(dict.fromkeys([*inferred_packs, "pack-media-core", "pack-pixel-jaycen", "pack-fonts-cjk"]))
            notes.append("识别为像素视频合成型 Skill，映射至 pixel_jaycen 并声明 pack-media-core + pack-pixel-jaycen + pack-fonts-cjk")
    elif re.search(r"卡片|海报|封面|小红书图|html/css|杂志|pillow|canvas|网页截图|png|jpg", low):
        inferred_mode = "client_hybrid"
        if re.search(r"html|css|杂志|chromium|playwright|网页截图", low):
            inferred_compiler = "guizang_html_card"
            inferred_packs = list(dict.fromkeys([*inferred_packs, "pack-web-render", "pack-fonts-cjk"]))
            notes.append("识别为高保真 HTML 排版卡片 Skill，映射至 guizang_html_card 并声明 pack-web-render + pack-fonts-cjk")
        else:
            inferred_compiler = "social_card"
            inferred_packs = list(dict.fromkeys([*inferred_packs, "pack-fonts-cjk"]))
            notes.append("识别为图文卡片生成 Skill，映射至 social_card 并声明 pack-fonts-cjk")
    else:
        inferred_mode = "cloud_only"
        inferred_compiler = "cloud_writer"
        inferred_packs = []
        notes.append("识别为纯文本/知识库写作 Skill，映射至 cloud_only + cloud_writer（零客户端依赖）")

    engine = "rule_engine"
    model_cfg = _resolve_model_config(db)
    if model_cfg and md_text:
        sys_prompt = (
            "你是获客空间 Skill 准入规范化专家。根据 Skill 说明推荐最合适的白名单配置，仅返回 JSON："
            '{"execution_mode":"cloud_only|client_hybrid","compiler_kind":"...","required_packs":[...],"note":"一句话说明"}'
        )
        raw = _call_platform_llm(app, model_cfg, sys_prompt, f"名称：{p.get('name')}\n说明：\n{md_text[:1800]}\n补充：{admin_hint}")
        parsed = _extract_json_block(raw or "")
        if parsed:
            clean = sanitize_escort_patch(parsed)
            if clean.get("execution_mode"):
                inferred_mode = clean["execution_mode"]
            if clean.get("compiler_kind"):
                inferred_compiler = clean["compiler_kind"]
            if "required_packs" in clean:
                inferred_packs = clean["required_packs"]
            if parsed.get("note"):
                notes.insert(0, str(parsed["note"])[:180])
            engine = "platform_llm"

    updated = refactor_studio_skill(
        data_dir,
        db,
        skill_id,
        execution_mode=inferred_mode,
        compiler_kind=inferred_compiler,
        required_packs=inferred_packs,
    )
    escort = dict(updated.get("ai_escort") or default_escort_state())
    escort["last_normalize"] = {
        "at": now(),
        "engine": engine,
        "execution_mode": inferred_mode,
        "compiler_kind": inferred_compiler,
        "required_packs": inferred_packs,
        "notes": notes,
    }
    escort["updated_at"] = now()
    updated["ai_escort"] = escort
    row2 = db.get(Record, skill_id)
    if row2:
        row2.payload = updated
        flag_modified(row2, "payload")
        row2.updated_at = now()
        db.commit()
    return {"skill": updated, "normalize_report": escort["last_normalize"]}
