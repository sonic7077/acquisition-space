import { Pagination, usePagination } from "./Pagination";
import { useEffect, useState } from "react";
import { RefreshCw, Radio, Pencil, Download, ArrowUpCircle, Copy, Check } from "lucide-react";
import { api, post, type Row } from "../api";
import { Badge, Card, Field, Modal, Notice } from "./ui";
import AgentDeployModal from "./AgentDeployModal";
import { type Ctx } from "../context";

const OS_OPTIONS = [
  { key: "macos_arm64", label: "macOS (Apple Silicon / M系列)" },
  { key: "macos_x64", label: "macOS (Intel x64)" },
  { key: "windows_x64", label: "Windows 10/11 (x64)" },
  { key: "linux_x64", label: "Linux (x64)" },
];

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
  const [upgradingId, setUpgradingId] = useState<string | null>(null);
  const [upgradeModal, setUpgradeModal] = useState<{ node: Row; plan: Row } | null>(null);
  const [copiedCmd, setCopiedCmd] = useState(false);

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
  const latestVersion = data?.latest_agent_version || "3.0.0";

  const canManage = (n: Row) =>
    typeof n.can_manage === "boolean" ? n.can_manage : isAdmin || n.owner_user_id === ctx.me?.id;

  const submitRename = (nodeId: string) =>
    ctx.run(async () => {
      await api(`/ops/nodes/${nodeId}`, {
        method: "PATCH",
        body: JSON.stringify({ name: draftName }),
      });
      setEditingId(null);
      fetchLatest();
    }, "本机执行端名称已更新");

  const triggerUpgrade = (n: Row, osKey?: string) =>
    ctx.run(async () => {
      setUpgradingId(n.id);
      setCopiedCmd(false);
      try {
        const res = (await post(`/ops/nodes/${n.id}/upgrade`, {
          ...(osKey ? { os_key: osKey } : {}),
          server_url: window.location.origin,
        })) as Row;
        if (res.mode === "in_place_script") {
          setUpgradeModal({ node: n, plan: res });
        } else {
          setUpgradeModal(null);
          ctx.notify(res.message || `本机执行端「${n.name}」已完成远程自升级`);
          fetchLatest();
        }
      } finally {
        setUpgradingId(null);
      }
    });

  const copyCommand = async (text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedCmd(true);
      ctx.notify("已复制一行原地升级命令");
      window.setTimeout(() => setCopiedCmd(false), 2000);
    } catch {
      ctx.notify("复制失败，请手动选中命令复制");
    }
  };

  const downloadUpgradeScript = (plan: Row) => {
    const blob = new Blob([String(plan.script_content || "")], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = String(plan.script_filename || "upgrade-vcat-agent.sh");
    a.click();
    URL.revokeObjectURL(url);
  };

  const body = (
    <div className="exec-panel-body">
      <div className="exec-live-bar">
        <div className="exec-live-left">
          <span className="exec-live-dot" />
          <span>1:1 本机伴生模式 · 服务端最新 Agent v{latestVersion} · 每 4 秒自动刷新状态</span>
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
              {nodePage.items.map((n: Row) => {
                const targetVer = n.latest_agent_version || latestVersion;
                const isUpgrading = upgradingId === n.id;
                return (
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
                          {n.owner_user_id === ctx.me?.id ? (
                            <span className="badge good">我的电脑</span>
                          ) : (
                            <span className="badge">
                              {n.owner_name ? `${n.owner_name} · ` : ""}
                              {canManage(n) ? "可管理" : "队员本机（只读）"}
                            </span>
                          )}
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
                    <td>
                      <div className="exec-status-cell">
                        <div style={{ display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
                          <span>Agent {n.agent_version ? `v${n.agent_version}` : "旧版"}</span>
                          {n.upgrade_available ? (
                            <span className="badge warn">可升级至 v{targetVer}</span>
                          ) : (
                            n.agent_version && <span className="badge good">最新</span>
                          )}
                        </div>
                        <small className="muted">发布端 MCP {n.vcat_version || "—"}</small>
                      </div>
                    </td>
                    <td>
                      <div className="button-row">
                        {canManage(n) && n.status !== "revoked" && (
                          <button
                            type="button"
                            className={n.upgrade_available ? "primary" : "text-button"}
                            disabled={isUpgrading}
                            title={`升级本机执行端 Agent 至 v${targetVer}（保留原配对凭据与令牌）`}
                            onClick={() => triggerUpgrade(n)}
                          >
                            <ArrowUpCircle size={12} /> {isUpgrading ? "升级中…" : "一键升级"}
                          </button>
                        )}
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
                        {!canManage(n) && <small className="muted">只读</small>}
                      </div>
                    </td>
                  </tr>
                );
              })}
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
      {upgradeModal && (
        <Modal
          title={`原地升级执行端 · ${upgradeModal.node.name}`}
          onClose={() => setUpgradeModal(null)}
        >
          <div style={{ display: "grid", gap: 12 }}>
            <Notice>{upgradeModal.plan.message}</Notice>
            <Field label="目标操作系统">
              <select
                value={upgradeModal.plan.os_key || "macos_arm64"}
                disabled={upgradingId === upgradeModal.node.id}
                onChange={(e) => triggerUpgrade(upgradeModal.node, e.target.value)}
              >
                {OS_OPTIONS.map((opt) => (
                  <option key={opt.key} value={opt.key}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </Field>
            <Field label={`一行原地升级命令（目标版本 v${upgradeModal.plan.target_version || latestVersion}）`}>
              <pre
                style={{
                  whiteSpace: "pre-wrap",
                  wordBreak: "break-all",
                  background: "var(--surface-2, #f1f5f9)",
                  padding: 10,
                  borderRadius: 8,
                  fontSize: 12,
                  margin: 0,
                }}
              >
                {upgradeModal.plan.one_line_command}
              </pre>
            </Field>
            <div className="button-row">
              <button
                type="button"
                className="primary"
                onClick={() => copyCommand(String(upgradeModal.plan.one_line_command || ""))}
              >
                {copiedCmd ? <Check size={14} /> : <Copy size={14} />}
                {copiedCmd ? "已复制" : "复制一行命令"}
              </button>
              <button
                type="button"
                className="text-button"
                onClick={() => downloadUpgradeScript(upgradeModal.plan)}
              >
                <Download size={14} />
                下载脚本（{upgradeModal.plan.script_filename}）
              </button>
            </div>
          </div>
        </Modal>
      )}
    </div>
  );

  if (embedded) return body;

  return (
    <Card
      title={`本机执行端状态 · 在线 ${nodes.filter((n) => n.status === "online").length}/${nodes.length}`}
      subtitle={`每位操作者 1:1 绑定当前电脑的轻量发布执行端（最新 Agent v${latestVersion}），支持零上传本机选片与自动发布`}
      action={<Radio size={16} className="muted" />}
    >
      {body}
    </Card>
  );
}
