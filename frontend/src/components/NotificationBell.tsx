import { useEffect, useRef, useState } from "react";
import { Bell, CheckCheck } from "lucide-react";
import { post, type Row } from "../api";
import { fmt } from "./ui";

type FilterTab = "all" | "unread" | "alert";

const CATEGORY_LABELS: Record<string, string> = {
  collection: "采集",
  sync: "同步",
  transcript: "逐字稿",
  writing: "AI写作",
  review: "审稿",
  media: "视频生成",
  publish: "发布",
  auth: "授权",
  dm: "私信",
  monitor: "监控告警",
  system: "执行端",
};

export default function NotificationBell({
  items,
  unreadCount,
  onNavigate,
  onRefresh,
}: {
  items: Row[];
  unreadCount: number;
  onNavigate: (page: string, targetId?: string) => void;
  onRefresh: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [filter, setFilter] = useState<FilterTab>("all");
  const [busy, setBusy] = useState(false);
  const wrapRef = useRef<HTMLDivElement>(null);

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

  const filtered = items.filter((item) => {
    if (filter === "unread") return !item.read;
    if (filter === "alert") return item.level === "error" || item.level === "warn";
    return true;
  });

  async function markAllRead() {
    if (busy || unreadCount === 0) return;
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

  return (
    <div className="notif-wrap" ref={wrapRef}>
      <button
        type="button"
        className={"icon-button notif-bell-btn" + (unreadCount > 0 ? " has-unread" : "")}
        aria-label="消息通知"
        aria-expanded={open}
        title={unreadCount > 0 ? `消息通知（${unreadCount} 条未读）` : "消息通知"}
        onClick={() => setOpen((v) => !v)}
      >
        <Bell size={17} />
        {unreadCount > 0 && (
          <span className="notif-badge" aria-hidden="true">
            {unreadCount > 99 ? "99+" : unreadCount}
          </span>
        )}
      </button>
      {open && (
        <div className="notif-popover" role="dialog" aria-label="系统消息通知中心">
          <div className="notif-head">
            <div>
              <strong>消息通知</strong>
              <small className="muted">
                {unreadCount > 0 ? `${unreadCount} 条未读` : "全部已读"} · 共 {items.length} 条
              </small>
            </div>
            <div className="button-row">
              {unreadCount > 0 && (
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
          <div className="notif-tabs" role="tablist">
            {(
              [
                ["all", "全部"],
                ["unread", `未读 (${unreadCount})`],
                ["alert", "告警"],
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
                    <p>{item.message}</p>
                    <small className="muted">{item.created_at ? fmt(item.created_at) : ""}</small>
                  </div>
                </button>
              ))
            ) : (
              <div className="notif-empty">
                <p className="muted">
                  {filter === "unread" ? "暂无未读消息" : filter === "alert" ? "暂无异常告警消息" : "暂无系统通知记录"}
                </p>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
