"""Admin-only FastAPI routes for Local Workshop (Stage 1)."""
from __future__ import annotations

from pathlib import Path
import json
import mimetypes
from typing import Any

from fastapi import Depends, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from ..db import AgentCommand, ExecutorNode, Record, User, now, uid
from ..security import admin_only
from .ai_escort import (
    MAX_AUTO_ESCORT_ROUNDS,
    ai_normalize_studio_skill,
    apply_safe_patch_to_copy,
    default_escort_state,
    diagnose_and_propose_repair,
)
from .demo_storage import (
    DEMO_COMPRESS_DEFAULTS,
    LocalDiskDemoStorage,
    S3CompatibleOssDemoStorage,
    compress_demo_image_bytes,
    compress_demo_video_bytes,
    extract_demo_video_cover_bytes,
    get_demo_storage,
    get_workshop_cos_client,
    register_platform_storage_manager,
)
from .demos import (
    backfill_missing_demo_covers,
    commit_presigned_demo,
    delete_skill_demo,
    ensure_default_demos,
    ensure_skill_demos_covers,
    get_skill_demos,
    resolve_demo_asset_path,
    set_default_demo,
    snapshot_job_as_demo,
    sync_demos_to_cos,
    upsert_manual_demo,
)
from .packs import (
    bootstrap_host_packs,
    ensure_pack_artifact,
    get_workshop_downloads_catalog,
    hydrate_catalog_from_cos,
    load_pack_catalog,
    sync_agent_installers_to_cos,
    sync_packs_to_cos,
)
from .render_profiles import DEMO_PROFILE_SPEC, PLATFORM_EXPORT_PRESETS, QUALITY_TIER_SETTINGS
from .skills import CARD_THEMES, PILOT_SKILLS, VIDEO_THEMES
from .style_tokens import (
    BRAND_COLOR_PRESETS,
    LAYOUT_ARCHETYPES,
    analyze_and_store_style_reference,
    derive_semantic_palette,
    resolve_style_reference_image,
)
from .service import (
    JOB_KIND,
    _resolve_model_config,
    cancel_workshop_scheduled_publish,
    create_hybrid_workshop_job,
    enqueue_agent_workshop_command,
    get_hydrated_revision_session,
    get_user_local_queue,
    hydrate_job_inputs,
    list_publish_targets,
    list_reusable_inputs,
    list_workshop_jobs,
    list_workshop_nodes,
    list_workshop_scheduled_publishes,
    refine_workshop_job,
    render_final_from_job,
    resolve_any_workshop_skill,
    retry_workshop_job,
    run_text_kb_enrich_job,
    schedule_workshop_job_publish,
    serialize_workshop_node,
    sync_workshop_job,
)
from .overlays import (
    delete_customer_skill,
    list_visible_customer_skills,
    resolve_effective_skill,
    rollback_customer_skill,
    save_revision_as_customer_skill,
)
from .studio import (
    LEGACY_SKILL_CATALOG,
    STUDIO_SKILL_KIND,
    import_legacy_skill_copy,
    import_uploaded_skill_copy,
    list_studio_skills,
    refactor_studio_skill,
    scan_copy_directory,
)
from .tool_landscape import (
    get_runtime_policy,
    get_tool_landscape_snapshot,
    sync_tool_cos_artifacts_from_catalog,
    update_runtime_policy,
    upsert_client_tool,
    upsert_skill_tool_demand,
    upsert_tool_cos_artifact,
)


class UpsertClientToolInput(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    domain: str | None = Field(default=None, max_length=64)
    pack_id: str | None = Field(default=None, max_length=64)
    size_mb_estimate: float | None = None
    supported_os: list[str] | None = None
    min_agent_version: str | None = Field(default=None, max_length=32)
    replaces_aliases: list[str] | None = None
    invocation_contract: str | None = Field(default=None, max_length=240)
    status: str | None = Field(default=None, max_length=32)
    notes: str | None = Field(default=None, max_length=1000)


class UpsertSkillToolDemandInput(BaseModel):
    skill_name: str | None = Field(default=None, max_length=120)
    source_path: str | None = Field(default=None, max_length=240)
    execution_mode: str | None = Field(default=None, max_length=32)
    modality: str | None = Field(default=None, max_length=32)
    required_tools: list[dict[str, Any]] | None = None
    optional_tools: list[dict[str, Any]] | None = None
    decision_record: dict[str, Any] | None = None
    notes: str | None = Field(default=None, max_length=1000)


class UpsertToolCosArtifactInput(BaseModel):
    tool_id: str | None = Field(default=None, max_length=64)
    pack_id: str | None = Field(default=None, max_length=64)
    pack_name: str | None = Field(default=None, max_length=120)
    expected_version: str | None = Field(default=None, max_length=32)
    version: str | None = Field(default=None, max_length=32)
    platform: str | None = Field(default=None, max_length=32)
    optional_only: bool | None = None
    storage_mode: str | None = Field(default=None, max_length=32)
    bucket: str | None = Field(default=None, max_length=128)
    region: str | None = Field(default=None, max_length=64)
    cos_object_key: str | None = Field(default=None, max_length=300)
    cos_url: str | None = Field(default=None, max_length=400)
    sha256: str | None = Field(default=None, max_length=128)
    size_bytes: int | None = None
    status: str | None = Field(default=None, max_length=32)
    source_mirror: str | None = Field(default=None, max_length=240)
    uploaded_at: str | None = Field(default=None, max_length=64)
    verified_at: str | None = Field(default=None, max_length=64)


class BootstrapPacksInput(BaseModel):
    force: bool = False
    platforms: list[str] | None = None
    include_cross_platform: bool = True
    include_browser_shell: bool = False


class InstallPackInput(BaseModel):
    pack_id: str = Field(min_length=1, max_length=64)
    version: str | None = Field(default=None, max_length=32)


class UninstallPackInput(BaseModel):
    pack_id: str = Field(min_length=1, max_length=64)
    version: str | None = Field(default=None, max_length=32)


class CreateWorkshopJobInput(BaseModel):
    skill_id: str = Field(min_length=1, max_length=80)
    node_id: str | None = Field(default=None, max_length=80)
    title: str = Field(default="", max_length=200)
    source_text: str = Field(default="", max_length=30000)
    media_ref_id: str | None = Field(default=None, max_length=160)
    local_file_path: str | None = Field(default=None, max_length=1000)
    pinned_knowledge_ids: list[str] = Field(default_factory=list)
    options: dict[str, Any] = Field(default_factory=dict)
    auto_install_packs: bool = True
    render_tier: str = Field(default="final", pattern="^(demo|final)$")
    initial_feedback: str = Field(default="", max_length=2000)
    ignore_cache: bool = False
    publish_deadline_at: str | None = None


class RetryWorkshopJobInput(BaseModel):
    ignore_cache: bool = False


class RenderFinalJobInput(BaseModel):
    platform_preset: str | None = Field(default=None, max_length=64)
    custom_width: int | None = Field(default=None, ge=240, le=3840)
    custom_height: int | None = Field(default=None, ge=180, le=3840)
    custom_fps: int | None = Field(default=None, ge=12, le=60)
    quality_tier: str = Field(default="standard", pattern="^(fast|standard|high)$")
    max_file_mb: float | None = Field(default=None, ge=0.2, le=1000.0)
    image_format: str | None = Field(default=None, pattern="^(png|jpeg|webp)$")
    node_id: str | None = Field(default=None, max_length=80)
    auto_install_packs: bool = True


class ImportLegacyInput(BaseModel):
    legacy_ids: list[str] = Field(default_factory=list)
    import_all: bool = False


class RefactorSkillInput(BaseModel):
    execution_mode: str | None = None
    compiler_kind: str | None = None
    required_packs: list[str] | None = None
    knowledge_policy: dict[str, Any] | None = None
    override_blockers: bool = False


class VerifySkillInput(BaseModel):
    node_id: str | None = None
    title: str = ""
    source_text: str = ""
    media_ref_id: str | None = None
    local_file_path: str | None = None
    options: dict[str, Any] = Field(default_factory=dict)
    auto_install_packs: bool = True
    ai_escort: bool = True
    max_auto_rounds: int = Field(default=3, ge=1, le=3)


class AiRepairSkillInput(BaseModel):
    node_id: str | None = None
    admin_hint: str = Field(default="", max_length=600)
    auto_install_packs: bool = True


class AiNormalizeSkillInput(BaseModel):
    admin_hint: str = Field(default="", max_length=600)


class UpdateSkillTagsInput(BaseModel):
    tags: dict[str, Any]
    knowledge_policy: dict[str, Any] | None = None


class PublishSkillInput(BaseModel):
    action: str = Field(default="publish", pattern="^(publish|disable)$")


class RefineJobInput(BaseModel):
    feedback_text: str = Field(min_length=1, max_length=2000)
    base_revision_no: int | None = None
    node_id: str | None = None


class SaveCustomerSkillInput(BaseModel):
    revision_no: int = Field(ge=0)
    name: str = Field(min_length=1, max_length=80)
    scope_type: str = Field(default="user", pattern="^(user|ip|team)$")
    scope_id: str = Field(default="", max_length=80)
    update_existing_id: str | None = Field(default=None, max_length=80)
    save_as_demo: bool = True
    demo_title: str = Field(default="", max_length=90)


class BootstrapDemosInput(BaseModel):
    force: bool = False


class PinJobAsDemoInput(BaseModel):
    job_id: str = Field(min_length=1, max_length=80)
    title: str = Field(default="", max_length=90)
    summary: str = Field(default="", max_length=240)
    replace_existing: bool = True


class PresignDemoUploadInput(BaseModel):
    filename: str = Field(min_length=1, max_length=120)
    content_type: str = Field(default="application/octet-stream", max_length=80)
    size_bytes: int = Field(ge=1, le=80 * 1024 * 1024)
    max_duration_sec: int | None = Field(default=30, ge=5, le=300)
    for_native_client: bool = False


class BatchRenderFinalInput(BaseModel):
    job_id: str = Field(min_length=1, max_length=80)
    platform_presets: list[str] = Field(min_length=1, max_length=8)
    quality_tier: str = Field(default="standard", pattern="^(fast|standard|high)$")
    node_id: str | None = Field(default=None, max_length=80)
    auto_install_packs: bool = True


class SchedulePublishInput(BaseModel):
    platform: str = Field(min_length=1, max_length=32)
    planned_at: str = Field(min_length=8, max_length=64)
    title: str = Field(default="", max_length=120)
    caption: str = Field(default="", max_length=3000)
    tags: list[str] = Field(default_factory=list)
    account_id: str = Field(default="", max_length=80)
    mode: str = Field(default="scheduled", pattern="^(scheduled|draft)$")
    content_type: str = Field(default="", max_length=32)


class SyncCosInput(BaseModel):
    force: bool = False


class CommitDemoUploadInput(BaseModel):
    title: str = Field(min_length=1, max_length=90)
    summary: str = Field(default="", max_length=240)
    input_title: str = Field(default="", max_length=160)
    input_text: str = Field(default="", max_length=3000)
    input_modality: str = Field(default="text", max_length=24)
    output_text: str = Field(default="", max_length=12000)
    uploaded_objects: list[dict[str, Any]] = Field(default_factory=list)
    cover_object: dict[str, Any] | None = None
    recommended_options: dict[str, Any] = Field(default_factory=dict)
    replace_existing: bool = False
    demo_id: str | None = Field(default=None, max_length=64)
    source_type: str = Field(default="manual_upload", max_length=32)


class PreviewPaletteInput(BaseModel):
    primary_color: str = Field(min_length=4, max_length=16)
    tone_mode: str = Field(default="auto", pattern="^(light|dark|auto)$")


class RollbackCustomerSkillInput(BaseModel):
    target_version: int | None = None


def _attach_demos_to_skill(skill: dict[str, Any], demos: list[dict[str, Any]], *, inherited: bool = False) -> dict[str, Any]:
    out = dict(skill)
    enriched = [({**d, "inherited_from_parent": True} if inherited else d) for d in demos]
    out["demos"] = enriched
    out["default_demo"] = next((d for d in enriched if d.get("is_default")), enriched[0] if enriched else None)
    return out


def _stream_file_with_range(path: Path, request: Request) -> Response:
    """Serve an authenticated image/video file with ETag 304 caching & HTTP Range 206 support."""
    st = path.stat()
    total = st.st_size
    etag = f'W/"{total:x}-{int(st.st_mtime_ns):x}"'
    mime, _ = mimetypes.guess_type(str(path))
    media_type = mime or "application/octet-stream"
    range_header = request.headers.get("range")
    base_headers = {
        "Accept-Ranges": "bytes",
        "Cache-Control": "private, max-age=86400",
        "ETag": etag,
    }

    if not range_header and request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=base_headers)

    if not range_header:
        def _iter_full():
            with path.open("rb") as fp:
                while True:
                    chunk = fp.read(256 * 1024)
                    if not chunk:
                        break
                    yield chunk

        return StreamingResponse(
            _iter_full(),
            status_code=200,
            media_type=media_type,
            headers={**base_headers, "Content-Length": str(total)},
        )

    raw = range_header.strip().lower()
    if not raw.startswith("bytes="):
        raise HTTPException(416, "不支持的 Range 格式")
    spec = raw[6:].split(",", 1)[0].strip()
    if "-" not in spec:
        raise HTTPException(416, "无效的 Range 范围")
    start_s, end_s = spec.split("-", 1)
    try:
        if start_s == "":
            suffix = int(end_s)
            if suffix <= 0:
                raise ValueError("invalid suffix")
            start = max(0, total - suffix)
            end = total - 1
        else:
            start = int(start_s)
            end = int(end_s) if end_s else total - 1
    except ValueError as exc:
        raise HTTPException(416, "Range 数值非法") from exc

    if start < 0 or start >= total or end < start:
        return Response(
            status_code=416,
            headers={"Content-Range": f"bytes */{total}", "Accept-Ranges": "bytes"},
        )
    end = min(end, total - 1)
    length = end - start + 1

    def _iter_range():
        with path.open("rb") as fp:
            fp.seek(start)
            remaining = length
            while remaining > 0:
                chunk = fp.read(min(256 * 1024, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    return StreamingResponse(
        _iter_range(),
        status_code=206,
        media_type=media_type,
        headers={
            **base_headers,
            "Content-Range": f"bytes {start}-{end}/{total}",
            "Content-Length": str(length),
        },
    )


def register_local_workshop(app, get_db, current, audit):
    register_platform_storage_manager(getattr(app.state, "storage", None))
    def require_admin(user: User = Depends(current)) -> User:
        admin_only(user)
        return user

    def _ensure_job_access(db, user: User, job_id: str) -> Record:
        row = db.get(Record, job_id)
        if not row or row.kind != JOB_KIND:
            raise HTTPException(404, "创作任务不存在")
        if user.role != "admin" and row.owner_id != user.id:
            raise HTTPException(403, "无权访问他人创作任务")
        return row

    def _ensure_node_access(db, user: User, node_id: str | None) -> None:
        if not node_id or user.role == "admin":
            return
        node = db.get(ExecutorNode, node_id)
        if not node or node.status == "revoked":
            raise HTTPException(404, "执行节点不存在或已吊销")
        if node.owner_user_id and node.owner_user_id != user.id:
            raise HTTPException(403, "无权使用他人的本机执行节点")

    def _ensure_cskill_owner(db, user: User, cskill_id: str) -> Record:
        row = db.get(Record, cskill_id)
        if not row or row.kind != "workshop_customer_skills":
            raise HTTPException(404, "常用模板不存在")
        if user.role != "admin" and row.owner_id != user.id:
            raise HTTPException(403, "仅可修改或删除本人保存的常用模板")
        return row

    @app.get("/api/admin/local-workshop/overview")
    def workshop_overview(user: User = Depends(current), db=Depends(get_db)):
        nodes = list_workshop_nodes(db, user=user)
        jobs = list_workshop_jobs(db, limit=15, user=user)
        published_studio = list_studio_skills(db, only_published=True)
        platform_raw = [*PILOT_SKILLS, *published_studio]
        demo_map = ensure_default_demos(app.state.data_dir, db, user.id, platform_raw)
        platform_skills = [_attach_demos_to_skill(s, demo_map.get(s["id"], [])) for s in platform_raw]

        raw_customer_skills = list_visible_customer_skills(db, user, resolve_any_workshop_skill)
        customer_skills: list[dict[str, Any]] = []
        for cs in raw_customer_skills:
            own_demos = ensure_skill_demos_covers(app.state.data_dir, db, user.id, cs["id"])
            if own_demos:
                customer_skills.append(_attach_demos_to_skill(cs, own_demos, inherited=False))
            else:
                parent_demos = demo_map.get(cs.get("parent_skill_id") or "") or ensure_skill_demos_covers(
                    app.state.data_dir, db, user.id, str(cs.get("parent_skill_id") or "")
                )
                customer_skills.append(_attach_demos_to_skill(cs, parent_demos, inherited=True))

        storage_inst = get_demo_storage(app.state.data_dir)
        is_adm = user.role == "admin"
        pack_cat: dict[str, Any] = {}
        if is_adm:
            pack_cat = load_pack_catalog(app.state.data_dir)
            if not any((p or {}).get("ready") for p in (pack_cat.get("packs") or {}).values()):
                pack_cat = hydrate_catalog_from_cos(app.state.data_dir)
        return {
            "nodes": nodes,
            "pack_catalog": pack_cat,
            "downloads_catalog": get_workshop_downloads_catalog(app.state.data_dir) if is_adm else {},
            "cos_status": storage_inst.describe() if is_adm else {"storage_mode": storage_inst.storage_mode},
            "skills": platform_skills,
            "customer_skills": customer_skills,
            "themes": {
                "card": list(CARD_THEMES.values()),
                "video": list(VIDEO_THEMES.values()),
            },
            "brand_color_presets": BRAND_COLOR_PRESETS,
            "layout_archetypes": [{"id": k, "label": v} for k, v in LAYOUT_ARCHETYPES.items()],
            "demo_standard": DEMO_PROFILE_SPEC,
            "demo_storage_mode": storage_inst.storage_mode,
            "demo_compress_defaults": DEMO_COMPRESS_DEFAULTS,
            "platform_export_presets": PLATFORM_EXPORT_PRESETS,
            "quality_tiers": [{"id": k, "label": v["label"]} for k, v in QUALITY_TIER_SETTINGS.items()],
            "recent_jobs": jobs,
        }

    @app.get("/api/admin/local-workshop/render-presets")
    def workshop_render_presets(user: User = Depends(current)):
        return {
            "demo_standard": DEMO_PROFILE_SPEC,
            "demo_storage_mode": get_demo_storage(app.state.data_dir).storage_mode,
            "demo_compress_defaults": DEMO_COMPRESS_DEFAULTS,
            "platform_export_presets": PLATFORM_EXPORT_PRESETS,
            "quality_tiers": [{"id": k, "label": v["label"]} for k, v in QUALITY_TIER_SETTINGS.items()],
        }

    # ---------- Semantic Brand Color Palette & Reference Image Visual Analyzer ----------

    @app.post("/api/admin/local-workshop/palette/preview")
    def workshop_preview_palette(data: PreviewPaletteInput, user: User = Depends(current)):
        return {"palette": derive_semantic_palette(data.primary_color, data.tone_mode)}

    @app.post("/api/admin/local-workshop/style-reference/analyze")
    async def workshop_analyze_style_reference(
        file: UploadFile = File(...),
        use_vlm: str = Form(default="true"),
        user: User = Depends(current),
        db=Depends(get_db),
    ):
        raw = await file.read()
        model_cfg = _resolve_model_config(db, prefer_vision=True) if str(use_vlm).lower() in ("1", "true", "yes") else None
        profile = analyze_and_store_style_reference(
            app.state.data_dir,
            raw,
            file.filename or "reference.jpg",
            app=app,
            model_cfg=model_cfg,
        )
        audit(db, user, "workshop.style_ref.analyze", f"{profile['ref_id']}:{profile['primary_color']}")
        db.commit()
        return profile

    @app.get("/api/admin/local-workshop/style-reference/{ref_id}")
    def workshop_get_style_reference_image(
        ref_id: str,
        request: Request,
        user: User = Depends(current),
    ):
        path = resolve_style_reference_image(app.state.data_dir, ref_id)
        return _stream_file_with_range(path, request)

    # ---------- Fixed Skill Demo Assets & Authenticated Range Streaming ----------

    @app.post("/api/admin/local-workshop/demos/bootstrap")
    def workshop_bootstrap_demos(data: BootstrapDemosInput, user: User = Depends(require_admin), db=Depends(get_db)):
        studio_skills = list_studio_skills(db, only_published=False)
        all_targets = [*PILOT_SKILLS, *studio_skills]
        bf_before = backfill_missing_demo_covers(app.state.data_dir, db, allow_remote_cos_fetch=True)
        demo_map = ensure_default_demos(app.state.data_dir, db, user.id, all_targets, force=bool(data.force))
        bf_after = backfill_missing_demo_covers(app.state.data_dir, db, allow_remote_cos_fetch=True)
        covers_backfilled = bf_before["updated_demos"] + bf_after["updated_demos"]
        audit(db, user, "workshop.demos.bootstrap", f"skills={len(demo_map)}:force={data.force}:covers={covers_backfilled}")
        db.commit()
        return {
            "ok": True,
            "skill_count": len(demo_map),
            "demo_count": sum(len(v) for v in demo_map.values()),
            "covers_backfilled": covers_backfilled,
            "demos_by_skill": demo_map,
        }

    @app.get("/api/admin/local-workshop/demos/{skill_id}")
    def workshop_list_skill_demos(skill_id: str, user: User = Depends(current), db=Depends(get_db)):
        return {"skill_id": skill_id, "demos": get_skill_demos(db, skill_id, data_dir=app.state.data_dir)}

    @app.get("/api/admin/local-workshop/demos/{skill_id}/assets/{filename}")
    def workshop_stream_demo_asset(
        skill_id: str,
        filename: str,
        request: Request,
        user: User = Depends(current),
    ):
        cos = get_workshop_cos_client(app.state.data_dir)
        if cos is not None:
            obj_key = cos.make_object_key(skill_id, filename)
            if cos.head_object(obj_key):
                return RedirectResponse(url=cos.presign_get_url(obj_key, expires_in=3600), status_code=302)
        asset_path = resolve_demo_asset_path(app.state.data_dir, skill_id, filename)
        return _stream_file_with_range(asset_path, request)

    @app.post("/api/admin/local-workshop/demos/{skill_id}/presign-upload")
    def workshop_presign_demo_upload(
        skill_id: str,
        data: PresignDemoUploadInput,
        user: User = Depends(require_admin),
    ):
        """Unified upload entry: native clients get length-locked COS PUT; browsers get COS PUT (when CORS on) or server-proxy-to-COS."""
        storage = get_demo_storage(app.state.data_dir)
        return storage.issue_presigned_upload(
            skill_id=skill_id,
            filename=data.filename,
            content_type=data.content_type,
            size_bytes=data.size_bytes,
            user_id=user.id,
            max_duration_sec=data.max_duration_sec,
            for_native_client=bool(data.for_native_client),
        )

    @app.put("/api/admin/local-workshop/demos/direct-upload/{upload_token}")
    async def workshop_direct_upload_demo_to_server(
        upload_token: str,
        request: Request,
        user: User = Depends(require_admin),
    ):
        """Server-hosted target for presigned PUT: compresses images->WebP & videos->360p MP4, then writes to local disk or Tencent COS."""
        storage = get_demo_storage(app.state.data_dir)
        if getattr(storage, "storage_mode", "") == "oss" and getattr(storage, "browser_direct_upload", False):
            raise HTTPException(409, "当前已开启浏览器直传 COS，请直接 PUT 到预签名 COS 地址")
        claims = storage.verify_upload_token(upload_token)
        raw = await request.body()
        if not raw:
            raise HTTPException(422, "上传文件为空")
        if len(raw) > 80 * 1024 * 1024:
            raise HTTPException(413, "上传文件超过单文件 80 MB 限制")
        orig_name = str(claims.get("fn") or "demo.bin")
        ext = Path(orig_name).suffix.lower()
        ct = str(claims.get("ct") or "").lower()
        is_video = ext in (".mp4", ".webm", ".mov") or ct.startswith("video/")
        if is_video:
            comp = compress_demo_video_bytes(
                raw,
                orig_name,
                max_duration_sec=claims.get("max_dur"),
            )
            mod = "video"
        else:
            comp = compress_demo_image_bytes(raw, orig_name)
            mod = "image"
        final_name = f"u-{uid()[:10]}{comp['ext']}"
        stored = storage.put_bytes(str(claims["raw_sid"]), final_name, comp["bytes"], content_type=comp["mime_type"])
        extracted_cover: dict[str, Any] | None = None
        if is_video:
            cov_comp = extract_demo_video_cover_bytes(comp["bytes"], final_name)
            if cov_comp is not None:
                cov_name = f"{Path(final_name).stem}-cover{cov_comp['ext']}"
                cov_stored = storage.put_bytes(
                    str(claims["raw_sid"]),
                    cov_name,
                    cov_comp["bytes"],
                    content_type=cov_comp["mime_type"],
                )
                extracted_cover = {
                    "modality": "image",
                    "filename": cov_stored["filename"],
                    "object_key": cov_stored["object_key"],
                    "storage_mode": cov_stored["storage_mode"],
                    "asset_url": cov_stored["asset_url"],
                    "mime_type": cov_comp["mime_type"],
                    "width": cov_comp.get("width"),
                    "height": cov_comp.get("height"),
                    "size_bytes": cov_comp["size_bytes"],
                    "source": "auto_video_frame",
                }
        resp_body: dict[str, Any] = {
            "ok": True,
            "modality": mod,
            "title": Path(orig_name).stem[:60],
            "filename": stored["filename"],
            "object_key": stored["object_key"],
            "storage_mode": stored["storage_mode"],
            "asset_url": stored["asset_url"],
            "mime_type": comp["mime_type"],
            "width": comp.get("width"),
            "height": comp.get("height"),
            "duration_sec": comp.get("duration_sec"),
            "size_bytes": comp["size_bytes"],
            "original_size_bytes": comp["original_size_bytes"],
            "saved_percent": comp["saved_percent"],
            "clipped_from_sec": comp.get("clipped_from_sec"),
        }
        if extracted_cover is not None:
            resp_body["cover"] = extracted_cover
            resp_body["poster_url"] = extracted_cover["asset_url"]
        return resp_body

    @app.post("/api/admin/local-workshop/demos/{skill_id}/commit-upload")
    def workshop_commit_demo_upload(
        skill_id: str,
        data: CommitDemoUploadInput,
        user: User = Depends(require_admin),
        db=Depends(get_db),
    ):
        demo = commit_presigned_demo(
            app.state.data_dir,
            db,
            user.id,
            skill_id=skill_id,
            title=data.title,
            summary=data.summary,
            input_title=data.input_title,
            input_text=data.input_text,
            input_modality=data.input_modality,
            output_text=data.output_text,
            uploaded_objects=data.uploaded_objects,
            cover_object=data.cover_object,
            recommended_options=data.recommended_options,
            replace_existing=data.replace_existing,
            demo_id=data.demo_id,
            source_type=data.source_type,
        )
        audit(db, user, "workshop.demos.commit_upload", f"{skill_id}:{demo['demo_id']}")
        db.commit()
        return {"ok": True, "demo": demo, "demos": get_skill_demos(db, skill_id)}

    @app.post("/api/admin/local-workshop/demos/{skill_id}/from-job")
    def workshop_pin_job_as_demo(
        skill_id: str,
        data: PinJobAsDemoInput,
        user: User = Depends(require_admin),
        db=Depends(get_db),
    ):
        job_row = db.get(Record, data.job_id)
        if not job_row or job_row.kind != JOB_KIND:
            raise HTTPException(404, "指定的任务不存在")
        job_payload = sync_workshop_job(db, job_row)
        if job_payload.get("status") != "succeeded":
            raise HTTPException(409, "仅可将已成功完成的任务结果设为固定 Demo")
        # Try to enrich input_sample from linked revision session or studio skill verify inputs
        in_sample: dict[str, Any] = {"title": job_payload.get("title") or ""}
        sess_id = str(job_payload.get("revision_session_id") or "")
        if sess_id:
            sess_row = db.get(Record, sess_id)
            if sess_row and isinstance(sess_row.payload, dict):
                bi = sess_row.payload.get("base_inputs") or {}
                in_sample.update({
                    "title": bi.get("title") or in_sample["title"],
                    "source_text": bi.get("source_text") or "",
                    "media_ref_id": bi.get("media_ref_id") or "",
                    "local_file_path": bi.get("local_file_path") or "",
                })
        st_row = db.get(Record, skill_id)
        if st_row and st_row.kind == STUDIO_SKILL_KIND and isinstance(st_row.payload, dict):
            vi = st_row.payload.get("last_verify_inputs") or {}
            if vi and not in_sample.get("source_text"):
                in_sample.update(vi)
        demo = snapshot_job_as_demo(
            app.state.data_dir,
            db,
            user.id,
            skill_id=skill_id,
            job_payload=job_payload,
            input_sample=in_sample,
            title=data.title,
            summary=data.summary,
            source_type="studio_verify",
            replace_existing=data.replace_existing,
        )
        if not demo:
            raise HTTPException(422, "该任务没有可用于生成固定 Demo 的产物")
        audit(db, user, "workshop.demos.pin_from_job", f"{skill_id}:{data.job_id}")
        db.commit()
        return {"ok": True, "demo": demo, "demos": get_skill_demos(db, skill_id)}

    @app.post("/api/admin/local-workshop/demos/{skill_id}/upload")
    async def workshop_upload_manual_demo(
        skill_id: str,
        title: str = Form(...),
        summary: str = Form(default=""),
        input_title: str = Form(default=""),
        input_text: str = Form(default=""),
        input_modality: str = Form(default="text"),
        output_text: str = Form(default=""),
        recommended_options_json: str = Form(default="{}"),
        replace_existing: str = Form(default="false"),
        demo_id: str = Form(default=""),
        source_type: str = Form(default="manual_upload"),
        files: list[UploadFile] = File(default=[]),
        cover_file: UploadFile | None = File(default=None),
        user: User = Depends(require_admin),
        db=Depends(get_db),
    ):
        uploaded: list[tuple[str, bytes, str]] = []
        for f in files or []:
            raw = await f.read()
            if raw:
                uploaded.append((f.filename or "demo.png", raw, f.content_type or ""))
        cover_tuple: tuple[str, bytes, str] | None = None
        if cover_file is not None:
            cov_raw = await cover_file.read()
            if cov_raw:
                cover_tuple = (cover_file.filename or "cover.png", cov_raw, cover_file.content_type or "")
        try:
            rec_opts = json.loads(recommended_options_json or "{}")
            if not isinstance(rec_opts, dict):
                rec_opts = {}
        except json.JSONDecodeError:
            rec_opts = {}
        demo = upsert_manual_demo(
            app.state.data_dir,
            db,
            user.id,
            skill_id=skill_id,
            title=title,
            summary=summary,
            input_title=input_title,
            input_text=input_text,
            input_modality=input_modality,
            output_text=output_text,
            uploaded_files=uploaded,
            cover_file=cover_tuple,
            recommended_options=rec_opts,
            replace_existing=str(replace_existing).lower() in ("1", "true", "yes"),
            demo_id=demo_id.strip() or None,
            source_type=source_type.strip() or "manual_upload",
        )
        audit(db, user, "workshop.demos.upload", f"{skill_id}:{demo['demo_id']}")
        db.commit()
        return {"ok": True, "demo": demo, "demos": get_skill_demos(db, skill_id)}

    @app.post("/api/admin/local-workshop/demos/{skill_id}/{demo_id}/default")
    def workshop_set_default_demo(
        skill_id: str,
        demo_id: str,
        user: User = Depends(require_admin),
        db=Depends(get_db),
    ):
        demos = set_default_demo(db, user.id, skill_id, demo_id)
        return {"ok": True, "demos": demos}

    @app.delete("/api/admin/local-workshop/demos/{skill_id}/{demo_id}")
    def workshop_delete_demo(
        skill_id: str,
        demo_id: str,
        user: User = Depends(require_admin),
        db=Depends(get_db),
    ):
        demos = delete_skill_demo(app.state.data_dir, db, user.id, skill_id, demo_id)
        audit(db, user, "workshop.demos.delete", f"{skill_id}:{demo_id}")
        db.commit()
        return {"ok": True, "demos": demos}

    # ---------- COS Direct Downloads (New Admin Menu Only; Zero Impact on Legacy Agent Download) ----------

    @app.get("/api/admin/local-workshop/downloads/catalog")
    def workshop_downloads_catalog(user: User = Depends(require_admin)):
        return get_workshop_downloads_catalog(app.state.data_dir)

    @app.post("/api/admin/local-workshop/downloads/sync-cos")
    def workshop_sync_all_to_cos(data: SyncCosInput, user: User = Depends(require_admin), db=Depends(get_db)):
        packs_res = sync_packs_to_cos(app.state.data_dir, force=bool(data.force))
        agents_res = sync_agent_installers_to_cos(app.state.data_dir, force=bool(data.force))
        demos_res = sync_demos_to_cos(app.state.data_dir, db)
        audit(db, user, "workshop.cos.sync", f"packs={len(packs_res.get('uploaded') or [])}:agents={len(agents_res.get('uploaded') or [])}:demos={demos_res.get('uploaded', 0)}")
        db.commit()
        return {
            "ok": True,
            "packs": packs_res,
            "installers": agents_res,
            "demos": demos_res,
            "catalog": get_workshop_downloads_catalog(app.state.data_dir),
        }

    @app.get("/api/admin/local-workshop/downloads/agent")
    def workshop_download_agent_installer(
        os: str = "macos_arm64",
        request: Request = None,
        user: User = Depends(current),
    ):
        """New-menu-only fused Agent installer download: 302 redirects straight to COS Presigned GET when synced."""
        cat = get_workshop_downloads_catalog(app.state.data_dir)
        info = (cat.get("installers") or {}).get(os)
        if not info or not info.get("available"):
            raise HTTPException(404, f"当前未找到 {os} 客户端安装包")
        if info.get("storage_mode") == "oss" and info.get("direct_cos_url"):
            return RedirectResponse(
                url=str(info["direct_cos_url"]),
                status_code=302,
                headers={
                    "X-Storage-Mode": "oss",
                    "X-Installer-Sha256": str(info.get("sha256") or ""),
                    "Cache-Control": "no-store",
                },
            )
        from .packs import _find_workshop_agent_installer_file

        local_f = _find_workshop_agent_installer_file(app.state.data_dir, os)
        if not local_f or not local_f.is_file():
            raise HTTPException(404, f"本机安装包文件缺失: {os}")
        return _stream_file_with_range(local_f, request)

    # ---------- Async Local Queue, Batch Multi-Platform Render & One-Click Scheduled Publish ----------

    @app.post("/api/admin/local-workshop/jobs/{job_id}/retry")
    def workshop_retry_job(
        job_id: str,
        data: RetryWorkshopJobInput = RetryWorkshopJobInput(),
        user: User = Depends(current),
        db=Depends(get_db),
    ):
        _ensure_job_access(db, user, job_id)
        job = retry_workshop_job(app, db, user, job_id=job_id, ignore_cache=bool(data.ignore_cache))
        audit(db, user, "workshop.job.retry", f"{job_id}:ignore_cache={data.ignore_cache}")
        db.commit()
        return job

    @app.post("/api/admin/local-workshop/nodes/{node_id}/evaluate-deadlines")
    def workshop_evaluate_node_deadlines(
        node_id: str,
        user: User = Depends(current),
        db=Depends(get_db),
    ):
        _ensure_node_access(db, user, node_id)
        from .deadline_scheduler import evaluate_and_apply_node_deadline_schedule

        return evaluate_and_apply_node_deadline_schedule(app, db, node_id)

    @app.get("/api/admin/local-workshop/queue")
    def workshop_local_queue(node_id: str = "", limit: int = 50, user: User = Depends(current), db=Depends(get_db)):
        return get_user_local_queue(db, user, node_id=node_id.strip() or None, limit=limit)

    @app.post("/api/admin/local-workshop/jobs/batch-render-final")
    def workshop_batch_render_final(data: BatchRenderFinalInput, user: User = Depends(current), db=Depends(get_db)):
        _ensure_job_access(db, user, data.job_id)
        _ensure_node_access(db, user, data.node_id)
        created: list[dict[str, Any]] = []
        for preset_id in data.platform_presets:
            job = render_final_from_job(
                app,
                db,
                user,
                job_id=data.job_id,
                platform_preset=preset_id,
                quality_tier=data.quality_tier,
                node_id=data.node_id,
                auto_install_packs=data.auto_install_packs,
            )
            created.append(job)
        audit(db, user, "workshop.job.batch_render_final", f"{data.job_id}:{','.join(data.platform_presets)}")
        db.commit()
        return {"ok": True, "count": len(created), "jobs": created}

    @app.get("/api/admin/local-workshop/publish-targets")
    def workshop_publish_targets(user: User = Depends(current), db=Depends(get_db)):
        return list_publish_targets(db, user)

    @app.post("/api/admin/local-workshop/jobs/{job_id}/schedule-publish")
    def workshop_schedule_publish(
        job_id: str,
        data: SchedulePublishInput,
        user: User = Depends(current),
        db=Depends(get_db),
    ):
        _ensure_job_access(db, user, job_id)
        res = schedule_workshop_job_publish(
            db,
            user,
            job_id=job_id,
            platform=data.platform,
            planned_at=data.planned_at,
            title=data.title,
            caption=data.caption,
            tags=data.tags,
            account_id=data.account_id,
            mode=data.mode,
            content_type=data.content_type,
        )
        audit(db, user, "workshop.publish.schedule", f"{res['schedule_id']}:{data.platform}@{data.planned_at}")
        db.commit()
        return res

    @app.get("/api/admin/local-workshop/scheduled-publishes")
    def workshop_list_scheduled_publishes(user: User = Depends(current), db=Depends(get_db)):
        return {"items": list_workshop_scheduled_publishes(db, user)}

    @app.post("/api/admin/local-workshop/scheduled-publishes/{sched_id}/cancel")
    def workshop_cancel_scheduled_publish(sched_id: str, user: User = Depends(current), db=Depends(get_db)):
        res = cancel_workshop_scheduled_publish(db, user, sched_id)
        audit(db, user, "workshop.publish.cancel", sched_id)
        db.commit()
        return res

    @app.get("/api/admin/local-workshop/inputs")
    def workshop_inputs(user: User = Depends(current), db=Depends(get_db)):
        return list_reusable_inputs(db, user)

    @app.post("/api/admin/local-workshop/packs/bootstrap")
    def workshop_bootstrap_packs(data: BootstrapPacksInput, user: User = Depends(require_admin), db=Depends(get_db)):
        res = bootstrap_host_packs(
            app.state.data_dir,
            force=bool(data.force),
            target_platforms=data.platforms,
            include_cross_platform=bool(data.include_cross_platform),
            include_browser_shell=bool(data.include_browser_shell),
        )
        audit(db, user, "workshop.packs.bootstrap", f"plugin-packs:built={len(res.get('built') or [])}")
        db.commit()
        return res

    @app.post("/api/admin/local-workshop/nodes/{node_id}/packs/install")
    def workshop_install_pack(node_id: str, data: InstallPackInput, user: User = Depends(require_admin), db=Depends(get_db)):
        node = db.get(ExecutorNode, node_id)
        if not node or node.status == "revoked":
            raise HTTPException(404, "执行节点不存在或已吊销")
        node_info = serialize_workshop_node(node)
        if not node_info["reachable"]:
            raise HTTPException(409, "目标执行节点当前离线")
        catalog = load_pack_catalog(app.state.data_dir)
        pack = (catalog.get("packs") or {}).get(data.pack_id)
        if not pack:
            raise HTTPException(404, f"未知插件包: {data.pack_id}")
        plat_key = node_info["platform_key"] or catalog.get("host_platform") or ""
        artifacts = pack.get("artifacts") or {}
        art = artifacts.get(plat_key) or artifacts.get("noarch")
        if not art:
            art = ensure_pack_artifact(app.state.data_dir, data.pack_id, plat_key)
        if not art:
            raise HTTPException(409, f"服务端尚无适配 {plat_key} 的 {data.pack_id}，请先点击「准备服务端插件包」")
        action_id = f"ws-pack-{uid()[:12]}"
        cmd = enqueue_agent_workshop_command(
            app,
            db,
            node_id=node.id,
            action_id=action_id,
            tool_name="plugin_install",
            arguments={
                "pack_id": data.pack_id,
                "version": data.version or art["version"],
                "platform_key": art.get("platform") or plat_key or "noarch",
                "sha256": art["sha256"],
                "size_bytes": art["size_bytes"],
                "download_path": art["download_path"],
            },
        )
        audit(db, user, "workshop.packs.install", f"{node.id}:{data.pack_id}@{art['version']}")
        db.commit()
        return {"ok": True, "action_id": action_id, "command_id": cmd.id, "pack": art}

    @app.post("/api/admin/local-workshop/nodes/{node_id}/packs/uninstall")
    def workshop_uninstall_pack(node_id: str, data: UninstallPackInput, user: User = Depends(require_admin), db=Depends(get_db)):
        node = db.get(ExecutorNode, node_id)
        if not node or node.status == "revoked":
            raise HTTPException(404, "执行节点不存在或已吊销")
        action_id = f"ws-pack-rm-{uid()[:12]}"
        cmd = enqueue_agent_workshop_command(
            app,
            db,
            node_id=node.id,
            action_id=action_id,
            tool_name="plugin_uninstall",
            arguments={"pack_id": data.pack_id, "version": data.version or ""},
        )
        return {"ok": True, "action_id": action_id, "command_id": cmd.id}

    @app.post("/api/admin/local-workshop/nodes/{node_id}/packs/prune")
    def workshop_prune_cache(node_id: str, user: User = Depends(require_admin), db=Depends(get_db)):
        node = db.get(ExecutorNode, node_id)
        if not node or node.status == "revoked":
            raise HTTPException(404, "执行节点不存在或已吊销")
        action_id = f"ws-prune-{uid()[:12]}"
        cmd = enqueue_agent_workshop_command(
            app,
            db,
            node_id=node.id,
            action_id=action_id,
            tool_name="plugin_prune_cache",
            arguments={"max_scratch_age_days": 7},
        )
        return {"ok": True, "action_id": action_id, "command_id": cmd.id}

    @app.post("/api/admin/local-workshop/jobs")
    def workshop_create_job(data: CreateWorkshopJobInput, user: User = Depends(current), db=Depends(get_db)):
        skill, _, cust_overlay = resolve_effective_skill(db, data.skill_id, resolve_any_workshop_skill)
        if skill.get("execution_mode") == "cloud_only":
            job = run_text_kb_enrich_job(
                app,
                db,
                user,
                title=data.title,
                source_text=data.source_text,
                pinned_knowledge_ids=data.pinned_knowledge_ids,
                options=data.options,
                skill_override=skill if data.skill_id != "workshop-text-kb-enrich" else None,
                overlay=cust_overlay,
                initial_feedback=data.initial_feedback,
            )
            audit(db, user, "workshop.job.create", f"{job['job_id']}:{data.skill_id}")
            db.commit()
            return job
        if not data.node_id:
            raise HTTPException(422, "端云协同模板需要选择一个在线的本机执行节点")
        _ensure_node_access(db, user, data.node_id)
        job = create_hybrid_workshop_job(
            app,
            db,
            user,
            skill_id=data.skill_id,
            node_id=data.node_id,
            title=data.title,
            source_text=data.source_text,
            media_ref_id=data.media_ref_id,
            local_file_path=data.local_file_path,
            options=data.options,
            auto_install_packs=data.auto_install_packs,
            skill_override=skill,
            overlay=cust_overlay,
            render_tier=data.render_tier,
            initial_feedback=data.initial_feedback,
            ignore_cache=bool(data.ignore_cache),
            publish_deadline_at=data.publish_deadline_at,
        )
        audit(db, user, "workshop.job.create", f"{job['job_id']}:{data.skill_id}@{data.node_id}:{data.render_tier}")
        db.commit()
        return job

    @app.post("/api/admin/local-workshop/jobs/{job_id}/render-final")
    def workshop_render_final_job(
        job_id: str,
        data: RenderFinalJobInput,
        user: User = Depends(current),
        db=Depends(get_db),
    ):
        _ensure_job_access(db, user, job_id)
        _ensure_node_access(db, user, data.node_id)
        final_job = render_final_from_job(
            app,
            db,
            user,
            job_id=job_id,
            platform_preset=data.platform_preset,
            custom_width=data.custom_width,
            custom_height=data.custom_height,
            custom_fps=data.custom_fps,
            quality_tier=data.quality_tier,
            max_file_mb=data.max_file_mb,
            image_format=data.image_format,
            node_id=data.node_id,
            auto_install_packs=data.auto_install_packs,
        )
        audit(db, user, "workshop.job.render_final", f"{job_id}->{final_job['job_id']}:{data.platform_preset or 'custom'}")
        db.commit()
        return final_job

    @app.post("/api/admin/local-workshop/jobs/{job_id}/refine")
    def workshop_refine_job(job_id: str, data: RefineJobInput, user: User = Depends(current), db=Depends(get_db)):
        _ensure_job_access(db, user, job_id)
        _ensure_node_access(db, user, data.node_id)
        res = refine_workshop_job(
            app,
            db,
            user,
            job_id=job_id,
            feedback_text=data.feedback_text,
            base_revision_no=data.base_revision_no,
            node_id=data.node_id,
        )
        audit(db, user, "workshop.job.refine", f"{job_id}->{res['job']['job_id']}")
        db.commit()
        return res

    @app.get("/api/admin/local-workshop/jobs/{job_id}/revisions")
    def workshop_get_job_revisions(job_id: str, user: User = Depends(current), db=Depends(get_db)):
        _ensure_job_access(db, user, job_id)
        return {"revision_session": get_hydrated_revision_session(db, job_id)}

    @app.post("/api/admin/local-workshop/revisions/{session_id}/save-customer-skill")
    def workshop_save_customer_skill(
        session_id: str,
        data: SaveCustomerSkillInput,
        user: User = Depends(current),
        db=Depends(get_db),
    ):
        sess_row_check = db.get(Record, session_id)
        if not sess_row_check:
            raise HTTPException(404, "修改会话不存在")
        if user.role != "admin" and sess_row_check.owner_id != user.id:
            raise HTTPException(403, "无权保存他人的修改记录为常用模板")
        effective_scope = data.scope_type if user.role == "admin" else "user"
        saved = save_revision_as_customer_skill(
            db,
            user,
            session_id=session_id,
            revision_no=data.revision_no,
            name=data.name,
            scope_type=effective_scope,
            scope_id=data.scope_id if user.role == "admin" else user.id,
            update_existing_id=data.update_existing_id,
        )
        pinned_demo = None
        if data.save_as_demo:
            sess_row = db.get(Record, session_id)
            sp = dict(sess_row.payload or {}) if sess_row else {}
            revs = list(sp.get("revisions") or [])
            chosen = next((r for r in revs if int(r.get("revision_no", -1)) == int(data.revision_no)), None)
            if chosen and chosen.get("job_id"):
                j_row = db.get(Record, str(chosen["job_id"]))
                if j_row and j_row.kind == JOB_KIND:
                    j_payload = sync_workshop_job(db, j_row)
                    pinned_demo = snapshot_job_as_demo(
                        app.state.data_dir,
                        db,
                        user.id,
                        skill_id=saved["id"],
                        job_payload=j_payload,
                        input_sample=dict(sp.get("base_inputs") or {}),
                        title=data.demo_title or f"{saved['name']} · 专属效果样片",
                        summary=f"固化自第 {data.revision_no} 轮修改效果（{chosen.get('feedback_text') or '客户级定制'}）。",
                        source_type="customer_revision",
                        recommended_options=(chosen.get("overlay_snapshot") or {}).get("style_overrides") or {},
                        replace_existing=True,
                    )
        audit(db, user, "workshop.customer_skill.save", f"{saved['id']}:v{saved['version']}")
        db.commit()
        return {**saved, "demo": pinned_demo}

    @app.get("/api/admin/local-workshop/customer-skills")
    def workshop_list_customer_skills(user: User = Depends(current), db=Depends(get_db)):
        return {"items": list_visible_customer_skills(db, user, resolve_any_workshop_skill)}

    @app.post("/api/admin/local-workshop/customer-skills/{cskill_id}/rollback")
    def workshop_rollback_customer_skill(
        cskill_id: str,
        data: RollbackCustomerSkillInput,
        user: User = Depends(current),
        db=Depends(get_db),
    ):
        _ensure_cskill_owner(db, user, cskill_id)
        res = rollback_customer_skill(db, cskill_id, target_version=data.target_version)
        audit(db, user, "workshop.customer_skill.rollback", f"{cskill_id}:v{res['version']}")
        db.commit()
        return res

    @app.delete("/api/admin/local-workshop/customer-skills/{cskill_id}")
    def workshop_delete_customer_skill(cskill_id: str, user: User = Depends(current), db=Depends(get_db)):
        _ensure_cskill_owner(db, user, cskill_id)
        res = delete_customer_skill(db, cskill_id)
        audit(db, user, "workshop.customer_skill.delete", cskill_id)
        db.commit()
        return res

    @app.get("/api/admin/local-workshop/jobs")
    def workshop_list_jobs(user: User = Depends(current), db=Depends(get_db)):
        return {"items": list_workshop_jobs(db, limit=30, user=user)}

    @app.get("/api/admin/local-workshop/jobs/{job_id}")
    def workshop_get_job(job_id: str, user: User = Depends(current), db=Depends(get_db)):
        row = _ensure_job_access(db, user, job_id)
        return hydrate_job_inputs(db, sync_workshop_job(db, row))

    @app.post("/api/admin/local-workshop/jobs/{job_id}/cancel")
    def workshop_cancel_job(job_id: str, user: User = Depends(current), db=Depends(get_db)):
        if job_id.startswith("pm:"):
            pm_id = job_id[len("pm:") :].strip()
            pm_row = db.get(Record, pm_id)
            if not pm_row or pm_row.kind != "pixel_media_jobs":
                raise HTTPException(404, "指定的经典视频渲染任务不存在")
            pp = dict(pm_row.payload or {})
            req_by = str(pp.get("requested_by") or pm_row.owner_id or "")
            if user.role != "admin" and req_by != user.id:
                raise HTTPException(403, "无权取消他人的渲染任务")
            if str(pp.get("status") or "").lower() in ("completed", "succeeded", "failed", "cancelled", "canceled"):
                return pp
            pp["cancel_requested"] = True
            pp["status"] = "cancelled"
            pp["error"] = "用户已取消任务"
            pp["finished_at"] = now()
            pm_row.payload = pp
            pm_row.updated_at = now()
            # Also cancel active client AgentCommand if present
            active_cmds = db.scalars(
                select(AgentCommand).where(
                    AgentCommand.action_id.like(f"pm-timeline-{pm_id}-%"),
                    AgentCommand.status.in_(("queued", "leased")),
                )
            ).all()
            for c_row in active_cmds:
                enqueue_agent_workshop_command(
                    app,
                    db,
                    node_id=c_row.node_id,
                    action_id=f"cancel-{c_row.action_id}",
                    tool_name="skill_plan_cancel",
                    arguments={"job_id": pm_id, "action_id": c_row.action_id},
                )
            db.commit()
            return pp
        row = _ensure_job_access(db, user, job_id)
        p = dict(row.payload or {})
        if p.get("status") in ("succeeded", "failed", "cancelled"):
            return p
        node_id = str(p.get("node_id") or "")
        if node_id:
            enqueue_agent_workshop_command(
                app,
                db,
                node_id=node_id,
                action_id=f"ws-cancel-{uid()[:10]}",
                tool_name="skill_plan_cancel",
                arguments={"job_id": job_id, "action_id": p.get("action_id") or ""},
            )
        p["status"] = "cancelled"
        p["stage"] = "cancelled"
        p["detail"] = "用户已取消任务"
        p["finished_at"] = now()
        row.payload = p
        row.updated_at = now()
        db.commit()
        return p

    # ---------- Stage 2: Admin Skill Studio (Copy-isolated Ingestion, Audit, Refactor, Verify, Tag, Publish) ----------

    @app.get("/api/admin/local-workshop/studio/skills")
    def studio_list_skills(user: User = Depends(require_admin), db=Depends(get_db)):
        copied = list_studio_skills(db, only_published=False)
        demo_map = ensure_default_demos(app.state.data_dir, db, user.id, copied)
        copied_with_demos = [_attach_demos_to_skill(s, demo_map.get(s["id"], [])) for s in copied]
        copied_legacy_ids = {str(s.get("legacy_id") or "") for s in copied}
        return {
            "skills": copied_with_demos,
            "legacy_catalog": [
                {
                    "legacy_id": item["legacy_id"],
                    "skill_id": item["skill_id"],
                    "name": item["name"],
                    "family": item["family"],
                    "execution_mode": item["execution_mode"],
                    "required_packs": item["required_packs"],
                    "already_copied": item["legacy_id"] in copied_legacy_ids,
                }
                for item in LEGACY_SKILL_CATALOG
            ],
        }

    @app.post("/api/admin/local-workshop/studio/import/legacy")
    def studio_import_legacy(data: ImportLegacyInput, user: User = Depends(require_admin), db=Depends(get_db)):
        ids = [x["legacy_id"] for x in LEGACY_SKILL_CATALOG] if data.import_all else list(data.legacy_ids)
        if not ids:
            raise HTTPException(422, "请指定要复制导入的存量 Skill，或勾选 import_all")
        imported = [import_legacy_skill_copy(app.state.data_dir, db, user, lid) for lid in ids]
        audit(db, user, "workshop.studio.import_legacy", f"count={len(imported)}")
        db.commit()
        return {"ok": True, "imported": imported}

    @app.post("/api/admin/local-workshop/studio/import/upload")
    async def studio_import_upload(
        name: str = Form(...),
        skill_id: str = Form(default=""),
        markdown_text: str = Form(default=""),
        execution_mode: str = Form(default="cloud_only"),
        compiler_kind: str = Form(default="cloud_writer"),
        file: UploadFile | None = File(default=None),
        user: User = Depends(require_admin),
        db=Depends(get_db),
    ):
        zip_bytes = None
        md_val = markdown_text
        if file is not None:
            raw = await file.read()
            if (file.filename or "").lower().endswith(".zip"):
                zip_bytes = raw
            else:
                md_val = raw.decode("utf-8", errors="ignore")
        rec = import_uploaded_skill_copy(
            app.state.data_dir,
            db,
            user,
            name=name,
            skill_id=skill_id or None,
            markdown_text=md_val,
            zip_bytes=zip_bytes,
            execution_mode=execution_mode,
            compiler_kind=compiler_kind,
        )
        audit(db, user, "workshop.studio.import_upload", rec["id"])
        db.commit()
        return rec

    @app.post("/api/admin/local-workshop/studio/skills/{skill_id}/audit")
    def studio_audit_skill(skill_id: str, user: User = Depends(require_admin), db=Depends(get_db)):
        row = db.get(Record, skill_id)
        if not row or row.kind != STUDIO_SKILL_KIND:
            raise HTTPException(404, "Skill 副本不存在")
        p = dict(row.payload or {})
        from pathlib import Path
        copy_dir = Path(str(p.get("copy_dir") or ""))
        if not copy_dir.is_dir():
            raise HTTPException(404, "Skill 副本目录缺失")
        p["audit_report"] = scan_copy_directory(copy_dir)
        p["updated_at"] = now()
        row.payload = p
        row.updated_at = p["updated_at"]
        db.commit()
        return p

    @app.post("/api/admin/local-workshop/studio/skills/{skill_id}/refactor")
    def studio_refactor_skill(skill_id: str, data: RefactorSkillInput, user: User = Depends(require_admin), db=Depends(get_db)):
        updated = refactor_studio_skill(
            app.state.data_dir,
            db,
            skill_id,
            execution_mode=data.execution_mode,
            compiler_kind=data.compiler_kind,
            required_packs=data.required_packs,
            knowledge_policy=data.knowledge_policy,
            override_blockers=data.override_blockers,
        )
        audit(db, user, "workshop.studio.refactor", skill_id)
        db.commit()
        return updated

    def _pick_auto_verify_media(db, user: User) -> str:
        pool = list_platform_inputs(db, user)
        for m in pool.get("media") or []:
            if m.get("modality") in ("video", "audio") and m.get("ref_id"):
                return str(m["ref_id"])
        return ""

    def _finalize_verify_success(skill_id: str, row: Record, p: dict[str, Any], job: dict[str, Any], user: User, db) -> dict[str, Any] | None:
        is_cloud = p.get("execution_mode") == "cloud_only"
        if is_cloud:
            prev_os = ["cloud"]
        else:
            plat = str(((job.get("runner_metrics") or {}).get("platform_key")) or "local")
            prev_os = list(((p.get("verification_report") or {}).get("verified_os")) or [])
            if plat not in prev_os:
                prev_os.append(plat)
        p["verification_report"] = {
            "job_id": job["job_id"],
            "status": "passed",
            "verified_at": now(),
            "verified_os": prev_os,
            "parity_check": {
                "zero_skill_source_leak": not bool((job.get("plan_audit") or {}).get("contains_skill_source")),
                "output_count": len(job.get("outputs") or []),
                "outputs": [
                    {"modality": o.get("modality"), "filename": o.get("filename"), "size_bytes": o.get("size_bytes")}
                    for o in (job.get("outputs") or [])
                ],
            },
        }
        if p.get("status") == "audited":
            p["status"] = "verified"

        escort = dict(p.get("ai_escort") or default_escort_state())
        rounds = list(escort.get("rounds") or [])
        if rounds and rounds[-1].get("retry_job_id") == job["job_id"]:
            rounds[-1]["outcome"] = "passed"
            rounds[-1]["resolved_at"] = now()
            escort["rounds"] = rounds
            escort["status"] = "healed"
        elif escort.get("auto_rounds_used", 0) > 0:
            escort["status"] = "healed"
        else:
            escort["status"] = "passed"
        escort["last_error"] = ""
        escort["manual_checklist"] = []
        escort["updated_at"] = now()
        p["ai_escort"] = escort
        p["updated_at"] = now()
        row.payload = p
        flag_modified(row, "payload")
        row.updated_at = p["updated_at"]
        db.commit()

        return snapshot_job_as_demo(
            app.state.data_dir,
            db,
            user.id,
            skill_id=skill_id,
            job_payload=job,
            input_sample=dict(p.get("last_verify_inputs") or {}),
            title=f"{p.get('name') or skill_id} · 试跑验收样片",
            summary="自动固化自 Skill 准入中心本机试跑验收结果，可随时替换。",
            source_type="studio_verify",
            recommended_options=dict((p.get("last_verify_inputs") or {}).get("options") or {}),
            replace_existing=False,
            only_if_missing_or_preset=True,
        )

    def _dispatch_studio_verify_attempt(
        skill_id: str,
        p: dict[str, Any],
        verify_inputs: dict[str, Any],
        user: User,
        db,
    ) -> dict[str, Any]:
        verify_title = str(verify_inputs.get("title") or p.get("name") or skill_id)
        verify_text = str(verify_inputs.get("source_text") or "")
        opts = dict(verify_inputs.get("options") or {})
        if p.get("execution_mode") == "cloud_only":
            return run_text_kb_enrich_job(
                app,
                db,
                user,
                title=verify_title,
                source_text=verify_text,
                options=opts,
                skill_override=p,
            )
        node_id = str(verify_inputs.get("node_id") or "")
        if not node_id:
            raise HTTPException(422, "端云协同 Skill 试跑需要选择一个在线的管理员本机节点")
        return create_hybrid_workshop_job(
            app,
            db,
            user,
            skill_id=skill_id,
            node_id=node_id,
            title=verify_title,
            source_text=verify_text,
            media_ref_id=verify_inputs.get("media_ref_id") or None,
            local_file_path=verify_inputs.get("local_file_path") or None,
            options=opts,
            auto_install_packs=bool(verify_inputs.get("auto_install_packs", True)),
            skill_override=p,
            render_tier=str(opts.get("render_tier") or "demo"),
        )

    def _execute_escort_repair_round(
        skill_id: str,
        row: Record,
        p: dict[str, Any],
        *,
        error_text: str,
        failed_job: dict[str, Any] | None,
        trigger: str,  # "auto" | "manual"
        admin_hint: str,
        user: User,
        db,
    ) -> tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any] | None]:
        escort = dict(p.get("ai_escort") or default_escort_state())
        rounds = list(escort.get("rounds") or [])
        verify_inputs = dict(p.get("last_verify_inputs") or {})
        round_no = len(rounds) + 1

        proposal = diagnose_and_propose_repair(
            app,
            db,
            skill_payload=p,
            error_text=error_text,
            verify_inputs=verify_inputs,
            job_payload=failed_job,
            prior_rounds=rounds,
            admin_hint=admin_hint,
        )

        round_rec: dict[str, Any] = {
            "round": round_no,
            "trigger": trigger,
            "at": now(),
            "failed_job_id": str((failed_job or {}).get("job_id") or ""),
            "error_text": str(error_text or "")[:360],
            "engine": proposal.get("engine") or "rule_engine",
            "category": proposal.get("category") or "runtime_unknown",
            "diagnosis": proposal.get("diagnosis") or "",
            "rationale": proposal.get("rationale") or "",
            "changes": list(proposal.get("changes") or []),
            "patch": dict(proposal.get("patch") or {}),
            "admin_hint": admin_hint[:300],
            "security_audit": {"passed": True, "reason": ""},
            "retry_job_id": "",
            "outcome": "retrying",
        }

        if proposal.get("hard_blocked"):
            round_rec["outcome"] = "hard_blocked"
            round_rec["security_audit"] = {"passed": False, "reason": "命中硬阻塞项，已按安全策略停止自动修复"}
            rounds.append(round_rec)
            escort["rounds"] = rounds[-12:]
            escort["total_rounds"] = len(escort["rounds"])
            escort["status"] = "hard_blocked"
            escort["last_error"] = str(error_text or "")[:360]
            escort["last_category"] = round_rec["category"]
            escort["manual_checklist"] = list(proposal.get("manual_checklist") or [])
            escort["updated_at"] = now()
            p["ai_escort"] = escort
            p["updated_at"] = now()
            row.payload = p
            flag_modified(row, "payload")
            row.updated_at = p["updated_at"]
            db.commit()
            return p, None, None

        # Auto-pick a sample media asset if repair requested auto_pick_media
        if (proposal.get("patch") or {}).get("auto_pick_media") and not verify_inputs.get("media_ref_id"):
            picked_media = _pick_auto_verify_media(db, user)
            if picked_media:
                verify_inputs["media_ref_id"] = picked_media
            else:
                round_rec["outcome"] = "hard_blocked"
                round_rec["security_audit"] = {"passed": True, "reason": "平台媒体库暂无可用音视频样本"}
                rounds.append(round_rec)
                escort["rounds"] = rounds[-12:]
                escort["total_rounds"] = len(escort["rounds"])
                escort["status"] = "hard_blocked"
                escort["last_error"] = str(error_text or "")[:360]
                escort["last_category"] = "corrupt_media"
                escort["manual_checklist"] = [
                    "当前 Skill 需要一段视频或音频素材，平台素材库暂无可用样本",
                    "请先上传或导入一条测试视频/音频，再在步骤 3 选中该素材试跑",
                ]
                escort["updated_at"] = now()
                p["ai_escort"] = escort
                p["updated_at"] = now()
                row.payload = p
                flag_modified(row, "payload")
                row.updated_at = p["updated_at"]
                db.commit()
                return p, None, None

        p, next_inputs, sec_audit = apply_safe_patch_to_copy(
            app.state.data_dir,
            db,
            skill_id,
            patch=dict(proposal.get("patch") or {}),
            verify_inputs=verify_inputs,
        )
        round_rec["security_audit"] = sec_audit
        if not sec_audit.get("passed"):
            round_rec["outcome"] = "hard_blocked"
            rounds.append(round_rec)
            escort["rounds"] = rounds[-12:]
            escort["total_rounds"] = len(escort["rounds"])
            escort["status"] = "hard_blocked"
            escort["last_error"] = str(sec_audit.get("reason") or error_text)[:360]
            escort["last_category"] = "security_redline"
            escort["manual_checklist"] = [
                str(sec_audit.get("reason") or "补丁未通过安全红线复核"),
                "请检查副本定义并人工修正后再试跑",
            ]
            escort["updated_at"] = now()
            p["ai_escort"] = escort
            row2 = db.get(Record, skill_id) or row
            row2.payload = p
            flag_modified(row2, "payload")
            row2.updated_at = now()
            db.commit()
            return p, None, None

        p["last_verify_inputs"] = next_inputs
        if trigger == "auto":
            escort["auto_rounds_used"] = int(escort.get("auto_rounds_used") or 0) + 1

        try:
            retry_job = _dispatch_studio_verify_attempt(skill_id, p, next_inputs, user, db)
        except Exception as exc:
            err_msg = exc.detail if isinstance(exc, HTTPException) else str(exc)
            round_rec["outcome"] = "failed"
            round_rec["dispatch_error"] = str(err_msg)[:300]
            rounds.append(round_rec)
            escort["rounds"] = rounds[-12:]
            escort["total_rounds"] = len(escort["rounds"])
            escort["last_error"] = str(err_msg)[:360]
            escort["last_category"] = round_rec["category"]
            escort["status"] = "exhausted" if int(escort.get("auto_rounds_used") or 0) >= int(escort.get("max_rounds") or MAX_AUTO_ESCORT_ROUNDS) else "hard_blocked"
            escort["manual_checklist"] = [f"修复后重跑派发仍报错：{err_msg}", "可补充排障说明后点击「一键 AI 诊断并修复重跑」"]
            escort["updated_at"] = now()
            p["ai_escort"] = escort
            row2 = db.get(Record, skill_id) or row
            row2.payload = p
            flag_modified(row2, "payload")
            row2.updated_at = now()
            db.commit()
            return p, None, None

        round_rec["retry_job_id"] = str(retry_job.get("job_id") or "")
        round_rec["outcome"] = "passed" if retry_job.get("status") == "succeeded" else "retrying"
        rounds.append(round_rec)
        escort["rounds"] = rounds[-12:]
        escort["total_rounds"] = len(escort["rounds"])
        escort["last_error"] = "" if retry_job.get("status") == "succeeded" else str(error_text or "")[:360]
        escort["last_category"] = round_rec["category"]
        escort["manual_checklist"] = []
        escort["status"] = "healed" if retry_job.get("status") == "succeeded" else "auto_retrying"
        escort["updated_at"] = now()
        p["ai_escort"] = escort
        p["last_verify_job_id"] = str(retry_job.get("job_id") or "")
        p["updated_at"] = now()

        row2 = db.get(Record, skill_id) or row
        row2.payload = p
        flag_modified(row2, "payload")
        row2.updated_at = p["updated_at"]
        db.commit()

        auto_demo = None
        if retry_job.get("status") == "succeeded":
            auto_demo = _finalize_verify_success(skill_id, row2, p, retry_job, user, db)
        audit(db, user, f"workshop.studio.ai_escort.{trigger}", f"{skill_id}:round={round_no}:job={retry_job.get('job_id')}")
        db.commit()
        return p, retry_job, auto_demo

    @app.post("/api/admin/local-workshop/studio/skills/{skill_id}/ai-normalize")
    def studio_ai_normalize_skill(
        skill_id: str,
        data: AiNormalizeSkillInput,
        user: User = Depends(require_admin),
        db=Depends(get_db),
    ):
        res = ai_normalize_studio_skill(app, app.state.data_dir, db, skill_id, admin_hint=data.admin_hint)
        audit(db, user, "workshop.studio.ai_normalize", skill_id)
        db.commit()
        return {
            "skill": _attach_demos_to_skill(res["skill"], get_skill_demos(db, skill_id)),
            "normalize_report": res["normalize_report"],
        }

    @app.post("/api/admin/local-workshop/studio/skills/{skill_id}/ai-repair")
    def studio_ai_repair_skill(
        skill_id: str,
        data: AiRepairSkillInput,
        user: User = Depends(require_admin),
        db=Depends(get_db),
    ):
        row = db.get(Record, skill_id)
        if not row or row.kind != STUDIO_SKILL_KIND:
            raise HTTPException(404, "Skill 副本不存在")
        p = dict(row.payload or {})
        verify_inputs = dict(p.get("last_verify_inputs") or {})
        if data.node_id:
            verify_inputs["node_id"] = data.node_id
        verify_inputs["auto_install_packs"] = bool(data.auto_install_packs)
        p["last_verify_inputs"] = verify_inputs

        failed_job = None
        last_jid = str(p.get("last_verify_job_id") or "")
        if last_jid:
            jrow = db.get(Record, last_jid)
            if jrow and isinstance(jrow.payload, dict):
                failed_job = dict(jrow.payload)
        err_text = (
            str((failed_job or {}).get("error_message") or "")
            or str(((p.get("ai_escort") or {}).get("last_error")) or "")
            or str(data.admin_hint or "")
            or "管理员手动触发 AI 诊断与安全修复重跑"
        )
        p, retry_job, auto_demo = _execute_escort_repair_round(
            skill_id,
            row,
            p,
            error_text=err_text,
            failed_job=failed_job,
            trigger="manual",
            admin_hint=data.admin_hint,
            user=user,
            db=db,
        )
        return {
            "skill": _attach_demos_to_skill(p, get_skill_demos(db, skill_id)),
            "job": retry_job,
            "auto_demo": auto_demo,
            "escort": p.get("ai_escort") or default_escort_state(),
        }

    @app.post("/api/admin/local-workshop/studio/skills/{skill_id}/verify")
    def studio_verify_skill(skill_id: str, data: VerifySkillInput, user: User = Depends(require_admin), db=Depends(get_db)):
        row = db.get(Record, skill_id)
        if not row or row.kind != STUDIO_SKILL_KIND:
            raise HTTPException(404, "Skill 副本不存在")
        p = dict(row.payload or {})
        if p.get("status") not in ("audited", "verified", "lab_published"):
            if not data.ai_escort:
                raise HTTPException(409, "请先完成「审查与改造确认」，再执行真机试跑验收")

        verify_title = data.title or p.get("name") or skill_id
        verify_text = data.source_text or (
            "很多家庭配置重疾险不知道保额买多少合适，请根据已核验知识库生成一条面向家庭客户的实用科普内容。"
            if p.get("execution_mode") == "cloud_only"
            else "家庭主力重疾险保额测算三大要点。\n按年收入3至5倍规划，覆盖康复期收入中断风险。"
        )
        verify_inputs = {
            "node_id": data.node_id or "",
            "title": verify_title,
            "source_text": verify_text,
            "media_ref_id": data.media_ref_id or "",
            "local_file_path": data.local_file_path or "",
            "options": data.options or {},
            "auto_install_packs": bool(data.auto_install_packs),
        }
        p["last_verify_inputs"] = verify_inputs

        prev_escort = dict(p.get("ai_escort") or default_escort_state())
        escort = default_escort_state()
        escort["enabled"] = bool(data.ai_escort)
        escort["max_rounds"] = max(1, min(MAX_AUTO_ESCORT_ROUNDS, int(data.max_auto_rounds or MAX_AUTO_ESCORT_ROUNDS)))
        escort["status"] = "monitoring" if data.ai_escort else "idle"
        if prev_escort.get("last_normalize"):
            escort["last_normalize"] = prev_escort["last_normalize"]
        p["ai_escort"] = escort
        row.payload = p
        flag_modified(row, "payload")
        db.commit()

        try:
            if p.get("status") not in ("audited", "verified", "lab_published"):
                raise HTTPException(409, "尚未完成改造确认（skill_manifest.json 未固化）")
            job = _dispatch_studio_verify_attempt(skill_id, p, verify_inputs, user, db)
        except Exception as exc:
            err_msg = exc.detail if isinstance(exc, HTTPException) else str(exc)
            if not data.ai_escort:
                if isinstance(exc, HTTPException):
                    raise
                raise HTTPException(500, str(exc))
            # Synchronous pre-check / compile failure -> auto AI Escort immediately!
            p, retry_job, auto_demo = _execute_escort_repair_round(
                skill_id,
                row,
                p,
                error_text=str(err_msg),
                failed_job=None,
                trigger="auto",
                admin_hint="",
                user=user,
                db=db,
            )
            return {
                "skill": _attach_demos_to_skill(p, get_skill_demos(db, skill_id)),
                "job": retry_job,
                "auto_demo": auto_demo,
                "escort_triggered": True,
            }

        p["last_verify_job_id"] = job["job_id"]
        p["updated_at"] = now()
        row.payload = p
        flag_modified(row, "payload")
        row.updated_at = p["updated_at"]
        db.commit()

        auto_demo = None
        if job.get("status") == "succeeded":
            auto_demo = _finalize_verify_success(skill_id, row, p, job, user, db)
        return {"skill": _attach_demos_to_skill(p, get_skill_demos(db, skill_id)), "job": job, "auto_demo": auto_demo}

    @app.post("/api/admin/local-workshop/studio/skills/{skill_id}/verify-sync")
    def studio_verify_sync(skill_id: str, user: User = Depends(require_admin), db=Depends(get_db)):
        row = db.get(Record, skill_id)
        if not row or row.kind != STUDIO_SKILL_KIND:
            raise HTTPException(404, "Skill 副本不存在")
        p = dict(row.payload or {})
        jid = str(p.get("last_verify_job_id") or "")
        if not jid:
            return {"skill": _attach_demos_to_skill(p, get_skill_demos(db, skill_id)), "job": None}
        job_row = db.get(Record, jid)
        if not job_row:
            return {"skill": _attach_demos_to_skill(p, get_skill_demos(db, skill_id)), "job": None}
        job = sync_workshop_job(db, job_row)
        auto_demo = None
        escort_triggered = False

        if job.get("status") == "succeeded":
            auto_demo = _finalize_verify_success(skill_id, row, p, job, user, db)
        elif job.get("status") == "failed":
            escort = dict(p.get("ai_escort") or default_escort_state())
            rounds = list(escort.get("rounds") or [])
            already_handled = any(r.get("failed_job_id") == jid for r in rounds)
            err_text = str(job.get("error_message") or job.get("detail") or "本机试跑执行失败")

            if not already_handled:
                # Mark previous retrying round as failed if this failed job was a retry
                if rounds and rounds[-1].get("retry_job_id") == jid and rounds[-1].get("outcome") == "retrying":
                    rounds[-1]["outcome"] = "failed"
                    escort["rounds"] = rounds
                    p["ai_escort"] = escort

                max_rounds = max(1, min(MAX_AUTO_ESCORT_ROUNDS, int(escort.get("max_rounds") or MAX_AUTO_ESCORT_ROUNDS)))
                used = int(escort.get("auto_rounds_used") or 0)
                if escort.get("enabled") and used < max_rounds:
                    p, retry_job, auto_demo = _execute_escort_repair_round(
                        skill_id,
                        row,
                        p,
                        error_text=err_text,
                        failed_job=job,
                        trigger="auto",
                        admin_hint="",
                        user=user,
                        db=db,
                    )
                    escort_triggered = True
                    if retry_job is not None:
                        job = retry_job
                else:
                    escort["status"] = "exhausted" if escort.get("enabled") else "idle"
                    escort["last_error"] = err_text[:360]
                    if escort.get("enabled"):
                        escort["manual_checklist"] = [
                            f"已达到自动保驾护航上限（{used}/{max_rounds} 轮），最新报错：{err_text[:180]}",
                            "可补充排障说明后点击「一键 AI 诊断并修复重跑」，或调整试跑输入与节点状态",
                        ]
                    escort["updated_at"] = now()
                    p["ai_escort"] = escort
                    row.payload = p
                    flag_modified(row, "payload")
                    row.updated_at = now()
                    db.commit()

        return {
            "skill": _attach_demos_to_skill(p, get_skill_demos(db, skill_id)),
            "job": job,
            "auto_demo": auto_demo,
            "escort_triggered": escort_triggered,
        }

    @app.put("/api/admin/local-workshop/studio/skills/{skill_id}/tags")
    def studio_update_tags(skill_id: str, data: UpdateSkillTagsInput, user: User = Depends(require_admin), db=Depends(get_db)):
        row = db.get(Record, skill_id)
        if not row or row.kind != STUDIO_SKILL_KIND:
            raise HTTPException(404, "Skill 副本不存在")
        p = dict(row.payload or {})
        p["tags"] = data.tags
        if data.knowledge_policy is not None:
            p["knowledge_policy"] = data.knowledge_policy
        p["updated_at"] = now()
        row.payload = p
        row.updated_at = p["updated_at"]
        db.commit()
        return p

    @app.post("/api/admin/local-workshop/studio/skills/{skill_id}/publish")
    def studio_publish_skill(skill_id: str, data: PublishSkillInput, user: User = Depends(require_admin), db=Depends(get_db)):
        row = db.get(Record, skill_id)
        if not row or row.kind != STUDIO_SKILL_KIND:
            raise HTTPException(404, "Skill 副本不存在")
        p = dict(row.payload or {})
        if data.action == "publish":
            if p.get("status") not in ("verified", "lab_published"):
                raise HTTPException(409, "必须先完成真机试跑验收（verified），才能上架到「本机工坊」")
            p["status"] = "lab_published"
        else:
            p["status"] = "disabled"
        p["updated_at"] = now()
        row.payload = p
        row.updated_at = p["updated_at"]
        audit(db, user, f"workshop.studio.{data.action}", skill_id)
        db.commit()
        return p

    @app.get("/api/admin/local-workshop/tool-landscape")
    def get_workshop_tool_landscape(user: User = Depends(require_admin), db=Depends(get_db)):
        return get_tool_landscape_snapshot(db, data_dir=app.state.data_dir)

    @app.put("/api/admin/local-workshop/tool-landscape/tools/{tool_id}")
    def put_workshop_client_tool(
        tool_id: str,
        data: UpsertClientToolInput,
        user: User = Depends(require_admin),
        db=Depends(get_db),
    ):
        try:
            item = upsert_client_tool(db, user, tool_id, data.model_dump(exclude_none=True))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        audit(db, user, "workshop.tool_landscape.tool.upsert", tool_id)
        return item

    @app.put("/api/admin/local-workshop/tool-landscape/skills/{skill_id}")
    def put_workshop_skill_tool_demand(
        skill_id: str,
        data: UpsertSkillToolDemandInput,
        user: User = Depends(require_admin),
        db=Depends(get_db),
    ):
        try:
            item = upsert_skill_tool_demand(db, user, skill_id, data.model_dump(exclude_none=True))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        audit(db, user, "workshop.tool_landscape.skill.upsert", skill_id)
        return item

    @app.put("/api/admin/local-workshop/tool-landscape/cos-artifacts/{artifact_key:path}")
    def put_workshop_tool_cos_artifact(
        artifact_key: str,
        data: UpsertToolCosArtifactInput,
        user: User = Depends(require_admin),
        db=Depends(get_db),
    ):
        try:
            item = upsert_tool_cos_artifact(db, user, artifact_key, data.model_dump(exclude_none=True))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        audit(db, user, "workshop.tool_landscape.cos_artifact.upsert", artifact_key)
        return item

    @app.post("/api/admin/local-workshop/tool-landscape/cos-artifacts/sync")
    def sync_workshop_tool_cos_artifacts(
        user: User = Depends(require_admin),
        db=Depends(get_db),
    ):
        res = sync_tool_cos_artifacts_from_catalog(db, user, app.state.data_dir, hydrate_cos=True)
        audit(db, user, "workshop.tool_landscape.cos_artifact.sync", f"ready={res['ready_count']}")
        return res

    @app.get("/api/admin/local-workshop/runtime-policy")
    def get_workshop_runtime_policy(
        user: User = Depends(require_admin),
        db=Depends(get_db),
    ):
        return get_runtime_policy(db)

    @app.put("/api/admin/local-workshop/runtime-policy")
    def put_workshop_runtime_policy(
        payload: dict[str, Any],
        user: User = Depends(require_admin),
        db=Depends(get_db),
    ):
        res = update_runtime_policy(db, user, payload or {})
        audit(db, user, "workshop.runtime_policy.update", f"version={res.get('policy_version')}")
        return res

    @app.post("/api/local-workshop/asr/transcribe-plan")
    def create_local_asr_transcribe_plan(
        payload: dict[str, Any],
        user: User = Depends(current),
        db=Depends(get_db),
    ):
        """B2: Compile a zero-upload thick-client Whisper ASR plan for a local media file."""
        from .client_asr import build_local_asr_transcribe_plan, find_online_asr_client

        client_info = find_online_asr_client(db, user)
        if not client_info and not bool(payload.get("force_cloud_fallback", False)):
            raise HTTPException(
                409,
                "未检测到在线本机执行端，已禁止自动回落服务器 Whisper（避免打满服务器 CPU）；请启动本机执行端或显式勾选临时云端转写。",
            )
        local_ref = str(payload.get("input_file") or "@local:selected_media").strip()
        language = str(payload.get("language") or "zh").strip() or "zh"
        is_video = bool(payload.get("is_video", False))
        job_id = f"asr-{uid()[:12]}"
        plan = build_local_asr_transcribe_plan(
            data_dir=app.state.data_dir,
            job_id=job_id,
            input_file_ref=local_ref,
            language=language,
            is_video=is_video,
            platform_key=(client_info or {}).get("platform_key") or "macos_arm64",
        )
        return {
            "ok": True,
            "mode": "thick_client" if client_info else "cloud_explicit",
            "node": client_info,
            "plan": plan,
        }

    from .media_tree import register_media_tree_routes
    register_media_tree_routes(app, get_db, current, audit)
