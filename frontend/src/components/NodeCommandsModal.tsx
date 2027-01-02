import { useEffect, useState } from "react";
import { RefreshCw, Trash2, Clock, Activity } from "lucide-react";
import { api, post, type Row } from "../api";
import { Modal, Notice, getError } from "./ui";

const STATUS_BADGE: Record<string, { label: string; cls: string }> = {
  queued: { label: "排队中", cls: "warn" },
  leased: { label: "执行中", cls: "good" },
  succeeded: { label: "已完成", cls: "good" },
  failed: { label: "失败", cls: "bad" },
  expired: { label: "已过期", cls: "" },
  unknown: { label: "超时收口", cls: "warn" },
};

const LANE_TONE: Record<string, string> = {
  instant_read: "good",
  throttled: "",
  heavy_publish: "warn",
  skill_fast: "good",
  skill_slow: "warn",
  skill_exec: "",
};

function formatDuration(ms?: number | null, ageSec?: number | null): string {
  if (typeof ms === "number" && ms >= 0) {
    return ms >= 1000 ? `${(ms / 1000).toFixed(2)}s` : `${ms}ms`;
  }
  if (typeof ageSec === "number" && ageSec >= 0) {
    return ageSec >= 60 ? `已等待 ${Math.floor(ageSec / 60)}m${ageSec % 60}s` : `已等待 ${ageSec}s`;
  }
  return "—";
}

function shortIsoTime(iso?: string | null): string {
  if (!iso) return "—";
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleTimeString("zh-CN", { hour12: false });
  } catch {
    return iso;
  }
}

export default function NodeCommandsModal({
  nodeId,
  nodeName,
  onClose,
  onChanged,
  notify,
}: {
  nodeId: string;
  nodeName: string;
  onClose: () => void;
  onChanged?: () => void;
  notify?: (msg: string) => void;
}) {
  const [data, setData] = useState<Row | null>(null);
  const [loading, setLoading] = useState(true);
  const [purging, setPurging] = useState(false);
  const [error, setError] = useState("");

  const loadCommands = async () => {
    setLoading(true);
    setError("");
    try {
      const res = await api<Row>(`/ops/nodes/${encodeURIComponent(nodeId)}/commands?limit=20`, {
        cache: "no-store",
      });
      setData(res);
    } catch (err) {
      setError(getError(err));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void loadCommands();
  }, [nodeId]);

  const handlePurge = async () => {
    setPurging(true);
    setError("");
    try {
      const res = (await post(`/ops/nodes/${encodeURIComponent(nodeId)}/commands/purge-stale`, {})) as Row;
      const totalCleaned = Number(res.expired_queued || 0) + Number(res.reaped_leased || 0);
      notify?.(
        totalCleaned > 0
          ? `已清理 ${totalCleaned} 条积压/超时指令（剩余在途 ${res.remaining_active ?? 0} 条）`
          : "当前没有可清理的非发布积压指令",
      );
      await loadCommands();
      onChanged?.();
    } catch (err) {
      setError(getError(err));
    } finally {
      setPurging(false);
    }
  };

  const activeRows: Row[] = data?.active || [];
  const recentRows: Row[] = data?.recent || [];
  const canManage = Boolean(data?.can_manage);

  return (
    <Modal title={`执行队列明细 · ${data?.node_name || nodeName}`} onClose={onClose} className="modal-wide">
      <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            flexWrap: "wrap",
            gap: 8,
          }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <span className="badge good">
              <Activity size={12} style={{ marginRight: 4 }} />
              执行中 {data?.running_count ?? 0}
            </span>
            <span className="badge warn">
              <Clock size={12} style={{ marginRight: 4 }} />
              排队中 {data?.queued_count ?? 0}
            </span>
            <small className="muted">
              A 类秒返读独立并发；B 类回复/私信高优插队；重发布自动隔离保护
            </small>
          </div>
          <div className="button-row">
            <button type="button" disabled={loading} onClick={() => void loadCommands()}>
              <RefreshCw size={13} /> {loading ? "刷新中…" : "刷新队列"}
            </button>
            {canManage && (
              <button
                type="button"
                disabled={purging || loading}
                onClick={() => void handlePurge()}
                title="清理所有排队中的非重发布指令以及已超租约的僵尸记录（不中断重资产发布任务）"
              >
                <Trash2 size={13} /> {purging ? "清理中…" : "清理积压"}
              </button>
            )}
          </div>
        </div>

        {error && <Notice>{error}</Notice>}

        <div>
          <strong style={{ display: "block", marginBottom: 6, fontSize: 13 }}>
            当前在途队列（{activeRows.length}）
          </strong>
          {activeRows.length > 0 ? (
            <div className="table-scroll">
              <table className="ops-interactions-table">
                <thead>
                  <tr>
                    <th>任务</th>
                    <th>通道 / 优先级</th>
                    <th>状态</th>
                    <th>入队时间</th>
                    <th>等待 / 进度</th>
                  </tr>
                </thead>
                <tbody>
                  {activeRows.map((row) => {
                    const st = STATUS_BADGE[String(row.status)] || { label: String(row.status), cls: "" };
                    const laneCls = LANE_TONE[String(row.lane)] || "";
                    return (
                      <tr key={row.id || row.action_id}>
                        <td>
                          <div>
                            <strong>{row.tool_label || row.tool_name}</strong>
                          </div>
                          <small className="muted">{row.tool_name}</small>
                        </td>
                        <td>
                          <span className={`badge ${laneCls}`}>{row.lane_label || row.lane}</span>{" "}
                          <small className="muted">P{row.priority ?? 50}</small>
                        </td>
                        <td>
                          <span className={`badge ${st.cls}`}>{st.label}</span>
                        </td>
                        <td>{shortIsoTime(row.created_at)}</td>
                        <td>
                          {row.progress?.detail ? (
                            <small>{String(row.progress.detail)}</small>
                          ) : (
                            <small className="muted">{formatDuration(row.duration_ms, row.age_sec)}</small>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          ) : (
            <p className="muted" style={{ margin: "6px 0 0", fontSize: 13 }}>
              当前节点队列空闲，无排队或执行中的指令。
            </p>
          )}
        </div>

        <div>
          <strong style={{ display: "block", marginBottom: 6, fontSize: 13 }}>
            最近执行记录（{recentRows.length}）
          </strong>
          {recentRows.length > 0 ? (
            <div className="table-scroll" style={{ maxHeight: 260, overflowY: "auto" }}>
              <table className="ops-interactions-table">
                <thead>
                  <tr>
                    <th>任务</th>
                    <th>通道</th>
                    <th>结果</th>
                    <th>开始时间</th>
                    <th>耗时 / 备注</th>
                  </tr>
                </thead>
                <tbody>
                  {recentRows.map((row) => {
                    const st = STATUS_BADGE[String(row.status)] || { label: String(row.status), cls: "" };
                    const laneCls = LANE_TONE[String(row.lane)] || "";
                    return (
                      <tr key={row.id || row.action_id}>
                        <td>
                          <div>{row.tool_label || row.tool_name}</div>
                          <small className="muted">{row.tool_name}</small>
                        </td>
                        <td>
                          <span className={`badge ${laneCls}`}>{row.lane_label || row.lane}</span>
                        </td>
                        <td>
                          <span className={`badge ${st.cls}`}>{st.label}</span>
                        </td>
                        <td>{shortIsoTime(row.created_at)}</td>
                        <td>
                          <div>{formatDuration(row.duration_ms, null)}</div>
                          {row.error_message && (
                            <small style={{ color: "#b91c1c" }}>{String(row.error_message)}</small>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          ) : (
            <p className="muted" style={{ margin: "6px 0 0", fontSize: 13 }}>
              暂无近期历史指令记录。
            </p>
          )}
        </div>

        <div className="modal-actions">
          <button type="button" onClick={onClose}>
            关闭
          </button>
        </div>
      </div>
    </Modal>
  );
}
