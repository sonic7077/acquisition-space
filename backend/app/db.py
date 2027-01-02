"""Persistent storage. JSON documents retain explicit version fields for optimistic writes."""
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
from uuid import uuid4
import weakref
from zoneinfo import ZoneInfo
from sqlalchemy import create_engine, event, String, Text, JSON, Integer, Boolean, Float, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker
from sqlalchemy.pool import NullPool


def now():
    return datetime.now(timezone.utc).isoformat()


def business_today():
    return datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()


def uid():
    return uuid4().hex


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = 'users'
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    username: Mapped[str] = mapped_column(String, unique=True)
    name: Mapped[str] = mapped_column(String)
    password_hash: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(String)
    team_id: Mapped[str | None] = mapped_column(String, nullable=True)
    ip_ids: Mapped[list] = mapped_column(JSON, default=list)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    failures: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[str | None] = mapped_column(String, nullable=True)


class LoginSession(Base):
    __tablename__ = 'sessions'
    id: Mapped[str] = mapped_column(String, primary_key=True)
    user_id: Mapped[str] = mapped_column(String, index=True)
    expires_at: Mapped[str] = mapped_column(String)


class Record(Base):
    __tablename__ = 'records'
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    kind: Mapped[str] = mapped_column(String, index=True)
    ip_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    owner_id: Mapped[str | None] = mapped_column(String, nullable=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[str] = mapped_column(String, default=now)
    updated_at: Mapped[str] = mapped_column(String, default=now)


def live_record(row, kind):
    return row is not None and row.kind == kind and not row.payload.get('deleted_at')


def mark_deleted(row, actor_id):
    timestamp = now()
    row.payload = {**row.payload, 'deleted_at': timestamp, 'deleted_by': actor_id}
    row.updated_at = timestamp


class ExecutorNode(Base):
    __tablename__ = 'executor_nodes'
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    name: Mapped[str] = mapped_column(String)
    provider: Mapped[str] = mapped_column(String, default='vcat')
    node_scope: Mapped[str] = mapped_column(String, index=True)  # server_direct | server_relay | client_local
    owner_user_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    machine_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    transport_mode: Mapped[str] = mapped_column(String)  # direct_http | agent_relay
    mcp_url: Mapped[str | None] = mapped_column(String, nullable=True)
    token_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    secret_hash: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    status: Mapped[str] = mapped_column(String, default='offline')  # online | offline | mcp_error | revoked
    revoked_at: Mapped[str | None] = mapped_column(String, nullable=True)
    vcat_version: Mapped[str | None] = mapped_column(String, nullable=True)
    last_heartbeat_at: Mapped[str | None] = mapped_column(String, nullable=True)
    capabilities_json: Mapped[dict] = mapped_column(JSON, default=dict)
    active_promoter_user_id: Mapped[str | None] = mapped_column(String, nullable=True)
    active_promoter_sub_id: Mapped[str | None] = mapped_column(String, nullable=True)
    active_promoter_label: Mapped[str | None] = mapped_column(String, nullable=True)
    detected_promoter_accounts_json: Mapped[list] = mapped_column(JSON, default=list)
    upload_key_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    storage_pool_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    storage_pool_type: Mapped[str] = mapped_column(String, default='local')  # local | shared
    mount_root: Mapped[str | None] = mapped_column(Text, nullable=True)
    mount_healthy: Mapped[bool] = mapped_column(Boolean, default=True)
    network_profile_json: Mapped[dict] = mapped_column(JSON, default=dict)
    egress_ip: Mapped[str | None] = mapped_column(String, nullable=True)
    lan_zone: Mapped[str | None] = mapped_column(String, nullable=True)
    is_activated: Mapped[bool] = mapped_column(Boolean, default=False)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[str] = mapped_column(String, default=now)
    updated_at: Mapped[str] = mapped_column(String, default=now, onupdate=now)


class NodeLinkMetric(Base):
    __tablename__ = 'node_link_metrics'
    __table_args__ = (UniqueConstraint('src_node_id', 'dst_node_id', name='uq_node_link_src_dst'),)
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    src_node_id: Mapped[str] = mapped_column(String, index=True)
    dst_node_id: Mapped[str] = mapped_column(String, index=True)
    reachable: Mapped[bool] = mapped_column(Boolean, default=False)
    link_type: Mapped[str] = mapped_column(String, default='none')  # lan | wan | p2p_ice | none
    best_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    rtt_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    est_mbps: Mapped[float | None] = mapped_column(Float, nullable=True)
    probed_at: Mapped[str] = mapped_column(String, default=now)


class NetworkRouteCache(Base):
    __tablename__ = 'network_route_cache'
    __table_args__ = (UniqueConstraint('client_network_key', 'node_id', name='uq_net_route_key_node'),)
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    client_network_key: Mapped[str] = mapped_column(String, index=True)
    node_id: Mapped[str] = mapped_column(String, index=True)
    endpoint_kind: Mapped[str] = mapped_column(String, default='lan_http')  # loopback | lan_https | lan_http | wan
    endpoint_url: Mapped[str] = mapped_column(Text, default='')
    ema_mbps: Mapped[float] = mapped_column(Float, default=0.0)
    success_count: Mapped[int] = mapped_column(Integer, default=0)
    last_success_at: Mapped[str] = mapped_column(String, default=now)


class AssetReplica(Base):
    __tablename__ = 'asset_replicas'
    __table_args__ = (UniqueConstraint('asset_id', 'storage_pool_id', name='uq_asset_replica_asset_pool'),)
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    asset_id: Mapped[str] = mapped_column(String, index=True)
    storage_pool_id: Mapped[str] = mapped_column(String, index=True)
    writer_node_id: Mapped[str] = mapped_column(String, index=True)
    role: Mapped[str] = mapped_column(String, default='primary')  # primary | standby | on_demand
    relative_path: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String)
    bytes: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String, default='ready', index=True)  # uploading | ready | syncing | missing | pending_delete | deleted | failed
    verified_at: Mapped[str | None] = mapped_column(String, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(String, default=now)
    updated_at: Mapped[str] = mapped_column(String, default=now, onupdate=now)


class AssetReplicationJob(Base):
    __tablename__ = 'asset_replication_jobs'
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    asset_id: Mapped[str] = mapped_column(String, index=True)
    source_pool_id: Mapped[str] = mapped_column(String, index=True)
    target_pool_id: Mapped[str] = mapped_column(String, index=True)
    source_node_id: Mapped[str] = mapped_column(String, index=True)
    target_node_id: Mapped[str] = mapped_column(String, index=True)
    direction: Mapped[str] = mapped_column(String, default='pull')  # push | pull | p2p
    link_type: Mapped[str] = mapped_column(String, default='lan')  # lan | wan | p2p_ice
    status: Mapped[str] = mapped_column(String, default='queued', index=True)  # queued | running | succeeded | failed | unreachable_peer
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_retry_at: Mapped[str | None] = mapped_column(String, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(String, default=now)
    updated_at: Mapped[str] = mapped_column(String, default=now, onupdate=now)


class AgentPairCode(Base):
    __tablename__ = 'agent_pair_codes'
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    code_hash: Mapped[str] = mapped_column(String, unique=True, index=True)
    node_scope: Mapped[str] = mapped_column(String)  # server_relay | client_local
    owner_user_id: Mapped[str | None] = mapped_column(String, nullable=True)
    label: Mapped[str] = mapped_column(String, default='')
    expires_at: Mapped[str] = mapped_column(String)
    used_at: Mapped[str | None] = mapped_column(String, nullable=True)
    created_by: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[str] = mapped_column(String, default=now)


class PromoterAccount(Base):
    __tablename__ = 'promoter_accounts'
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    provider: Mapped[str] = mapped_column(String, default='vcat', index=True)
    external_user_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    external_sub_id: Mapped[str | None] = mapped_column(String, nullable=True)
    nickname: Mapped[str] = mapped_column(String, default='')
    username: Mapped[str | None] = mapped_column(String, nullable=True)
    masked_mobile: Mapped[str | None] = mapped_column(String, nullable=True)
    remark: Mapped[str] = mapped_column(String, default='')
    avatar: Mapped[str | None] = mapped_column(Text, nullable=True)
    node_id: Mapped[str] = mapped_column(String, index=True)
    owner_scope: Mapped[str] = mapped_column(String, default='team_shared')  # team_shared | personal
    owner_user_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    identity_source: Mapped[str] = mapped_column(String, default='local_probe')  # local_probe | manual_fallback
    capabilities_json: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String, default='active')  # active | disabled
    deactivated_at: Mapped[str | None] = mapped_column(String, nullable=True)
    activated_by: Mapped[str | None] = mapped_column(String, nullable=True)
    activated_at: Mapped[str | None] = mapped_column(String, nullable=True)
    last_seen_at: Mapped[str | None] = mapped_column(String, nullable=True)
    last_synced_at: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[str] = mapped_column(String, default=now)
    updated_at: Mapped[str] = mapped_column(String, default=now, onupdate=now)


class PlatformAccount(Base):
    __tablename__ = 'platform_accounts'
    __table_args__ = (UniqueConstraint('promoter_account_id', 'vendor_uid', name='uq_platform_account_promoter_vendor'),)
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    node_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    promoter_account_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    owner_user_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    vendor_uid: Mapped[str] = mapped_column(String, index=True)
    platform: Mapped[str] = mapped_column(String, index=True)
    platform_name: Mapped[str] = mapped_column(String, default='')
    nickname: Mapped[str] = mapped_column(String, default='')
    avatar: Mapped[str | None] = mapped_column(Text, nullable=True)
    source: Mapped[str] = mapped_column(String, default='promoter_import')  # promoter_import | web_iframe
    group_name: Mapped[str | None] = mapped_column(String, nullable=True)
    tags_json: Mapped[list] = mapped_column(JSON, default=list)
    remark: Mapped[str] = mapped_column(String, default='')
    fans_total: Mapped[int | None] = mapped_column(Integer, nullable=True)
    team_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    ip_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    login_status: Mapped[str] = mapped_column(String, default='未知')
    login_checked_at: Mapped[str | None] = mapped_column(String, nullable=True)
    last_active_probe_at: Mapped[str | None] = mapped_column(String, nullable=True)
    login_status_source: Mapped[str] = mapped_column(String, default='')
    login_expired_at: Mapped[str | None] = mapped_column(String, nullable=True)
    last_login_sub_type: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    last_verified_at: Mapped[str | None] = mapped_column(String, nullable=True)
    verify_summary_json: Mapped[dict] = mapped_column(JSON, default=dict)
    bound_by: Mapped[str | None] = mapped_column(String, nullable=True)
    account_status: Mapped[str] = mapped_column(String, default='active')  # active | disabled | deleted | removed
    disabled_at: Mapped[str | None] = mapped_column(String, nullable=True)
    deleted_at: Mapped[str | None] = mapped_column(String, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    removed_at: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[str] = mapped_column(String, default=now)
    updated_at: Mapped[str] = mapped_column(String, default=now, onupdate=now)


class PublishTarget(Base):
    __tablename__ = 'publish_targets'
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    schedule_id: Mapped[str] = mapped_column(String, index=True)
    ip_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    draft_id: Mapped[str] = mapped_column(String, index=True)
    draft_version: Mapped[int] = mapped_column(Integer)
    account_id: Mapped[str] = mapped_column(String, index=True)
    platform: Mapped[str] = mapped_column(String)
    content_type: Mapped[str] = mapped_column(String, default='video')  # video | pics | wechat_draft
    schedule_owner: Mapped[str] = mapped_column(String, default='server')  # server | platform
    approved_snapshot_json: Mapped[dict] = mapped_column(JSON, default=dict)
    snapshot_hash: Mapped[str] = mapped_column(String)
    planned_at_utc: Mapped[str] = mapped_column(String, index=True)
    execution_mode: Mapped[str] = mapped_column(String, default='publish')  # draft | publish | manual
    schedule_mode: Mapped[str] = mapped_column(String, default='auto_publish')  # auto_publish | scheduled_draft | immediate_draft
    prepublish_lead_minutes: Mapped[int] = mapped_column(Integer, default=120)
    prepublish_at_utc: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    vcat_draft_id: Mapped[str | None] = mapped_column(String, nullable=True)
    draft_pushed_at_utc: Mapped[str | None] = mapped_column(String, nullable=True)
    published_at_utc: Mapped[str | None] = mapped_column(String, nullable=True)
    draft_retry_count: Mapped[int] = mapped_column(Integer, default=0)
    next_draft_retry_at_utc: Mapped[str | None] = mapped_column(String, nullable=True)
    last_error_stage: Mapped[str | None] = mapped_column(String, nullable=True)
    status: Mapped[str] = mapped_column(String, default='QUEUED', index=True)
    created_by: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[str] = mapped_column(String, default=now)
    updated_at: Mapped[str] = mapped_column(String, default=now, onupdate=now)


class PublishEvent(Base):
    __tablename__ = 'publish_events'
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    schedule_id: Mapped[str] = mapped_column(String, index=True)
    target_id: Mapped[str] = mapped_column(String, index=True)
    attempt_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    event_type: Mapped[str] = mapped_column(String, index=True)
    from_planned_at_utc: Mapped[str | None] = mapped_column(String, nullable=True)
    to_planned_at_utc: Mapped[str | None] = mapped_column(String, nullable=True)
    status_after: Mapped[str] = mapped_column(String, default='pending')
    actor: Mapped[str | None] = mapped_column(String, nullable=True)
    detail_json: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[str] = mapped_column(String, default=now, index=True)


class PublishAttempt(Base):
    __tablename__ = 'publish_attempts'
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    target_id: Mapped[str] = mapped_column(String, index=True)
    attempt_no: Mapped[int] = mapped_column(Integer, default=1)
    idempotency_key: Mapped[str] = mapped_column(String, unique=True, index=True)
    state: Mapped[str] = mapped_column(String, default='QUEUED', index=True)
    node_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    node_name_snapshot: Mapped[str | None] = mapped_column(String, nullable=True)
    lease_until: Mapped[str | None] = mapped_column(String, nullable=True)
    submit_started_at: Mapped[str | None] = mapped_column(String, nullable=True)
    vendor_local_id: Mapped[str | None] = mapped_column(String, nullable=True)
    vendor_draft_id: Mapped[str | None] = mapped_column(String, nullable=True)
    vendor_batch_name: Mapped[str | None] = mapped_column(String, nullable=True)
    platform_post_id: Mapped[str | None] = mapped_column(String, nullable=True)
    evidence_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    remote_status: Mapped[str | None] = mapped_column(String, nullable=True)
    verification_status: Mapped[str] = mapped_column(String, default='pending')
    verification_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_verified_at: Mapped[str | None] = mapped_column(String, nullable=True)
    last_progress_at: Mapped[str | None] = mapped_column(String, nullable=True)
    verify_attempts: Mapped[int] = mapped_column(Integer, default=0)
    error_class: Mapped[str | None] = mapped_column(String, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[str] = mapped_column(String, default=now)
    updated_at: Mapped[str] = mapped_column(String, default=now, onupdate=now)


class AgentCommand(Base):
    __tablename__ = 'agent_commands'
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    action_id: Mapped[str] = mapped_column(String, unique=True, index=True)
    node_id: Mapped[str] = mapped_column(String, index=True)
    tool_name: Mapped[str] = mapped_column(String)
    arguments_json: Mapped[dict] = mapped_column(JSON, default=dict)
    media_refs_json: Mapped[list] = mapped_column(JSON, default=list)
    lane: Mapped[str] = mapped_column(String, default='throttled', index=True)
    priority: Mapped[int] = mapped_column(Integer, default=50, index=True)
    expires_at: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    requires_rate_limit: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String, default='queued', index=True)
    lease_until: Mapped[str | None] = mapped_column(String, nullable=True)
    progress_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    result_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[str] = mapped_column(String, default=now)
    updated_at: Mapped[str] = mapped_column(String, default=now, onupdate=now)
    finished_at: Mapped[str | None] = mapped_column(String, nullable=True)


class AuthChallenge(Base):
    __tablename__ = 'auth_challenges'
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    node_id: Mapped[str] = mapped_column(String, index=True)
    account_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    target_id: Mapped[str | None] = mapped_column(String, nullable=True)
    platform: Mapped[str] = mapped_column(String)
    challenge_type: Mapped[str] = mapped_column(String)  # new_account_iframe | channels_face_verify
    status: Mapped[str] = mapped_column(String, default='WAITING_SCAN', index=True)
    vendor_link_id: Mapped[str | None] = mapped_column(String, nullable=True)
    encrypted_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    baseline_accounts_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    expires_at: Mapped[str] = mapped_column(String)
    created_by: Mapped[str | None] = mapped_column(String, nullable=True)
    completed_by: Mapped[str | None] = mapped_column(String, nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[str] = mapped_column(String, default=now)
    updated_at: Mapped[str] = mapped_column(String, default=now, onupdate=now)


class PublishedPost(Base):
    __tablename__ = 'published_posts'
    __table_args__ = (UniqueConstraint('platform', 'vendor_uid', 'vendor_post_id', name='uq_post_platform_uid_pid'),)
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    platform: Mapped[str] = mapped_column(String, index=True)
    account_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    ip_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    vendor_uid: Mapped[str] = mapped_column(String, index=True)
    vendor_post_id: Mapped[str] = mapped_column(String, index=True)
    draft_id: Mapped[str | None] = mapped_column(String, nullable=True)
    target_id: Mapped[str | None] = mapped_column(String, nullable=True)
    title: Mapped[str] = mapped_column(String, default='')
    desc: Mapped[str | None] = mapped_column(Text, nullable=True)
    cover_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    url: Mapped[str | None] = mapped_column(Text, nullable=True)
    visibility: Mapped[str | None] = mapped_column(String, nullable=True)
    publish_status: Mapped[str] = mapped_column(String, default='published')
    post_time_utc: Mapped[str | None] = mapped_column(String, nullable=True)
    last_synced_at: Mapped[str] = mapped_column(String, default=now)
    created_at: Mapped[str] = mapped_column(String, default=now)
    updated_at: Mapped[str] = mapped_column(String, default=now, onupdate=now)


class MetricSnapshot(Base):
    __tablename__ = 'metric_snapshots'
    __table_args__ = (UniqueConstraint('subject_type', 'subject_id', 'observed_date', 'metric_type', name='uq_metric_subject_date_type'),)
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    subject_type: Mapped[str] = mapped_column(String, index=True)  # account | post
    subject_id: Mapped[str] = mapped_column(String, index=True)
    ip_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    observed_date: Mapped[str] = mapped_column(String, index=True)
    metric_type: Mapped[str] = mapped_column(String, default='cumulative')
    views: Mapped[int | None] = mapped_column(Integer, nullable=True)
    likes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    comments: Mapped[int | None] = mapped_column(Integer, nullable=True)
    forwards: Mapped[int | None] = mapped_column(Integer, nullable=True)
    favorites: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fans_total: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fans_add: Mapped[int | None] = mapped_column(Integer, nullable=True)
    full_view_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    avg_view_sec: Mapped[float | None] = mapped_column(Float, nullable=True)
    updated_at: Mapped[str] = mapped_column(String, default=now, onupdate=now)


class VcatActionLog(Base):
    __tablename__ = 'vcat_action_logs'
    id: Mapped[str] = mapped_column(String, primary_key=True, default=uid)
    actor_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    node_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    account_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    action_type: Mapped[str] = mapped_column(String)
    tool_name: Mapped[str] = mapped_column(String)
    request_summary_json: Mapped[dict] = mapped_column(JSON, default=dict)
    result_status: Mapped[str] = mapped_column(String)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[str] = mapped_column(String, default=now)


def _close_quietly(conn) -> None:
    try:
        conn.close()
    except Exception:
        pass


def database(path):
    is_memory = str(path) == ':memory:'
    is_fresh_db = is_memory
    if not is_memory:
        try:
            db_file = Path(path)
            is_fresh_db = (not db_file.exists()) or db_file.stat().st_size == 0
        except OSError:
            is_fresh_db = False
    fast_sqlite = os.environ.get('ACQUISITION_TEST_FAST_SQLITE') == '1'
    engine_kwargs = {'connect_args': {'check_same_thread': False, 'timeout': 30}}
    if not is_memory:
        # File-based SQLite handles concurrent multi-threaded FastAPI workers best with NullPool:
        # each Session opens a lightweight local handle (<0.1ms) and closes immediately on exit,
        # preventing SQLAlchemy 2.0's default QueuePool(5+10=15) exhaustion and re-entrant deadlocks.
        engine_kwargs['poolclass'] = NullPool
    engine = create_engine(f'sqlite:///{path}', **engine_kwargs)

    @event.listens_for(engine, 'connect')
    def configure(dbapi, _):
        # Connection-local pragmas only (lock-free); persistent WAL mode is configured once at startup below.
        dbapi.execute('PRAGMA busy_timeout=30000')
        dbapi.execute('PRAGMA synchronous=OFF' if fast_sqlite else 'PRAGMA synchronous=NORMAL')
        dbapi.execute('PRAGMA foreign_keys=ON')
        dbapi.execute('PRAGMA temp_store=MEMORY')

    if not is_memory:
        with engine.connect() as conn:
            conn.exec_driver_sql('PRAGMA journal_mode=WAL')
            conn.exec_driver_sql('PRAGMA wal_autocheckpoint=1000')
    Base.metadata.create_all(engine)

    def _run_legacy_migrations(conn):
        added_cols: set[tuple[str, str]] = set()
        for table, column, col_type in (
            ('executor_nodes', 'owner_user_id', 'TEXT'),
            ('executor_nodes', 'machine_id', 'TEXT'),
            ('executor_nodes', 'last_heartbeat_at', 'TEXT'),
            ('executor_nodes', 'created_at', 'TEXT'),
            ('executor_nodes', 'updated_at', 'TEXT'),
            ('executor_nodes', 'revoked_at', 'TEXT'),
            ('executor_nodes', 'provider', "TEXT DEFAULT 'vcat'"),
            ('executor_nodes', 'active_promoter_user_id', 'TEXT'),
            ('executor_nodes', 'active_promoter_sub_id', 'TEXT'),
            ('executor_nodes', 'active_promoter_label', 'TEXT'),
            ('executor_nodes', 'detected_promoter_accounts_json', "JSON DEFAULT '[]'"),
            ('executor_nodes', 'upload_key_encrypted', 'TEXT'),
            ('executor_nodes', 'storage_pool_id', 'TEXT'),
            ('executor_nodes', 'storage_pool_type', "TEXT DEFAULT 'local'"),
            ('executor_nodes', 'mount_root', 'TEXT'),
            ('executor_nodes', 'mount_healthy', 'BOOLEAN DEFAULT 1'),
            ('executor_nodes', 'network_profile_json', "JSON DEFAULT '{}'"),
            ('executor_nodes', 'egress_ip', 'TEXT'),
            ('executor_nodes', 'lan_zone', 'TEXT'),
            ('executor_nodes', 'is_activated', 'BOOLEAN DEFAULT 0'),
            ('executor_nodes', 'is_default', 'BOOLEAN DEFAULT 0'),
            ('promoter_accounts', 'deactivated_at', 'TEXT'),
            ('platform_accounts', 'removed_at', 'TEXT'),
            ('platform_accounts', 'owner_user_id', 'TEXT'),
            ('platform_accounts', 'bound_by', 'TEXT'),
            ('platform_accounts', 'account_status', "TEXT DEFAULT 'active'"),
            ('platform_accounts', 'disabled_at', 'TEXT'),
            ('platform_accounts', 'deleted_at', 'TEXT'),
            ('platform_accounts', 'promoter_account_id', 'TEXT'),
            ('platform_accounts', 'source', "TEXT DEFAULT 'promoter_import'"),
            ('platform_accounts', 'group_name', 'TEXT'),
            ('platform_accounts', 'tags_json', "JSON DEFAULT '[]'"),
            ('platform_accounts', 'remark', "TEXT DEFAULT ''"),
            ('platform_accounts', 'fans_total', 'INTEGER'),
            ('platform_accounts', 'login_checked_at', 'TEXT'),
            ('platform_accounts', 'last_active_probe_at', 'TEXT'),
            ('platform_accounts', 'login_status_source', "TEXT DEFAULT ''"),
            ('platform_accounts', 'login_expired_at', 'TEXT'),
            ('platform_accounts', 'last_login_sub_type', 'INTEGER'),
            ('auth_challenges', 'vendor_link_id', 'TEXT'),
            ('auth_challenges', 'baseline_accounts_json', 'JSON'),
            ('publish_targets', 'schedule_mode', "TEXT DEFAULT 'auto_publish'"),
            ('publish_targets', 'prepublish_lead_minutes', 'INTEGER DEFAULT 120'),
            ('publish_targets', 'prepublish_at_utc', 'TEXT'),
            ('publish_targets', 'vcat_draft_id', 'TEXT'),
            ('publish_targets', 'draft_pushed_at_utc', 'TEXT'),
            ('publish_targets', 'published_at_utc', 'TEXT'),
            ('publish_targets', 'draft_retry_count', 'INTEGER DEFAULT 0'),
            ('publish_targets', 'next_draft_retry_at_utc', 'TEXT'),
            ('publish_targets', 'last_error_stage', 'TEXT'),
            ('publish_attempts', 'vendor_batch_name', 'TEXT'),
            ('publish_attempts', 'remote_status', 'TEXT'),
            ('publish_attempts', 'verification_status', "TEXT DEFAULT 'pending'"),
            ('publish_attempts', 'verification_detail', 'TEXT'),
            ('publish_attempts', 'last_verified_at', 'TEXT'),
            ('publish_attempts', 'last_progress_at', 'TEXT'),
            ('publish_attempts', 'verify_attempts', 'INTEGER DEFAULT 0'),
            ('publish_attempts', 'node_name_snapshot', 'TEXT'),
            ('agent_commands', 'progress_json', 'JSON'),
            ('agent_commands', 'lane', "TEXT DEFAULT 'throttled'"),
            ('agent_commands', 'priority', 'INTEGER DEFAULT 50'),
            ('agent_commands', 'expires_at', 'TEXT'),
            ('agent_commands', 'requires_rate_limit', 'INTEGER DEFAULT 1'),
        ):
            cols = {row[1] for row in conn.exec_driver_sql(f'PRAGMA table_info({table})').fetchall()}
            if column not in cols:
                conn.exec_driver_sql(f'ALTER TABLE {table} ADD COLUMN {column} {col_type}')
                added_cols.add((table, column))
        if ('executor_nodes', 'machine_id') in added_cols:
            conn.exec_driver_sql('CREATE INDEX IF NOT EXISTS ix_executor_nodes_machine_id ON executor_nodes (machine_id)')
        # Migrate legacy platform_accounts where node_id had NOT NULL constraint
        pa_info = conn.exec_driver_sql('PRAGMA table_info(platform_accounts)').fetchall()
        node_id_col = next((row for row in pa_info if row[1] == 'node_id'), None)
        if node_id_col is not None and int(node_id_col[3] or 0) == 1:
            old_cols_set = {row[1] for row in pa_info}
            conn.exec_driver_sql('DROP TABLE IF EXISTS platform_accounts__old_mig')
            conn.exec_driver_sql('ALTER TABLE platform_accounts RENAME TO platform_accounts__old_mig')
            for (idx_name,) in conn.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='platform_accounts__old_mig' AND sql IS NOT NULL"
            ).fetchall():
                conn.exec_driver_sql(f'DROP INDEX IF EXISTS "{idx_name}"')
            PlatformAccount.__table__.create(conn)
            new_info = conn.exec_driver_sql('PRAGMA table_info(platform_accounts)').fetchall()
            ts_mig = now()
            notnull_defaults = {
                'platform_name': "''",
                'nickname': "''",
                'source': "'promoter_import'",
                'tags_json': "'[]'",
                'remark': "''",
                'login_status': "'未知'",
                'login_status_source': "''",
                'is_verified': '0',
                'verify_summary_json': "'{}'",
                'account_status': "'active'",
                'active': '1',
                'created_at': f"'{ts_mig}'",
                'updated_at': f"'{ts_mig}'",
            }
            target_cols: list[str] = []
            select_exprs: list[str] = []
            for row in new_info:
                col_name = row[1]
                if col_name in old_cols_set:
                    target_cols.append(f'"{col_name}"')
                    if col_name in notnull_defaults:
                        select_exprs.append(f'COALESCE("{col_name}", {notnull_defaults[col_name]})')
                    else:
                        select_exprs.append(f'"{col_name}"')
                elif col_name in notnull_defaults:
                    target_cols.append(f'"{col_name}"')
                    select_exprs.append(notnull_defaults[col_name])
            conn.exec_driver_sql(
                f'INSERT INTO platform_accounts ({", ".join(target_cols)}) '
                f'SELECT {", ".join(select_exprs)} FROM platform_accounts__old_mig'
            )
            conn.exec_driver_sql('DROP TABLE platform_accounts__old_mig')
        conn.exec_driver_sql("""
            UPDATE platform_accounts
            SET owner_user_id = COALESCE(
                (SELECT COALESCE(owner_user_id, activated_by) FROM promoter_accounts
                 WHERE id = platform_accounts.promoter_account_id),
                (SELECT owner_user_id FROM executor_nodes WHERE id = platform_accounts.node_id),
                bound_by
            )
            WHERE owner_user_id IS NULL
        """)
        conn.exec_driver_sql("""
            UPDATE executor_nodes
            SET storage_pool_id = 'local:' || id
            WHERE storage_pool_id IS NULL OR storage_pool_id = ''
        """)
        if ('executor_nodes', 'is_activated') in added_cols:
            conn.exec_driver_sql("""
                UPDATE executor_nodes
                SET is_activated = 1
                WHERE id = 'server-direct-default'
                   OR id IN (SELECT DISTINCT node_id FROM promoter_accounts WHERE status = 'active' AND node_id IS NOT NULL)
            """)
        # Ensure every user with active client_local nodes has a default node
        owners_without_default = [
            row[0]
            for row in conn.exec_driver_sql("""
                SELECT DISTINCT owner_user_id
                FROM executor_nodes
                WHERE node_scope = 'client_local'
                  AND status != 'revoked'
                  AND owner_user_id IS NOT NULL
                  AND owner_user_id NOT IN (
                      SELECT DISTINCT owner_user_id
                      FROM executor_nodes
                      WHERE node_scope = 'client_local'
                        AND status != 'revoked'
                        AND is_default = 1
                        AND owner_user_id IS NOT NULL
                  )
            """).fetchall()
        ]
        for owner_uid in owners_without_default:
            pick = conn.exec_driver_sql(
                """
                SELECT id FROM executor_nodes
                WHERE owner_user_id = ?
                  AND node_scope = 'client_local'
                  AND status != 'revoked'
                ORDER BY COALESCE(last_heartbeat_at, updated_at, created_at) DESC
                LIMIT 1
                """,
                (owner_uid,),
            ).fetchone()
            if pick:
                conn.exec_driver_sql('UPDATE executor_nodes SET is_default = 1 WHERE id = ?', (pick[0],))
        # Composite indexes for frequent kind + chronological notification / feed / worker status queries.
        conn.exec_driver_sql('CREATE INDEX IF NOT EXISTS ix_records_kind_updated_at ON records (kind, updated_at)')
        conn.exec_driver_sql('CREATE INDEX IF NOT EXISTS ix_records_kind_created_at ON records (kind, created_at)')
        conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_records_kind_status ON records (kind, json_extract(payload, '$.status'))")

    with engine.begin() as conn:
        if is_fresh_db:
            # 全新建库时 Base.metadata.create_all 已生成最新列结构，只需补充复合索引即可。
            conn.exec_driver_sql('CREATE INDEX IF NOT EXISTS ix_records_kind_updated_at ON records (kind, updated_at)')
            conn.exec_driver_sql('CREATE INDEX IF NOT EXISTS ix_records_kind_created_at ON records (kind, created_at)')
            conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_records_kind_status ON records (kind, json_extract(payload, '$.status'))")
        else:
            _run_legacy_migrations(conn)
    if not is_memory:
        # Keep one idle WAL anchor handle open (with zero active transaction/locks) so SQLite
        # retains -wal/-shm while NullPool closes request connections immediately. This prevents
        # external read-only backup tools (?mode=ro) from failing when -shm is unlinked during idle gaps.
        anchor = sqlite3.connect(str(path), check_same_thread=False, timeout=30)
        anchor.execute('SELECT count(*) FROM sqlite_master').fetchone()
        anchor.commit()
        engine._wal_anchor = anchor  # type: ignore[attr-defined]
        weakref.finalize(engine, _close_quietly, anchor)
        orig_dispose = engine.dispose

        def _dispose_with_anchor(close: bool = True) -> None:
            _close_quietly(anchor)
            orig_dispose(close=close)

        engine.dispose = _dispose_with_anchor  # type: ignore[method-assign]
    return engine, sessionmaker(engine, expire_on_commit=False)


def as_record(row):
    return {**row.payload, 'id': row.id, 'ip_id': row.ip_id, 'created_at': row.created_at, 'updated_at': row.updated_at}


def resolve_live_material_draft_counts(db) -> dict[str, int]:
    """Return {material_id: live_draft_count} including derivative drafts via parent/root_draft_id."""
    from sqlalchemy import func, select

    rows = db.execute(
        select(
            Record.id,
            func.json_extract(Record.payload, '$.material_id'),
            func.json_extract(Record.payload, '$.parent_draft_id'),
            func.json_extract(Record.payload, '$.root_draft_id'),
        ).where(
            Record.kind == 'drafts',
            func.json_extract(Record.payload, '$.deleted_at').is_(None),
        )
    ).all()
    meta: dict[str, tuple[str, str, str]] = {
        str(did): (
            str(mid or '').strip(),
            str(pid or '').strip(),
            str(rid or '').strip(),
        )
        for did, mid, pid, rid in rows
    }
    counts: dict[str, int] = {}
    for did in meta:
        cur = did
        visited: set[str] = set()
        resolved_mid = ''
        while cur and cur not in visited and len(visited) < 8:
            visited.add(cur)
            entry = meta.get(cur)
            if not entry:
                break
            mid, pid, rid = entry
            if mid:
                resolved_mid = mid
                break
            cur = pid or rid
        if resolved_mid:
            counts[resolved_mid] = counts.get(resolved_mid, 0) + 1
    return counts
