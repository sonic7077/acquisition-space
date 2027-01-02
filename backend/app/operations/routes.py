"""Unified /api/ops/* routes for user multi-node local companion agent publishing and operations."""
from __future__ import annotations

import os
from typing import Literal
from urllib.parse import urlparse

from fastapi import Depends, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse, Response
from pydantic import BaseModel, Field

from .service import VcatOperationsService
from .transport import CURRENT_LOCAL_NODE_ID, RelayEventBus


def _resolve_public_base_url(request: Request, explicit: str | None = None) -> str:
    def _checked(raw: str) -> str:
        val = (raw or "").strip().rstrip("/")
        parsed = urlparse(val)
        if (parsed.scheme not in ("http", "https") or not parsed.netloc
                or parsed.username or parsed.password
                or any(ch in val for ch in ("\r", "\n", "\x00", " ", "\t", "\"", "'", "`", "$", ";", "|", "&"))):
            raise HTTPException(422, "服务端访问地址格式无效")
        return val

    candidate = (explicit or "").strip()
    if candidate:
        return _checked(candidate)
    env_url = os.environ.get("ACQUISITION_PUBLIC_URL", "").strip()
    if env_url:
        parsed = urlparse(env_url)
        if parsed.scheme in ("http", "https") and parsed.netloc:
            return env_url.rstrip("/")
    fwd_host = (request.headers.get("x-forwarded-host") or "").split(",")[0].strip()
    fwd_proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    if fwd_host and not any(ch in fwd_host for ch in ("/", "\\", "@", " ", "\t", "\r", "\n", "\"", "'", "`", "$", ";", "|", "&")):
        scheme = fwd_proto if fwd_proto in ("http", "https") else (request.url.scheme or "http")
        return f"{scheme}://{fwd_host}".rstrip("/")
    if fwd_proto in ("http", "https") and request.url.netloc:
        return f"{fwd_proto}://{request.url.netloc}".rstrip("/")
    return str(request.base_url).rstrip("/")


class PairCodeInput(BaseModel):
    label: str = Field(default="", max_length=60)


class LocalTicketInput(BaseModel):
    node_id: str | None = Field(default=None, max_length=120)


class AgentDeployPlanInput(BaseModel):
    os_key: str = Field(default="macos_arm64", max_length=32)
    label: str = Field(default="", max_length=60)
    download_url: str | None = Field(default=None, max_length=1000)
    server_url: str | None = Field(default=None, max_length=500)
    poll_wait: float = Field(default=25.0, ge=0.0, le=30.0)


class UpdateNodeInput(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class UpgradeNodeInput(BaseModel):
    os_key: str | None = Field(default=None, max_length=32)
    server_url: str | None = Field(default=None, max_length=500)
    restart: bool = True


class UninstallNodeInput(BaseModel):
    os_key: str | None = Field(default=None, max_length=32)
    remove_record: bool = False
    revoke_server_node: bool = True


class AgentUninstallPlanInput(BaseModel):
    os_key: str = Field(default="macos_arm64", max_length=32)


class AgentLaunchSessionInput(BaseModel):
    port: int | None = Field(default=None, ge=1024, le=65535)
    server_url: str | None = Field(default=None, max_length=500)
    action: str = Field(default="start", max_length=32)


class BindAccountInput(BaseModel):
    ip_id: str = Field(min_length=1)


class WechatAccountInput(BaseModel):
    nickname: str = Field(min_length=1, max_length=80)
    app_id: str = Field(default="", max_length=64)
    app_secret: str = Field(default="", max_length=128)
    author: str = Field(default="", max_length=16)
    certified: bool = False
    need_open_comment: bool = False
    remark: str = Field(default="", max_length=200)
    ip_id: str | None = Field(default=None, max_length=64)
    verify: bool = True


class LoginLinkInput(BaseModel):
    platform: str = Field(min_length=1, max_length=32)
    node_id: str | None = None
    sub_type: int | None = Field(default=None, ge=1, le=2)


class AccountLoginLinkInput(BaseModel):
    sub_type: int | None = Field(default=None, ge=1, le=2)
    force_new: bool = False


class DispatchScheduleInput(BaseModel):
    account_id: str = Field(min_length=1)
    mode: str = Field(default="publish")
    content_type: str | None = None
    schedule_owner: str = Field(default="server")
    platform_options: dict | None = None
    tags: list[str] | None = None
    comment: str | dict | None = None


class ConfirmPublishedInput(BaseModel):
    evidence_url: str = Field(min_length=1, max_length=1000)


class ToggleMonitorInput(BaseModel):
    enabled: bool
    node_id: str | None = None


class RemoveAccountInput(BaseModel):
    confirm: bool = False
    confirm_nickname: str = Field(default="", max_length=120)
    cancel_pending: bool = False


class PublishDraftInput(BaseModel):
    confirm: bool = False
    schedule_owner: str = Field(default="server")
    planned_at: str | None = None
    platform_options: dict | None = None


class RepublishAttemptInput(BaseModel):
    mode: str | None = None
    schedule_owner: str | None = None
    title: str | None = Field(default=None, max_length=120)
    publish_copy: str | None = Field(default=None, max_length=1000)
    tags: list[str] | None = None
    comment: str | None = Field(default=None, max_length=500)
    platform_options: dict | None = None
    planned_at: str | None = None


class DraftReplyInput(BaseModel):
    account_id: str = Field(min_length=1)
    comment_id: str | None = None
    session_id: str | None = None
    requirement: str = Field(default="", max_length=500)


class CommentReplyInput(BaseModel):
    account_id: str = Field(min_length=1)
    content: str = Field(min_length=1, max_length=1000)


class CommentActionInput(BaseModel):
    account_id: str = Field(min_length=1)
    cancel: bool = False


class SendMessageInput(BaseModel):
    account_id: str = Field(min_length=1)
    text: str = Field(min_length=1, max_length=2000)


class FetchRecentInteractionsInput(BaseModel):
    account_id: str = Field(min_length=1)
    scope: Literal["both", "comments", "messages"] = "both"
    days: Literal[7, 30, 90] = 90
    limit: Literal[5, 10, 50, 100] = 50
    include_author: bool = False


class MarkInteractionReadItem(BaseModel):
    account_id: str = ""
    comment_id: str | None = None
    session_id: str | None = None
    last_message: str | None = None
    last_time: str | None = None
    time_ts: int | None = None


class MarkInteractionsReadInput(BaseModel):
    kind: Literal["comment", "dm", "all"] = "all"
    items: list[MarkInteractionReadItem] = Field(default_factory=list, max_length=200)
    mark_all: bool = False


class ResolveInteractionPostInput(BaseModel):
    account_id: str | None = Field(default=None, max_length=64)
    post_id: str = Field(default="", max_length=128)
    post_url: str = Field(default="", max_length=1200)
    platform: str = Field(default="", max_length=64)
    session_id: str = Field(default="", max_length=160)
    comment_id: str = Field(default="", max_length=160)
    force_refresh: bool = False


class ConfirmIdInput(BaseModel):
    confirm: bool = False
    node_id: str | None = None


class HidePunishInput(BaseModel):
    account_id: str = Field(min_length=1)
    export_id: str = Field(min_length=1)
    confirm: bool = False


class PostVisibilityInput(BaseModel):
    visible: int
    confirm: bool = False


class PlatformBatchSyncInput(BaseModel):
    platform: str = Field(min_length=1, max_length=64)


class AccountRemarkInput(BaseModel):
    remark: str = Field(default="", max_length=200)


class DedupeAccountsInput(BaseModel):
    confirm: bool = False
    uids: list[str] | None = None
    node_id: str | None = None


class SoftDeleteAccountInput(BaseModel):
    confirm: bool = False
    cancel_pending: bool = False


class HardDeleteAccountInput(BaseModel):
    confirm: bool = False
    confirm_nickname: str = Field(default="", max_length=120)


class CalendarRescheduleInput(BaseModel):
    planned_at: str | None = Field(default=None, max_length=64)
    planned_at_bj: str | None = Field(default=None, max_length=64)
    source: str = Field(default="manual_input", max_length=32)


def register_operations(app, authenticated_user):
    if not hasattr(app.state, "relay_bus"):
        app.state.relay_bus = RelayEventBus()
    service = VcatOperationsService(app)
    app.state.ops_service = service

    @app.middleware("http")
    async def bind_local_node_header(request: Request, call_next):
        local_nid = (request.headers.get("x-local-node-id") or "").strip() or None
        token = CURRENT_LOCAL_NODE_ID.set(local_nid)
        try:
            return await call_next(request)
        finally:
            CURRENT_LOCAL_NODE_ID.reset(token)

    def actor_dep(request: Request):
        with app.state.Session() as db:
            return authenticated_user(request, db)

    @app.get("/api/ops/nodes")
    def list_nodes(actor=Depends(actor_dep)):
        return service.list_nodes(actor)

    @app.get("/api/ops/nodes/{node_id}/commands")
    def list_node_commands(node_id: str, limit: int = 20, actor=Depends(actor_dep)):
        return service.list_node_commands(actor, node_id, limit=limit)

    @app.post("/api/ops/nodes/{node_id}/commands/purge-stale")
    def purge_stale_node_commands(node_id: str, actor=Depends(actor_dep)):
        return service.purge_stale_node_commands(actor, node_id)

    @app.post("/api/ops/my-agent/local-ticket")
    def issue_local_ticket(data: LocalTicketInput | None = None, actor=Depends(actor_dep)):
        return service.issue_local_ticket(actor, node_id=data.node_id if data else None)

    @app.post("/api/ops/nodes/pair-code")
    def create_pair_code(data: PairCodeInput | None = None, actor=Depends(actor_dep)):
        return service.create_pair_code(actor, label=data.label if data else "")

    @app.patch("/api/ops/nodes/{node_id}")
    def rename_node(node_id: str, data: UpdateNodeInput, actor=Depends(actor_dep)):
        return service.rename_node(actor, node_id, data.name)

    @app.post("/api/ops/nodes/{node_id}/probe")
    def probe_node(node_id: str, actor=Depends(actor_dep)):
        return service.probe_node(actor, node_id)

    @app.post("/api/ops/nodes/{node_id}/upgrade")
    def upgrade_node_agent(node_id: str, request: Request, data: UpgradeNodeInput | None = None, actor=Depends(actor_dep)):
        base_url = _resolve_public_base_url(request, data.server_url if data else None)
        return service.upgrade_node_agent(
            actor,
            node_id,
            server_url=base_url,
            os_key=data.os_key if data else None,
            restart=data.restart if data else True,
        )

    @app.post("/api/ops/nodes/{node_id}/uninstall")
    def uninstall_node_agent(node_id: str, data: UninstallNodeInput | None = None, actor=Depends(actor_dep)):
        body = data or UninstallNodeInput()
        return service.uninstall_node_agent(
            actor,
            node_id,
            os_key=body.os_key,
            remove_record=body.remove_record,
            revoke_server_node=body.revoke_server_node,
        )

    @app.post("/api/ops/nodes/{node_id}/set-default")
    def set_default_node(node_id: str, actor=Depends(actor_dep)):
        return service.set_default_node(actor, node_id)

    @app.post("/api/ops/nodes/{node_id}/revoke")
    def revoke_node(node_id: str, actor=Depends(actor_dep)):
        return service.revoke_node(actor, node_id)

    @app.delete("/api/ops/nodes/{node_id}")
    def delete_node(node_id: str, actor=Depends(actor_dep)):
        return service.delete_node(actor, node_id)

    @app.get("/api/ops/agent/deploy-config")
    def get_agent_deploy_config(request: Request, actor=Depends(actor_dep)):
        base_url = _resolve_public_base_url(request)
        return service.get_agent_deploy_config(actor, base_url)

    @app.post("/api/ops/agent/deploy-plan")
    def create_agent_deploy_plan(data: AgentDeployPlanInput, request: Request, actor=Depends(actor_dep)):
        base_url = _resolve_public_base_url(request, data.server_url)
        return service.create_agent_deploy_plan(
            actor,
            os_key=data.os_key,
            label=data.label,
            download_url=data.download_url,
            server_url=base_url,
            poll_wait=data.poll_wait,
        )

    @app.post("/api/ops/agent/uninstall-plan")
    def create_agent_uninstall_plan(data: AgentUninstallPlanInput | None = None, actor=Depends(actor_dep)):
        body = data or AgentUninstallPlanInput()
        return service.create_agent_uninstall_plan(actor, os_key=body.os_key)

    @app.post("/api/ops/agent/launch-session")
    def create_agent_launch_session(
        request: Request,
        data: AgentLaunchSessionInput | None = None,
        actor=Depends(actor_dep),
    ):
        body = data or AgentLaunchSessionInput()
        base_url = _resolve_public_base_url(request, body.server_url)
        return service.create_agent_launch_session(
            actor,
            base_url,
            port=body.port,
            action=body.action,
        )

    @app.get("/api/ops/agent/launch-session/{launch_id}")
    def get_agent_launch_session(launch_id: str, actor=Depends(actor_dep)):
        return service.get_agent_launch_session(actor, launch_id)

    @app.get("/api/ops/agent/installer")
    def download_agent_gui_installer(request: Request, os: str = "macos_arm64"):
        base_url = _resolve_public_base_url(request)
        info = service.resolve_gui_installer_download(os, base_url)
        if info["mode"] == "redirect":
            headers = {"Cache-Control": "no-store"}
            if info.get("storage_mode"):
                headers["X-Storage-Mode"] = str(info["storage_mode"])
            return RedirectResponse(url=info["url"], status_code=302, headers=headers)
        return FileResponse(
            path=info["path"],
            filename=info["filename"],
            media_type=info["media_type"],
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/ops/agent/package")
    def download_agent_package(os: str = "macos_arm64"):
        from .agent_installer import build_agent_package
        try:
            filename, media_type, content = build_agent_package(os)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        return Response(
            content=content,
            media_type=media_type,
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Cache-Control": "no-store",
            },
        )

    @app.get("/api/ops/accounts")
    def list_accounts(
        ip_id: str = "",
        include_removed: bool = False,
        availability_status: str = "",
        unbound_only: bool = False,
        actor=Depends(actor_dep),
    ):
        return service.list_accounts(
            actor,
            ip_id=ip_id,
            include_removed=include_removed,
            availability_status=availability_status,
            unbound_only=unbound_only,
        )

    @app.get("/api/ops/publish-account-options")
    def publish_account_options(ip_id: str = "", actor=Depends(actor_dep)):
        fields = ("id", "platform", "platform_name", "nickname", "ip_id", "node_id")
        return [{field: account.get(field) for field in fields}
                for account in service.list_accounts(actor, ip_id=ip_id)]

    @app.get("/api/ops/account-health")
    def account_health(actor=Depends(actor_dep)):
        fields = (
            "id",
            "platform",
            "platform_name",
            "nickname",
            "login_status",
            "availability_status",
            "availability_reason",
            "can_operate_node",
            "login_checked_at",
            "login_expired_at",
            "is_verified",
            "verify_summary",
        )
        return [{field: account.get(field) for field in fields} for account in service.list_accounts(actor)]

    @app.get("/api/ops/schedule-accounts")
    def list_schedule_accounts(
        platform: str,
        ip_id: str | None = None,
        include_expired: bool = False,
        actor=Depends(actor_dep),
    ):
        return service.list_schedule_accounts(actor, ip_id, platform, include_expired=include_expired)

    @app.post("/api/ops/accounts/sync")
    def sync_accounts(data: dict | None = None, actor=Depends(actor_dep)):
        payload = data or {}
        source = str(payload.get("source") or "local_agent").strip() or "local_agent"
        if source not in ("local_agent", "promoter_import", "web_iframe"):
            raise HTTPException(400, "source 仅支持 local_agent / web_iframe")
        return service.sync_accounts(actor, node_id=payload.get("node_id"), default_source=source)

    @app.post("/api/ops/accounts/wechat")
    def create_wechat_account(data: WechatAccountInput, actor=Depends(actor_dep)):
        return service.upsert_wechat_account(
            actor,
            account_id=None,
            nickname=data.nickname,
            app_id=data.app_id,
            app_secret=data.app_secret,
            author=data.author,
            certified=data.certified,
            need_open_comment=data.need_open_comment,
            remark=data.remark,
            ip_id=data.ip_id,
            verify=data.verify,
        )

    @app.put("/api/ops/accounts/{account_id}/wechat")
    def update_wechat_account(account_id: str, data: WechatAccountInput, actor=Depends(actor_dep)):
        return service.upsert_wechat_account(
            actor,
            account_id=account_id,
            nickname=data.nickname,
            app_id=data.app_id,
            app_secret=data.app_secret,
            author=data.author,
            certified=data.certified,
            need_open_comment=data.need_open_comment,
            remark=data.remark,
            ip_id=data.ip_id,
            verify=data.verify,
        )

    @app.post("/api/ops/accounts/{account_id}/wechat/verify")
    def verify_wechat_account(account_id: str, actor=Depends(actor_dep)):
        return service.verify_wechat_account(actor, account_id)

    @app.get("/api/ops/accounts/duplicates")
    def list_duplicate_accounts(node_id: str | None = None, actor=Depends(actor_dep)):
        return service.list_duplicate_accounts(actor, node_id=node_id)

    @app.post("/api/ops/accounts/dedupe")
    def dedupe_accounts(data: DedupeAccountsInput, actor=Depends(actor_dep)):
        return service.dedupe_accounts(actor, confirm=data.confirm, uids=data.uids, node_id=data.node_id)

    @app.post("/api/ops/accounts/{account_id}/bind")
    def bind_account(account_id: str, data: BindAccountInput, actor=Depends(actor_dep)):
        return service.bind_account(actor, account_id, data.ip_id)

    @app.post("/api/ops/accounts/{account_id}/unbind")
    def unbind_account(account_id: str, actor=Depends(actor_dep)):
        return service.unbind_account(actor, account_id)

    @app.post("/api/ops/accounts/{account_id}/remove")
    def remove_account(account_id: str, data: RemoveAccountInput, actor=Depends(actor_dep)):
        return service.remove_account(
            actor,
            account_id,
            confirm=data.confirm,
            confirm_nickname=data.confirm_nickname,
            cancel_pending=data.cancel_pending,
        )

    @app.post("/api/ops/accounts/{account_id}/offline")
    def offline_account(account_id: str, actor=Depends(actor_dep)):
        return service.set_account_offline(actor, account_id, offline=True)

    @app.post("/api/ops/accounts/{account_id}/online")
    def online_account(account_id: str, actor=Depends(actor_dep)):
        return service.set_account_offline(actor, account_id, offline=False)

    @app.post("/api/ops/accounts/{account_id}/soft-delete")
    def soft_delete_account(account_id: str, data: SoftDeleteAccountInput, actor=Depends(actor_dep)):
        return service.soft_delete_account(
            actor,
            account_id,
            confirm=data.confirm,
            cancel_pending=data.cancel_pending,
        )

    @app.post("/api/ops/accounts/{account_id}/hard-delete")
    def hard_delete_account(account_id: str, data: HardDeleteAccountInput, actor=Depends(actor_dep)):
        return service.hard_delete_account(
            actor,
            account_id,
            confirm=data.confirm,
            confirm_nickname=data.confirm_nickname,
        )

    @app.post("/api/ops/accounts/{account_id}/remark")
    def set_account_remark(account_id: str, data: AccountRemarkInput, actor=Depends(actor_dep)):
        return service.set_account_remark(actor, account_id, data.remark)

    @app.post("/api/ops/accounts/{account_id}/verify")
    def verify_account(account_id: str, actor=Depends(actor_dep)):
        return service.verify_account(actor, account_id)

    @app.post("/api/ops/accounts/{account_id}/verify-link")
    def create_verify_link(account_id: str, data: dict | None = None, actor=Depends(actor_dep)):
        return service.create_verify_link_challenge(actor, account_id, target_id=(data or {}).get("target_id"))

    @app.post("/api/ops/accounts/{account_id}/login-link")
    def create_account_login_link(
        account_id: str,
        data: AccountLoginLinkInput | None = None,
        actor=Depends(actor_dep),
    ):
        return service.create_account_login_link_challenge(
            actor,
            account_id,
            sub_type=data.sub_type if data else None,
            force_new=bool(data.force_new) if data else False,
        )

    @app.post("/api/ops/login-links")
    def create_login_link(data: LoginLinkInput, actor=Depends(actor_dep)):
        return service.create_login_link_challenge(
            actor,
            data.platform,
            node_id=data.node_id,
            sub_type=data.sub_type,
        )

    @app.get("/api/ops/auth-challenges")
    def list_challenges(actor=Depends(actor_dep)):
        return service.list_challenges(actor)

    @app.get("/api/ops/auth-challenges/{challenge_id}/qr")
    def challenge_qr(challenge_id: str, actor=Depends(actor_dep)):
        png = service.challenge_qr_png(actor, challenge_id)
        return Response(content=png, media_type="image/png", headers={"Cache-Control": "no-store"})

    @app.post("/api/ops/auth-challenges/{challenge_id}/complete")
    def complete_challenge(challenge_id: str, actor=Depends(actor_dep)):
        return service.complete_challenge(actor, challenge_id)

    @app.post("/api/ops/auth-challenges/{challenge_id}/poll")
    def poll_challenge(challenge_id: str, data: dict | None = None, actor=Depends(actor_dep)):
        payload = data or {}
        return service.poll_login_challenge(
            actor,
            challenge_id,
            confirm_relogin=bool(payload.get("confirm_relogin", False)),
        )

    @app.post("/api/ops/auth-challenges/{challenge_id}/cancel")
    def cancel_challenge(challenge_id: str, actor=Depends(actor_dep)):
        return service.cancel_challenge(actor, challenge_id)

    @app.get("/api/ops/publish-options/{platform}")
    def publish_options(platform: str, refresh: bool = False, actor=Depends(actor_dep)):
        return service.get_publish_options(actor, platform, refresh=refresh)

    @app.post("/api/ops/schedules/{schedule_id}/dispatch")
    def dispatch_schedule(schedule_id: str, data: DispatchScheduleInput, actor=Depends(actor_dep)):
        return service.dispatch_schedule(
            actor,
            schedule_id,
            account_id=data.account_id,
            mode=data.mode,
            content_type=data.content_type,
            schedule_owner=data.schedule_owner,
            platform_options=data.platform_options,
            tags=data.tags,
            comment=data.comment,
        )

    @app.get("/api/ops/publish-tasks")
    def list_publish_tasks(ip_id: str = "", actor=Depends(actor_dep)):
        return service.list_attempts(actor, ip_id=ip_id)

    @app.post("/api/ops/publish-tasks/reconcile-active")
    def reconcile_active_attempts(ip_id: str = "", actor=Depends(actor_dep)):
        return service.reconcile_active_attempts(actor, ip_id=ip_id)

    @app.post("/api/ops/publish-tasks/{attempt_id}/reconcile")
    def reconcile_attempt(attempt_id: str, deep: bool = False, actor=Depends(actor_dep)):
        return service.reconcile_attempt(actor, attempt_id, deep=deep)

    @app.post("/api/ops/publish-tasks/{attempt_id}/cancel")
    def cancel_attempt(attempt_id: str, actor=Depends(actor_dep)):
        return service.cancel_attempt(actor, attempt_id)

    @app.post("/api/ops/publish-tasks/{attempt_id}/retry")
    def retry_attempt(attempt_id: str, actor=Depends(actor_dep)):
        return service.retry_attempt(actor, attempt_id)

    @app.post("/api/ops/publish-tasks/{attempt_id}/republish")
    def republish_attempt(attempt_id: str, data: RepublishAttemptInput | None = None, actor=Depends(actor_dep)):
        return service.republish_attempt(
            actor,
            attempt_id,
            mode=data.mode if data else None,
            schedule_owner=data.schedule_owner if data else None,
            title=data.title if data else None,
            publish_copy=data.publish_copy if data else None,
            tags=data.tags if data else None,
            comment=data.comment if data else None,
            platform_options=data.platform_options if data else None,
            planned_at=data.planned_at if data else None,
        )

    @app.post("/api/ops/publish-tasks/{attempt_id}/confirm-published")
    def confirm_wechat_published(attempt_id: str, data: ConfirmPublishedInput, actor=Depends(actor_dep)):
        return service.confirm_wechat_published(actor, attempt_id, data.evidence_url)

    @app.get("/api/ops/drafts")
    def list_drafts(ip_id: str = "", sync_remote: bool = False, actor=Depends(actor_dep)):
        return service.list_drafts(actor, ip_id=ip_id, sync_remote=sync_remote)

    @app.post("/api/ops/publish-tasks/{attempt_id}/publish-draft")
    def publish_draft(attempt_id: str, data: PublishDraftInput, actor=Depends(actor_dep)):
        return service.publish_draft(
            actor,
            attempt_id,
            confirm=data.confirm,
            schedule_owner=data.schedule_owner,
            planned_at=data.planned_at,
            platform_options=data.platform_options,
        )

    @app.post("/api/ops/accounts/{account_id}/stats/refresh")
    def refresh_stats(account_id: str, actor=Depends(actor_dep)):
        return service.refresh_account_stats(actor, account_id)

    @app.post("/api/ops/stats/accounts/refresh-by-platform")
    def refresh_stats_by_platform(data: PlatformBatchSyncInput, actor=Depends(actor_dep)):
        return service.refresh_platform_account_stats(actor, data.platform)

    @app.get("/api/ops/stats/accounts")
    def account_stats(ip_id: str = "", actor=Depends(actor_dep)):
        return service.list_account_stats(actor, ip_id=ip_id)

    @app.post("/api/ops/accounts/{account_id}/posts/sync")
    def sync_posts(account_id: str, actor=Depends(actor_dep)):
        return service.sync_posts(actor, account_id)

    @app.post("/api/ops/posts/sync-by-platform")
    def sync_posts_by_platform(data: PlatformBatchSyncInput, actor=Depends(actor_dep)):
        return service.sync_platform_posts(actor, data.platform)

    @app.get("/api/ops/posts")
    def list_posts(ip_id: str = "", actor=Depends(actor_dep)):
        return service.list_posts(actor, ip_id=ip_id)

    @app.get("/api/ops/posts/trend")
    def post_trend(account_id: str | None = None, start_date: str | None = None, end_date: str | None = None, actor=Depends(actor_dep)):
        try:
            return service.get_post_trend(actor, account_id=account_id, start_date=start_date, end_date=end_date)
        except HTTPException as exc:
            if exc.status_code in (409, 502):
                return {"daily": [], "notice": exc.detail}
            raise

    @app.get("/api/ops/posts/{post_id}/detail")
    def post_detail(post_id: str, refresh: bool = True, actor=Depends(actor_dep)):
        return service.get_post_detail(actor, post_id, refresh=refresh)

    @app.get("/api/ops/posts/{post_id}/daily")
    def post_daily(
        post_id: str,
        start_date: str | None = None,
        end_date: str | None = None,
        days: int | None = None,
        actor=Depends(actor_dep),
    ):
        return service.get_post_daily(actor, post_id, start_date=start_date, end_date=end_date, days=days)

    @app.get("/api/ops/posts/{post_id}/comments")
    def post_comments(
        post_id: str,
        days: int = 90,
        limit: int = 50,
        include_author: bool = True,
        actor=Depends(actor_dep),
    ):
        try:
            return service.list_post_comments(
                actor,
                post_id,
                days=days,
                limit=limit,
                include_author=include_author,
            )
        except HTTPException as exc:
            if exc.status_code in (409, 502):
                return {
                    "post_id": post_id,
                    "list": [],
                    "total": 0,
                    "days": max(0, min(int(days or 0), 365)),
                    "limit": max(1, min(int(limit or 50), 100)),
                    "include_author": bool(include_author),
                    "allow_interaction_write": False,
                    "notice": exc.detail,
                    "diagnostic_notice": "",
                }
            raise

    @app.post("/api/ops/posts/{post_id}/visibility")
    def update_post_visibility(post_id: str, data: PostVisibilityInput, actor=Depends(actor_dep)):
        return service.update_post_visibility(actor, post_id, visible=data.visible, confirm=data.confirm)

    @app.get("/api/ops/comments")
    def list_comments(
        account_id: str | None = None,
        days: int = 0,
        status: str = "all",
        mode: str = "live",
        limit: int | None = None,
        include_author: bool = False,
        actor=Depends(actor_dep),
    ):
        try:
            return service.list_comments(
                actor,
                account_id=account_id,
                days=days,
                status=status,
                mode=mode,
                limit=limit,
                include_author=include_author,
            )
        except HTTPException as exc:
            if exc.status_code in (409, 502):
                return {
                    "list": [],
                    "total": 0,
                    "period_days": max(0, min(int(days or 0), 365)),
                    "status": (status or "all").strip().lower(),
                    "summary_counts": {"total": 0, "unreplied": 0, "replied": 0},
                    "allow_interaction_write": False,
                    "notice": exc.detail,
                }
            raise

    @app.post("/api/ops/interactions/fetch-recent")
    def fetch_recent_interactions(data: FetchRecentInteractionsInput, actor=Depends(actor_dep)):
        return service.fetch_recent_interactions(
            actor,
            account_id=data.account_id,
            scope=data.scope,
            days=data.days,
            limit=data.limit,
            include_author=data.include_author,
        )

    @app.get("/api/ops/comments/summary")
    def comment_summary(node_id: str | None = None, actor=Depends(actor_dep)):
        try:
            return service.get_comment_summary(actor, node_id=node_id)
        except HTTPException as exc:
            if exc.status_code in (409, 502):
                return {"notice": exc.detail}
            raise

    @app.post("/api/ops/interactions/draft-reply")
    def draft_reply(data: DraftReplyInput, actor=Depends(actor_dep)):
        return service.draft_interaction_reply(
            actor,
            data.account_id,
            comment_id=data.comment_id,
            session_id=data.session_id,
            requirement=data.requirement,
        )

    @app.post("/api/ops/interactions/mark-read")
    def mark_interactions_read(data: MarkInteractionsReadInput, actor=Depends(actor_dep)):
        return service.mark_interactions_read(
            actor,
            kind=data.kind,
            items=[it.model_dump() for it in data.items],
            mark_all=data.mark_all,
        )

    @app.post("/api/ops/interactions/resolve-post")
    def resolve_interaction_post(data: ResolveInteractionPostInput, actor=Depends(actor_dep)):
        return service.resolve_interaction_post_copy(
            actor,
            account_id=data.account_id,
            post_id=data.post_id,
            post_url=data.post_url,
            platform=data.platform,
            session_id=data.session_id,
            comment_id=data.comment_id,
            force_refresh=data.force_refresh,
        )

    @app.post("/api/ops/comments/{comment_id}/reply")
    def reply_comment(comment_id: str, data: CommentReplyInput, actor=Depends(actor_dep)):
        return service.reply_comment(actor, comment_id, data.account_id, data.content)

    @app.post("/api/ops/comments/{comment_id}/like")
    def like_comment(comment_id: str, data: CommentActionInput, actor=Depends(actor_dep)):
        return service.like_comment(actor, comment_id, data.account_id, cancel=data.cancel)

    @app.post("/api/ops/comments/{comment_id}/top")
    def top_comment(comment_id: str, data: CommentActionInput, actor=Depends(actor_dep)):
        return service.top_comment(actor, comment_id, data.account_id)

    @app.get("/api/ops/messages/sessions")
    def list_message_sessions(
        account_id: str | None = None,
        days: int = 0,
        unread_only: bool = False,
        mode: str = "live",
        limit: int | None = None,
        actor=Depends(actor_dep),
    ):
        try:
            return service.list_message_sessions(
                actor,
                account_id=account_id,
                days=days,
                unread_only=unread_only,
                mode=mode,
                limit=limit,
            )
        except HTTPException as exc:
            if exc.status_code in (409, 502):
                return {
                    "list": [],
                    "total": 0,
                    "period_days": max(0, min(int(days or 0), 365)),
                    "unread_only": bool(unread_only),
                    "unread_total": 0,
                    "summary_counts": {"total": 0, "unread_sessions": 0, "unread_messages": 0},
                    "allow_interaction_write": False,
                    "notice": exc.detail,
                }
            raise

    @app.post("/api/ops/messages/heartbeat")
    def trigger_dm_heartbeat(actor=Depends(actor_dep)):
        return service.get_dm_heartbeat_status(actor, trigger=True)

    @app.get("/api/ops/messages/sessions/{session_id}/messages")
    def session_messages(
        session_id: str,
        account_id: str,
        refresh: bool = False,
        peer_uid: str = "",
        peer_nickname: str = "",
        actor=Depends(actor_dep),
    ):
        return service.get_session_messages(
            actor,
            session_id,
            account_id,
            refresh=refresh,
            peer_uid=peer_uid,
            peer_nickname=peer_nickname,
        )

    @app.post("/api/ops/messages/sessions/{session_id}/send")
    def send_message(session_id: str, data: SendMessageInput, actor=Depends(actor_dep)):
        return service.send_session_message(actor, session_id, data.account_id, data.text)

    @app.get("/api/ops/monitors")
    def list_monitors(node_id: str | None = None, actor=Depends(actor_dep)):
        try:
            return service.list_monitors(actor, node_id=node_id)
        except HTTPException as exc:
            if exc.status_code in (409, 502):
                return {"list": [], "notice": exc.detail}
            raise

    @app.post("/api/ops/monitors/{monitor_id}/toggle")
    def toggle_monitor(monitor_id: int, data: ToggleMonitorInput, actor=Depends(actor_dep)):
        return service.toggle_monitor(actor, monitor_id, data.enabled, node_id=data.node_id)

    @app.post("/api/ops/monitors/{monitor_id}/run")
    def run_monitor(monitor_id: int, data: ConfirmIdInput, actor=Depends(actor_dep)):
        return service.run_monitor(actor, monitor_id, confirm=data.confirm, node_id=data.node_id)

    @app.get("/api/ops/monitors/flow-report")
    def flow_report(account_id: str | None = None, platform: str | None = None, node_id: str | None = None, actor=Depends(actor_dep)):
        try:
            return service.get_flow_report(actor, account_id=account_id, platform=platform, node_id=node_id)
        except HTTPException as exc:
            if exc.status_code in (409, 502):
                return {"list": [], "notice": exc.detail}
            raise

    @app.get("/api/ops/punish-feeds")
    def punish_feeds(account_id: str | None = None, actor=Depends(actor_dep)):
        try:
            return service.list_punish_feeds(actor, account_id=account_id)
        except HTTPException as exc:
            if exc.status_code in (409, 502):
                return {"list": [], "total": 0, "notice": exc.detail}
            raise

    @app.post("/api/ops/punish-feeds/hide")
    def hide_punish_post(data: HidePunishInput, actor=Depends(actor_dep)):
        return service.hide_punish_post(actor, data.account_id, data.export_id, confirm=data.confirm)

    @app.get("/api/ops/calendar/filters")
    def get_calendar_filters(ip_id: str = "", actor=Depends(actor_dep)):
        return service.get_calendar_filters(actor, ip_id=ip_id)

    @app.get("/api/ops/calendar")
    def list_calendar_items(
        start_date: str,
        end_date: str,
        ip_id: str = "",
        account_id: str = "",
        status: str = "",
        actor=Depends(actor_dep),
    ):
        return service.list_calendar_items(
            actor,
            start_date=start_date,
            end_date=end_date,
            ip_id=ip_id,
            account_id=account_id,
            status=status,
        )

    @app.patch("/api/ops/calendar/targets/{target_id}/reschedule")
    def reschedule_calendar_target(target_id: str, data: CalendarRescheduleInput, actor=Depends(actor_dep)):
        return service.reschedule_target(
            actor,
            target_id,
            planned_at=data.planned_at,
            planned_at_bj=data.planned_at_bj,
            source=data.source,
        )

    @app.post("/api/ops/calendar/targets/{target_id}/retry-draft")
    def retry_calendar_draft(target_id: str, actor=Depends(actor_dep)):
        return service.retry_draft_target(actor, target_id)

    @app.get("/api/ops/calendar/targets/{target_id}/timeline")
    def get_calendar_target_timeline(target_id: str, actor=Depends(actor_dep)):
        return service.get_target_timeline(actor, target_id)

    @app.get("/api/ops/calendar/posts/{post_id}/timeline")
    def get_calendar_post_timeline(post_id: str, actor=Depends(actor_dep)):
        return service.get_post_timeline(actor, post_id)
