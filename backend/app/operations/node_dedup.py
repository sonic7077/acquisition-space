"""Safe same-machine ExecutorNode deduplication and legacy record convergence.

Prevents one physical machine from accumulating multiple client_local ExecutorNode rows:
1. Strong match: same (owner_user_id, node_scope, machine_id).
2. Legacy fallback match: an offline/revoked legacy row with machine_id IS NULL whose
   distinctive hardware signature (hostname + os_platform + arch) matches the active/new row.
3. Lossless atomic merge: transfers is_default, platform_accounts, promoter_accounts,
   pending publish_attempts, active auth_challenges, expires stale commands, writes an
   audit log entry, and deletes the redundant row.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
from typing import Any

from sqlalchemy import select

from ..db import (
    AgentCommand,
    AuthChallenge,
    ExecutorNode,
    PlatformAccount,
    PromoterAccount,
    PublishAttempt,
    VcatActionLog,
    now,
    uid,
)

logger = logging.getLogger(__name__)

NODE_OFFLINE_THRESHOLD_SEC = 90

_GENERIC_HOSTNAMES = frozenset(
    {
        "本机执行端",
        "local-agent",
        "localhost",
        "localhost.localdomain",
        "macbook",
        "macbook air",
        "macbook pro",
        "imac",
        "mac mini",
        "mac studio",
        "desktop",
        "laptop",
        "pc",
        "windows",
        "linux",
        "unknown",
    }
)


def normalize_machine_id(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    cleaned = "".join(ch for ch in raw.strip() if ch.isprintable() and not ch.isspace())
    if not cleaned:
        return None
    return cleaned[:128]


def normalize_hostname(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    cleaned = " ".join(raw.strip().split())
    if not cleaned:
        return None
    return cleaned[:120]


def is_distinctive_hostname(hostname: str | None) -> bool:
    clean = normalize_hostname(hostname)
    if not clean or len(clean) < 2:
        return False
    return clean.lower() not in _GENERIC_HOSTNAMES


def normalize_os_platform(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    val = raw.strip().lower()
    if not val:
        return None
    if val in ("darwin", "macos", "osx", "mac"):
        return "darwin"
    if val.startswith("win"):
        return "windows"
    if val.startswith("linux"):
        return "linux"
    return val[:32]


def normalize_arch(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    val = raw.strip().lower()
    if not val:
        return None
    if val in ("arm64", "aarch64"):
        return "arm64"
    if val in ("x86_64", "amd64", "x64"):
        return "x86_64"
    if val in ("x86", "i386", "i686"):
        return "x86"
    return val[:32]


def extract_node_hw_signature(node: ExecutorNode) -> tuple[str | None, str | None, str | None]:
    caps = node.capabilities_json if isinstance(node.capabilities_json, dict) else {}
    hostname = normalize_hostname(caps.get("hostname"))
    os_platform = normalize_os_platform(caps.get("os_platform"))
    arch = normalize_arch(caps.get("arch"))
    return hostname, os_platform, arch


def hw_signature_key(
    hostname: str | None,
    os_platform: str | None,
    arch: str | None,
) -> tuple[str, str, str] | None:
    clean_host = normalize_hostname(hostname)
    clean_os = normalize_os_platform(os_platform)
    clean_arch = normalize_arch(arch)
    if not is_distinctive_hostname(clean_host) or not clean_os or not clean_arch:
        return None
    return (clean_host.lower(), clean_os, clean_arch)


def is_node_offline_or_revoked(
    node: ExecutorNode,
    *,
    active_poll: bool = False,
    cutoff_iso: str | None = None,
) -> bool:
    if node.status == "revoked":
        return True
    if active_poll:
        return False
    if node.status == "offline":
        return True
    cutoff = cutoff_iso or (datetime.now(timezone.utc) - timedelta(seconds=NODE_OFFLINE_THRESHOLD_SEC)).isoformat()
    return (not node.last_heartbeat_at) or (node.last_heartbeat_at < cutoff)


def node_priority_key(node: ExecutorNode, *, relay_bus: Any = None, cutoff_iso: str | None = None) -> tuple[Any, ...]:
    active_poll = bool(relay_bus and relay_bus.is_long_polling(node.id))
    offline = is_node_offline_or_revoked(node, active_poll=active_poll, cutoff_iso=cutoff_iso)
    return (
        1 if node.status != "revoked" else 0,
        1 if not offline else 0,
        1 if node.status == "online" else 0,
        1 if node.machine_id else 0,
        node.last_heartbeat_at or "",
        1 if getattr(node, "is_default", False) else 0,
        node.updated_at or "",
        node.created_at or "",
    )


def find_legacy_offline_match(
    db,
    *,
    owner_user_id: str,
    node_scope: str,
    hostname: str | None,
    os_platform: str | None,
    arch: str | None,
    relay_bus: Any = None,
    cutoff_iso: str | None = None,
) -> ExecutorNode | None:
    """Find an offline/revoked legacy (machine_id IS NULL) node matching the exact hardware signature."""
    sig = hw_signature_key(hostname, os_platform, arch)
    if not sig or not owner_user_id:
        return None
    cutoff = cutoff_iso or (datetime.now(timezone.utc) - timedelta(seconds=NODE_OFFLINE_THRESHOLD_SEC)).isoformat()
    candidates = list(
        db.scalars(
            select(ExecutorNode).where(
                ExecutorNode.owner_user_id == owner_user_id,
                ExecutorNode.node_scope == node_scope,
                ExecutorNode.transport_mode == "agent_relay",
                ExecutorNode.machine_id.is_(None),
            )
        )
    )
    matched: list[ExecutorNode] = []
    for row in candidates:
        active_poll = bool(relay_bus and relay_bus.is_long_polling(row.id))
        if not is_node_offline_or_revoked(row, active_poll=active_poll, cutoff_iso=cutoff):
            continue
        row_sig = hw_signature_key(*extract_node_hw_signature(row))
        if row_sig == sig:
            matched.append(row)
    if not matched:
        return None
    matched.sort(key=lambda r: node_priority_key(r, relay_bus=relay_bus, cutoff_iso=cutoff), reverse=True)
    return matched[0]


def collect_duplicate_nodes_for(
    db,
    *,
    keep: ExecutorNode,
    relay_bus: Any = None,
    cutoff_iso: str | None = None,
) -> list[ExecutorNode]:
    """Collect redundant sibling rows belonging to the same user and same physical machine as `keep`."""
    if not keep.owner_user_id or keep.transport_mode != "agent_relay":
        return []
    keep_mid = normalize_machine_id(keep.machine_id)
    keep_sig = hw_signature_key(*extract_node_hw_signature(keep))
    if not keep_mid and not keep_sig:
        return []
    cutoff = cutoff_iso or (datetime.now(timezone.utc) - timedelta(seconds=NODE_OFFLINE_THRESHOLD_SEC)).isoformat()
    siblings = list(
        db.scalars(
            select(ExecutorNode).where(
                ExecutorNode.owner_user_id == keep.owner_user_id,
                ExecutorNode.node_scope == keep.node_scope,
                ExecutorNode.transport_mode == "agent_relay",
                ExecutorNode.id != keep.id,
            )
        )
    )
    duplicates: list[ExecutorNode] = []
    for row in siblings:
        row_mid = normalize_machine_id(row.machine_id)
        # 1. Strong match: exact same non-empty machine_id
        if keep_mid and row_mid and row_mid == keep_mid:
            duplicates.append(row)
            continue
        # 2. Legacy fallback match: keep has machine_id, row has machine_id IS NULL,
        #    row is offline/revoked and not newer than keep, and distinctive (hostname, os, arch) matches.
        if keep_mid and not row_mid and keep_sig is not None:
            active_poll = bool(relay_bus and relay_bus.is_long_polling(row.id))
            if not is_node_offline_or_revoked(row, active_poll=active_poll, cutoff_iso=cutoff):
                continue
            if row.last_heartbeat_at and keep.last_heartbeat_at and row.last_heartbeat_at > keep.last_heartbeat_at:
                continue
            row_sig = hw_signature_key(*extract_node_hw_signature(row))
            if row_sig == keep_sig:
                duplicates.append(row)
    return duplicates


def merge_duplicate_nodes_into(
    db,
    keep: ExecutorNode,
    duplicates: list[ExecutorNode],
    *,
    reason: str,
    ts: str | None = None,
) -> list[str]:
    """Losslessly migrate references from duplicate ExecutorNode rows into `keep` and delete the duplicates.

    Caller must run inside an active transaction (BEGIN IMMEDIATE) and commit afterwards.
    Returns the list of deleted duplicate node IDs (for relay_bus notification after commit).
    """
    unique_dups: list[ExecutorNode] = []
    seen: set[str] = {keep.id}
    for dup in duplicates:
        if dup is None or dup.id in seen:
            continue
        seen.add(dup.id)
        unique_dups.append(dup)
    if not unique_dups:
        return []

    now_ts = ts or now()
    merged_ids: list[str] = []
    inherited_default = False
    migrated_accounts = 0
    migrated_promoters = 0
    migrated_attempts = 0
    expired_commands = 0
    migrated_challenges = 0
    keep_name_generic = (not (keep.name or "").strip()) or ((keep.name or "").strip() == "本机执行端")

    for dup in unique_dups:
        if getattr(dup, "is_default", False):
            inherited_default = True
        if keep_name_generic:
            dup_name = (dup.name or "").strip()
            if dup_name and dup_name != "本机执行端":
                keep.name = dup_name[:80]
                keep_name_generic = False

        for acc in db.scalars(select(PlatformAccount).where(PlatformAccount.node_id == dup.id)):
            if not acc.owner_user_id:
                acc.owner_user_id = keep.owner_user_id or dup.owner_user_id or acc.bound_by
            acc.node_id = keep.id
            acc.updated_at = now_ts
            migrated_accounts += 1

        for pa in db.scalars(select(PromoterAccount).where(PromoterAccount.node_id == dup.id)):
            pa.node_id = keep.id
            pa.updated_at = now_ts
            migrated_promoters += 1

        for att in db.scalars(select(PublishAttempt).where(PublishAttempt.node_id == dup.id)):
            if not getattr(att, "node_name_snapshot", None):
                att.node_name_snapshot = dup.name
            if att.state in ("QUEUED", "WAITING_CLIENT_ONLINE"):
                att.node_id = keep.id
                att.updated_at = now_ts
                migrated_attempts += 1

        for cmd in db.scalars(
            select(AgentCommand).where(
                AgentCommand.node_id == dup.id,
                AgentCommand.status.in_(("queued", "leased")),
            )
        ):
            cmd.status = "expired"
            cmd.finished_at = now_ts
            cmd.updated_at = now_ts
            expired_commands += 1

        for ch in db.scalars(
            select(AuthChallenge).where(
                AuthChallenge.node_id == dup.id,
                AuthChallenge.status == "WAITING_SCAN",
            )
        ):
            ch.node_id = keep.id
            ch.updated_at = now_ts
            migrated_challenges += 1

        merged_ids.append(dup.id)
        db.delete(dup)

    if inherited_default and keep.status != "revoked" and keep.node_scope == "client_local":
        if keep.owner_user_id:
            for sib in db.scalars(
                select(ExecutorNode).where(
                    ExecutorNode.owner_user_id == keep.owner_user_id,
                    ExecutorNode.node_scope == "client_local",
                    ExecutorNode.id != keep.id,
                    ExecutorNode.is_default.is_(True),
                )
            ):
                if sib.id not in seen:
                    sib.is_default = False
                    sib.updated_at = now_ts
        keep.is_default = True
        keep.updated_at = now_ts

    db.add(
        VcatActionLog(
            id=uid(),
            actor_id=keep.owner_user_id,
            node_id=keep.id,
            account_id=None,
            action_type="merge_duplicate_node",
            tool_name="local_node_dedup",
            request_summary_json={
                "keep_node_id": keep.id,
                "merged_node_ids": merged_ids,
                "reason": reason,
                "inherited_default": inherited_default,
                "migrated_accounts": migrated_accounts,
                "migrated_promoters": migrated_promoters,
                "migrated_attempts": migrated_attempts,
                "migrated_challenges": migrated_challenges,
                "expired_commands": expired_commands,
            },
            result_status="SUCCEEDED",
            error_message=None,
            duration_ms=0,
            created_at=now_ts,
        )
    )
    return merged_ids


def reconcile_all_duplicate_nodes(session_factory, *, relay_bus: Any = None) -> dict[str, int]:
    """Idempotent startup/maintenance reconciliation of duplicate client_local ExecutorNode rows."""
    merged_total = 0
    groups_merged = 0
    notify_ids: list[str] = []
    cutoff = (datetime.now(timezone.utc) - timedelta(seconds=NODE_OFFLINE_THRESHOLD_SEC)).isoformat()
    ts = now()

    with session_factory() as db:
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        all_rows = list(
            db.scalars(
                select(ExecutorNode).where(
                    ExecutorNode.transport_mode == "agent_relay",
                    ExecutorNode.node_scope == "client_local",
                    ExecutorNode.owner_user_id.is_not(None),
                )
            )
        )
        by_owner: dict[str, list[ExecutorNode]] = {}
        for row in all_rows:
            if row.owner_user_id:
                by_owner.setdefault(row.owner_user_id, []).append(row)

        deleted_ids: set[str] = set()
        for _owner_id, rows in by_owner.items():
            if len(rows) < 2:
                continue

            # Phase 1: Strong match by machine_id
            by_mid: dict[str, list[ExecutorNode]] = {}
            for r in rows:
                mid = normalize_machine_id(r.machine_id)
                if mid:
                    by_mid.setdefault(mid, []).append(r)
            for _mid, group in by_mid.items():
                if len(group) < 2:
                    continue
                group.sort(key=lambda r: node_priority_key(r, relay_bus=relay_bus, cutoff_iso=cutoff), reverse=True)
                keep = group[0]
                dups = [r for r in group[1:] if r.id not in deleted_ids]
                if dups:
                    mids = merge_duplicate_nodes_into(db, keep, dups, reason="startup_same_machine_id", ts=ts)
                    deleted_ids.update(mids)
                    notify_ids.extend(mids)
                    merged_total += len(mids)
                    groups_merged += 1

            # Phase 2: Legacy fallback match (machine_id IS NULL offline rows matching a machine_id-bearing row)
            remaining = [r for r in rows if r.id not in deleted_ids]
            anchors = [r for r in remaining if normalize_machine_id(r.machine_id) and r.status != "revoked"]
            anchors.sort(key=lambda r: node_priority_key(r, relay_bus=relay_bus, cutoff_iso=cutoff), reverse=True)
            for keep in anchors:
                if keep.id in deleted_ids:
                    continue
                keep_sig = hw_signature_key(*extract_node_hw_signature(keep))
                if keep_sig is None:
                    continue
                legacy_dups: list[ExecutorNode] = []
                for cand in remaining:
                    if cand.id == keep.id or cand.id in deleted_ids:
                        continue
                    if normalize_machine_id(cand.machine_id):
                        continue
                    active_poll = bool(relay_bus and relay_bus.is_long_polling(cand.id))
                    if not is_node_offline_or_revoked(cand, active_poll=active_poll, cutoff_iso=cutoff):
                        continue
                    if cand.last_heartbeat_at and keep.last_heartbeat_at and cand.last_heartbeat_at > keep.last_heartbeat_at:
                        continue
                    if hw_signature_key(*extract_node_hw_signature(cand)) == keep_sig:
                        legacy_dups.append(cand)
                if legacy_dups:
                    mids = merge_duplicate_nodes_into(db, keep, legacy_dups, reason="startup_legacy_hw_match", ts=ts)
                    deleted_ids.update(mids)
                    notify_ids.extend(mids)
                    merged_total += len(mids)
                    groups_merged += 1

        db.commit()

    if relay_bus is not None:
        for rid in notify_ids:
            try:
                relay_bus.notify_command(rid)
            except Exception:
                pass
    if merged_total > 0:
        logger.info("Startup node dedup merged %d duplicate node(s) across %d group(s)", merged_total, groups_merged)
    return {"merged_nodes": merged_total, "merged_groups": groups_merged}
