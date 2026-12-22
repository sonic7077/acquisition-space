"""Customer-level Skill Overlay engine & multi-round revision session tracking.

Design principles:
1. Base platform Skills (and Studio copies) are strictly READ-ONLY and never mutated by feedback.
2. Submitting feedback on a generated result creates an ephemeral revision node
   (feedback_text + incremental overlay snapshot + new job/outputs) inside a revision session.
3. Ephemeral overlays are NEVER visible in the creation Skill picker.
4. Only when the user explicitly selects a revision's overlay and clicks "Save as Customer Skill"
   does it become a reusable customer-level Skill (`kind="workshop_customer_skills"`) with
   scope metadata (`user` / `ip` / `team`) ready for future multi-member rollout.
5. Security boundary: Overlays may ONLY customize prompt rules, typography/style/layout parameters,
   knowledge preferences, and channel defaults — NEVER atomic tool whitelists or shell commands.
"""
from __future__ import annotations

import copy
import json
import re
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from ..db import Record, User, now, uid
from .style_tokens import LAYOUT_ARCHETYPES, normalize_hex_color

REVISION_SESSION_KIND = "workshop_revision_sessions"
CUSTOMER_SKILL_KIND = "workshop_customer_skills"

# Whitelist of safe style override keys allowed in a Customer Overlay
ALLOWED_STYLE_OVERRIDE_KEYS = frozenset({
    "theme",
    "primary_color",
    "tone_mode",
    "layout_archetype",
    "style_reference_id",
    "deck_format",
    "max_cards",
    "aspect_ratio",
    "seconds_per_slide",
    "font_scale",
    "eyebrow_label",
    "heading_max_chars",
    "target_channel",
    "enrich_goal",
})


def empty_overlay() -> dict[str, Any]:
    return {
        "prompt_rules": [],
        "style_overrides": {},
        "knowledge_policy": {},
        "channel_defaults": {},
    }


def sanitize_overlay(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Enforce strict Overlay security boundary: only safe rules/style/KB/channel keys allowed."""
    src = raw if isinstance(raw, dict) else {}
    rules = [
        str(r).strip()[:240]
        for r in (src.get("prompt_rules") or [])
        if str(r or "").strip()
    ][:20]
    # Deduplicate preserving order
    dedup_rules: list[str] = []
    for r in rules:
        if r not in dedup_rules:
            dedup_rules.append(r)

    raw_style = src.get("style_overrides") if isinstance(src.get("style_overrides"), dict) else {}
    clean_style: dict[str, Any] = {}
    for k, v in raw_style.items():
        if k not in ALLOWED_STYLE_OVERRIDE_KEYS:
            continue
        if k == "font_scale":
            try:
                clean_style[k] = round(max(0.8, min(1.35, float(v))), 2)
            except (TypeError, ValueError):
                pass
        elif k == "max_cards":
            try:
                clean_style[k] = max(2, min(8, int(v)))
            except (TypeError, ValueError):
                pass
        elif k == "seconds_per_slide":
            try:
                clean_style[k] = round(max(1.5, min(8.0, float(v))), 1)
            except (TypeError, ValueError):
                pass
        elif k == "heading_max_chars":
            try:
                clean_style[k] = max(8, min(48, int(v)))
            except (TypeError, ValueError):
                pass
        elif k == "primary_color":
            hx = normalize_hex_color(v)
            if hx:
                clean_style[k] = hx
        elif k == "tone_mode":
            if str(v or "").strip() in ("light", "dark", "auto"):
                clean_style[k] = str(v).strip()
        elif k == "layout_archetype":
            if str(v or "").strip() in LAYOUT_ARCHETYPES:
                clean_style[k] = str(v).strip()
        elif k == "style_reference_id":
            cleaned_ref = re.sub(r"[^a-zA-Z0-9_-]", "", str(v or "").strip())[:48]
            if cleaned_ref:
                clean_style[k] = cleaned_ref
        elif isinstance(v, (str, bool, int, float)):
            clean_style[k] = v

    raw_kp = src.get("knowledge_policy") if isinstance(src.get("knowledge_policy"), dict) else {}
    clean_kp: dict[str, Any] = {}
    if "enabled" in raw_kp:
        clean_kp["enabled"] = bool(raw_kp["enabled"])
    if raw_kp.get("mode") in ("auto_prefetch", "agentic_tool", "hybrid", "none"):
        clean_kp["mode"] = raw_kp["mode"]
    if isinstance(raw_kp.get("preferred_categories"), list):
        clean_kp["preferred_categories"] = [str(x).strip()[:40] for x in raw_kp["preferred_categories"][:8] if str(x).strip()]
    # Never allow customer overlay to weaken verified_only=True compliance guard
    if clean_kp:
        clean_kp["verified_only"] = True

    raw_ch = src.get("channel_defaults") if isinstance(src.get("channel_defaults"), dict) else {}
    clean_ch = {
        str(k)[:32]: str(v)[:40]
        for k, v in raw_ch.items()
        if k in ("target_channel", "aspect_ratio", "deck_format") and str(v or "").strip()
    }

    return {
        "prompt_rules": dedup_rules,
        "style_overrides": clean_style,
        "knowledge_policy": clean_kp,
        "channel_defaults": clean_ch,
    }


def merge_overlays(base: dict[str, Any] | None, delta: dict[str, Any] | None) -> dict[str, Any]:
    b = sanitize_overlay(base)
    d = sanitize_overlay(delta)
    merged_rules = list(b["prompt_rules"])
    for r in d["prompt_rules"]:
        if r not in merged_rules:
            merged_rules.append(r)
    return sanitize_overlay({
        "prompt_rules": merged_rules,
        "style_overrides": {**b["style_overrides"], **d["style_overrides"]},
        "knowledge_policy": {**b["knowledge_policy"], **d["knowledge_policy"]},
        "channel_defaults": {**b["channel_defaults"], **d["channel_defaults"]},
    })


def parse_feedback_to_overlay_delta(feedback_text: str, *, base_skill: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Deterministically extract structured style/channel/KB overrides + prompt rule from user feedback."""
    fb = str(feedback_text or "").strip()
    if not fb:
        raise HTTPException(422, "请填写具体的修改意见")

    delta = empty_overlay()
    summary: list[str] = []

    # 1. Theme / palette intent
    theme_map = [
        (r"暗夜|鎏金|黑金|深色金", "midnight_gold", "切换为暗夜鎏金风格"),
        (r"森绿|绿色|护眼绿|健康绿", "sage_forest", "切换为素纸森绿风格"),
        (r"靛蓝|蓝色|商务蓝|专业蓝", "slate_indigo", "切换为云灰靛蓝风格"),
        (r"暖白|朱红|杂志风|宣纸", "bone_vermilion", "切换为暖白朱红风格"),
        (r"科技终端|终端风|青绿暗黑", "console", "切换为科技终端风格"),
        (r"街机|霓虹", "arcade", "切换为街机闯关风格"),
        (r"留白讲稿|留白风", "editorial", "切换为留白讲稿风格"),
    ]
    for pat, tid, desc in theme_map:
        if re.search(pat, fb):
            delta["style_overrides"]["theme"] = tid
            summary.append(desc)
            break

    # 1b. Explicit primary Hex color / tone_mode / layout archetype intent
    m_hex = re.search(r"(#[0-9a-fA-F]{6}|#[0-9a-fA-F]{3})\b", fb)
    if m_hex:
        hx = normalize_hex_color(m_hex.group(1))
        if hx:
            delta["style_overrides"]["primary_color"] = hx
            summary.append(f"主色调切换为 {hx}")
    else:
        named_colors = [
            (r"主色[^，。]*?(?:深蓝|藏蓝|商务蓝)", "#22509E", "主色调设为商务深蓝 #22509E"),
            (r"主色[^，。]*?(?:墨绿|森绿|医疗绿)", "#226448", "主色调设为健康森绿 #226448"),
            (r"主色[^，。]*?(?:朱红|中国红|酒红)", "#C8442C", "主色调设为朱红 #C8442C"),
            (r"主色[^，。]*?(?:金色|琥珀|暖金)", "#D97706", "主色调设为暖金 #D97706"),
        ]
        for pat, hx, desc in named_colors:
            if re.search(pat, fb):
                delta["style_overrides"]["primary_color"] = hx
                summary.append(desc)
                break

    if re.search(r"深色底|暗色底|黑底|暗黑背景", fb):
        delta["style_overrides"]["tone_mode"] = "dark"
        summary.append("基底切换为深色模式")
    elif re.search(r"浅色底|白底|浅底|明亮背景", fb):
        delta["style_overrides"]["tone_mode"] = "light"
        summary.append("基底切换为浅色模式")

    if re.search(r"撞色分栏|顶部色块|上下分栏", fb):
        delta["style_overrides"]["layout_archetype"] = "split_header"
        summary.append("版式切换为上下撞色分栏卡")
    elif re.search(r"极简留白|极简卡|大留白", fb):
        delta["style_overrides"]["layout_archetype"] = "minimal_card"
        summary.append("版式切换为极简留白干货卡")
    elif re.search(r"海报风|强冲击", fb):
        delta["style_overrides"]["layout_archetype"] = "bold_poster"
        summary.append("版式切换为高对比海报风")

    # 2. Aspect ratio / deck format intent
    if re.search(r"横屏|16\s*[:：比]\s*9", fb):
        delta["style_overrides"]["aspect_ratio"] = "16:9"
        delta["channel_defaults"]["aspect_ratio"] = "16:9"
        summary.append("画幅调整为 16:9 横屏")
    elif re.search(r"竖屏|9\s*[:：比]\s*16", fb):
        delta["style_overrides"]["aspect_ratio"] = "9:16"
        delta["channel_defaults"]["aspect_ratio"] = "9:16"
        summary.append("画幅调整为 9:16 竖屏")

    if re.search(r"公众号封面|双封面|2\.35", fb):
        delta["style_overrides"]["deck_format"] = "wechat_cover_pair"
        delta["channel_defaults"]["deck_format"] = "wechat_cover_pair"
        summary.append("版式切换为公众号双封面")
    elif re.search(r"方图|1\s*[:：比]\s*1|朋友圈图", fb):
        delta["style_overrides"]["deck_format"] = "square_1x1"
        delta["channel_defaults"]["deck_format"] = "square_1x1"
        summary.append("版式切换为 1:1 方图")
    elif re.search(r"小红书|3\s*[:：比]\s*4", fb):
        delta["style_overrides"]["deck_format"] = "xhs_3x4"
        delta["channel_defaults"]["target_channel"] = "xiaohongshu"
        summary.append("适配小红书 3:4 版式")

    # 3. Font size / pace / card count intent
    if re.search(r"字[号体]?[大加放]|放大字|更大", fb):
        delta["style_overrides"]["font_scale"] = 1.18
        summary.append("字号放大至 1.18x")
    elif re.search(r"字[号体]?[小缩减]|缩小字", fb):
        delta["style_overrides"]["font_scale"] = 0.88
        summary.append("字号收紧至 0.88x")

    if re.search(r"节奏快|快一点|紧凑|缩短时长", fb):
        delta["style_overrides"]["seconds_per_slide"] = 2.0
        summary.append("分镜节奏加快至 2.0 秒/页")
    elif re.search(r"节奏慢|慢一点|停留久", fb):
        delta["style_overrides"]["seconds_per_slide"] = 4.5
        summary.append("分镜停留放慢至 4.5 秒/页")

    m_cards = re.search(r"(\d)\s*[页张]", fb)
    if m_cards:
        cnt = max(2, min(8, int(m_cards.group(1))))
        delta["style_overrides"]["max_cards"] = cnt
        summary.append(f"卡片页数限定为 {cnt} 页")

    m_title_len = re.search(r"标题[^0-9]{0,6}(\d{1,2})\s*字", fb)
    if m_title_len:
        lim = max(8, min(36, int(m_title_len.group(1))))
        delta["style_overrides"]["heading_max_chars"] = lim
        summary.append(f"标题精简至 {lim} 字以内")

    # 4. Knowledge policy intent
    if re.search(r"多引用案例|结合案例|客户案例", fb):
        delta["knowledge_policy"]["enabled"] = True
        delta["knowledge_policy"]["preferred_categories"] = ["cases", "product"]
        summary.append("知识库优先召回「客户案例 + 产品知识」")
    elif re.search(r"少用知识库|不用知识库|仅基于原文", fb):
        delta["knowledge_policy"]["enabled"] = False
        delta["knowledge_policy"]["mode"] = "none"
        summary.append("关闭自动知识库检索，仅基于原文改写")

    # Always record the user's feedback rule in prompt_rules so cloud compilation applies it visibly
    delta["prompt_rules"].append(fb[:240])
    if not summary:
        summary.append(f"新增云端规则约束：{fb[:48]}")

    return sanitize_overlay(delta), summary


def resolve_effective_skill(
    db,
    skill_id: str,
    base_resolver,
) -> tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any]]:
    """Resolve either a base/studio Skill or a saved Customer Skill into
    `(effective_skill_dict, customer_skill_record_payload_or_None, active_overlay)`.
    """
    rec = db.get(Record, skill_id)
    if rec and rec.kind == CUSTOMER_SKILL_KIND:
        cp = dict(rec.payload or {})
        if cp.get("status") != "active":
            raise HTTPException(410, "该客户级 Skill 已删除或停用")
        parent_id = str(cp.get("parent_skill_id") or "")
        parent_skill = base_resolver(db, parent_id)
        if not parent_skill:
            raise HTTPException(404, f"客户级 Skill 继承的底层 Skill 不存在: {parent_id}")
        overlay = sanitize_overlay(cp.get("overlays"))
        effective = copy.deepcopy(parent_skill)
        effective["id"] = cp["id"]
        effective["name"] = cp["name"]
        effective["is_customer_skill"] = True
        effective["parent_skill_id"] = parent_id
        effective["parent_skill_name"] = parent_skill.get("name") or parent_id
        effective["customer_version"] = int(cp.get("version") or 1)
        effective["scope_type"] = cp.get("scope_type") or "user"
        effective["scope_id"] = cp.get("scope_id") or ""
        effective["active_overlay"] = overlay
        # Merge knowledge policy overlay safely
        if overlay.get("knowledge_policy"):
            kp = dict(effective.get("knowledge_policy") or {})
            kp.update(overlay["knowledge_policy"])
            kp["verified_only"] = True
            effective["knowledge_policy"] = kp
        return effective, cp, overlay

    base = base_resolver(db, skill_id)
    if not base:
        raise HTTPException(404, f"Skill 不存在: {skill_id}")
    return base, None, empty_overlay()


def apply_overlay_to_inputs(
    *,
    title: str,
    source_text: str,
    options: dict[str, Any] | None,
    overlay: dict[str, Any] | None,
) -> tuple[str, str, dict[str, Any]]:
    ov = sanitize_overlay(overlay)
    merged_opts = {**(options or {}), **(ov.get("style_overrides") or {})}
    eff_title = str(title or "").strip()
    max_h = merged_opts.get("heading_max_chars")
    if isinstance(max_h, int) and eff_title and len(eff_title) > max_h:
        eff_title = eff_title[:max_h]
    return eff_title, str(source_text or ""), merged_opts


def create_revision_session(
    db,
    user: User,
    *,
    base_skill: dict[str, Any],
    initial_job: dict[str, Any],
    initial_inputs: dict[str, Any],
    initial_overlay: dict[str, Any] | None = None,
    customer_skill_id: str | None = None,
    initial_feedback: str = "",
    initial_change_summary: list[str] | None = None,
    initial_overlay_delta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create a revision session record starting at revision 0 (ephemeral overlays invisible in Skill picker)."""
    session_id = f"wsrev-{uid()[:12]}"
    ts = now()
    ov = sanitize_overlay(initial_overlay)
    delta_ov = sanitize_overlay(initial_overlay_delta) if initial_overlay_delta else empty_overlay()
    parent_id = str(base_skill.get("parent_skill_id") or base_skill.get("id") or "")
    fb_clean = str(initial_feedback or "").strip()[:2000]
    rev0_summary = list(initial_change_summary) if initial_change_summary else (["初始生成（含首次附加要求）"] if fb_clean else ["初始生成"])
    session_payload = {
        "session_id": session_id,
        "parent_skill_id": parent_id,
        "parent_skill_name": str(base_skill.get("parent_skill_name") or base_skill.get("name") or parent_id),
        "parent_version": str(base_skill.get("version") or "1.0.0"),
        "source_customer_skill_id": customer_skill_id or "",
        "execution_mode": str(base_skill.get("execution_mode") or "cloud_only"),
        "base_inputs": initial_inputs,
        "revisions": [
            {
                "revision_no": 0,
                "job_id": initial_job["job_id"],
                "feedback_text": fb_clean,
                "change_summary": rev0_summary,
                "overlay_delta": delta_ov,
                "overlay_snapshot": ov,
                "visibility": "ephemeral",
                "saved_as_skill_id": None,
                "saved_as_skill_name": None,
                "created_at": ts,
            }
        ],
        "created_by": user.id,
        "created_at": ts,
        "updated_at": ts,
    }
    db.add(Record(id=session_id, kind=REVISION_SESSION_KIND, owner_id=user.id, payload=session_payload, created_at=ts, updated_at=ts))
    db.commit()
    return session_payload


def append_revision_entry(
    db,
    session_id: str,
    *,
    job_id: str,
    feedback_text: str,
    change_summary: list[str],
    overlay_delta: dict[str, Any],
    overlay_snapshot: dict[str, Any],
) -> dict[str, Any]:
    row = db.get(Record, session_id)
    if not row or row.kind != REVISION_SESSION_KIND:
        raise HTTPException(404, f"修改流程会话不存在: {session_id}")
    p = copy.deepcopy(row.payload or {})
    revs = list(p.get("revisions") or [])
    next_no = (max((int(r.get("revision_no", 0)) for r in revs), default=0) + 1) if revs else 1
    ts = now()
    entry = {
        "revision_no": next_no,
        "job_id": job_id,
        "feedback_text": feedback_text,
        "change_summary": change_summary,
        "overlay_delta": sanitize_overlay(overlay_delta),
        "overlay_snapshot": sanitize_overlay(overlay_snapshot),
        "visibility": "ephemeral",  # Invisible in Skill creation picker until explicitly saved!
        "saved_as_skill_id": None,
        "saved_as_skill_name": None,
        "created_at": ts,
    }
    revs.append(entry)
    p["revisions"] = revs
    p["updated_at"] = ts
    row.payload = p
    flag_modified(row, "payload")
    row.updated_at = ts
    db.commit()
    return p


def save_revision_as_customer_skill(
    db,
    user: User,
    *,
    session_id: str,
    revision_no: int,
    name: str,
    scope_type: str = "user",
    scope_id: str = "",
    update_existing_id: str | None = None,
) -> dict[str, Any]:
    """Explicitly promote ONE chosen revision's overlay into a reusable Customer Skill.

    All other unselected revisions remain `ephemeral` (invisible during content creation).
    """
    sess_row = db.get(Record, session_id)
    if not sess_row or sess_row.kind != REVISION_SESSION_KIND:
        raise HTTPException(404, "修改流程记录不存在")
    sp = copy.deepcopy(sess_row.payload or {})
    revs = list(sp.get("revisions") or [])
    chosen = next((r for r in revs if int(r.get("revision_no", -1)) == int(revision_no)), None)
    if not chosen:
        raise HTTPException(404, f"未找到第 {revision_no} 轮修改记录")

    clean_scope = scope_type if scope_type in ("user", "ip", "team") else "user"
    eff_scope_id = str(scope_id or "").strip()
    if clean_scope == "user" and not eff_scope_id:
        eff_scope_id = user.id
    elif clean_scope == "team" and not eff_scope_id:
        eff_scope_id = str(user.team_id or user.id)
    ip_col = eff_scope_id if clean_scope == "ip" else None

    overlay_snap = sanitize_overlay(chosen.get("overlay_snapshot"))
    clean_name = str(name or "").strip()[:80]
    if not clean_name:
        raise HTTPException(422, "请为另存为的客户级 Skill 填写名称")

    ts = now()
    if update_existing_id:
        c_row = db.get(Record, update_existing_id)
        if not c_row or c_row.kind != CUSTOMER_SKILL_KIND:
            raise HTTPException(404, "要更新的客户级 Skill 不存在")
        cp = copy.deepcopy(c_row.payload or {})
        history = list(cp.get("history") or [])
        history.append({
            "version": int(cp.get("version") or 1),
            "overlays": cp.get("overlays"),
            "saved_at": cp.get("updated_at") or ts,
            "note": cp.get("last_change_note") or "",
        })
        cp["name"] = clean_name
        cp["version"] = int(cp.get("version") or 1) + 1
        cp["overlays"] = overlay_snap
        cp["last_change_note"] = str(chosen.get("feedback_text") or "从修改流程更新")
        cp["history"] = history[-20:]
        cp["source_session_id"] = session_id
        cp["source_revision_no"] = int(revision_no)
        cp["updated_at"] = ts
        c_row.payload = cp
        flag_modified(c_row, "payload")
        c_row.updated_at = ts
        saved_id = c_row.id
        result_payload = cp
    else:
        saved_id = f"cskill-{uid()[:12]}"
        result_payload = {
            "id": saved_id,
            "name": clean_name,
            "parent_skill_id": sp.get("parent_skill_id") or "",
            "parent_skill_name": sp.get("parent_skill_name") or "",
            "parent_version": sp.get("parent_version") or "1.0.0",
            "execution_mode": sp.get("execution_mode") or "cloud_only",
            "scope_type": clean_scope,
            "scope_id": eff_scope_id,
            "owner_id": user.id,
            "team_id": user.team_id or "",
            "ip_id": ip_col or "",
            "status": "active",
            "visible_in_creation": True,
            "version": 1,
            "overlays": overlay_snap,
            "last_change_note": str(chosen.get("feedback_text") or "另存为客户级 Skill"),
            "source_session_id": session_id,
            "source_revision_no": int(revision_no),
            "history": [],
            "created_by": user.id,
            "created_at": ts,
            "updated_at": ts,
        }
        db.add(
            Record(
                id=saved_id,
                kind=CUSTOMER_SKILL_KIND,
                ip_id=ip_col,
                owner_id=user.id,
                payload=result_payload,
                created_at=ts,
                updated_at=ts,
            )
        )

    # Mark ONLY this chosen revision as saved; leave all other revisions ephemeral!
    chosen["visibility"] = "saved_customer_skill"
    chosen["saved_as_skill_id"] = saved_id
    chosen["saved_as_skill_name"] = clean_name
    sp["revisions"] = revs
    sp["updated_at"] = ts
    sess_row.payload = sp
    flag_modified(sess_row, "payload")
    sess_row.updated_at = ts
    db.commit()
    return result_payload


def list_visible_customer_skills(db, user: User, base_resolver) -> list[dict[str, Any]]:
    """Return ONLY explicitly saved, active customer skills visible to `user` (ready for future member rollout)."""
    rows = db.scalars(
        select(Record).where(Record.kind == CUSTOMER_SKILL_KIND).order_by(Record.updated_at.desc())
    ).all()
    items: list[dict[str, Any]] = []
    user_ips = set(user.ip_ids or [])
    for row in rows:
        cp = dict(row.payload or {})
        if cp.get("status") != "active" or not cp.get("visible_in_creation"):
            continue
        # Future-proof scope visibility check (admin sees all; non-admin sees own/team/authorized IP)
        if user.role != "admin":
            st = cp.get("scope_type") or "user"
            sid = str(cp.get("scope_id") or "")
            if st == "user" and row.owner_id != user.id:
                continue
            if st == "team" and sid != str(user.team_id or ""):
                continue
            if st == "ip" and sid not in user_ips:
                continue
        parent = base_resolver(db, str(cp.get("parent_skill_id") or ""))
        if not parent:
            continue
        # Merge metadata for seamless rendering in the creation picker
        ov = sanitize_overlay(cp.get("overlays"))
        merged_tags = copy.deepcopy(parent.get("tags") or {})
        if ov.get("channel_defaults", {}).get("target_channel"):
            ch = ov["channel_defaults"]["target_channel"]
            cur_ch = list(merged_tags.get("target_channels") or [])
            if ch not in cur_ch:
                cur_ch.insert(0, ch)
            merged_tags["target_channels"] = cur_ch
        items.append({
            "id": cp["id"],
            "name": cp["name"],
            "version": f"c-v{cp.get('version', 1)}",
            "customer_version": int(cp.get("version") or 1),
            "is_customer_skill": True,
            "parent_skill_id": cp.get("parent_skill_id") or "",
            "parent_skill_name": cp.get("parent_skill_name") or parent.get("name") or "",
            "scope_type": cp.get("scope_type") or "user",
            "scope_id": cp.get("scope_id") or "",
            "summary": f"客户级定制（继承自「{parent.get('name')}」，{len(ov.get('prompt_rules') or [])} 条规则覆写）",
            "execution_mode": parent.get("execution_mode") or "cloud_only",
            "compiler_kind": parent.get("compiler_kind") or "",
            "required_packs": list(parent.get("required_packs") or []),
            "optional_packs": list(parent.get("optional_packs") or []),
            "knowledge_policy": {**(parent.get("knowledge_policy") or {}), **(ov.get("knowledge_policy") or {})},
            "tags": merged_tags,
            "overlays": ov,
            "history_count": len(cp.get("history") or []),
            "last_change_note": cp.get("last_change_note") or "",
            "updated_at": cp.get("updated_at") or row.updated_at,
        })
    return items


def rollback_customer_skill(db, cskill_id: str, target_version: int | None = None) -> dict[str, Any]:
    row = db.get(Record, cskill_id)
    if not row or row.kind != CUSTOMER_SKILL_KIND:
        raise HTTPException(404, "客户级 Skill 不存在")
    cp = copy.deepcopy(row.payload or {})
    history = list(cp.get("history") or [])
    if not history:
        raise HTTPException(409, "当前客户级 Skill 尚无历史版本可回滚")
    snap = (
        next((h for h in history if int(h.get("version", -1)) == int(target_version)), None)
        if target_version is not None
        else history[-1]
    )
    if not snap:
        raise HTTPException(404, f"未找到历史版本 v{target_version}")
    ts = now()
    history.append({
        "version": int(cp.get("version") or 1),
        "overlays": cp.get("overlays"),
        "saved_at": cp.get("updated_at") or ts,
        "note": f"回滚前快照 (v{cp.get('version')})",
    })
    cp["version"] = int(cp.get("version") or 1) + 1
    cp["overlays"] = sanitize_overlay(snap.get("overlays"))
    cp["last_change_note"] = f"已回滚至 v{snap.get('version')}"
    cp["history"] = history[-20:]
    cp["updated_at"] = ts
    row.payload = cp
    flag_modified(row, "payload")
    row.updated_at = ts
    db.commit()
    return cp


def delete_customer_skill(db, cskill_id: str) -> dict[str, Any]:
    row = db.get(Record, cskill_id)
    if not row or row.kind != CUSTOMER_SKILL_KIND:
        raise HTTPException(404, "客户级 Skill 不存在")
    cp = copy.deepcopy(row.payload or {})
    cp["status"] = "deleted"
    cp["visible_in_creation"] = False
    cp["updated_at"] = now()
    row.payload = cp
    flag_modified(row, "payload")
    row.updated_at = cp["updated_at"]
    db.commit()
    return {"ok": True, "id": cskill_id}
