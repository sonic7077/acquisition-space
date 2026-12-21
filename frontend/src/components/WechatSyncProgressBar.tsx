import { CheckCircle2, Loader2 } from "lucide-react";
import type { WechatDailySyncProgress } from "../api";

export default function WechatSyncProgressBar({
  progress,
}: {
  progress: WechatDailySyncProgress | null;
}) {
  if (!progress) return null;
  const pct = Math.max(0, Math.min(100, Math.round(progress.percent || 0)));
  const isDone = Boolean(progress.done || pct >= 100);
  const total = Number(progress.total_customers || 0);
  const completed = Number(progress.completed_customers || 0);

  return (
    <div
      data-testid="wechat-sync-progress"
      style={{
        marginTop: 14,
        padding: "14px 16px",
        borderRadius: 12,
        border: isDone ? "1px solid #5eead4" : "1px solid #99f6e4",
        background: isDone ? "#f0fdfa" : "linear-gradient(180deg, #f0fdfa 0%, #ffffff 100%)",
        display: "grid",
        gap: 10,
      }}
    >
      <style>{`@keyframes crmProgressSpin { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }`}</style>
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          gap: 12,
          flexWrap: "wrap",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13.5, fontWeight: 600, color: "#0f172a" }}>
          {isDone ? (
            <CheckCircle2 size={16} style={{ color: "#0d9488", flexShrink: 0 }} />
          ) : (
            <Loader2
              size={16}
              style={{
                color: "#0d9488",
                flexShrink: 0,
                animation: "crmProgressSpin 1s linear infinite",
              }}
            />
          )}
          <span>{progress.message || "正在读取聊天记录并分析客户想法与意图…"}</span>
        </div>

        <div style={{ display: "flex", alignItems: "baseline", gap: 8 }}>
          {typeof progress.elapsed_sec === "number" && progress.elapsed_sec > 0 && (
            <span className="crm-row-sub">已用时 {progress.elapsed_sec.toFixed(1)}s</span>
          )}
          <strong
            data-testid="wechat-sync-percent"
            style={{
              fontSize: 20,
              fontWeight: 700,
              color: "#0f766e",
              fontVariantNumeric: "tabular-nums",
            }}
          >
            {pct}%
          </strong>
        </div>
      </div>

      <div
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={pct}
        style={{
          width: "100%",
          height: 10,
          borderRadius: 999,
          background: "#e2e8f0",
          overflow: "hidden",
        }}
      >
        <div
          style={{
            width: `${pct}%`,
            height: "100%",
            borderRadius: 999,
            background: isDone
              ? "linear-gradient(90deg, #10b981 0%, #0d9488 100%)"
              : "linear-gradient(90deg, #14b8a6 0%, #0f766e 60%, #0284c7 100%)",
            transition: "width 0.35s ease",
          }}
        />
      </div>

      {total > 0 && (
        <div style={{ display: "flex", gap: 10, flexWrap: "wrap", alignItems: "center", fontSize: 12, color: "#475569" }}>
          <span className="crm-chip teal">
            客户进度：{completed} / {total} 位
          </span>
          {progress.current_customer && !isDone && (
            <span className="crm-chip neutral">当前分析：{progress.current_customer}</span>
          )}
          {typeof progress.days_processed === "number" && progress.days_processed > 0 && (
            <span className="crm-chip neutral">已按天归档：{progress.days_processed} 天</span>
          )}
        </div>
      )}
    </div>
  );
}
