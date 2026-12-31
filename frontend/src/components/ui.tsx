import { type MouseEvent as ReactMouseEvent, type ReactNode } from "react";
import { FolderOpen, X, ShieldCheck } from "lucide-react";
import { type Row } from "../api";
export const ROLE: Row = { admin: "管理员", leader: "团队长", member: "队员" };

export function safeHttpUrl(raw?: string | null): string | undefined {
  const url = String(raw ?? "").trim();
  if (/^https?:\/\//i.test(url)) return url;
  return undefined;
}
export const STATE: Row = {
  pending: "待审核",
  expired: "证据失效",
  writing: "待写",
  verified: "已核验",
  template: "模板资料",
  archived: "已归档",
  new: "新记录",
  approved: "已批准",
  returned: "已退回",
  planned: "已排期",
  staged: "待人工发表",
  published: "已发表",
  unknown: "结果未知",
  cancelled: "已取消",
  needs_review: "需重新审核",
  candidate: "候选",
  adopted: "已采纳",
  pending_rewrite: "待处理",
  excluded: "已排除",
  queued: "排队中",
  running: "生成中",
  failed: "失败",
  completed: "已完成",
  partial: "部分完成",
  confirmed: "已确认",
  unprepared: "未准备",
  producing: "制作中",
  review: "待审",
  dependency: "待依赖",
  manual: "待人工发表",
  skipped: "已跳过",
  QUEUED: "排队中",
  PREFLIGHT: "预检中",
  STAGING: "媒体同步中",
  SUBMITTING: "提交中",
  ACCEPTED: "平台已受理",
  PUBLISHING: "上传发布中",
  PLATFORM_SCHEDULED: "平台定时中",
  REVIEWING: "审核中",
  DRAFT_PUSHED: "已推草稿箱",
  PUBLISHED: "已发表",
  REJECTED: "平台拒绝",
  UNKNOWN: "结果未知",
  RETRYABLE_FAILED: "失败可重试",
  MISSED: "错过排期",
  CANCELLED: "已取消",
  WAITING_AUTH: "等待扫码验证",
  WAITING_CLIENT_ONLINE: "等待本机上线",
  WAITING_MEDIA_SOURCE_ONLINE: "等待媒体源上线",
  WAITING_SCAN: "待扫码",
  under_replicated: "副本不足",
  syncing: "热备同步中",
  unreachable_peer: "跨网不可直连",
  degraded: "副本缺失",
  VERIFIED: "已验证",
  EXPIRED: "已过期",
  online: "在线",
  offline: "离线",
  mcp_error: "MCP异常",
  revoked: "已吊销",
  online_active: "在线 · 当前登录",
  switched_away: "已切换其他账号",
  service_error: "服务异常",
  ready: "可执行",
  disabled: "已下线禁用",
  promoter_disabled: "推广器已下线",
  deleted: "已逻辑删除",
  platform_expired: "登录失效",
  ACCOUNT_LOGIN_EXPIRED: "账号未登录",
  promoter_switched: "宿主账号已切换",
  node_offline: "节点离线",
  removed: "已移除",
  promoter_import: "客户端同步",
  web_iframe: "平台新增",
};

export function Badge({ value }: { value: string }) {
  return (
    <span
      className={
        "badge " +
        ([
          "verified",
          "approved",
          "published",
          "adopted",
          "completed",
          "confirmed",
          "PUBLISHED",
          "VERIFIED",
          "online",
          "online_active",
          "ready",
          "登录有效",
        ].includes(value)
          ? "good"
          : [
                "switched_away",
                "promoter_switched",
                "disabled",
                "pending_rewrite",
                "WAITING_CLIENT_ONLINE",
                "WAITING_MEDIA_SOURCE_ONLINE",
                "WAITING_AUTH",
                "WAITING_SCAN",
                "node_offline",
                "under_replicated",
                "syncing",
                "unreachable_peer",
              ].includes(value)
            ? "warn"
            : [
                "failed",
                "degraded",
                "needs_review",
                "unknown",
                "returned",
                "UNKNOWN",
                "REJECTED",
                "RETRYABLE_FAILED",
                "MISSED",
                "EXPIRED",
                "mcp_error",
                "offline",
                "revoked",
                "service_error",
                "platform_expired",
                "ACCOUNT_LOGIN_EXPIRED",
                "promoter_disabled",
                "deleted",
                "removed",
                "已从渠道推广器移除",
                "已在渠道推广器移除",
                "登录失效",
              ].includes(value)
              ? "bad"
              : "")
      }
    >
      {STATE[value] || value}
    </span>
  );
}
export function Empty({
  title = "暂无数据",
  body = "从新增或导入开始，建立你的内容资产。",
  children,
}: {
  title?: string;
  body?: string;
  children?: ReactNode;
}) {
  return (
    <div className="empty">
      <div className="empty-icon">
        <FolderOpen size={30} />
      </div>
      <h3>{title}</h3>
      <p>{body}</p>
      {children}
    </div>
  );
}
export function Card({
  title,
  subtitle,
  action,
  children,
  className = "",
}: {
  title?: ReactNode;
  subtitle?: string;
  action?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={"card " + className}>
      {title && (
        <div className="card-head">
          <div>
            <h2>{title}</h2>
            {subtitle && <p>{subtitle}</p>}
          </div>
          {action}
        </div>
      )}
      {children}
    </section>
  );
}
export function Modal({
  title,
  children,
  onClose,
  closeOnBackdrop = false,
  className = "",
  headerActions,
  headerActionsRef,
}: {
  title: string;
  children: ReactNode;
  onClose: () => void;
  closeOnBackdrop?: boolean;
  className?: string;
  headerActions?: ReactNode;
  headerActionsRef?: (el: HTMLDivElement | null) => void;
}) {
  return (
    <div className="modal-backdrop" onClick={closeOnBackdrop ? onClose : undefined}>
      <section
        role="dialog"
        aria-modal="true"
        aria-label={title}
        className={className ? `modal ${className}` : "modal"}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="card-head modal-header">
          <h2>{title}</h2>
          <div className="modal-header-right">
            {headerActions}
            {headerActionsRef && <div ref={headerActionsRef} className="modal-header-actions" />}
            <button
              type="button"
              className="icon-button modal-close-btn"
              onClick={onClose}
              aria-label="关闭"
              title="关闭"
            >
              <X size={20} strokeWidth={2.4} />
            </button>
          </div>
        </div>
        <div className="modal-body">{children}</div>
      </section>
    </div>
  );
}
export function Field({
  label,
  children,
}: {
  label: string;
  children: ReactNode;
}) {
  const preventLabelTrigger = (e: ReactMouseEvent<HTMLLabelElement>) => {
    const target = e.target as HTMLElement | null;
    if (
      !target?.closest(
        'input, select, textarea, button, a, [role="button"], [role="combobox"], [role="listbox"], [role="option"], [contenteditable="true"]',
      )
    ) {
      e.preventDefault();
    }
  };
  return (
    <label
      className="field"
      onMouseDown={preventLabelTrigger}
      onClick={preventLabelTrigger}
    >
      <span>{label}</span>
      {children}
    </label>
  );
}
export function Notice({ children }: { children: ReactNode }) {
  return (
    <div className="notice">
      <ShieldCheck size={17} />
      <span>{children}</span>
    </div>
  );
}
export function fmt(v: string) {
  return v
    ? new Date(v).toLocaleString("zh-CN", {
        hour12: false,
        timeZone: "Asia/Shanghai",
      })
    : "—";
}

export const getError = (e: unknown) =>
  e instanceof Error ? e.message : "操作失败";
