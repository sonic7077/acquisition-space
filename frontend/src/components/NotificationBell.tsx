import { useEffect, useRef, useState } from "react";
import { Bell, CheckCheck, Clock, Loader2, QrCode } from "lucide-react";
import { post, type Row } from "../api";
import { fmt } from "./ui";
import { useAccountHealth } from "./AccountHealthContext";

type FilterTab = "all" | "unread";

export type TranscriptQueueItem = {
  id: string;
  material_id: string;
  title: string;
  platform?: string;
  status: "running" | "queued" | "syncing";
  progress: number;
  stage: string;
  retries?: number;
  max_retries?: number;
  queue_position?: number | null;
  page?: string;
  updated_at?: string;
};

export type TranscriptQueue = {
  active_count: number;
  running_count: number;
  queued_count: number;
  syncing_count: number;
  items: TranscriptQueueItem[];
};

const EMPTY_QUEUE: TranscriptQueue = {
  active_count: 0,
  running_count: 0,
  queued_count: 0,
  syncing_count: 0,
  items: [],
};

const CATEGORY_LABELS: Record<string, string> = {
  collection: "采集",
  sync: "同步",
  transcript: "逐字稿",
  writing: "AI写作",
  review: "审稿",
  media: "视频生成",
  publish: "发布",
  dm: "私信",
  account_login: "账号登录",
  customer_correction: "客户纠错",
};

export default function NotificationBell({
  items,
  unreadCount,
  transcriptQueue = EMPTY_QUEUE,
  onNavigate,
  onRefresh,
}: {
  items: Row[];
  unreadCount: number;
  transcriptQueue?: TranscriptQueue;
  onNavigate: (page: string, targetId?: string) => void;
  onRefresh: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [filter, setFilter] = useState<FilterTab>("all");
  const [busy, setBusy] = useState(false);
  const wrapRef = useRef<HTMLDivElement>(null);
  const { openRelogin } = useAccountHealth();

  useEffect(() => {
    if (!open) return;
    const onDown = (event: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(event.target as Node)) {
        setOpen(false);
      }
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [open]);

  const normalItems = items.filter(
    (item) =>
      item.category === "account_login" ||
      (item.level !== "error" && item.level !== "warn"),
  );
  const visibleUnread = normalItems.filter((item) => !item.read).length;
  const effectiveUnread = normalItems.length === items.length ? unreadCount : visibleUnread;
  const filtered = normalItems.filter((item) => {
    if (filter === "unread") return !item.read;
    return true;
  });

  const activeQueueCount = Number(transcriptQueue?.active_count || 0);
  const runningCount = Number(transcriptQueue?.running_count || 0);
  const queuedCount = Number(transcriptQueue?.queued_count || 0);
  const syncingCount = Number(transcriptQueue?.syncing_count || 0);
  const queueItems = Array.isArray(transcriptQueue?.items) ? transcriptQueue.items : [];
  const firstRunning = queueItems.find((item) => item.status === "running");

  const livePillLabel = (() => {
    if (activeQueueCount <= 0) return "";
    if (firstRunning) {
      const pct = Math.max(0, Math.min(100, Math.round(Number(firstRunning.progress || 0))));
      return queuedCount > 0 ? `逐字稿 ${pct}% · 排队${queuedCount}` : `逐字稿提取 ${pct}%`;
    }
    if (queuedCount > 0) return `逐字稿排队 ${queuedCount}`;
    if (syncingCount > 0) return `逐字稿同步 ${syncingCount}`;
    return `逐字稿处理中 ${activeQueueCount}`;
  })();

  const bellTooltip = [
    activeQueueCount > 0
      ? `逐字稿队列：${runningCount > 0 ? `处理中 ${runningCount}` : ""}${runningCount > 0 && queuedCount > 0 ? "，" : ""}${queuedCount > 0 ? `排队 ${queuedCount}` : ""}${syncingCount > 0 ? `${runningCount > 0 || queuedCount > 0 ? "，" : ""}同步 ${syncingCount}` : ""}`
      : "",
    effectiveUnread > 0 ? `消息通知（${effectiveUnread} 条未读）` : "消息通知",
  ]
    .filter(Boolean)
    .join(" · ");

  async function markAllRead() {
    if (busy || effectiveUnread === 0) return;
    setBusy(true);
    try {
      await post("/notifications/read", { all: true });
      onRefresh();
    } catch {
      // ignore transient error
    } finally {
      setBusy(false);
    }
  }

  async function handleItemClick(item: Row) {
    if (!item.read) {
      post("/notifications/read", { ids: [item.id] })
        .then(() => onRefresh())
        .catch(() => {});
    }
    setOpen(false);
    if (item.page) {
      onNavigate(item.page, item.target_id || undefined);
    }
  }

  function handleQueueItemClick(item: TranscriptQueueItem) {
    setOpen(false);
    onNavigate(item.page || "materials");
  }

  return (
    <div className="notif-wrap" ref={wrapRef}>
      {activeQueueCount > 0 && (
        <button
          type="button"
          className="notif-live-pill"
          aria-expanded={open}
          title={bellTooltip}
          onClick={() => setOpen((v) => !v)}
        >
          <Loader2 size={13} className="inline-spin" />
          <span>{livePillLabel}</span>
        </button>
      )}
      <button
        type="button"
        className={
          "icon-button notif-bell-btn"
          + (effectiveUnread > 0 ? " has-unread" : "")
          + (activeQueueCount > 0 ? " has-active-queue" : "")
        }
        aria-label="消息通知"
        aria-expanded={open}
        title={bellTooltip}
        onClick={() => setOpen((v) => !v)}
      >
        <Bell size={17} />
        {effectiveUnread > 0 ? (
          <span className="notif-badge" aria-hidden="true">
            {effectiveUnread > 99 ? "99+" : effectiveUnread}
          </span>
        ) : activeQueueCount > 0 ? (
          <span className="notif-badge is-progress" aria-hidden="true">
            {activeQueueCount > 99 ? "99+" : activeQueueCount}
          </span>
        ) : null}
      </button>
      {open && (
        <div className="notif-popover" role="dialog" aria-label="系统消息通知中心">
          <div className="notif-head">
            <div>
              <strong>消息通知</strong>
              <small className="muted">
                {activeQueueCount > 0
                  ? `提取队列 ${activeQueueCount} 条（处理中 ${runningCount} · 排队 ${queuedCount}${syncingCount > 0 ? ` · 同步 ${syncingCount}` : ""}）`
                  : `${effectiveUnread > 0 ? `${effectiveUnread} 条未读` : "全部已读"} · 共 ${normalItems.length} 条`}
              </small>
            </div>
            <div className="button-row">
              {effectiveUnread > 0 && (
                <button
                  type="button"
                  className="text-button"
                  disabled={busy}
                  onClick={markAllRead}
                >
                  <CheckCheck size={13} /> 全部已读
                </button>
              )}
              <button type="button" className="text-button" onClick={() => setOpen(false)}>
                关闭
              </button>
            </div>
          </div>

          {activeQueueCount > 0 && (
            <div className="notif-queue-section" aria-live="polite">
              <div className="notif-queue-head">
                <span className="notif-queue-title">
                  <Loader2 size={13} className="inline-spin" />
                  逐字稿排队与处理进度
                </span>
                <div className="notif-queue-chips">
                  {runningCount > 0 && <span className="notif-q-chip is-running">处理中 {runningCount}</span>}
                  {queuedCount > 0 && <span className="notif-q-chip is-queued">排队中 {queuedCount}</span>}
                  {syncingCount > 0 && <span className="notif-q-chip is-syncing">同步中 {syncingCount}</span>}
                </div>
              </div>
              <div className="notif-queue-list">
                {queueItems.map((q) => {
                  const pct = Math.max(0, Math.min(100, Math.round(Number(q.progress || 0))));
                  const isRunning = q.status === "running";
                  const isSyncing = q.status === "syncing";
                  const isQueued = q.status === "queued";
                  return (
                    <button
                      key={q.id}
                      type="button"
                      className={`notif-queue-item is-${q.status}`}
                      onClick={() => handleQueueItemClick(q)}
                    >
                      <div className="notif-queue-item-top">
                        <span className={`notif-queue-state is-${q.status}`}>
                          {isQueued ? (
                            <>
                              <Clock size={11} /> 排队 #{q.queue_position ?? 1}
                            </>
                          ) : isSyncing ? (
                            <>
                              <Loader2 size={11} className="inline-spin" /> 同步中
                            </>
                          ) : (
                            <>
                              <Loader2 size={11} className="inline-spin" /> 提取中
                            </>
                          )}
                        </span>
                        <strong className="notif-queue-item-title" title={q.title}>
                          {q.title}
                        </strong>
                        {q.platform && <span className="notif-cat">{q.platform}</span>}
                        {!isQueued && <span className="notif-queue-pct">{pct}%</span>}
                      </div>
                      {!isQueued && (
                        <div className="notif-queue-bar" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}>
                          <div
                            className={`notif-queue-bar-fill${isSyncing ? " is-syncing" : ""}`}
                            style={{ width: `${Math.max(4, pct)}%` }}
                          />
                        </div>
                      )}
                      <div className="notif-queue-stage">
                        <span>
                          {isQueued
                            ? `排队第 ${q.queue_position ?? 1} 位 · ${q.stage || "等待前序任务完成"}`
                            : q.stage || (isRunning ? "正在提取逐字稿…" : "正在同步逐字稿…")}
                        </span>
                        {q.page === "pending-materials" && <span className="notif-queue-loc">待处理素材</span>}
                      </div>
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          <div className="notif-tabs" role="tablist">
            {(
              [
                ["all", "全部"],
                ["unread", `未读 (${effectiveUnread})`],
              ] as [FilterTab, string][]
            ).map(([key, label]) => (
              <button
                key={key}
                type="button"
                className={filter === key ? "active" : ""}
                onClick={() => setFilter(key)}
              >
                {label}
              </button>
            ))}
          </div>
          <div className="notif-list">
            {filtered.length > 0 ? (
              filtered.map((item) => (
                <button
                  key={item.id}
                  type="button"
                  className={"notif-item" + (item.read ? " is-read" : " is-unread")}
                  onClick={() => handleItemClick(item)}
                >
                  <span className={`notif-dot level-${item.level || "info"}`} aria-hidden="true" />
                  <div className="notif-body">
                    <div className="notif-title-row">
                      <strong>{item.title}</strong>
                      <span className="notif-cat">{CATEGORY_LABELS[item.category] || "通知"}</span>
                    </div>
                    {Array.isArray(item.metrics) && item.metrics.length > 0 ? (
                      <div className="notif-metrics-grid">
                        {item.metrics.map((m: Row, idx: number) => (
                          <div className="notif-metric-cell" key={`${m.label}-${idx}`}>
                            <span className="notif-metric-label">{m.label}</span>
                            <strong className="notif-metric-val">{m.value}</strong>
                          </div>
                        ))}
                      </div>
                    ) : (
                      <p>{item.message}</p>
                    )}
                    <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                      <small className="muted">{item.created_at ? fmt(item.created_at) : ""}</small>
                      {item.category === "account_login" && item.account_id && item.can_operate_node !== false && (
                        <span
                          role="button"
                          tabIndex={0}
                          className="acc-login-badge"
                          onClick={(e) => {
                            e.stopPropagation();
                            e.preventDefault();
                            setOpen(false);
                            openRelogin(String(item.account_id));
                          }}
                          onKeyDown={(e) => {
                            if (e.key === "Enter" || e.key === " ") {
                              e.stopPropagation();
                              e.preventDefault();
                              setOpen(false);
                              openRelogin(String(item.account_id));
                            }
                          }}
                        >
                          <QrCode size={11} />
                          <span>立即登录</span>
                        </span>
                      )}
                    </div>
                  </div>
                </button>
              ))
            ) : (
              <div className="notif-empty">
                <p className="muted">
                  {filter === "unread" ? "暂无未读消息" : "暂无系统通知记录"}
                </p>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
