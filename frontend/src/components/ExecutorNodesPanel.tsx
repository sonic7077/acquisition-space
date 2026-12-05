import { Pagination, usePagination } from "./Pagination";
import { useEffect, useState } from "react";
import { RefreshCw, Radio, Pencil, Download } from "lucide-react";
import { api, post, type Row } from "../api";
import { Badge, Card } from "./ui";
import AgentDeployModal from "./AgentDeployModal";
import { type Ctx } from "../context";

export function channelLabel(channel?: string): string {
  if (channel === "long_poll") return "长轮询 (即时)";
  if (channel === "short_poll") return "短轮询";
  return channel || "本机伴生";
}

export function formatHeartbeatAge(ageSec?: number | null): string {
  if (ageSec === null || ageSec === undefined) return "暂无心跳";
  if (ageSec < 60) return `${ageSec}秒前心跳`;
  const mins = Math.floor(ageSec / 60);
  if (mins < 60) return `${mins}分前心跳`;
  return `${Math.floor(mins / 60)}小时前心跳`;
}

type Props = {
  ctx: Ctx;
  nodesInfo?: Row | null;
  onChanged?: (next: Row) => void;
  embedded?: boolean;
};

export default function ExecutorNodesPanel({ ctx, nodesInfo, onChanged, embedded = false }: Props) {
  const [data, setData] = useState<Row | null>(nodesInfo || null);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [draftName, setDraftName] = useState("");
  const [deployOpen, setDeployOpen] = useState(false);

  useEffect(() => {
    if (nodesInfo) setData(nodesInfo);
  }, [nodesInfo]);

  const fetchLatest = () => {
    api<Row>("/ops/nodes")
      .then((res) => {
        setData(res);
        onChanged?.(res);
      })
      .catch(() => {});
  };

  useEffect(() => {
    fetchLatest();
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") {
        fetchLatest();
      }
    }, 4000);
    return () => window.clearInterval(timer);
  }, [ctx.version]);

  const nodes: Row[] = data?.nodes || [];
  const nodePage = usePagination(nodes);
  const isAdmin = ctx.me?.role === "admin";

  const canManage = (n: Row) => isAdmin || n.owner_user_id === ctx.me?.id;

  const submitRename = (nodeId: string) =>
    ctx.run(async () => {
      await api(`/ops/nodes/${nodeId}`, {
        method: "PATCH",
        body: JSON.stringify({ name: draftName }),
      });
      setEditingId(null);
      fetchLatest();
    }, "本机执行端名称已更新");

  const body = (
    <div className="exec-panel-body">
      <div className="exec-live-bar">
        <div className="exec-live-left">
          <span className="exec-live-dot" />
          <span>1:1 本机伴生模式 · 每 4 秒自动刷新状态</span>
        </div>
        <div className="button-row">
          <button type="button" className="primary" onClick={() => setDeployOpen(true)}>
            <Download size={14} />
            部署 / 配对本机执行端
          </button>
          <button type="button" className="text-button" onClick={fetchLatest}>
            <RefreshCw size={14} />
            刷新状态
          </button>
        </div>
      </div>

      {nodes.length > 0 ? (
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>执行端名称</th>
                <th>本机端口</th>
                <th>实时状态</th>
                <th>通道与队列</th>
                <th>版本</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {nodePage.items.map((n: Row) => (
                <tr key={n.id}>
                  <td>
                    {editingId === n.id ? (
                      <div className="inline-rename">
                        <input
                          aria-label="编辑执行端名称"
                          value={draftName}
                          onChange={(e) => setDraftName(e.target.value)}
                          maxLength={80}
                        />
                        <button type="button" className="text-button" onClick={() => submitRename(n.id)}>
                          保存
                        </button>
                        <button type="button" className="text-button" onClick={() => setEditingId(null)}>
                          取消
                        </button>
                      </div>
                    ) : (
                      <div className="exec-node-name">
                        <strong>{n.name}</strong>
                        {n.owner_user_id === ctx.me?.id && <span className="badge good">我的电脑</span>}
                      </div>
                    )}
                  </td>
                  <td>
                    <code>127.0.0.1:{n.local_port || 18899}</code>
                  </td>
                  <td>
                    <div className="exec-status-cell">
                      <Badge value={n.status} />
                      <small className="muted">
                        {n.active_poll ? "长轮询连线中" : formatHeartbeatAge(n.heartbeat_age_sec)}
                      </small>
                    </div>
                  </td>
                  <td>
                    <div className="exec-status-cell">
                      <span>{channelLabel(n.channel)}</span>
                      <small className="muted">
                        排队 {n.queued_commands ?? 0} · 执行中 {n.running_commands ?? 0}
                      </small>
                    </div>
                  </td>
                  <td>{n.vcat_version || "—"}</td>
                  <td>
                    <div className="button-row">
                      {canManage(n) && (
                        <button
                          type="button"
                          className="text-button"
                          onClick={() => {
                            setEditingId(n.id);
                            setDraftName(n.name || "");
                          }}
                        >
                          <Pencil size={12} /> 改名
                        </button>
                      )}
                      {canManage(n) && n.status !== "revoked" && (
                        <button
                          type="button"
                          className="text-button"
                          onClick={() =>
                            ctx.run(async () => {
                              await post(`/ops/nodes/${n.id}/probe`, {});
                              fetchLatest();
                            }, "本机执行端连接探测成功")
                          }
                        >
                          探测连接
                        </button>
                      )}
                      {canManage(n) && n.status !== "revoked" && (
                        <button
                          type="button"
                          className="text-button"
                          onClick={() =>
                            ctx.run(async () => {
                              await post(`/ops/nodes/${n.id}/revoke`, {});
                              fetchLatest();
                            }, "本机执行端已吊销下线")
                          }
                        >
                          吊销下线
                        </button>
                      )}
                      {canManage(n) && ["revoked", "offline"].includes(n.status) && (
                        <button
                          type="button"
                          className="text-button"
                          onClick={() =>
                            ctx.run(async () => {
                              await api(`/ops/nodes/${n.id}`, { method: "DELETE" });
                              fetchLatest();
                            }, "离线执行端已移除")
                          }
                        >
                          移除
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="muted">尚未配对本机执行端。每位操作者只需在本机安装并配对 1 个轻量执行端。</p>
      )}
      <Pagination label="本机执行端" state={nodePage} />
      {deployOpen && (
        <AgentDeployModal ctx={ctx} onClose={() => setDeployOpen(false)} onDone={fetchLatest} />
      )}
    </div>
  );

  if (embedded) return body;

  return (
    <Card
      title={`本机执行端状态 · 在线 ${nodes.filter((n) => n.status === "online").length}/${nodes.length}`}
      subtitle="每位操作者 1:1 绑定当前电脑的轻量发布执行端，支持零上传本机选片与自动发布"
      action={<Radio size={16} className="muted" />}
    >
      {body}
    </Card>
  );
}
