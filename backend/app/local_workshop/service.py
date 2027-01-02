"""Core orchestration service for the Admin-only Local Workshop (Stage 1)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
from pathlib import Path
import re
from typing import Any

import httpx
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from ..db import AgentCommand, ExecutorNode, Record, User, now, uid
from ..knowledge import search_documents, verified_document, writer_knowledge_documents
from ..operations.transport import classify_command_routing, sanitize_summary
from .packs import STANDARD_PACK_SPECS, ensure_pack_artifact, installed_pack_satisfies, load_pack_catalog
from .render_profiles import (
    infer_plan_primary_modality,
    resolve_render_spec,
    retarget_master_plan,
)
from .skills import (
    PILOT_SKILLS,
    audit_execution_plan,
    compile_media_video_plan,
    compile_social_card_plan,
    compile_style_clone_plan,
    get_pilot_skill,
)
from .style_tokens import load_style_reference_profile
from .studio import (
    STUDIO_SKILL_KIND,
    compile_studio_skill_plan,
    list_studio_skills,
)
from .overlays import (
    REVISION_SESSION_KIND,
    append_revision_entry,
    apply_overlay_to_inputs,
    create_revision_session,
    empty_overlay,
    merge_overlays,
    parse_feedback_to_overlay_delta,
    resolve_effective_skill,
    sanitize_overlay,
)

LOG = logging.getLogger(__name__)

JOB_KIND = "workshop_jobs"
OUTPUT_KIND = "workshop_outputs"
HEARTBEAT_ONLINE_WINDOW_SEC = 180.0
_ETA_FROM_DETAIL_RE = re.compile(r"预计剩余\s*(\d+)\s*s")


def _iso_age_seconds(ts: str | None) -> float | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.0, (datetime.now(timezone.utc) - dt).total_seconds())
    except ValueError:
        return None


def serialize_workshop_node(
    node: ExecutorNode,
    *,
    active_poll: bool = False,
    has_active_lease: bool = False,
) -> dict[str, Any]:
    caps = dict(node.capabilities_json or {})
    age_sec = _iso_age_seconds(node.last_heartbeat_at)
    is_reachable = (
        node.status != "revoked"
        and (
            active_poll
            or has_active_lease
            or (age_sec is not None and age_sec <= HEARTBEAT_ONLINE_WINDOW_SEC)
        )
    )
    installed_packs = caps.get("installed_packs") if isinstance(caps.get("installed_packs"), dict) else {}
    return {
        "id": node.id,
        "name": node.name,
        "status": "online" if (is_reachable and node.status == "offline") else node.status,
        "workshop_ready": bool(is_reachable and caps.get("supports_local_workshop")),
        "reachable": is_reachable,
        "active_poll": bool(active_poll),
        "has_active_lease": bool(has_active_lease),
        "heartbeat_age_sec": round(age_sec, 1) if age_sec is not None else None,
        "agent_version": caps.get("agent_version") or "",
        "os_platform": caps.get("os_platform") or "",
        "platform_key": caps.get("platform_key") or "",
        "arch": caps.get("arch") or "",
        "local_port": int(caps.get("local_port") or 18899),
        "cpu_cores": caps.get("cpu_cores"),
        "disk_free_gb": caps.get("disk_free_gb"),
        "hw_encoders": caps.get("hw_encoders") or [],
        "system_browsers": caps.get("system_browsers") or [],
        "installed_packs": installed_packs,
        "skill_runner_protocol": caps.get("skill_runner_protocol") or "",
        "supports_local_workshop": bool(caps.get("supports_local_workshop")),
        "mcp_ready": bool(caps.get("mcp_ready")),
        "owner_user_id": node.owner_user_id,
    }


def list_workshop_nodes(db, user: User | None = None, *, relay_bus=None) -> list[dict[str, Any]]:
    q = select(ExecutorNode).where(ExecutorNode.status != "revoked")
    if user is not None and user.role != "admin":
        q = q.where((ExecutorNode.owner_user_id == user.id) | (ExecutorNode.owner_user_id.is_(None)))
    rows = db.scalars(
        q.order_by(ExecutorNode.last_heartbeat_at.desc(), ExecutorNode.created_at.desc())
    ).all()
    now_iso = now()
    leased_node_ids = set(
        db.scalars(
            select(AgentCommand.node_id).where(
                AgentCommand.status == "leased",
                (AgentCommand.lease_until.is_(None)) | (AgentCommand.lease_until >= now_iso),
            )
        ).all()
    )
    items = [
        serialize_workshop_node(
            n,
            active_poll=bool(relay_bus and relay_bus.is_long_polling(n.id)),
            has_active_lease=(n.id in leased_node_ids),
        )
        for n in rows
    ]
    items.sort(key=lambda x: (not x["workshop_ready"], not x["reachable"], x["heartbeat_age_sec"] or 999999))
    return items


def list_reusable_inputs(db, user: User) -> dict[str, Any]:
    """Aggregate existing platform texts, videos, images, and previous workshop outputs."""
    texts: list[dict[str, Any]] = []
    media: list[dict[str, Any]] = []

    # 1. Previous workshop outputs first (easy chained reuse, scoped to current user for non-admin!)
    out_q = select(Record).where(Record.kind == OUTPUT_KIND)
    if user.role != "admin":
        out_q = out_q.where(Record.owner_id == user.id)
    ws_outputs = db.scalars(
        out_q.order_by(Record.created_at.desc()).limit(40)
    ).all()
    for row in ws_outputs:
        p = row.payload or {}
        modality = str(p.get("modality") or "")
        if modality == "text":
            body = str(p.get("text") or "").strip()
            if body:
                texts.append({
                    "ref_id": f"workshop_output:{row.id}",
                    "source_type": "workshop_output",
                    "source_label": "本机工坊产出",
                    "title": str(p.get("title") or "工坊补全文本"),
                    "preview": body[:140],
                    "text": body,
                    "created_at": row.created_at,
                    "skill_id": p.get("skill_id") or "",
                })
        elif modality in ("image", "video"):
            media.append({
                "ref_id": f"workshop_output:{row.id}",
                "source_type": "workshop_output",
                "source_label": "本机工坊产出",
                "modality": modality,
                "title": str(p.get("title") or p.get("filename") or "本机产物"),
                "storage_mode": str(p.get("storage_mode") or "local_path"),
                "node_id": p.get("node_id") or "",
                "local_asset_id": p.get("local_asset_id") or "",
                "local_path": p.get("local_path") or "",
                "local_port": p.get("local_port") or 18899,
                "width": p.get("width"),
                "height": p.get("height"),
                "duration_sec": p.get("duration_sec"),
                "size_bytes": p.get("size_bytes"),
                "created_at": row.created_at,
            })

    # 2. Existing drafts (written / reviewed / approved copies, scoped to user for non-admin)
    draft_q = select(Record).where(Record.kind == "drafts")
    if user.role != "admin":
        draft_q = draft_q.where(Record.owner_id == user.id)
    drafts = db.scalars(
        draft_q.order_by(Record.updated_at.desc()).limit(40)
    ).all()
    for row in drafts:
        p = row.payload or {}
        body = str(p.get("body") or "").strip()
        if not body:
            continue
        texts.append({
            "ref_id": f"draft:{row.id}",
            "source_type": "draft",
            "source_label": f"稿件（{p.get('status') or '草稿'}）",
            "title": str(p.get("title") or "未命名稿件"),
            "preview": body[:140],
            "text": body,
            "created_at": row.updated_at or row.created_at,
        })

    # 3. Existing materials (topics & transcripts, scoped to user for non-admin)
    mat_q = select(Record).where(Record.kind == "materials")
    if user.role != "admin":
        mat_q = mat_q.where(Record.owner_id == user.id)
    materials = db.scalars(
        mat_q.order_by(Record.created_at.desc()).limit(30)
    ).all()
    for row in materials:
        p = row.payload or {}
        body = str(p.get("transcript") or p.get("description") or p.get("content") or "").strip()
        if not body:
            continue
        texts.append({
            "ref_id": f"material:{row.id}",
            "source_type": "material",
            "source_label": "选题/逐字稿",
            "title": str(p.get("title") or body[:24]),
            "preview": body[:140],
            "text": body,
            "created_at": row.created_at,
        })

    # 4. Existing pixel_media_jobs generated videos & covers
    pm_jobs = db.scalars(
        select(Record).where(Record.kind == "pixel_media_jobs").order_by(Record.updated_at.desc()).limit(25)
    ).all()
    for row in pm_jobs:
        p = row.payload or {}
        if p.get("status") not in ("ready", "succeeded", "completed"):
            continue
        outputs = p.get("outputs") if isinstance(p.get("outputs"), dict) else {}
        base_title = str(p.get("title") or p.get("scheme") or "历史生成视频")
        if outputs.get("video"):
            media.append({
                "ref_id": f"pixel_media:{row.id}:video",
                "source_type": "pixel_media",
                "source_label": "平台已生成视频",
                "modality": "video",
                "title": f"{base_title}（视频）",
                "storage_mode": "server_hosted",
                "preview_url": f"/api/pixel-media/{row.id}/video",
                "created_at": row.updated_at or row.created_at,
            })
        for cov_key, cov_label in (("portrait", "3:4封面"), ("landscape", "4:3封面")):
            if outputs.get(cov_key):
                media.append({
                    "ref_id": f"pixel_media:{row.id}:{cov_key}",
                    "source_type": "pixel_media",
                    "source_label": f"平台已生成{cov_label}",
                    "modality": "image",
                    "title": f"{base_title}（{cov_label}）",
                    "storage_mode": "server_hosted",
                    "preview_url": f"/api/pixel-media/{row.id}/{cov_key}",
                    "created_at": row.updated_at or row.created_at,
                })

    # 5. Existing uploaded/generated assets (video / image)
    assets = db.scalars(
        select(Record).where(Record.kind == "assets").order_by(Record.created_at.desc()).limit(40)
    ).all()
    for row in assets:
        p = row.payload or {}
        ctype = str(p.get("content_type") or p.get("mime") or "").lower()
        fname = str(p.get("filename") or p.get("title") or row.id)
        ext = Path(fname).suffix.lower()
        if ctype.startswith("video/") or ext in (".mp4", ".mov", ".webm", ".mkv"):
            modality = "video"
        elif ctype.startswith("image/") or ext in (".png", ".jpg", ".jpeg", ".webp"):
            modality = "image"
        else:
            continue
        storage_mode = str(p.get("storage_mode") or "server_hosted")
        media.append({
            "ref_id": f"asset:{row.id}",
            "source_type": "asset",
            "source_label": "待发布/资产库",
            "modality": modality,
            "title": fname,
            "storage_mode": storage_mode,
            "local_path": p.get("local_path") or "",
            "node_id": p.get("node_id") or "",
            "preview_url": "" if storage_mode == "local_path" else f"/api/assets/{row.id}/file",
            "created_at": row.created_at,
        })

    # 6. Verified knowledge documents (for optional pinning in KB enrich skill, excluding CRM customer archives)
    docs = [d for d in writer_knowledge_documents(db, user) if verified_document(d)]
    knowledge_items = [
        {
            "id": d.id,
            "title": str((d.payload or {}).get("title") or d.id),
            "category_path": str((d.payload or {}).get("category_path") or ""),
            "preview": str((d.payload or {}).get("text") or "")[:100],
        }
        for d in docs[:60]
    ]

    return {
        "texts": texts,
        "media": media,
        "knowledge_items": knowledge_items,
    }


def _resolve_model_config(db, *, prefer_vision: bool = False) -> dict[str, Any] | None:
    row = db.get(Record, "system-settings") or db.get(Record, "settings")
    if not row or not isinstance(row.payload, dict):
        return None
    sections = ("vision", "model") if prefer_vision else ("model",)
    for sec in sections:
        m = row.payload.get(sec)
        if not isinstance(m, dict):
            continue
        if sec == "vision" and m.get("enabled") is False:
            continue
        if m.get("base_url") and m.get("model") and m.get("api_key_encrypted"):
            return m
    return None


def _call_platform_llm(app, model_cfg: dict[str, Any], system_prompt: str, user_prompt: str) -> str | None:
    try:
        api_key = app.state.secrets.decrypt(model_cfg["api_key_encrypted"])
        base = str(model_cfg["base_url"]).rstrip("/")
        endpoint = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
        body = {
            "model": str(model_cfg["model"]),
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.35,
            "max_tokens": 2400,
        }
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        transport = getattr(app.state, "workshop_llm_transport", None)
        kwargs: dict[str, Any] = {"timeout": httpx.Timeout(60.0, connect=10.0), "trust_env": False}
        if transport is not None:
            kwargs["transport"] = transport
        with httpx.Client(**kwargs) as client:
            resp = client.post(endpoint, headers=headers, json=body)
            resp.raise_for_status()
            data = resp.json()
        try:
            from ..credits.ai_gateway import record_chat_response
            record_chat_response(app, model=str(model_cfg["model"]), body=data,
                                 action_key="non_billable_local_workshop", ref_kind="local_workshop")
        except Exception:
            pass
        choices = data.get("choices") or []
        if choices and isinstance(choices[0], dict):
            content = ((choices[0].get("message") or {}).get("content") or "").strip()
            if content:
                return content
    except Exception as exc:
        LOG.warning("Local workshop LLM call failed, falling back to deterministic enrichment: %s", exc)
    return None


def _extract_query_terms(text: str) -> str:
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    return cleaned[:240]


def run_text_kb_enrich_job(
    app,
    db,
    user: User,
    *,
    title: str,
    source_text: str,
    pinned_knowledge_ids: list[str] | None = None,
    options: dict[str, Any] | None = None,
    skill_override: dict[str, Any] | None = None,
    overlay: dict[str, Any] | None = None,
    revision_session_id: str | None = None,
    revision_no: int = 0,
    create_session: bool = True,
    render_tier: str = "final",
    initial_feedback: str = "",
    ignore_cache: bool = False,
    publish_deadline_at: str | None = None,
) -> dict[str, Any]:
    raw_text = str(source_text or "").strip()
    if not raw_text:
        raise HTTPException(422, "请先选择平台已有文字或输入原始文本")
    active_overlay = sanitize_overlay(overlay or (skill_override or {}).get("active_overlay"))
    init_fb_clean = str(initial_feedback or "").strip()
    init_delta = None
    init_summary: list[str] | None = None
    if init_fb_clean:
        base_sk_for_parse = skill_override or get_pilot_skill("workshop-text-kb-enrich") or {}
        init_delta, init_summary = parse_feedback_to_overlay_delta(init_fb_clean, base_skill=base_sk_for_parse)
        active_overlay = merge_overlays(active_overlay, init_delta)
    eff_title_in, raw_text, opts = apply_overlay_to_inputs(
        title=title, source_text=raw_text, options=options, overlay=active_overlay
    )
    goal = str(opts.get("enrich_goal") or "事实与数据补全")
    target_channel = str(opts.get("target_channel") or "universal")
    eff_skill_id = str((skill_override or {}).get("id") or "workshop-text-kb-enrich")
    eff_skill_name = str((skill_override or {}).get("name") or "已有文字 · 知识库精准补全")
    kp = {**((skill_override or {}).get("knowledge_policy") or {}), **(active_overlay.get("knowledge_policy") or {})}
    pref_groups = tuple(kp.get("preferred_categories") or ("product", "cases", "owner", "methods"))
    kb_enabled = bool(kp.get("enabled", True))
    overlay_rules = list(active_overlay.get("prompt_rules") or [])
    copy_prompt = ""
    if skill_override and skill_override.get("copy_dir"):
        md_file = Path(str(skill_override["copy_dir"])) / "SKILL.md"
        if md_file.is_file():
            copy_prompt = md_file.read_text(encoding="utf-8", errors="ignore")[:6000]

    sources: list[dict[str, Any]] = []
    pinned = tuple(str(x).strip() for x in (pinned_knowledge_ids or []) if str(x).strip())
    if kb_enabled:
        all_docs = [d for d in writer_knowledge_documents(db, user) if verified_document(d)]
        sources = search_documents(
            all_docs,
            eff_title_in or raw_text[:80],
            limit=6,
            detail=_extract_query_terms(raw_text),
            preferred_groups=pref_groups,
            pinned_ids=pinned,
        )

    llm_used = False
    enriched_text = ""
    model_cfg = _resolve_model_config(db)
    if model_cfg is not None:
        sys_prompt = (
            "你是专业内容编辑助手。基于用户提供的原始文字与【已核验知识库证据】，按给定 Skill 规则完成改写与精准补全。"
            "严禁编造知识库中未记载的价格、资质、数据；引用知识库事实时在句末标注 [知识ID]；输出纯文本。"
        )
        if copy_prompt:
            sys_prompt += "\n\n【云端留存 Skill 规则（永不下发客户端）】\n" + copy_prompt
        if overlay_rules:
            sys_prompt += "\n\n【客户级覆写规则（Overlay，优先遵循）】\n" + "\n".join(f"- {r}" for r in overlay_rules)
        usr_prompt = (
            f"目标渠道：{target_channel}\n目标方向：{goal}\n\n"
            f"【原始文字】\n{raw_text}\n\n"
            f"【已核验知识库证据】\n{json.dumps(sources, ensure_ascii=False)}"
        )
        llm_out = _call_platform_llm(app, model_cfg, sys_prompt, usr_prompt)
        if llm_out:
            enriched_text = llm_out
            llm_used = True

    if not enriched_text:
        lines = [f"【{eff_skill_name} · 云端生成】" if skill_override else raw_text]
        if skill_override:
            lines.append(raw_text)
        if overlay_rules:
            lines.append("")
            lines.append("【已应用本轮修改要求（Overlay）】")
            for idx_r, rule in enumerate(overlay_rules, start=1):
                lines.append(f"• 要求 {idx_r}：{rule}")
        if sources:
            lines.append("")
            lines.append("【知识库事实补全（已核验）】")
            for idx, src in enumerate(sources[:4], start=1):
                sid = src.get("id") or f"kb-{idx}"
                stitle = src.get("title") or "资料"
                snippet = str(src.get("snippet") or src.get("text") or "").strip().replace("\n", " ")[:180]
                lines.append(f"{idx}. {stitle}：{snippet} [{sid}]")
        elif kb_enabled:
            lines.append("")
            lines.append("【知识库检索提示】当前未检索到强匹配的已核验知识条目，原文核心表述已保留。")
        enriched_text = "\n".join(lines)

    ts = now()
    job_id = f"ws-{uid()[:12]}"
    out_id = f"wso-{uid()[:12]}"
    out_title = (eff_title_in or raw_text.splitlines()[0][:26] or eff_skill_name).strip()
    out_payload = {
        "job_id": job_id,
        "skill_id": eff_skill_id,
        "modality": "text",
        "title": f"{out_title}（{eff_skill_name[:12]}）",
        "text": enriched_text,
        "source_ids": [s.get("id") for s in sources if s.get("id")],
        "llm_used": llm_used,
        "target_channel": target_channel,
        "created_by": user.id,
    }
    db.add(Record(id=out_id, kind=OUTPUT_KIND, owner_id=user.id, payload=out_payload, created_at=ts, updated_at=ts))

    job_payload = {
        "job_id": job_id,
        "skill_id": eff_skill_id,
        "skill_name": eff_skill_name,
        "execution_mode": "cloud_only",
        "status": "succeeded",
        "stage": "completed",
        "percent": 100,
        "detail": f"云端完成（命中 {len(sources)} 条已核验知识，{'AI 模型' if llm_used else '规则引擎'}，应用 {len(overlay_rules)} 条覆写规则）",
        "title": out_title,
        "input_summary": {"source_text_len": len(raw_text), "pinned_knowledge_count": len(pinned)},
        "input_snapshot": {
            "title": out_title,
            "source_text": raw_text,
            "media_ref_id": "",
            "local_file_path": "",
            "options": dict(options or {}),
            "initial_feedback": str(initial_feedback or "").strip(),
        },
        "knowledge_hits": [{"id": s.get("id"), "title": s.get("title")} for s in sources],
        "applied_overlay": active_overlay,
        "revision_session_id": revision_session_id or "",
        "revision_no": int(revision_no),
        "plan_audit": {
            "passed": True,
            "contains_skill_source": False,
            "cloud_only": True,
        },
        "outputs": [
            {
                "output_record_id": out_id,
                "modality": "text",
                "title": out_payload["title"],
                "text": enriched_text,
                "source_ids": out_payload["source_ids"],
                "llm_used": llm_used,
            }
        ],
        "created_by": user.id,
        "created_at": ts,
        "finished_at": ts,
    }
    job_rec = Record(id=job_id, kind=JOB_KIND, owner_id=user.id, payload=job_payload, created_at=ts, updated_at=ts)
    db.add(job_rec)
    db.commit()

    if create_session and not revision_session_id:
        base_sk = skill_override or get_pilot_skill("workshop-text-kb-enrich") or {"id": eff_skill_id, "name": eff_skill_name, "execution_mode": "cloud_only"}
        sess = create_revision_session(
            db,
            user,
            base_skill=base_sk,
            initial_job=job_payload,
            initial_inputs={
                "title": title,
                "source_text": source_text,
                "pinned_knowledge_ids": list(pinned),
                "options": options or {},
            },
            initial_overlay=active_overlay,
            customer_skill_id=eff_skill_id if (skill_override or {}).get("is_customer_skill") else None,
            initial_feedback=init_fb_clean,
            initial_change_summary=init_summary,
            initial_overlay_delta=init_delta,
        )
        job_payload = {**job_payload, "revision_session_id": sess["session_id"]}
        job_rec.payload = job_payload
        job_rec.updated_at = now()
        db.commit()
    return job_payload


def _resolve_media_input(
    db,
    data_dir: Path,
    *,
    media_ref_id: str | None,
    local_file_path: str | None,
    target_node_id: str,
) -> tuple[str | None, str | None, list[dict[str, Any]]]:
    """Resolve a media input into (token_or_path, modality, media_refs_for_agent)."""
    if local_file_path and str(local_file_path).strip():
        raw = str(local_file_path).strip()
        ext = Path(raw).suffix.lower()
        if ext in (".mp4", ".mov", ".webm", ".mkv"):
            mod = "video"
        elif ext in (".m4a", ".mp3", ".wav", ".aac", ".ogg", ".flac"):
            mod = "audio"
        else:
            mod = "image"
        return raw, mod, []

    ref = str(media_ref_id or "").strip()
    if not ref:
        return None, None, []

    if ref.startswith("workshop_output:"):
        rec_id = ref.split(":", 1)[1]
        row = db.get(Record, rec_id)
        if not row or row.kind != OUTPUT_KIND:
            raise HTTPException(404, "所选工坊历史产物不存在")
        p = row.payload or {}
        if p.get("node_id") and p.get("node_id") != target_node_id:
            raise HTTPException(409, "所选本机产物属于另一台执行节点，请在对应节点执行或改选服务端资产")
        lpath = str(p.get("local_path") or "").strip()
        if not lpath:
            raise HTTPException(422, "所选工坊产物缺少本机路径")
        return lpath, str(p.get("modality") or "image"), []

    if ref.startswith("asset:"):
        asset_id = ref.split(":", 1)[1]
        row = db.get(Record, asset_id)
        if not row or row.kind != "assets":
            raise HTTPException(404, "所选资产不存在")
        p = row.payload or {}
        fname = str(p.get("filename") or f"{asset_id}.bin")
        ext = Path(fname).suffix.lower()
        ctype = str(p.get("content_type") or p.get("mime") or "").lower()
        if ctype.startswith("video/") or ext in (".mp4", ".mov", ".webm", ".mkv"):
            mod = "video"
        elif ctype.startswith("audio/") or ext in (".m4a", ".mp3", ".wav", ".aac", ".ogg", ".flac"):
            mod = "audio"
        else:
            mod = "image"
        if p.get("storage_mode") == "local_path" and p.get("local_path"):
            return str(p["local_path"]), mod, []
        fpath = Path(data_dir) / "assets" / asset_id
        if not fpath.is_file():
            raise HTTPException(404, "所选服务端资产文件缺失")
        token = f"$ASSET:{asset_id}"
        sha = hashlib.sha256(fpath.read_bytes()).hexdigest()
        return token, mod, [
            {
                "token": token,
                "asset_id": asset_id,
                "filename": fname,
                "sha256": sha,
                "size_bytes": fpath.stat().st_size,
                "download_path": f"/internal/agents/assets/{asset_id}",
            }
        ]

    if ref.startswith("pixel_media:") or ref.startswith("pixel_media__"):
        sep = ":" if ref.startswith("pixel_media:") else "__"
        parts = ref.split(sep, 2)
        if len(parts) != 3:
            raise HTTPException(422, "pixel_media 引用格式无效")
        _, pm_id, kind = parts
        row = db.get(Record, pm_id)
        if not row or row.kind != "pixel_media_jobs":
            raise HTTPException(404, "所选历史生成媒体不存在")
        outputs = (row.payload or {}).get("outputs") or {}
        fname = outputs.get(kind)
        if not fname:
            raise HTTPException(404, "所选历史生成媒体文件未就绪")
        fpath = Path(data_dir) / "pixel_media" / pm_id / str(fname)
        if not fpath.is_file():
            fpath = Path(data_dir) / "pixel-media" / pm_id / str(fname)
        if not fpath.is_file():
            raise HTTPException(404, "所选历史生成媒体文件已丢失")
        mod = "video" if kind == "video" else "image"
        virtual_id = f"pixel_media__{pm_id}__{kind}"
        token = f"$ASSET:{virtual_id}"
        sha = hashlib.sha256(fpath.read_bytes()).hexdigest()
        return token, mod, [
            {
                "token": token,
                "asset_id": virtual_id,
                "filename": str(fname),
                "sha256": sha,
                "size_bytes": fpath.stat().st_size,
                "download_path": f"/internal/agents/assets/{virtual_id}",
            }
        ]

    raise HTTPException(422, f"不支持的媒体引用格式: {ref}")


def enqueue_agent_workshop_command(
    app,
    db,
    *,
    node_id: str,
    action_id: str,
    tool_name: str,
    arguments: dict[str, Any],
    media_refs: list[dict[str, Any]] | None = None,
    lane: str | None = None,
    priority: int | None = None,
) -> AgentCommand:
    eff_lane, prio, ttl_sec, req_rl = classify_command_routing(
        tool_name,
        media_refs=media_refs,
        lane=lane,
        priority=priority,
    )
    ts = now()
    expires_at = (
        (datetime.now(timezone.utc) + timedelta(seconds=ttl_sec)).isoformat()
        if ttl_sec
        else None
    )
    cmd = AgentCommand(
        id=uid(),
        node_id=node_id,
        action_id=action_id,
        tool_name=tool_name,
        arguments_json=arguments,
        media_refs_json=media_refs or [],
        lane=eff_lane,
        priority=prio,
        expires_at=expires_at,
        requires_rate_limit=req_rl,
        status="queued",
        created_at=ts,
        updated_at=ts,
    )
    db.add(cmd)
    db.commit()
    relay_bus = getattr(app.state, "relay_bus", None)
    if relay_bus is not None:
        relay_bus.notify_command(node_id, lane=eff_lane)
    return cmd


def estimate_plan_render_duration(
    db,
    *,
    node: ExecutorNode | None,
    plan: dict[str, Any],
    render_spec: dict[str, Any] | None,
    primary_modality: str,
) -> dict[str, Any]:
    """Estimate render seconds for any Execution Plan (video uses EWMA history/hardware baseline)."""
    from .deadline_scheduler import estimate_video_render_sec

    spec = dict(render_spec or (plan.get("render_spec") or {}))
    tier = str(spec.get("render_tier") or "final").strip().lower()
    if str(primary_modality or "image").lower() != "video":
        return {
            "estimated_render_sec": 6 if tier == "demo" else 10,
            "total_frames": 0,
            "fps_rate_used": 0.0,
            "rate_source": "image_fast_default",
            "safety_factor": 1.0,
        }
    steps = plan.get("steps") or []
    first_video_step = next(
        (
            s for s in steps
            if isinstance(s, dict)
            and str(s.get("op") or "") in (
                "render.timeline_video",
                "render.pixel_video",
                "media.assemble_video",
                "media.video_polish",
            )
        ),
        None,
    )
    params = dict((first_video_step or {}).get("params") or {})
    op_name = str((first_video_step or {}).get("op") or "")
    engine = str(params.get("engine") or ("assemble" if op_name == "media.assemble_video" else "polish" if op_name == "media.video_polish" else "flat"))
    dur = float(params.get("max_duration_sec") or params.get("duration_sec") or spec.get("duration_sec") or (12.0 if tier == "demo" else 45.0))
    fps = int(params.get("fps") or spec.get("fps") or (12 if tier == "demo" else 30))
    width = int(params.get("width") or spec.get("width") or (640 if tier == "demo" else 1920))
    height = int(params.get("height") or spec.get("height") or (360 if tier == "demo" else 1080))
    return estimate_video_render_sec(
        db,
        node=node,
        engine=engine,
        duration_sec=dur,
        fps=fps,
        width=width,
        height=height,
        render_tier=tier,
    )


def resolve_any_workshop_skill(db, skill_id: str) -> dict[str, Any] | None:
    pilot = get_pilot_skill(skill_id)
    if pilot:
        return pilot
    rec = db.get(Record, skill_id)
    if rec and rec.kind == STUDIO_SKILL_KIND:
        return dict(rec.payload or {})
    from .studio import get_official_baseline_studio_skill

    baseline = get_official_baseline_studio_skill(skill_id)
    if baseline:
        return baseline
    return None


def create_hybrid_workshop_job(
    app,
    db,
    user: User,
    *,
    skill_id: str,
    node_id: str,
    title: str,
    source_text: str,
    media_ref_id: str | None = None,
    local_file_path: str | None = None,
    options: dict[str, Any] | None = None,
    auto_install_packs: bool = True,
    skill_override: dict[str, Any] | None = None,
    overlay: dict[str, Any] | None = None,
    revision_session_id: str | None = None,
    revision_no: int = 0,
    create_session: bool = True,
    render_tier: str = "final",
    initial_feedback: str = "",
    ignore_cache: bool = False,
    publish_deadline_at: str | None = None,
) -> dict[str, Any]:
    if skill_override is not None:
        skill = skill_override
        active_overlay = sanitize_overlay(overlay or skill.get("active_overlay"))
    else:
        skill, _, cust_ov = resolve_effective_skill(db, skill_id, resolve_any_workshop_skill)
        active_overlay = merge_overlays(cust_ov, overlay) if overlay else cust_ov

    # Optional Priority 2 & 3: if style_reference_id is provided, merge its Style Overlay DNA cleanly
    ref_id = str((options or {}).get("style_reference_id") or (active_overlay.get("style_overrides") or {}).get("style_reference_id") or "").strip()
    style_profile = load_style_reference_profile(app.state.data_dir, ref_id) if ref_id else None
    if style_profile and isinstance(style_profile.get("overlay_delta"), dict):
        active_overlay = merge_overlays(style_profile["overlay_delta"], active_overlay)

    # Optional upfront user requirements on first run (Rev 0 ephemeral overlay)
    init_fb_clean = str(initial_feedback or "").strip()
    init_delta = None
    init_summary: list[str] | None = None
    if init_fb_clean:
        init_delta, init_summary = parse_feedback_to_overlay_delta(init_fb_clean, base_skill=skill)
        active_overlay = merge_overlays(active_overlay, init_delta)

    eff_title, eff_text, merged_options = apply_overlay_to_inputs(
        title=title, source_text=source_text, options=options, overlay=active_overlay
    )
    compiler_skill_id = str(skill.get("parent_skill_id") or skill.get("id") or skill_id)

    node = db.get(ExecutorNode, node_id)
    if not node or node.status == "revoked":
        raise HTTPException(404, "目标本机执行节点不存在或已吊销")
    node_info = serialize_workshop_node(node)
    if not node_info["reachable"]:
        raise HTTPException(409, "目标本机执行节点当前离线，请先在本机启动融合执行端")

    media_token, media_mod, media_refs = _resolve_media_input(
        db,
        app.state.data_dir,
        media_ref_id=media_ref_id,
        local_file_path=local_file_path,
        target_node_id=node.id,
    )
    image_token = media_token if media_mod == "image" else None
    video_token = media_token if media_mod == "video" else None

    eff_render_tier = str((merged_options or {}).get("render_tier") or render_tier or "final")
    job_id = f"ws-{uid()[:12]}"
    if compiler_skill_id == "workshop-social-card-local":
        if not (eff_text or "").strip() and not image_token:
            raise HTTPException(422, "请先选择已有文字或图片作为图文卡片入参")
        plan = compile_social_card_plan(
            job_id=job_id,
            title=eff_title,
            source_text=eff_text,
            image_token=image_token,
            options=merged_options,
            render_tier=eff_render_tier,
        )
    elif compiler_skill_id == "workshop-style-clone-local":
        if not (eff_text or "").strip():
            raise HTTPException(422, "参考图仿版图文需要先输入用于生成的新文字内容")
        use_html = bool((merged_options or {}).get("use_html_render")) and "pack-web-render" in (node_info.get("installed_packs") or {})
        plan = compile_style_clone_plan(
            job_id=job_id,
            title=eff_title,
            source_text=eff_text,
            style_profile=style_profile,
            image_token=image_token,
            options=merged_options,
            use_html_render=use_html,
            render_tier=eff_render_tier,
        )
    elif compiler_skill_id == "workshop-media-video-local":
        if not (eff_text or "").strip() and not video_token and not image_token:
            raise HTTPException(422, "请先选择已有文字、图片或视频作为视频加工入参")
        plan = compile_media_video_plan(
            job_id=job_id,
            title=eff_title,
            source_text=eff_text,
            video_token=video_token,
            image_token=image_token,
            options=merged_options,
            render_tier=eff_render_tier,
        )
    elif compiler_skill_id in (
        "workshop-timeline-flat",
        "workshop-timeline-markmap",
        "workshop-timeline-lanshu",
        "copy-flat-vector-video",
        "copy-markmap-mindmap-video",
        "copy-lanshu-explainer",
        "copy-pixel-explainer",
    ) or str(skill.get("compiler_kind") or "") in (
        "timeline_flat",
        "timeline_markmap",
        "timeline_lanshu",
        "pixel_jaycen",
        "pixel_video",
    ):
        if not (eff_text or "").strip():
            raise HTTPException(422, "请先输入口播文案或正文作为视频生成入参")
        from .render_profiles import DEMO_PROFILE_SPEC
        from ..pixel_media import RenderError
        from .timeline_bundler import build_timeline_dispatch_payload, prepare_workshop_timeline_inputs

        ck = str(skill.get("compiler_kind") or "")
        if ck in ("pixel_jaycen", "pixel_video") or "pixel" in compiler_skill_id:
            tl_scheme = "pixel"
        elif ck.startswith("timeline_"):
            tl_scheme = ck.removeprefix("timeline_")
        elif "markmap" in compiler_skill_id:
            tl_scheme = "markmap"
        elif "lanshu" in compiler_skill_id:
            tl_scheme = "lanshu"
        else:
            tl_scheme = "flat"
        audio_src_path: Path | None = None
        if media_mod == "audio":
            if local_file_path and Path(str(local_file_path)).is_file():
                audio_src_path = Path(str(local_file_path))
            elif media_ref_id and str(media_ref_id).startswith("asset:"):
                cand = Path(app.state.data_dir) / "assets" / str(media_ref_id).split(":", 1)[1]
                if cand.is_file():
                    audio_src_path = cand
        tl_work = Path(app.state.data_dir) / "pixel-media" / job_id
        bundle_info = None
        try:
            bundle_info = prepare_workshop_timeline_inputs(
                app,
                db,
                user.id,
                tl_work,
                scheme=tl_scheme,
                title=eff_title,
                source_text=eff_text,
                options=merged_options,
                audio_source_path=audio_src_path,
                node_info=node_info,
                ignore_cache=ignore_cache,
            )
        except (RenderError, RuntimeError, ValueError) as tl_exc:
            raise HTTPException(422, str(tl_exc)[:240]) from None
        if bundle_info is not None:
            max_demo_dur: float | None = None
            if eff_render_tier == "demo" and (merged_options or {}).get("max_duration_sec"):
                max_demo_dur = float((merged_options or {})["max_duration_sec"])
            dispatch = build_timeline_dispatch_payload(
                data_dir=app.state.data_dir,
                job_id=job_id,
                bundle_info=bundle_info,
                node_info=node_info,
                render_tier=eff_render_tier,
                max_duration_sec=max_demo_dur,
                generate_covers=(eff_render_tier != "demo"),
                upload_to_server=False,
            )
            plan = dispatch["plan"]
            plan["render_spec"] = resolve_render_spec(
                render_tier=eff_render_tier,
                modality="video",
                aspect_ratio="16:9",
                platform_preset=None if eff_render_tier == "demo" else "channels_landscape_1080p",
            )
            media_refs = list(dispatch["media_refs"])
    elif skill.get("compiler_kind"):
        plan = compile_studio_skill_plan(
            skill,
            job_id=job_id,
            title=eff_title,
            source_text=eff_text,
            image_token=image_token,
            video_token=video_token,
            options={**(merged_options or {}), "render_tier": eff_render_tier},
        )
    else:
        raise HTTPException(400, f"该 Skill ({skill_id}) 暂不支持端云执行编译")

    audit_report = audit_execution_plan(plan)

    # Determine required packs & catalog download descriptors for lazy auto-install
    catalog = load_pack_catalog(app.state.data_dir)
    installed_packs = node_info["installed_packs"] or {}
    plat_key = node_info["platform_key"] or catalog.get("host_platform") or ""
    needed_packs: list[dict[str, Any]] = []
    optional_packs = list(plan.get("optional_packs") or [])
    req_pack_map = dict(plan.get("pack_requirements") or {})
    # Never let optional_only packs (e.g. pack-asr-local) hard-block dispatch
    for pid in list(req_pack_map.keys()):
        if (STANDARD_PACK_SPECS.get(pid) or {}).get("optional_only"):
            req_pack_map.pop(pid, None)
            if pid not in optional_packs:
                optional_packs.append(pid)
    # Bare-machine portable browser fallback: only lazy-load pack-browser-shell when node lacks Chrome/Edge >= 120
    has_eligible_browser = any(
        isinstance(b, dict) and b.get("eligible")
        for b in (node_info.get("system_browsers") or [])
    )
    if (
        "pack-web-render" in req_pack_map
        and not has_eligible_browser
        and "pack-browser-shell" not in installed_packs
        and "pack-browser-shell" not in optional_packs
    ):
        optional_packs.append("pack-browser-shell")
    plan["pack_requirements"] = req_pack_map
    plan["optional_packs"] = optional_packs

    for pack_id in list(req_pack_map.keys()) + optional_packs:
        is_required = pack_id in req_pack_map
        vspec = req_pack_map.get(pack_id) if is_required else None
        pack_entry = (catalog.get("packs") or {}).get(pack_id) or {}
        latest_ver = str(pack_entry.get("latest_version") or (STANDARD_PACK_SPECS.get(pack_id) or {}).get("default_version") or "")
        if installed_pack_satisfies(installed_packs, pack_id, target_version=latest_ver or None, version_spec=vspec):
            continue
        artifacts = pack_entry.get("artifacts") or {}
        art = artifacts.get(plat_key) or artifacts.get("noarch")
        art_outdated = bool(
            art and latest_ver and not installed_pack_satisfies({pack_id: {"version": art.get("version")}}, pack_id, target_version=latest_ver, version_spec=vspec)
        )
        if (not art or art_outdated) and not (STANDARD_PACK_SPECS.get(pack_id) or {}).get("optional_only"):
            art = ensure_pack_artifact(app.state.data_dir, pack_id, plat_key)
        if art and not installed_pack_satisfies(installed_packs, pack_id, target_version=str(art.get("version") or ""), version_spec=vspec):
            needed_packs.append({
                "pack_id": pack_id,
                "version": art["version"],
                "platform_key": art.get("platform") or plat_key or "noarch",
                "sha256": art["sha256"],
                "size_bytes": art["size_bytes"],
                "download_path": art["download_path"],
                "required": is_required,
            })
        elif is_required and not installed_pack_satisfies(installed_packs, pack_id, target_version=latest_ver or None, version_spec=vspec):
            if user.role == "admin":
                msg = (
                    f"工具包 {pack_id}（目标平台 {plat_key or 'unknown'}）尚未预置到 COS（已禁止用户执行时在线现打），"
                    "请先运行预构建脚本上传至 COS 或在「工具 COS 台账」完成同步后重试"
                )
            else:
                msg = (
                    f"当前设备（{plat_key or 'unknown'}）所需的运行工具包 {pack_id} 尚未预置到 COS，"
                    "请联系管理员提前上传至 COS 后重试"
                )
            raise HTTPException(409, msg)

    action_id = f"workshop-{job_id}"
    ts = now()
    primary_mod = infer_plan_primary_modality(plan)
    eff_tier_final = str((plan.get("render_spec") or {}).get("render_tier") or eff_render_tier)
    est_info = estimate_plan_render_duration(
        db,
        node=node,
        plan=plan,
        render_spec=plan.get("render_spec") or {},
        primary_modality=primary_mod,
    )
    from .deadline_scheduler import evaluate_and_apply_node_deadline_schedule, resolve_queue_routing

    routing = resolve_queue_routing(
        node,
        render_tier=eff_tier_final,
        primary_modality=primary_mod,
        estimated_render_sec=est_info["estimated_render_sec"],
        publish_deadline_at=publish_deadline_at,
    )
    command_args = {
        "job_id": job_id,
        "plan": plan,
        "ensure_packs": needed_packs if auto_install_packs else [],
        "queue_lane": routing["queue_lane"],
        "estimated_render_sec": est_info["estimated_render_sec"],
        "ignore_local_checkpoint": bool(ignore_cache),
    }
    cmd = enqueue_agent_workshop_command(
        app,
        db,
        node_id=node.id,
        action_id=action_id,
        tool_name="skill_plan_run",
        arguments=command_args,
        media_refs=media_refs,
        lane=routing["effective_lane"],
        priority=routing["priority"],
    )

    reused_stages = list((bundle_info or {}).get("reused_stages") or []) if 'bundle_info' in locals() and isinstance(bundle_info, dict) else []
    stage_fingerprints = dict((bundle_info or {}).get("stage_fingerprints") or {}) if 'bundle_info' in locals() and isinstance(bundle_info, dict) else {}
    dirty_warnings = list((bundle_info or {}).get("dirty_cache_warnings") or []) if 'bundle_info' in locals() and isinstance(bundle_info, dict) else []

    job_payload = {
        "job_id": job_id,
        "action_id": action_id,
        "command_id": cmd.id,
        "skill_id": skill_id,
        "skill_name": skill["name"],
        "execution_mode": "client_hybrid",
        "node_id": node.id,
        "node_name": node.name,
        "node_local_port": node_info["local_port"],
        "status": "queued",
        "stage": "queued",
        "percent": 5,
        "detail": (
            f"已编译执行计划并派发至【{node.name}】（将自动懒加载 {len(needed_packs)} 个插件包）"
            if needed_packs and auto_install_packs
            else f"已编译执行计划并派发至【{node.name}】"
        ),
        "title": eff_title or skill["name"],
        "input_summary": {
            "source_text_len": len(eff_text or ""),
            "media_ref_id": media_ref_id or "",
            "local_file_path": local_file_path or "",
        },
        "input_snapshot": {
            "title": eff_title or "",
            "source_text": eff_text or "",
            "media_ref_id": media_ref_id or "",
            "local_file_path": local_file_path or "",
            "options": dict(options or {}),
            "initial_feedback": str(initial_feedback or "").strip(),
        },
        "applied_overlay": active_overlay,
        "revision_session_id": revision_session_id or "",
        "revision_no": int(revision_no),
        "render_tier": eff_tier_final,
        "render_spec": plan.get("render_spec") or {},
        "master_plan": plan,
        "directed_timeline": str(plan.get("skill_id") or "").startswith("workshop-timeline-video-"),
        "master_media_refs": media_refs,
        "primary_modality": primary_mod,
        "queue_lane": routing["queue_lane"],
        "effective_lane": routing["effective_lane"],
        "queue_priority": routing["priority"],
        "routing_reason": routing["routing_reason"],
        "estimated_render_sec": est_info["estimated_render_sec"],
        "estimation_meta": est_info,
        "publish_deadline_at": publish_deadline_at or None,
        "reused_stages": reused_stages,
        "stage_fingerprints": stage_fingerprints,
        "dirty_cache_warnings": dirty_warnings,
        "preempted_count": 0,
        "zero_ai_retarget": False,
        "parent_demo_job_id": "",
        "final_exports": [],
        "planned_packs": needed_packs,
        "plan_audit": audit_report,
        "plan_preview": {
            "protocol_version": plan["protocol_version"],
            "pack_requirements": plan.get("pack_requirements") or {},
            "steps": [{"step_id": s["step_id"], "op": s["op"]} for s in plan["steps"]],
        },
        "outputs": [],
        "created_by": user.id,
        "created_at": ts,
        "finished_at": None,
        "error_message": None,
    }
    job_rec = Record(id=job_id, kind=JOB_KIND, owner_id=user.id, payload=job_payload, created_at=ts, updated_at=ts)
    db.add(job_rec)
    db.commit()
    try:
        evaluate_and_apply_node_deadline_schedule(app, db, node.id)
    except Exception:
        pass

    if create_session and not revision_session_id:
        sess = create_revision_session(
            db,
            user,
            base_skill=skill,
            initial_job=job_payload,
            initial_inputs={
                "node_id": node.id,
                "title": title,
                "source_text": source_text,
                "media_ref_id": media_ref_id or "",
                "local_file_path": local_file_path or "",
                "options": options or {},
                "auto_install_packs": auto_install_packs,
            },
            initial_overlay=active_overlay,
            customer_skill_id=skill_id if skill.get("is_customer_skill") else None,
            initial_feedback=init_fb_clean,
            initial_change_summary=init_summary,
            initial_overlay_delta=init_delta,
        )
        job_payload = {**job_payload, "revision_session_id": sess["session_id"]}
        job_rec.payload = job_payload
        job_rec.updated_at = now()
        db.commit()
    return job_payload


def sync_workshop_job(db, job_row: Record) -> dict[str, Any]:
    p = dict(job_row.payload or {})
    if p.get("execution_mode") != "client_hybrid":
        return p
    if p.get("status") in ("succeeded", "failed", "cancelled", "expired"):
        return p
    action_id = str(p.get("action_id") or "")
    if not action_id:
        return p
    cmd = db.scalar(select(AgentCommand).where(AgentCommand.action_id == action_id))
    if not cmd:
        # Auto-close stale jobs whose AgentCommand was purged or missing after > 30 min
        stale_age = _iso_age_seconds(p.get("updated_at") or job_row.updated_at or job_row.created_at)
        if stale_age is not None and stale_age > 1800:
            p["status"] = "expired"
            p["stage"] = "failed"
            p["error_message"] = "任务超时无响应（执行指令已过期），已自动收口"
            p["detail"] = p["error_message"]
            p["finished_at"] = now()
            job_row.payload = p
            flag_modified(job_row, "payload")
            job_row.updated_at = now()
            db.commit()
        return p

    changed = False
    if cmd.progress_json and isinstance(cmd.progress_json, dict):
        prog = cmd.progress_json
        if prog.get("stage") and prog.get("stage") != p.get("stage"):
            p["stage"] = prog["stage"]
            changed = True
        if prog.get("percent") is not None and prog.get("percent") != p.get("percent"):
            p["percent"] = int(prog["percent"])
            changed = True
        if prog.get("detail") and prog.get("detail") != p.get("detail"):
            p["detail"] = str(prog["detail"])
            changed = True
        raw_eta = prog.get("eta_seconds")
        if raw_eta is None and prog.get("detail"):
            m_eta = _ETA_FROM_DETAIL_RE.search(str(prog["detail"]))
            if m_eta:
                raw_eta = int(m_eta.group(1))
        if raw_eta is not None:
            eta_val = max(0, int(raw_eta))
            eta_ts = str(prog.get("updated_at") or now())
            if p.get("eta_seconds") != eta_val or p.get("eta_updated_at") != eta_ts:
                p["eta_seconds"] = eta_val
                p["eta_updated_at"] = eta_ts
                changed = True

    if cmd.status == "leased":
        last_hb_ts = (
            (cmd.progress_json or {}).get("updated_at")
            if isinstance(cmd.progress_json, dict)
            else None
        ) or cmd.updated_at or job_row.updated_at
        stale_age = _iso_age_seconds(last_hb_ts)
        if stale_age is not None and stale_age > 1800:
            p["status"] = "expired"
            p["stage"] = "failed"
            p["error_message"] = "本机执行超过 30 分钟无进度心跳，已自动超时收口"
            p["detail"] = p["error_message"]
            p["finished_at"] = now()
            changed = True
        else:
            if p.get("status") == "queued":
                p["status"] = "running"
                changed = True
            if not p.get("started_at"):
                p["started_at"] = cmd.updated_at or now()
                changed = True
    elif cmd.status == "paused":
        res = cmd.result_json if isinstance(cmd.result_json, dict) else {}
        payload = res.get("payload") if isinstance(res.get("payload"), dict) else {}
        cp = payload.get("checkpoint") if isinstance(payload.get("checkpoint"), dict) else {}
        p["status"] = "paused_preempted"
        p["stage"] = "paused_preempted"
        p["percent"] = max(int(p.get("percent") or 0), int(cp.get("percent") or 0))
        p["preempted_count"] = int(p.get("preempted_count") or 0) + 1
        p["preempt_pause_requested"] = False
        p["resume_from_job_id"] = str(payload.get("scratch_job_id") or p.get("resume_from_job_id") or job_row.id)
        p["local_checkpoint"] = cp
        p["detail"] = str(payload.get("summary") or "已礼让紧急发布任务，断点已保存，稍后自动续跑")
        changed = True
    elif cmd.status in ("succeeded", "failed", "unknown", "expired"):
        res = cmd.result_json if isinstance(cmd.result_json, dict) else {}
        if cmd.status == "succeeded" and res.get("ok"):
            payload = res.get("payload") if isinstance(res.get("payload"), dict) else {}
            raw_outputs = payload.get("outputs") if isinstance(payload.get("outputs"), list) else []
            saved_outputs: list[dict[str, Any]] = []
            ts = now()
            for item in raw_outputs:
                if not isinstance(item, dict):
                    continue
                out_id = f"wso-{uid()[:12]}"
                out_rec = {
                    "job_id": job_row.id,
                    "skill_id": p.get("skill_id") or "",
                    "modality": str(item.get("modality") or "image"),
                    "title": str(item.get("title") or item.get("filename") or p.get("title") or "本机产物"),
                    "filename": str(item.get("filename") or ""),
                    "text": item.get("text") or "",
                    "storage_mode": "local_path",
                    "node_id": p.get("node_id") or "",
                    "local_port": p.get("node_local_port") or 18899,
                    "local_asset_id": str(item.get("local_asset_id") or ""),
                    "local_path": str(item.get("local_path") or ""),
                    "width": item.get("width"),
                    "height": item.get("height"),
                    "duration_sec": item.get("duration_sec"),
                    "size_bytes": item.get("size_bytes"),
                    "mime_type": item.get("mime_type") or "",
                    "created_by": job_row.owner_id,
                }
                db.add(Record(id=out_id, kind=OUTPUT_KIND, owner_id=job_row.owner_id, payload=out_rec, created_at=ts, updated_at=ts))
                saved_outputs.append({"output_record_id": out_id, **out_rec})
            p["status"] = "succeeded"
            p["stage"] = "completed"
            p["percent"] = 100
            p["preempt_pause_requested"] = False
            p["detail"] = str(payload.get("summary") or f"本机执行完成，产出 {len(saved_outputs)} 个本地文件")
            p["outputs"] = saved_outputs
            p["runner_metrics"] = payload.get("metrics") or {}
            p["installed_packs_delta"] = payload.get("installed_packs") or []
            p["finished_at"] = cmd.finished_at or ts
            # Record node EWMA rendering FPS for Phase 3 duration estimation self-calibration
            rm = p["runner_metrics"] if isinstance(p["runner_metrics"], dict) else {}
            if rm.get("avg_fps") and p.get("node_id"):
                try:
                    from .deadline_scheduler import record_node_render_perf

                    spec = p.get("render_spec") or {}
                    record_node_render_perf(
                        db,
                        node_id=str(p["node_id"]),
                        engine=str(rm.get("engine") or "flat"),
                        width=int(spec.get("width") or 1920),
                        height=int(spec.get("height") or 1080),
                        avg_fps=float(rm["avg_fps"]),
                        render_elapsed_sec=float(rm.get("render_elapsed_sec") or 0.0),
                        frame_count=int(rm.get("frame_count") or 0),
                    )
                except Exception:
                    pass
            changed = True
        else:
            p["status"] = "expired" if cmd.status == "expired" else "failed"
            p["stage"] = "failed"
            p["preempt_pause_requested"] = False
            p["error_message"] = sanitize_summary(str(res.get("error_message") or "本机执行失败"))
            p["detail"] = p["error_message"]
            p["finished_at"] = cmd.finished_at or now()
            changed = True

    if changed:
        job_row.payload = p
        flag_modified(job_row, "payload")
        job_row.updated_at = now()
        db.commit()
    return p


def hydrate_job_inputs(db, job_payload: dict[str, Any]) -> dict[str, Any]:
    """Attach full `input_snapshot` (title, source_text, media_ref_id, options, initial_feedback)
    to a job response so selecting any historical task cleanly restores Step 1 inputs."""
    out = dict(job_payload)
    snap = dict(out.get("input_snapshot") or {})
    if snap.get("source_text") or snap.get("media_ref_id") or snap.get("local_file_path"):
        out["input_snapshot"] = snap
        return out

    # Fallback 1: linked revision_session (or parent_demo_job's revision_session)
    sess_id = str(out.get("revision_session_id") or "")
    if not sess_id and out.get("parent_demo_job_id"):
        parent_row = db.get(Record, str(out["parent_demo_job_id"]))
        if parent_row and parent_row.kind == JOB_KIND:
            sess_id = str((parent_row.payload or {}).get("revision_session_id") or "")
    if sess_id:
        sess_row = db.get(Record, sess_id)
        if sess_row and sess_row.kind == REVISION_SESSION_KIND and isinstance(sess_row.payload, dict):
            bi = dict(sess_row.payload.get("base_inputs") or {})
            revs = list(sess_row.payload.get("revisions") or [])
            rev0_fb = str((revs[0] or {}).get("feedback_text") or "") if revs else ""
            if rev0_fb == "初始执行":
                rev0_fb = ""
            snap = {
                "title": str(bi.get("title") or out.get("title") or ""),
                "source_text": str(bi.get("source_text") or ""),
                "media_ref_id": str(bi.get("media_ref_id") or ""),
                "local_file_path": str(bi.get("local_file_path") or ""),
                "options": dict(bi.get("options") or {}),
                "initial_feedback": str(snap.get("initial_feedback") or rev0_fb),
            }

    # Fallback 2: Studio verification inputs if job came from Studio verify
    if not snap.get("source_text") and not snap.get("media_ref_id"):
        sid = str(out.get("skill_id") or "")
        st_row = db.get(Record, sid) if sid else None
        if st_row and st_row.kind == STUDIO_SKILL_KIND and isinstance(st_row.payload, dict):
            vi = dict(st_row.payload.get("last_verify_inputs") or {})
            if vi:
                snap = {
                    "title": str(vi.get("title") or out.get("title") or ""),
                    "source_text": str(vi.get("source_text") or ""),
                    "media_ref_id": str(vi.get("media_ref_id") or ""),
                    "local_file_path": str(vi.get("local_file_path") or ""),
                    "options": dict(vi.get("options") or {}),
                    "initial_feedback": "",
                }

    # Ensure style overrides from applied_overlay are reflected in options if options lacked them
    if not snap:
        snap = {
            "title": str(out.get("title") or ""),
            "source_text": "",
            "media_ref_id": str((out.get("input_summary") or {}).get("media_ref_id") or ""),
            "local_file_path": str((out.get("input_summary") or {}).get("local_file_path") or ""),
            "options": {},
            "initial_feedback": "",
        }
    ov_style = dict(((out.get("applied_overlay") or {}).get("style_overrides")) or {})
    if ov_style:
        opts = dict(snap.get("options") or {})
        if ov_style.get("primary_color") and not opts.get("primary_color"):
            opts["primary_color"] = ov_style["primary_color"]
        if ov_style.get("tone_mode") and not opts.get("tone_mode"):
            opts["tone_mode"] = ov_style["tone_mode"]
        snap["options"] = opts

    out["input_snapshot"] = snap
    return out


def list_workshop_jobs(db, *, limit: int = 30, user: User | None = None) -> list[dict[str, Any]]:
    q = select(Record).where(Record.kind == JOB_KIND)
    if user is not None and user.role != "admin":
        q = q.where(Record.owner_id == user.id)
    rows = db.scalars(
        q.order_by(Record.created_at.desc()).limit(limit)
    ).all()
    return [sync_workshop_job(db, r) for r in rows]


def get_hydrated_revision_session(db, job_id: str) -> dict[str, Any] | None:
    job_row = db.get(Record, job_id)
    if not job_row or job_row.kind != JOB_KIND:
        raise HTTPException(404, "工坊任务不存在")
    jp = sync_workshop_job(db, job_row)
    sess_id = str(jp.get("revision_session_id") or "")
    if not sess_id:
        return None
    sess_row = db.get(Record, sess_id)
    if not sess_row or sess_row.kind != REVISION_SESSION_KIND:
        return None
    sp = dict(sess_row.payload or {})
    hydrated_revs: list[dict[str, Any]] = []
    for rev in (sp.get("revisions") or []):
        r_copy = dict(rev)
        r_jid = str(rev.get("job_id") or "")
        if r_jid:
            r_jrow = db.get(Record, r_jid)
            if r_jrow and r_jrow.kind == JOB_KIND:
                r_jp = sync_workshop_job(db, r_jrow)
                r_copy["job_status"] = r_jp.get("status")
                r_copy["job_percent"] = r_jp.get("percent")
                r_copy["job_detail"] = r_jp.get("detail")
                r_copy["outputs"] = r_jp.get("outputs") or []
                r_copy["node_id"] = r_jp.get("node_id") or ""
                r_copy["plan_audit"] = r_jp.get("plan_audit")
        hydrated_revs.append(r_copy)
    sp["revisions"] = hydrated_revs
    return sp


def refine_workshop_job(
    app,
    db,
    user: User,
    *,
    job_id: str,
    feedback_text: str,
    base_revision_no: int | None = None,
    node_id: str | None = None,
) -> dict[str, Any]:
    """Submit user feedback on a generated result, build an ephemeral overlay, and re-run cleanly.

    Never mutates the original Skill and keeps the resulting overlay invisible in Skill creation
    unless explicitly saved as a Customer Skill later.
    """
    job_row = db.get(Record, job_id)
    if not job_row or job_row.kind != JOB_KIND:
        raise HTTPException(404, "工坊任务不存在")
    jp = sync_workshop_job(db, job_row)
    sess_id = str(jp.get("revision_session_id") or "")
    if not sess_id:
        raise HTTPException(409, "该历史任务未关联修改流程会话，请重新运行一次后再迭代")
    sess_row = db.get(Record, sess_id)
    if not sess_row or sess_row.kind != REVISION_SESSION_KIND:
        raise HTTPException(404, "修改流程会话不存在")
    sp = dict(sess_row.payload or {})
    revs = list(sp.get("revisions") or [])
    if not revs:
        raise HTTPException(409, "修改流程为空")

    # Select which revision to refine from (defaults to the current job's revision or latest)
    target_rev = None
    if base_revision_no is not None:
        target_rev = next((r for r in revs if int(r.get("revision_no", -1)) == int(base_revision_no)), None)
    if target_rev is None:
        target_rev = next((r for r in revs if r.get("job_id") == job_id), revs[-1])

    parent_skill_id = str(sp.get("parent_skill_id") or jp.get("skill_id") or "")
    base_skill = resolve_any_workshop_skill(db, parent_skill_id)
    if not base_skill:
        raise HTTPException(404, f"原始底座 Skill 不存在: {parent_skill_id}")

    prev_overlay = sanitize_overlay(target_rev.get("overlay_snapshot"))
    delta, change_summary = parse_feedback_to_overlay_delta(feedback_text, base_skill=base_skill)
    merged_overlay = merge_overlays(prev_overlay, delta)
    next_rev_no = max((int(r.get("revision_no", 0)) for r in revs), default=0) + 1
    base_inputs = dict(sp.get("base_inputs") or {})

    if base_skill.get("execution_mode") == "cloud_only":
        new_job = run_text_kb_enrich_job(
            app,
            db,
            user,
            title=str(base_inputs.get("title") or jp.get("title") or ""),
            source_text=str(base_inputs.get("source_text") or ""),
            pinned_knowledge_ids=list(base_inputs.get("pinned_knowledge_ids") or []),
            options=dict(base_inputs.get("options") or {}),
            skill_override=base_skill if parent_skill_id != "workshop-text-kb-enrich" else None,
            overlay=merged_overlay,
            revision_session_id=sess_id,
            revision_no=next_rev_no,
            create_session=False,
        )
    else:
        eff_node_id = str(node_id or base_inputs.get("node_id") or jp.get("node_id") or "").strip()
        if not eff_node_id:
            raise HTTPException(422, "端云协同重生成需要指定在线的本机执行节点")
        new_job = create_hybrid_workshop_job(
            app,
            db,
            user,
            skill_id=parent_skill_id,
            node_id=eff_node_id,
            title=str(base_inputs.get("title") or jp.get("title") or ""),
            source_text=str(base_inputs.get("source_text") or ""),
            media_ref_id=str(base_inputs.get("media_ref_id") or "") or None,
            local_file_path=str(base_inputs.get("local_file_path") or "") or None,
            options=dict(base_inputs.get("options") or {}),
            auto_install_packs=bool(base_inputs.get("auto_install_packs", True)),
            skill_override=base_skill,
            overlay=merged_overlay,
            revision_session_id=sess_id,
            revision_no=next_rev_no,
            create_session=False,
            render_tier=str(jp.get("render_tier") or "final"),
        )

    append_revision_entry(
        db,
        sess_id,
        job_id=new_job["job_id"],
        feedback_text=feedback_text.strip(),
        change_summary=change_summary,
        overlay_delta=delta,
        overlay_snapshot=merged_overlay,
    )
    return {
        "job": new_job,
        "revision_session": get_hydrated_revision_session(db, new_job["job_id"]),
    }


def render_final_from_job(
    app,
    db,
    user: User,
    *,
    job_id: str,
    platform_preset: str | None = None,
    custom_width: int | None = None,
    custom_height: int | None = None,
    custom_fps: int | None = None,
    quality_tier: str = "standard",
    max_file_mb: float | None = None,
    image_format: str | None = None,
    node_id: str | None = None,
    auto_install_packs: bool = True,
) -> dict[str, Any]:
    """Zero-AI Final Render: reuse a confirmed job's saved Master Plan at full platform/custom resolution.

    NEVER calls any AI/LLM model and NEVER re-splits text/storyboards — guarantees 100% content
    fidelity with the confirmed Demo preview while scaling cleanly to any platform specification.
    """
    src_row = db.get(Record, job_id)
    if not src_row or src_row.kind != JOB_KIND:
        raise HTTPException(404, "源预览任务不存在")
    src = sync_workshop_job(db, src_row)
    if src.get("execution_mode") != "client_hybrid":
        raise HTTPException(409, "纯云端文本任务已直接输出终稿，无需二次正片渲染")
    master_plan = src.get("master_plan")
    if not isinstance(master_plan, dict) or not master_plan.get("steps"):
        raise HTTPException(409, "该历史任务缺少可复用的母版执行计划，请重新生成一次后再导出正片")

    if any(step.get("op") in ("render.timeline_video", "render.pixel_video") for step in master_plan["steps"]):
        from .timeline_bundler import _sha256_file
        if src.get("directed_timeline") is not True or src.get("status") != "succeeded":
            raise HTTPException(409, "缺少已通过的导演小样，请先重新生成并确认预览")
        refs = src.get("master_media_refs") or []
        source_work = Path(app.state.data_dir) / "pixel-media" / (src.get("parent_demo_job_id") or job_id)
        try:
            intact = len(refs) == 2 and all(
                _sha256_file(source_work / Path(ref["filename"]).name) == ref["sha256"] for ref in refs
            )
        except (OSError, KeyError, TypeError):
            intact = False
        if not intact:
            raise HTTPException(409, "小样工程或配音已丢失或变化，请重新生成小样")
    eff_node_id = str(node_id or src.get("node_id") or "").strip()
    node = db.get(ExecutorNode, eff_node_id) if eff_node_id else None
    if not node or node.status == "revoked":
        raise HTTPException(404, "目标本机执行节点不存在或已吊销")
    node_info = serialize_workshop_node(node)
    if not node_info["reachable"]:
        raise HTTPException(409, "目标本机执行节点当前离线，请先启动本机执行端")

    modality = str(src.get("primary_modality") or infer_plan_primary_modality(master_plan))
    src_spec = src.get("render_spec") or {}
    final_spec = resolve_render_spec(
        render_tier="final",
        modality=modality,
        deck_format=str(src_spec.get("deck_format") or "xhs_3x4"),
        aspect_ratio=str(src_spec.get("aspect_ratio") or "9:16"),
        platform_preset=platform_preset,
        custom_width=custom_width,
        custom_height=custom_height,
        custom_fps=custom_fps,
        quality_tier=quality_tier,
        max_file_mb=max_file_mb,
        image_format=image_format,
    )

    new_job_id = f"ws-{uid()[:12]}"
    retargeted_plan = retarget_master_plan(master_plan, final_spec, new_job_id=new_job_id)
    audit_report = audit_execution_plan(retargeted_plan)

    catalog = load_pack_catalog(app.state.data_dir)
    installed_packs = node_info["installed_packs"] or {}
    plat_key = node_info["platform_key"] or catalog.get("host_platform") or ""
    needed_packs: list[dict[str, Any]] = []
    optional_packs = list(retargeted_plan.get("optional_packs") or [])
    req_pack_map = dict(retargeted_plan.get("pack_requirements") or {})
    for pid in list(req_pack_map.keys()):
        if (STANDARD_PACK_SPECS.get(pid) or {}).get("optional_only"):
            req_pack_map.pop(pid, None)
            if pid not in optional_packs:
                optional_packs.append(pid)
    has_eligible_browser = any(
        isinstance(b, dict) and b.get("eligible")
        for b in (node_info.get("system_browsers") or [])
    )
    if (
        "pack-web-render" in req_pack_map
        and not has_eligible_browser
        and "pack-browser-shell" not in installed_packs
        and "pack-browser-shell" not in optional_packs
    ):
        optional_packs.append("pack-browser-shell")
    retargeted_plan["pack_requirements"] = req_pack_map
    retargeted_plan["optional_packs"] = optional_packs

    for pack_id in list(req_pack_map.keys()) + optional_packs:
        is_required = pack_id in req_pack_map
        vspec = req_pack_map.get(pack_id) if is_required else None
        pack_entry = (catalog.get("packs") or {}).get(pack_id) or {}
        latest_ver = str(pack_entry.get("latest_version") or (STANDARD_PACK_SPECS.get(pack_id) or {}).get("default_version") or "")
        if installed_pack_satisfies(installed_packs, pack_id, target_version=latest_ver or None, version_spec=vspec):
            continue
        artifacts = pack_entry.get("artifacts") or {}
        art = artifacts.get(plat_key) or artifacts.get("noarch")
        art_outdated = bool(
            art and latest_ver and not installed_pack_satisfies({pack_id: {"version": art.get("version")}}, pack_id, target_version=latest_ver, version_spec=vspec)
        )
        if (not art or art_outdated) and not (STANDARD_PACK_SPECS.get(pack_id) or {}).get("optional_only"):
            art = ensure_pack_artifact(app.state.data_dir, pack_id, plat_key)
        if art and not installed_pack_satisfies(installed_packs, pack_id, target_version=str(art.get("version") or ""), version_spec=vspec):
            needed_packs.append({
                "pack_id": pack_id,
                "version": art["version"],
                "platform_key": art.get("platform") or plat_key or "noarch",
                "sha256": art["sha256"],
                "size_bytes": art["size_bytes"],
                "download_path": art["download_path"],
                "required": is_required,
            })
        elif is_required and not installed_pack_satisfies(installed_packs, pack_id, target_version=latest_ver or None, version_spec=vspec):
            if user.role == "admin":
                msg = (
                    f"工具包 {pack_id}（目标平台 {plat_key or 'unknown'}）尚未预置到 COS（已禁止用户执行时在线现打），"
                    "请先运行预构建脚本上传至 COS 或在「工具 COS 台账」完成同步后重试"
                )
            else:
                msg = (
                    f"当前设备（{plat_key or 'unknown'}）所需的运行工具包 {pack_id} 尚未预置到 COS，"
                    "请联系管理员提前上传至 COS 后重试"
                )
            raise HTTPException(409, msg)

    action_id = f"workshop-{new_job_id}"
    ts = now()
    media_refs = list(src.get("master_media_refs") or [])
    est_info = estimate_plan_render_duration(
        db,
        node=node,
        plan=retargeted_plan,
        render_spec=final_spec,
        primary_modality=modality,
    )
    from .deadline_scheduler import evaluate_and_apply_node_deadline_schedule, resolve_queue_routing

    routing = resolve_queue_routing(
        node,
        render_tier="final",
        primary_modality=modality,
        estimated_render_sec=est_info["estimated_render_sec"],
    )
    cmd = enqueue_agent_workshop_command(
        app,
        db,
        node_id=node.id,
        action_id=action_id,
        tool_name="skill_plan_run",
        arguments={
            "job_id": new_job_id,
            "plan": retargeted_plan,
            "ensure_packs": needed_packs if auto_install_packs else [],
            "queue_lane": routing["queue_lane"],
            "estimated_render_sec": est_info["estimated_render_sec"],
        },
        media_refs=media_refs,
        lane=routing["effective_lane"],
        priority=routing["priority"],
    )

    final_payload = {
        "job_id": new_job_id,
        "action_id": action_id,
        "command_id": cmd.id,
        "skill_id": src.get("skill_id") or "",
        "skill_name": src.get("skill_name") or "",
        "execution_mode": "client_hybrid",
        "node_id": node.id,
        "node_name": node.name,
        "node_local_port": node_info["local_port"],
        "status": "queued",
        "stage": "queued",
        "percent": 5,
        "detail": f"零 AI 复用母版计划，正在本机【{node.name}】渲染高清正片：{final_spec['preset_label']}",
        "title": src.get("title") or "高清正片",
        "input_summary": dict(src.get("input_summary") or {}),
        "applied_overlay": dict(src.get("applied_overlay") or {}),
        "revision_session_id": src.get("revision_session_id") or "",
        "revision_no": int(src.get("revision_no") or 0),
        "render_tier": "final",
        "render_spec": final_spec,
        "master_plan": retargeted_plan,
        "directed_timeline": src.get("directed_timeline") is True,
        "master_media_refs": media_refs,
        "primary_modality": modality,
        "queue_lane": routing["queue_lane"],
        "effective_lane": routing["effective_lane"],
        "queue_priority": routing["priority"],
        "routing_reason": routing["routing_reason"],
        "estimated_render_sec": est_info["estimated_render_sec"],
        "estimation_meta": est_info,
        "publish_deadline_at": None,
        "reused_stages": ["master_plan_zero_ai"],
        "stage_fingerprints": dict(src.get("stage_fingerprints") or {}),
        "preempted_count": 0,
        "zero_ai_retarget": True,
        "parent_demo_job_id": str(src.get("parent_demo_job_id") or job_id),
        "final_exports": [],
        "planned_packs": needed_packs,
        "plan_audit": audit_report,
        "plan_preview": {
            "protocol_version": retargeted_plan["protocol_version"],
            "pack_requirements": retargeted_plan.get("pack_requirements") or {},
            "steps": [{"step_id": s["step_id"], "op": s["op"]} for s in retargeted_plan["steps"]],
        },
        "outputs": [],
        "created_by": user.id,
        "created_at": ts,
        "finished_at": None,
        "error_message": None,
    }
    db.add(Record(id=new_job_id, kind=JOB_KIND, owner_id=user.id, payload=final_payload, created_at=ts, updated_at=ts))

    # Record link back on the source Demo job so users can see all multi-platform exports from one Demo
    src_mut = dict(src_row.payload or {})
    exports = list(src_mut.get("final_exports") or [])
    exports.insert(0, {
        "job_id": new_job_id,
        "preset_id": final_spec.get("platform_preset") or "custom",
        "preset_label": final_spec.get("preset_label") or "",
        "width": final_spec.get("width"),
        "height": final_spec.get("height"),
        "created_at": ts,
    })
    src_mut["final_exports"] = exports[:12]
    src_row.payload = src_mut
    flag_modified(src_row, "payload")
    src_row.updated_at = ts
    db.commit()
    return final_payload


# ---------- Local Async Queue & One-Click Scheduled Publish (Customer-Trial Studio) ----------

WORKSHOP_SCHEDULE_KIND = "workshop_scheduled_publishes"

STAGE_LABELS_ZH: dict[str, str] = {
    "queued": "排队等待本机处理",
    "installing_packs": "准备本机运行组件",
    "rendering": "正在本机渲染生成",
    "yielded": "已礼让前台预览，稍后自动续跑",
    "paused_preempted": "已礼让紧急发布任务，待自动续跑",
    "uploading": "同步预览结果",
    "completed": "已生成完成",
    "failed": "生成失败",
    "cancelled": "已取消",
    "expired": "已超时",
}

PUBLISH_PLATFORM_CATALOG: list[dict[str, Any]] = [
    {"id": "xiaohongshu", "label": "小红书", "modalities": ["image", "video", "text"]},
    {"id": "douyin", "label": "抖音", "modalities": ["video", "image"]},
    {"id": "wechat_mp", "label": "微信公众号", "modalities": ["image", "text"]},
    {"id": "wechat_channels", "label": "微信视频号", "modalities": ["video", "image"]},
    {"id": "moments", "label": "朋友圈", "modalities": ["image", "text", "video"]},
]


def _human_stage_label(job: dict[str, Any]) -> str:
    st = str(job.get("status") or "queued")
    stage = str(job.get("stage") or st)
    if st == "queued":
        return "排队等待中"
    if st == "running":
        if job.get("render_tier") == "demo":
            return "正在快速生成预览"
        return STAGE_LABELS_ZH.get(stage, "正在本机生成成品")
    return STAGE_LABELS_ZH.get(st, st)


_CUSTOMER_AGENT_CMD_LABELS: dict[str, str] = {
    "skill_plan_run": "本机内容制作",
    "vcat_create_publish_task": "本机发布任务",
    "vcat_create_draft": "推送至草稿箱",
    "vcat_publish_draft": "草稿一键发布",
    "vcat_create_del_post_task": "删除已发布作品",
}


def _parse_iso_dt(raw: Any) -> datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def _duration_between_iso(start_iso: Any, end_iso: Any) -> int | None:
    s_dt = _parse_iso_dt(start_iso)
    e_dt = _parse_iso_dt(end_iso)
    if s_dt is None or e_dt is None:
        return None
    return max(0, int(round((e_dt - s_dt).total_seconds())))


def get_user_local_queue(db, user: User, *, node_id: str | None = None, limit: int = 50) -> dict[str, Any]:
    """Build a unified, real-time local thick-client task queue snapshot for the current user.

    Unifies:
    1. `workshop_jobs` (Unified Studio demos / 0-AI final exports / standalone local workshop jobs)
    2. `draft_media_tree_nodes` currently in cloud `preparing` phase before workshop job dispatch
    3. `pixel_media_jobs` dispatched to thick client (`pm-timeline-*` classic 1080p renders)
    4. Unclaimed customer-initiated `AgentCommand`s on the user's thick-client nodes
    """
    from ..db import AgentCommand, ExecutorNode, live_record

    clamped_limit = max(1, min(int(limit or 50), 100))
    now_dt = datetime.now(timezone.utc)
    server_now_iso = now_dt.isoformat()

    # Load user's accessible executor nodes for cross-referencing AgentCommands
    all_nodes = db.scalars(
        select(ExecutorNode).where(ExecutorNode.transport_mode == "agent_relay")
    ).all()
    node_name_by_id = {n.id: (n.name or "本机执行端") for n in all_nodes}
    accessible_node_ids = {
        n.id
        for n in all_nodes
        if (user.role == "admin" or n.owner_user_id == user.id)
        and (not node_id or n.id == node_id)
    }

    # 1. Workshop jobs
    all_jobs = list_workshop_jobs(db, limit=max(clamped_limit, 80))
    filtered_ws = [
        j
        for j in all_jobs
        if (user.role == "admin" or str(j.get("created_by") or "") == user.id)
        and (not node_id or str(j.get("node_id") or "") == node_id)
    ]

    # Attach scheduled publish count per job
    sched_rows = db.scalars(select(Record).where(Record.kind == WORKSHOP_SCHEDULE_KIND)).all()
    sched_by_job: dict[str, list[dict[str, Any]]] = {}
    for sr in sched_rows:
        sp = sr.payload or {}
        if sp.get("status") == "cancelled":
            continue
        jid = str(sp.get("job_id") or "")
        if jid:
            sched_by_job.setdefault(jid, []).append(sp)

    claimed_cmd_ids: set[str] = set()
    claimed_action_ids: set[str] = set()
    claimed_tree_node_ids: set[str] = set()

    # Preload recent relevant AgentCommands for exact timing/claiming
    recent_cmds: list[AgentCommand] = []
    if accessible_node_ids:
        recent_cmds = list(
            db.scalars(
                select(AgentCommand)
                .where(AgentCommand.node_id.in_(accessible_node_ids))
                .order_by(AgentCommand.created_at.desc())
                .limit(180)
            )
        )
    cmd_by_id = {c.id: c for c in recent_cmds}
    cmd_by_action = {c.action_id: c for c in recent_cmds if c.action_id}

    def _compute_timing(
        *,
        status: str,
        created_at: Any,
        started_at: Any,
        finished_at: Any,
        percent: int,
        detail: str = "",
        raw_eta: Any = None,
        eta_updated_at: Any = None,
        explicit_elapsed_sec: int | None = None,
    ) -> tuple[str | None, str | None, int | None, int | None, str | None]:
        is_running = status in ("running", "preparing")
        is_done = status in ("succeeded", "failed", "cancelled", "expired")
        eff_started = str(started_at or "") or (str(created_at or "") if (is_running or is_done) else "") or None
        eff_finished = (str(finished_at or "") or None) if is_done else None

        elapsed_sec: int | None = explicit_elapsed_sec
        if elapsed_sec is None:
            if is_running and eff_started:
                age = _iso_age_seconds(eff_started)
                if age is not None:
                    elapsed_sec = max(0, int(age))
            elif is_done and eff_started and eff_finished:
                elapsed_sec = _duration_between_iso(eff_started, eff_finished)

        eta_sec: int | None = None
        if is_running:
            parsed_eta = raw_eta
            if parsed_eta is None and detail:
                m_eta = _ETA_FROM_DETAIL_RE.search(str(detail))
                if m_eta:
                    parsed_eta = int(m_eta.group(1))
            if parsed_eta is not None:
                eta_age = _iso_age_seconds(eta_updated_at) if eta_updated_at else 0.0
                eta_sec = max(1, int(round(int(parsed_eta) - (eta_age or 0.0)))) if int(parsed_eta) > 0 else 0
            elif elapsed_sec is not None and elapsed_sec >= 3 and 5 <= percent < 100:
                eta_sec = max(1, int(round(elapsed_sec * (100 - percent) / float(percent))))

        estimated_finish_at = (
            (now_dt + timedelta(seconds=eta_sec)).isoformat()
            if (is_running and eta_sec is not None)
            else None
        )
        return eff_started, eff_finished, elapsed_sec, eta_sec, estimated_finish_at

    unified_items: list[dict[str, Any]] = []

    for j in filtered_ws:
        cmd_id = str(j.get("command_id") or "")
        act_id = str(j.get("action_id") or "")
        tnode_id = str(j.get("tree_node_id") or "")
        if cmd_id:
            claimed_cmd_ids.add(cmd_id)
        if act_id:
            claimed_action_ids.add(act_id)
        if tnode_id:
            claimed_tree_node_ids.add(tnode_id)

        spec = j.get("render_spec") or {}
        st = str(j.get("status") or "queued")
        pct = int(j.get("percent") or (100 if st == "succeeded" else 0))
        tier = "demo" if str(j.get("render_tier") or "final") == "demo" else "final"
        cmd_obj = cmd_by_id.get(cmd_id) or cmd_by_action.get(act_id)
        eff_started, eff_finished, elapsed_sec, eta_sec, est_finish = _compute_timing(
            status=st,
            created_at=j.get("created_at"),
            started_at=j.get("started_at") or (getattr(cmd_obj, "created_at", None) if st == "running" else None),
            finished_at=j.get("finished_at") or (getattr(cmd_obj, "finished_at", None) if st != "running" else None),
            percent=pct,
            detail=str(j.get("detail") or ""),
            raw_eta=j.get("eta_seconds"),
            eta_updated_at=j.get("eta_updated_at"),
        )
        unified_items.append(
            {
                "job_id": j.get("job_id"),
                "title": j.get("title") or j.get("skill_name") or "未命名任务",
                "draft_id": j.get("draft_id") or "",
                "tree_node_id": tnode_id,
                "skill_id": j.get("skill_id") or "",
                "skill_name": j.get("skill_name") or "",
                "source_kind": "workshop",
                "source_label": "统一工作台 · 小样" if tier == "demo" else "统一工作台 · 正式成品",
                "execution_mode": j.get("execution_mode") or "client_hybrid",
                "node_id": j.get("node_id") or "",
                "node_name": j.get("node_name") or node_name_by_id.get(str(j.get("node_id") or ""), ""),
                "status": st,
                "stage_label": _human_stage_label(j),
                "detail": j.get("detail") or "",
                "percent": pct,
                "render_tier": tier,
                "render_spec": spec,
                "preset_label": spec.get("preset_label") or ("快速预览小样" if tier == "demo" else "正式成品"),
                "platform_preset": spec.get("platform_preset") or "",
                "primary_modality": j.get("primary_modality") or "image",
                "queue_lane": str(j.get("queue_lane") or ("fast" if (tier == "demo" or (j.get("primary_modality") or "image") != "video") else "slow")),
                "effective_lane": str(j.get("effective_lane") or getattr(cmd_obj, "lane", "") or "skill_exec"),
                "queue_priority": int(j.get("queue_priority") or getattr(cmd_obj, "priority", 60) or 60),
                "estimated_render_sec": j.get("estimated_render_sec"),
                "publish_deadline_at": j.get("publish_deadline_at"),
                "projected_finish_at": j.get("projected_finish_at"),
                "deadline_at_risk": bool(j.get("deadline_at_risk", False)),
                "deadline_unrecoverable_risk": bool(j.get("deadline_unrecoverable_risk", False)),
                "preempted_count": int(j.get("preempted_count") or 0),
                "reused_stages": list(j.get("reused_stages") or []),
                "dirty_cache_warnings": list(j.get("dirty_cache_warnings") or []),
                "queue_position": None,
                "lane_queue_position": None,
                "can_cancel": st in ("queued", "running", "paused_preempted"),
                "can_retry": st in ("failed", "cancelled", "expired"),
                "parent_demo_job_id": j.get("parent_demo_job_id") or "",
                "revision_session_id": j.get("revision_session_id") or "",
                "revision_no": int(j.get("revision_no") or 0),
                "output_count": len(j.get("outputs") or []),
                "outputs": j.get("outputs") or [],
                "scheduled_publishes": sched_by_job.get(str(j.get("job_id") or ""), []),
                "created_at": j.get("created_at"),
                "started_at": eff_started,
                "elapsed_sec": elapsed_sec,
                "eta_seconds": eta_sec,
                "eta_updated_at": j.get("eta_updated_at"),
                "estimated_finish_at": est_finish,
                "finished_at": eff_finished,
                "error_message": j.get("error_message"),
            }
        )

    # 2. Media Studio tree nodes currently in cloud `preparing` phase before workshop job is created
    tree_rows = db.scalars(
        select(Record)
        .where(Record.kind == "draft_media_tree_nodes")
        .order_by(Record.updated_at.desc())
        .limit(40)
    ).all()
    for trow in tree_rows:
        if not live_record(trow, "draft_media_tree_nodes"):
            continue
        if user.role != "admin" and trow.owner_id != user.id:
            continue
        tp = trow.payload or {}
        if str(tp.get("demo_status") or "") != "preparing":
            continue
        if trow.id in claimed_tree_node_ids or str(tp.get("demo_job_id") or "").strip():
            continue
        tnode_target = str(tp.get("node_id") or "")
        if node_id and tnode_target and tnode_target != node_id:
            continue
        pct = max(5, min(95, int(tp.get("demo_percent") or 15)))
        label = str(tp.get("demo_stage_label") or "云端正在准备配音与分镜…")
        ver_lbl = str(tp.get("version_label") or "v0")
        draft_title = str(tp.get("draft_title") or tp.get("title") or tp.get("skill_name") or "视频小样").strip()
        eff_started, eff_finished, elapsed_sec, eta_sec, est_finish = _compute_timing(
            status="preparing",
            created_at=trow.created_at,
            started_at=trow.created_at,
            finished_at=None,
            percent=pct,
            detail=label,
        )
        unified_items.append(
            {
                "job_id": f"tree:{trow.id}",
                "title": f"{draft_title} · 小样 {ver_lbl}",
                "draft_id": str(tp.get("draft_id") or ""),
                "tree_node_id": trow.id,
                "skill_id": str(tp.get("skill_id") or ""),
                "skill_name": str(tp.get("skill_name") or ""),
                "source_kind": "media_tree_preparing",
                "source_label": "统一工作台 · 云端准备中",
                "execution_mode": "client_hybrid",
                "node_id": tnode_target,
                "node_name": node_name_by_id.get(tnode_target, ""),
                "status": "running",
                "stage": "preparing",
                "stage_label": label,
                "detail": label,
                "percent": pct,
                "render_tier": "demo",
                "render_spec": {},
                "preset_label": "云端前置准备",
                "platform_preset": "",
                "primary_modality": str(tp.get("modality") or "video"),
                "queue_position": None,
                "can_cancel": False,
                "parent_demo_job_id": "",
                "revision_session_id": "",
                "revision_no": 0,
                "output_count": 0,
                "outputs": [],
                "scheduled_publishes": [],
                "created_at": trow.created_at,
                "started_at": eff_started,
                "elapsed_sec": elapsed_sec,
                "eta_seconds": eta_sec,
                "eta_updated_at": trow.updated_at,
                "estimated_finish_at": est_finish,
                "finished_at": None,
                "error_message": None,
            }
        )

    # 3. Classic pixel_media jobs dispatched to thick client (`pm-timeline-*` & `pm-presenter-*` AgentCommands)
    pm_cmds_list_by_job_id: dict[str, list[AgentCommand]] = {}
    for cmd in recent_cmds:
        if cmd.id in claimed_cmd_ids or (cmd.action_id and cmd.action_id in claimed_action_ids):
            continue
        act = str(cmd.action_id or "")
        prefix = "pm-timeline-" if act.startswith("pm-timeline-") else ("pm-presenter-" if act.startswith("pm-presenter-") else "")
        if prefix:
            args_j = cmd.arguments_json if isinstance(cmd.arguments_json, dict) else {}
            pm_jid = str(args_j.get("job_id") or "").strip()
            if not pm_jid:
                # Format: pm-timeline-{job_id}-{6hex} or pm-presenter-{job_id}-{6hex}
                body = act[len(prefix) :]
                pm_jid = body.rsplit("-", 1)[0] if "-" in body else body
            if pm_jid:
                pm_cmds_list_by_job_id.setdefault(pm_jid, []).append(cmd)

    pm_rows = db.scalars(
        select(Record)
        .where(Record.kind == "pixel_media_jobs")
        .order_by(Record.updated_at.desc())
        .limit(60)
    ).all()
    scheme_labels = {
        "flat": "平涂矢量 1080p",
        "markmap": "思维导图 1080p",
        "lanshu": "蓝书信息图 1080p",
        "pixel": "像素讲解 1080p",
        "framevideo": "数字人口播 1080p",
        "digital": "数字人口播 1080p",
    }
    for pm_row in pm_rows:
        if not live_record(pm_row, "pixel_media_jobs"):
            continue
        pp = pm_row.payload or {}
        req_by = str(pp.get("requested_by") or pm_row.owner_id or "")
        if user.role != "admin" and req_by != user.id:
            continue
        cmd_list = pm_cmds_list_by_job_id.get(pm_row.id) or []
        cmd_obj = cmd_list[0] if cmd_list else None
        has_client_node = bool(cmd_obj is not None or str(pp.get("render_node_name") or "").strip())
        if not has_client_node:
            continue
        cmd_node_id = cmd_obj.node_id if cmd_obj is not None else ""
        if node_id and cmd_node_id and cmd_node_id != node_id:
            continue
        for c_item in cmd_list:
            claimed_cmd_ids.add(c_item.id)
            if c_item.action_id:
                claimed_action_ids.add(c_item.action_id)

        raw_pm_status = str(pp.get("status") or "").lower()
        cmd_status = str(cmd_obj.status or "").lower() if cmd_obj is not None else ""
        if raw_pm_status in ("completed", "succeeded", "ready", "attached"):
            st = "succeeded"
        elif raw_pm_status in ("cancelled", "canceled"):
            st = "cancelled"
        elif raw_pm_status == "failed":
            st = "failed"
        elif cmd_status == "succeeded":
            st = "succeeded"
        elif cmd_status in ("failed", "expired", "cancelled"):
            st = cmd_status
        elif cmd_status == "leased" or raw_pm_status in ("running", "rendering", "preparing", "narrating", "calibrating", "presenting", "covering"):
            st = "running"
        elif cmd_status == "queued" or raw_pm_status == "queued":
            st = "queued"
        else:
            st = "running" if raw_pm_status else "queued"

        c_prog = (cmd_obj.progress_json if (cmd_obj and isinstance(cmd_obj.progress_json, dict)) else {}) or {}
        c_res = (cmd_obj.result_json if (cmd_obj and isinstance(cmd_obj.result_json, dict)) else {}) or {}
        # Stale zombie auto-closure: if still running/queued > 30 min with no recent heartbeat/update, mark expired
        if st in ("running", "queued"):
            last_act = c_prog.get("updated_at") or (cmd_obj.updated_at if cmd_obj is not None else None) or pm_row.updated_at or pm_row.created_at
            stale_sec = _iso_age_seconds(last_act)
            if stale_sec is not None and stale_sec > 1800:
                st = "expired"
                c_res = {**c_res, "error_message": "任务超过 30 分钟无进展，已自动超时收口"}
        pct = int(c_prog.get("percent") or pp.get("progress") or (100 if st == "succeeded" else 0))
        detail_msg = str(c_prog.get("message") or pp.get("render_detail") or pp.get("stage") or "").strip()
        scheme = str(pp.get("scheme") or "").lower()
        preset_lbl = scheme_labels.get(scheme, "经典配音 1080p")
        pm_title = str(pp.get("title") or pp.get("draft_title") or preset_lbl).strip()
        stage_lbl = (
            "已完成"
            if st == "succeeded"
            else "已取消"
            if st == "cancelled"
            else "生成失败"
            if st == "failed"
            else "排队等待本机空闲"
            if st == "queued"
            else (detail_msg or "本机渲染正片中")
        )
        err_msg = None
        if st in ("failed", "expired"):
            err_msg = str(pp.get("error") or c_res.get("error_message") or "渲染失败")[:240]

        started_iso = (cmd_obj.created_at if cmd_obj is not None else None) or pp.get("started_at") or pm_row.created_at
        finished_iso = (
            (pp.get("finished_at") or (cmd_obj.finished_at if cmd_obj is not None else None) or pm_row.updated_at)
            if st in ("succeeded", "failed", "cancelled", "expired")
            else None
        )
        eff_started, eff_finished, elapsed_sec, eta_sec, est_finish = _compute_timing(
            status=st,
            created_at=pm_row.created_at,
            started_at=started_iso,
            finished_at=finished_iso,
            percent=pct,
            detail=detail_msg,
            eta_updated_at=c_prog.get("updated_at") or pm_row.updated_at,
        )
        unified_items.append(
            {
                "job_id": f"pm:{pm_row.id}",
                "title": pm_title,
                "draft_id": str(pp.get("draft_id") or ""),
                "tree_node_id": "",
                "skill_id": f"pixel_media:{scheme}" if scheme else "pixel_media",
                "skill_name": preset_lbl,
                "source_kind": "pixel_media",
                "source_label": f"经典正片 · {preset_lbl}",
                "execution_mode": "client_hybrid",
                "node_id": cmd_node_id,
                "node_name": str(pp.get("render_node_name") or node_name_by_id.get(cmd_node_id, "")),
                "status": st,
                "stage_label": stage_lbl,
                "detail": detail_msg,
                "percent": pct,
                "render_tier": "final",
                "render_spec": {"preset_label": preset_lbl},
                "preset_label": preset_lbl,
                "platform_preset": "",
                "primary_modality": "video",
                "queue_position": None,
                "can_cancel": st in ("queued", "running"),
                "parent_demo_job_id": "",
                "revision_session_id": "",
                "revision_no": 0,
                "output_count": 1 if st == "succeeded" else 0,
                "outputs": [],
                "scheduled_publishes": [],
                "created_at": pm_row.created_at,
                "started_at": eff_started,
                "elapsed_sec": elapsed_sec,
                "eta_seconds": eta_sec,
                "eta_updated_at": c_prog.get("updated_at"),
                "estimated_finish_at": est_finish,
                "finished_at": eff_finished,
                "error_message": err_msg,
            }
        )

    # 4. Fallback unclaimed customer-triggered AgentCommands (publish / draft / standalone skill_plan_run)
    for cmd in recent_cmds:
        if cmd.id in claimed_cmd_ids or (cmd.action_id and cmd.action_id in claimed_action_ids):
            continue
        tool = str(cmd.tool_name or "")
        if tool not in _CUSTOMER_AGENT_CMD_LABELS:
            continue
        c_st = str(cmd.status or "").lower()
        if c_st == "leased":
            st = "running"
        elif c_st == "queued":
            st = "queued"
        elif c_st in ("succeeded", "failed", "expired", "cancelled"):
            st = c_st
        else:
            continue
        c_prog = (cmd.progress_json if isinstance(cmd.progress_json, dict) else {}) or {}
        c_res = (cmd.result_json if isinstance(cmd.result_json, dict) else {}) or {}
        args_j = (cmd.arguments_json if isinstance(cmd.arguments_json, dict) else {}) or {}
        pct = int(c_prog.get("percent") or (100 if st == "succeeded" else (10 if st == "running" else 0)))
        detail_msg = str(c_prog.get("message") or "").strip()
        cmd_title = str(
            args_j.get("title")
            or (args_j.get("plan") or {}).get("title")
            or _CUSTOMER_AGENT_CMD_LABELS[tool]
        ).strip()
        eff_started, eff_finished, elapsed_sec, eta_sec, est_finish = _compute_timing(
            status=st,
            created_at=cmd.created_at,
            started_at=cmd.created_at if st != "queued" else None,
            finished_at=cmd.finished_at,
            percent=pct,
            detail=detail_msg,
            eta_updated_at=c_prog.get("updated_at"),
        )
        unified_items.append(
            {
                "job_id": f"cmd:{cmd.id}",
                "title": cmd_title,
                "draft_id": str(args_j.get("draft_id") or ""),
                "tree_node_id": "",
                "skill_id": tool,
                "skill_name": _CUSTOMER_AGENT_CMD_LABELS[tool],
                "source_kind": "agent_command",
                "source_label": f"本机任务 · {_CUSTOMER_AGENT_CMD_LABELS[tool]}",
                "execution_mode": "client_hybrid",
                "node_id": cmd.node_id,
                "node_name": node_name_by_id.get(cmd.node_id, ""),
                "status": st,
                "stage_label": detail_msg or (_CUSTOMER_AGENT_CMD_LABELS[tool] if st == "running" else STAGE_LABELS_ZH.get(st, st)),
                "detail": detail_msg,
                "percent": pct,
                "render_tier": "final",
                "render_spec": {},
                "preset_label": _CUSTOMER_AGENT_CMD_LABELS[tool],
                "platform_preset": "",
                "primary_modality": "video" if tool == "skill_plan_run" else "task",
                "queue_position": None,
                "can_cancel": False,
                "parent_demo_job_id": "",
                "revision_session_id": "",
                "revision_no": 0,
                "output_count": 0,
                "outputs": [],
                "scheduled_publishes": [],
                "created_at": cmd.created_at,
                "started_at": eff_started,
                "elapsed_sec": elapsed_sec,
                "eta_seconds": eta_sec,
                "eta_updated_at": c_prog.get("updated_at"),
                "estimated_finish_at": est_finish,
                "finished_at": eff_finished,
                "error_message": str(c_res.get("error_message") or "")[:240] or None if st in ("failed", "expired") else None,
            }
        )

    running_view = sorted(
        [it for it in unified_items if it["status"] == "running"],
        key=lambda x: str(x.get("started_at") or x.get("created_at") or ""),
        reverse=True,
    )
    for it in running_view:
        it["queue_position"] = 0

    queued_view = sorted(
        [it for it in unified_items if it["status"] in ("queued", "paused_preempted")],
        key=lambda x: (
            0 if str(x.get("queue_lane") or "slow") == "fast" else 1,
            int(x.get("queue_priority") or 60),
            str(x.get("created_at") or ""),
        ),
    )
    lane_counters: dict[str, int] = {"fast": 0, "slow": 0}
    for idx, it in enumerate(queued_view, start=1):
        it["queue_position"] = idx
        ql = "fast" if str(it.get("queue_lane") or ("fast" if it.get("render_tier") == "demo" or it.get("primary_modality") != "video" else "slow")) == "fast" else "slow"
        it["queue_lane"] = ql
        lane_counters[ql] += 1
        it["lane_queue_position"] = lane_counters[ql]

    for it in running_view:
        if not it.get("queue_lane"):
            it["queue_lane"] = "fast" if (it.get("render_tier") == "demo" or it.get("primary_modality") != "video") else "slow"
        it["lane_queue_position"] = 0

    done_view = sorted(
        [it for it in unified_items if it["status"] in ("succeeded", "failed", "cancelled", "expired")],
        key=lambda x: str(x.get("finished_at") or x.get("created_at") or ""),
        reverse=True,
    )[:clamped_limit]
    for it in done_view:
        if not it.get("queue_lane"):
            it["queue_lane"] = "fast" if (it.get("render_tier") == "demo" or it.get("primary_modality") != "video") else "slow"

    all_visible = [*running_view, *queued_view, *done_view]
    preparing_count = sum(1 for it in running_view if it.get("source_kind") == "media_tree_preparing")
    succeeded_count = sum(1 for it in done_view if it["status"] == "succeeded")
    failed_count = sum(1 for it in done_view if it["status"] in ("failed", "expired"))
    demo_count = sum(1 for it in all_visible if it.get("render_tier") == "demo")
    final_count = sum(1 for it in all_visible if it.get("render_tier") != "demo")
    fast_running = [it for it in running_view if it.get("queue_lane") == "fast"]
    fast_queued = [it for it in queued_view if it.get("queue_lane") == "fast"]
    slow_running = [it for it in running_view if it.get("queue_lane") != "fast"]
    slow_queued = [it for it in queued_view if it.get("queue_lane") != "fast"]

    return {
        "server_now": server_now_iso,
        "summary": {
            "active_total": len(running_view) + len(queued_view),
            "running_count": len(running_view),
            "queued_count": len(queued_view),
            "fast_active_count": len(fast_running) + len(fast_queued),
            "slow_active_count": len(slow_running) + len(slow_queued),
            "preparing_count": preparing_count,
            "unfinished_count": len(running_view) + len(queued_view),
            "completed_count": len(done_view),
            "succeeded_count": succeeded_count,
            "failed_count": failed_count,
            "demo_count": demo_count,
            "final_count": final_count,
            "total_count": len(all_visible),
        },
        "lanes": {
            "fast": {
                "running": fast_running,
                "queued": fast_queued,
                "running_count": len(fast_running),
                "queued_count": len(fast_queued),
            },
            "slow": {
                "running": slow_running,
                "queued": slow_queued,
                "running_count": len(slow_running),
                "queued_count": len(slow_queued),
            },
        },
        "running": running_view,
        "queued": queued_view,
        "recent_done": done_view,
    }


def retry_workshop_job(
    app,
    db,
    user: User,
    *,
    job_id: str,
    ignore_cache: bool = False,
) -> dict[str, Any]:
    """Retry a failed/cancelled/paused workshop job, reusing its compiled master plan & local checkpoint by default."""
    src_row = db.get(Record, job_id)
    if not src_row or src_row.kind != JOB_KIND:
        raise HTTPException(404, "指定的任务不存在")
    if user.role != "admin" and src_row.owner_id != user.id:
        raise HTTPException(403, "无权操作此任务")
    src = sync_workshop_job(db, src_row)
    if src.get("status") not in ("failed", "cancelled", "expired", "paused_preempted"):
        raise HTTPException(409, "仅失败、已取消或已暂停的任务支持断点重试")

    plan = copy.deepcopy(src.get("master_plan") or {})
    if not plan or not plan.get("steps"):
        raise HTTPException(409, "原任务缺少可复用的执行计划，请重新发起生成")

    node_id = str(src.get("node_id") or "")
    node = db.get(ExecutorNode, node_id) if node_id else None
    if not node or node.status == "revoked":
        raise HTTPException(409, "原执行节点不可用，请重新选择在线节点")

    from .deadline_scheduler import evaluate_and_apply_node_deadline_schedule, resolve_queue_routing

    resume_id = "" if ignore_cache else str(src.get("resume_from_job_id") or job_id)
    new_action_id = f"workshop-{job_id}-r{uid()[:6]}"
    ts = now()
    routing = resolve_queue_routing(
        node,
        render_tier=str(src.get("render_tier") or "final"),
        primary_modality=str(src.get("primary_modality") or "image"),
        estimated_render_sec=src.get("estimated_render_sec"),
        publish_deadline_at=src.get("publish_deadline_at"),
    )
    media_refs = list(src.get("master_media_refs") or [])
    cmd = enqueue_agent_workshop_command(
        app,
        db,
        node_id=node.id,
        action_id=new_action_id,
        tool_name="skill_plan_run",
        arguments={
            "job_id": job_id,
            "plan": plan,
            "ensure_packs": list(src.get("planned_packs") or []),
            "resume_from_job_id": resume_id or None,
            "queue_lane": routing["queue_lane"],
            "estimated_render_sec": src.get("estimated_render_sec"),
            "ignore_local_checkpoint": bool(ignore_cache),
        },
        media_refs=media_refs,
        lane=routing["effective_lane"],
        priority=routing["priority"],
    )
    updated = dict(src)
    updated.update({
        "action_id": new_action_id,
        "command_id": cmd.id,
        "status": "queued",
        "stage": "queued",
        "percent": int(src.get("percent") or 5) if resume_id else 5,
        "queue_lane": routing["queue_lane"],
        "effective_lane": routing["effective_lane"],
        "queue_priority": routing["priority"],
        "resume_from_job_id": resume_id,
        "error_message": None,
        "finished_at": None,
        "preempt_pause_requested": False,
        "detail": (
            "已发起断点续跑（复用已完成 AI/分片产物）"
            if not ignore_cache
            else "已发起强制从头重做（忽略本地断点）"
        ),
    })
    if not ignore_cache and "master_plan_reused" not in (updated.get("reused_stages") or []):
        updated["reused_stages"] = [*list(updated.get("reused_stages") or []), "master_plan_reused"]
    src_row.payload = updated
    flag_modified(src_row, "payload")
    src_row.updated_at = ts
    db.commit()
    try:
        evaluate_and_apply_node_deadline_schedule(app, db, node.id)
    except Exception:
        pass
    return updated


def handle_workshop_command_finished(app, action_id: str) -> None:
    """Reactive background finalizer when any `workshop-*` AgentCommand completes, fails, or pauses."""
    from .deadline_scheduler import evaluate_and_apply_node_deadline_schedule, resolve_queue_routing
    from .stage_cache import record_stage_render_outcome

    with app.state.Session() as db:
        rows = db.scalars(select(Record).where(Record.kind == JOB_KIND).order_by(Record.updated_at.desc()).limit(200)).all()
        job_row = next((r for r in rows if str((r.payload or {}).get("action_id") or "") == action_id), None)
        if not job_row:
            return
        synced = sync_workshop_job(db, job_row)
        node_id = str(synced.get("node_id") or "")
        st = str(synced.get("status") or "")
        fps = synced.get("stage_fingerprints") if isinstance(synced.get("stage_fingerprints"), dict) else {}

        if st == "succeeded":
            if fps:
                record_stage_render_outcome(app.state.data_dir, fps, succeeded=True)
        elif st in ("failed", "expired"):
            if fps:
                record_stage_render_outcome(app.state.data_dir, fps, succeeded=False)
        elif st == "paused_preempted" and node_id:
            # Automatically re-enqueue preempted slow job back to slow lane with checkpoint resume
            node = db.get(ExecutorNode, node_id)
            if node and node.status != "revoked":
                plan = copy.deepcopy(synced.get("master_plan") or {})
                if plan and plan.get("steps"):
                    resume_action = f"workshop-{job_row.id}-p{uid()[:6]}"
                    routing = resolve_queue_routing(
                        node,
                        render_tier=str(synced.get("render_tier") or "final"),
                        primary_modality=str(synced.get("primary_modality") or "video"),
                        estimated_render_sec=synced.get("estimated_render_sec"),
                        publish_deadline_at=synced.get("publish_deadline_at"),
                    )
                    cmd = enqueue_agent_workshop_command(
                        app,
                        db,
                        node_id=node.id,
                        action_id=resume_action,
                        tool_name="skill_plan_run",
                        arguments={
                            "job_id": job_row.id,
                            "plan": plan,
                            "ensure_packs": list(synced.get("planned_packs") or []),
                            "resume_from_job_id": str(synced.get("resume_from_job_id") or job_row.id),
                            "queue_lane": routing["queue_lane"],
                            "estimated_render_sec": synced.get("estimated_render_sec"),
                        },
                        media_refs=list(synced.get("master_media_refs") or []),
                        lane=routing["effective_lane"],
                        priority=routing["priority"],
                    )
                    re_p = dict(synced)
                    re_p.update({
                        "action_id": resume_action,
                        "command_id": cmd.id,
                        "status": "queued",
                        "stage": "paused_preempted",
                        "detail": "已礼让紧急发布任务并保存分片断点，排队等待自动续跑",
                    })
                    job_row.payload = re_p
                    flag_modified(job_row, "payload")
                    job_row.updated_at = now()
                    db.commit()

        # Sync linked media_tree node and trigger WAITING_MEDIA publish activation / failure blocking
        tree_node_id = str(synced.get("tree_node_id") or "")
        if tree_node_id and st in ("succeeded", "failed", "cancelled", "expired"):
            try:
                from .media_tree import on_workshop_job_settled

                on_workshop_job_settled(app, db, job_id=job_row.id, tree_node_id=tree_node_id, job_payload=synced)
            except Exception:
                pass

        if node_id:
            try:
                evaluate_and_apply_node_deadline_schedule(app, db, node_id)
            except Exception:
                pass


def list_publish_targets(db, user: User) -> dict[str, Any]:
    """List publish platforms & any bound platform accounts for scheduled publishing."""
    from ..db import PlatformAccount

    accts_raw = db.scalars(select(PlatformAccount).order_by(PlatformAccount.updated_at.desc())).all()
    accounts: list[dict[str, Any]] = []
    for a in accts_raw:
        if user.role != "admin" and getattr(a, "owner_user_id", None) not in (None, user.id):
            continue
        accounts.append({
            "id": a.id,
            "platform": a.platform,
            "name": getattr(a, "account_name", None) or getattr(a, "nickname", None) or a.id,
            "status": getattr(a, "login_status", None) or getattr(a, "status", None) or "unknown",
        })
    return {
        "platforms": PUBLISH_PLATFORM_CATALOG,
        "accounts": accounts,
    }


def schedule_workshop_job_publish(
    db,
    user: User,
    *,
    job_id: str,
    platform: str,
    planned_at: str,
    title: str = "",
    caption: str = "",
    tags: list[str] | None = None,
    account_id: str = "",
    mode: str = "scheduled",
    content_type: str = "",
) -> dict[str, Any]:
    """Deprecated legacy stub — all publishing is strictly unified on the standalone publish_service (/api/schedules)."""
    raise HTTPException(
        410,
        "旧版内容创作独立排期入口已下线；全系统发布统一收口至正式发布服务（/api/schedules）",
    )


def list_workshop_scheduled_publishes(db, user: User, *, limit: int = 30) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(Record).where(Record.kind == WORKSHOP_SCHEDULE_KIND).order_by(Record.created_at.desc()).limit(limit)
    ).all()
    items = []
    for r in rows:
        if user.role != "admin" and r.owner_id != user.id:
            continue
        items.append(dict(r.payload or {}))
    return items


def cancel_workshop_scheduled_publish(db, user: User, schedule_id: str) -> dict[str, Any]:
    row = db.get(Record, schedule_id)
    if not row or row.kind != WORKSHOP_SCHEDULE_KIND:
        raise HTTPException(404, "定时发布计划不存在")
    if user.role != "admin" and row.owner_id != user.id:
        raise HTTPException(403, "无权取消此发布计划")
    p = dict(row.payload or {})
    p["status"] = "cancelled"
    p["updated_at"] = now()
    row.payload = p
    flag_modified(row, "payload")
    row.updated_at = p["updated_at"]
    db.commit()
    return p
