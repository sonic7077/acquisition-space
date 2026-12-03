import { Pagination, usePagination } from "./Pagination";
import { useEffect, useState } from "react";
import {
  RefreshCw,
  Radio,
  Check,
  Pencil,
  Star,
  Download,
  FolderOpen,
  ArrowUpCircle,
  Settings,
  Copy,
  CheckCircle2,
  UserPlus,
  Power,
} from "lucide-react";
import { api, post, type Row } from "../api";
import { Card, Field, Modal, Notice } from "./ui";
import AgentDeployModal from "./AgentDeployModal";
import { type Ctx } from "../context";

export const EXECUTOR_MODES: Record<string, string> = {
  server_direct: "本地直连兜底",
  server_relay: "远端托管Agent",
  client_local: "个人本机代理",
  hybrid: "混合路由",
  manual: "仅手工登记",
};

const MODE_ORDER = ["server_direct", "server_relay", "client_local", "hybrid", "manual"];

const OS_OPTIONS: [string, string][] = [
  ["macos_arm64", "macOS (Apple Silicon / M系列)"],
  ["macos_x64", "macOS (Intel x64)"],
  ["windows_x64", "Windows 10/11 (x64)"],
  ["linux_x64", "Linux (x64)"],
];

export function channelLabel(channel?: string): string {
  if (channel === "direct_http") return "本地直连";
  if (channel === "long_poll") return "长轮询 (即时)";
  if (channel === "short_poll") return "短轮询";
  return channel || "未知";
}

export function scopeLabel(scope?: string): string {
  if (scope === "server_direct") return "本地直连兜底";
  if (scope === "server_relay") return "团队公共Agent";
  if (scope === "client_local") return "个人私有Agent";
  return scope || "未知";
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
  onImportNode?: (nodeId: string) => void;
  onActivateNode?: (nodeId: string) => void;
  embedded?: boolean;
};

export default function ExecutorNodesPanel({
  ctx,
  nodesInfo,
  onChanged,
  onImportNode,
  onActivateNode,
  embedded = false,
}: Props) {
  const [data, setData] = useState<Row | null>(nodesInfo || null);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [draftName, setDraftName] = useState("");
  const [deployOpen, setDeployOpen] = useState(false);

  // Storage path edit modal state
  const [storageNode, setStorageNode] = useState<Row | null>(null);
  const [draftStoragePath, setDraftStoragePath] = useState("");
  const [migrateFiles, setMigrateFiles] = useState(true);
  const [storageSaving, setStorageSaving] = useState(false);

  // Upgrade modal state (for legacy in-place upgrade script)
  const [upgradeModal, setUpgradeModal] = useState<Row | null>(null);
  const [upgradeLoadingId, setUpgradeLoadingId] = useState<string | null>(null);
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
    }, 3000);
    return () => window.clearInterval(timer);
  }, [ctx.version]);

  const nodes: Row[] = data?.nodes || [];
  const nodePage = usePagination(nodes);
  const currentMode: string = data?.mode || "manual";
  const mediaSummary: Row = data?.media_storage_summary || {};
  const uploadMode: string = mediaSummary.upload_mode || "server";
  const isAdmin = ctx.me?.role === "admin";

  const canManage = (n: Row) =>
    isAdmin || (n.node_scope === "client_local" && n.owner_user_id === ctx.me?.id);

  const switchMode = (mode: string) =>
    ctx.run(async () => {
      const next = await post("/ops/executor/switch", { mode });
      setData(next);
      onChanged?.(next);
    }, `执行模式已切换为「${EXECUTOR_MODES[mode] || mode}」`);

  const setDefaultNode = (nodeId: string, nodeName: string) =>
    ctx.run(async () => {
      const next = await post("/ops/executor/switch", { default_node_id: nodeId });
      setData(next);
      onChanged?.(next);
    }, `已将「${nodeName}」设为默认执行节点`);

  const submitRename = (nodeId: string) =>
    ctx.run(async () => {
      await api(`/ops/nodes/${nodeId}`, {
        method: "PATCH",
        body: JSON.stringify({ name: draftName }),
      });
      setEditingId(null);
      fetchLatest();
    }, "执行节点名称已更新");

  const activateNodeOnly = (n: Row) =>
    ctx.run(async () => {
      await post(`/ops/nodes/${n.id}/activate`, {});
      fetchLatest();
    }, `节点「${n.name}」已激活，可用于上传、热备与发布任务`);

  const deactivateNodeOnly = (n: Row) =>
    ctx.run(async () => {
      await post(`/ops/nodes/${n.id}/deactivate`, {});
      fetchLatest();
    }, `节点「${n.name}」已停用`);

  const triggerImportNode = (n: Row) => {
    if (!n.is_activated) {
      ctx.notify("请先点击「激活」启用该 Agent 节点后再导入账号数据");
      return;
    }
    if (!n.mcp_online) {
      ctx.notify(`节点「${n.name}」的 MCP 服务离线（${n.mcp_error || "未开启"}），请先开启 MCP 后再导入账号`);
      return;
    }
    const handler = onImportNode || onActivateNode;
    if (handler) {
      handler(String(n.id));
    } else {
      try {
        sessionStorage.setItem("pending_import_node", String(n.id));
      } catch {
        // ignore storage errors
      }
      ctx.go("ops-accounts");
    }
  };

  const openStorageConfig = (n: Row) => {
    setStorageNode(n);
    setDraftStoragePath(String(n.mount_root || n.capabilities?.asset_dir || ""));
    setMigrateFiles(true);
  };

  const submitStorageConfig = async () => {
    if (!storageNode) return;
    setStorageSaving(true);
    try {
      const res = await ctx.run(
        async () =>
          post(`/ops/nodes/${storageNode.id}/storage-config`, {
            asset_dir: draftStoragePath.trim(),
            migrate_existing: migrateFiles,
          }),
        "",
      );
      if (res) {
        const migrated = Number(res.migrated_files || 0);
        ctx.notify(
          migrated > 0
            ? `保存路径已更新为 ${res.mount_root}（已迁移 ${migrated} 个文件）`
            : `保存路径已更新为 ${res.mount_root}`,
        );
        setStorageNode(null);
        fetchLatest();
      }
    } finally {
      setStorageSaving(false);
    }
  };

  const triggerUpgrade = async (n: Row, osKey?: string) => {
    setUpgradeLoadingId(String(n.id));
    try {
      const res = await ctx.run(
        async () =>
          post(`/ops/nodes/${n.id}/upgrade`, {
            server_url: window.location.origin,
            os_key: osKey || undefined,
          }),
        "",
      );
      if (!res) return;
      if (res.mode === "remote_self_upgrade") {
        ctx.notify(res.message || `已向节点「${n.name}」下发一键升级，守护进程将自动重启`);
        setUpgradeModal(null);
        fetchLatest();
      } else {
        setCopiedCmd(false);
        setUpgradeModal({ ...res, _node: n });
      }
    } finally {
      setUpgradeLoadingId(null);
    }
  };

  const downloadUpgradeScript = () => {
    if (!upgradeModal?.script_content) return;
    const blob = new Blob([String(upgradeModal.script_content)], {
      type: "text/plain;charset=utf-8",
    });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = String(upgradeModal.script_filename || "upgrade_vcat_agent.sh");
    a.click();
    URL.revokeObjectURL(url);
  };

  const copyUpgradeCommand = async () => {
    if (!upgradeModal?.one_line_command) return;
    try {
      await navigator.clipboard.writeText(String(upgradeModal.one_line_command));
      setCopiedCmd(true);
      ctx.notify("升级命令已复制到剪贴板");
      window.setTimeout(() => setCopiedCmd(false), 2500);
    } catch {
      ctx.notify("复制失败，请手动选中命令复制");
    }
  };

  const agentOnlineCount = nodes.filter((n) => n.agent_online).length;
  const mcpOnlineCount = nodes.filter((n) => n.mcp_online).length;

  const body = (
    <div className="exec-panel-body">
      <div className="exec-live-bar">
        <div className="exec-live-left" style={{ flexWrap: "wrap", gap: 8 }}>
          <span className="exec-live-dot" />
          <span>实时状态 · 每3秒自动更新</span>
          {data?.local_fallback_ready ? (
            <span className="badge good">本地兜底就绪</span>
          ) : (
            <span className="badge">本地兜底未配令牌</span>
          )}
          <span
            className={`badge ${
              uploadMode === "agent"
                ? Number(mediaSummary.active_upload_agent_count || 0) > 0
                  ? "good"
                  : "warn"
                : ""
            }`}
          >
            当前全局上传模式：
            {uploadMode === "agent"
              ? `Agent 直传（热备 ${mediaSummary.hot_standby_replicas ?? 2} 副本 · 可用 ${mediaSummary.active_upload_agent_count ?? 0} 台）`
              : "服务器模式"}
          </span>
          {isAdmin && (
            <button
              type="button"
              className="text-button"
              onClick={() => ctx.go("settings", "media_storage")}
              title="前往系统设置 → 媒体上传与存储修改全局上传模式"
            >
              <Settings size={13} />
              修改
            </button>
          )}
        </div>
        <div className="button-row">
          <button type="button" className="primary" onClick={() => setDeployOpen(true)}>
            <Download size={14} />
            部署 / 启动 Agent
          </button>
          {isAdmin && (
            <button
              type="button"
              className="text-button"
              onClick={() =>
                ctx.run(async () => {
                  await post("/ops/nodes/probe-links", {});
                  fetchLatest();
                }, "已向在线 Agent 下发互联测速探测")
              }
            >
              <Radio size={14} />
              探测节点互联
            </button>
          )}
          <button type="button" className="text-button" onClick={fetchLatest}>
            <RefreshCw size={14} />
            刷新节点状态
          </button>
        </div>
      </div>

      {uploadMode === "agent" &&
        mediaSummary.unreachable_upload_policy !== "fallback_server_mode" &&
        Number(mediaSummary.active_upload_agent_count || 0) === 0 && (
          <div style={{ marginBottom: 10 }}>
            <Notice>
              {mediaSummary.upload_blocked_reason ||
                "当前为 Agent 直传模式，但没有可用的已激活在线 Agent，视频上传与热备将被阻断；请先激活或升级在线 Agent。"}
            </Notice>
          </div>
        )}

      <div className="mode-switcher-row">
        <span className="mode-switcher-label">运行模式快捷切换：</span>
        <div className="mode-switcher">
          {MODE_ORDER.map((m) => (
            <button
              key={m}
              type="button"
              disabled={!isAdmin}
              className={
                "mode-pill" +
                (currentMode === m ? " active" : "") +
                (m === "server_direct" ? " fallback" : "")
              }
              onClick={() => switchMode(m)}
            >
              {currentMode === m && <Check size={12} />}
              {EXECUTOR_MODES[m]}
            </button>
          ))}
        </div>
      </div>

      {currentMode === "server_direct" && data && !data.local_fallback_ready && (
        <p className="muted" style={{ marginBottom: 10 }}>
          提示：当前已选择「本地直连兜底」，请在「系统设置 → 发布执行器」填写本机渠道推广器访问令牌后保存。
        </p>
      )}

      {nodes.length > 0 ? (
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>节点名称</th>
                <th>类型与归属</th>
                <th>当前渠道推广器账号</th>
                <th>实时状态（Agent / MCP）</th>
                <th>文件保存路径与直传</th>
                <th>通道与队列</th>
                <th>版本</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {nodePage.items.map((n: Row) => {
                const isDirect = n.transport_mode === "direct_http";
                const agentOnline = Boolean(n.agent_online);
                const mcpOnline = Boolean(n.mcp_online);
                const activated = Boolean(n.is_activated);
                const mountRoot = String(n.mount_root || n.capabilities?.asset_dir || "");
                return (
                  <tr key={n.id}>
                    <td>
                      {editingId === n.id ? (
                        <div className="inline-rename">
                          <input
                            aria-label="编辑节点名称"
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
                        <div className="exec-node-name" style={{ flexWrap: "wrap", gap: 6 }}>
                          <strong>{n.name}</strong>
                          {n.status !== "revoked" && (
                            <span className={`badge ${activated ? "good" : "warn"}`}>
                              {activated ? "已激活" : "未激活"}
                            </span>
                          )}
                          {n.is_default && (
                            <span className="badge good">
                              <Star size={11} /> 默认节点
                            </span>
                          )}
                        </div>
                      )}
                    </td>
                    <td>{scopeLabel(n.node_scope)}</td>
                    <td>
                      <div className="exec-status-cell">
                        <span>{n.active_promoter_label || "未检测到"}</span>
                        <div style={{ display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
                          {n.active_promoter_user_id && (
                            <small className="muted">#{n.active_promoter_user_id}</small>
                          )}
                          {n.promoter_activated && (
                            <span className="badge good">已关联推广器</span>
                          )}
                        </div>
                      </div>
                    </td>
                    <td>
                      <div className="exec-status-cell" style={{ gap: 6 }}>
                        {n.status === "revoked" ? (
                          <span className="badge bad">已吊销</span>
                        ) : (
                          <>
                            <div style={{ display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
                              <span className={`badge ${agentOnline ? "good" : "bad"}`}>
                                {agentOnline ? "Agent 在线" : "Agent 离线"}
                              </span>
                              <small className="muted">
                                {n.active_poll
                                  ? "长轮询连线中"
                                  : n.id === "server-direct-default" && !n.token_configured
                                    ? "未配置访问令牌"
                                    : formatHeartbeatAge(n.heartbeat_age_sec)}
                              </small>
                            </div>
                            <div style={{ display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
                              <span className={`badge ${mcpOnline ? "good" : agentOnline ? "warn" : "bad"}`}>
                                {mcpOnline ? "MCP 在线" : "MCP 离线"}
                              </span>
                              <small className="muted">
                                {mcpOnline
                                  ? `已就绪${n.mcp_tool_count ? ` · ${n.mcp_tool_count} 工具` : ""}`
                                  : n.mcp_error || (agentOnline ? "MCP 未开启" : "随 Agent 离线")}
                              </small>
                            </div>
                          </>
                        )}
                      </div>
                    </td>
                    <td>
                      <div className="exec-status-cell" style={{ gap: 4 }}>
                        {isDirect ? (
                          <small className="muted">本地兜底（不使用 Agent 直传）</small>
                        ) : (
                          <>
                            <div style={{ display: "flex", gap: 4, alignItems: "center", flexWrap: "wrap" }}>
                              {n.network_profile?.upload_enabled ? (
                                <>
                                  <span className="badge good">
                                    直传就绪 :{n.network_profile.upload_port || 18900}
                                    {n.network_profile.supports_tls ? " TLS" : ""}
                                  </span>
                                  {n.lan_zone && <span className="badge">{n.lan_zone}</span>}
                                </>
                              ) : n.is_outdated ? (
                                <span className="badge warn">旧版 Agent（未启用直传）</span>
                              ) : (
                                <span className="badge">未启用直传</span>
                              )}
                            </div>
                            <div style={{ display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
                              {canManage(n) && n.status !== "revoked" ? (
                                <button
                                  type="button"
                                  className="text-button"
                                  style={{
                                    padding: "2px 4px",
                                    fontSize: 12,
                                    textAlign: "left",
                                    maxWidth: 280,
                                    overflow: "hidden",
                                    textOverflow: "ellipsis",
                                    whiteSpace: "nowrap",
                                  }}
                                  title={mountRoot ? `点击修改保存路径：${mountRoot}` : "点击配置本机保存路径"}
                                  onClick={() => openStorageConfig(n)}
                                >
                                  <FolderOpen size={12} />{" "}
                                  <code>{mountRoot || "未上报（需升级 Agent）"}</code>
                                </button>
                              ) : (
                                <small className="muted" title={mountRoot}>
                                  <code>{mountRoot || "未上报"}</code>
                                </small>
                              )}
                            </div>
                            {n.network_profile?.upload_enabled && (
                              <small className="muted">
                                {n.network_profile.disk_free_bytes != null
                                  ? `可用 ${(Number(n.network_profile.disk_free_bytes) / 1024 / 1024 / 1024).toFixed(1)}GB`
                                  : "磁盘未知"}
                                {n.peer_links && Number(n.peer_links.total_peers || 0) > 0
                                  ? ` · 可达 ${n.peer_links.reachable_peers ?? 0}/${n.peer_links.total_peers} 节点`
                                  : ""}
                              </small>
                            )}
                          </>
                        )}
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
                      <div className="exec-status-cell" style={{ gap: 4 }}>
                        {isDirect ? (
                          <span>{n.vcat_version || "—"}</span>
                        ) : (
                          <>
                            <div style={{ display: "flex", gap: 4, alignItems: "center", flexWrap: "wrap" }}>
                              <span>{n.agent_version ? `Agent v${n.agent_version}` : "Agent 旧版"}</span>
                              {n.is_outdated && <span className="badge warn">旧版</span>}
                            </div>
                            <small className="muted">MCP {n.vcat_version || "—"}</small>
                          </>
                        )}
                      </div>
                    </td>
                    <td>
                      <div className="button-row" style={{ flexWrap: "wrap" }}>
                        {canManage(n) && n.status !== "revoked" && !activated && (
                          <button
                            type="button"
                            className="primary"
                            onClick={() => activateNodeOnly(n)}
                          >
                            <CheckCircle2 size={13} />
                            激活
                          </button>
                        )}
                        {canManage(n) && n.status !== "revoked" && activated && (
                          <button
                            type="button"
                            className="primary"
                            disabled={!mcpOnline}
                            title={
                              mcpOnline
                                ? "从当前已激活 Agent 的 MCP 导入或增量同步平台账号数据"
                                : `MCP 离线（${n.mcp_error || "未开启"}），开启后可导入账号`
                            }
                            onClick={() => triggerImportNode(n)}
                          >
                            <UserPlus size={13} />
                            导入账号
                          </button>
                        )}
                        {canManage(n) && !isDirect && n.status !== "revoked" && n.is_outdated && (
                          <button
                            type="button"
                            className="text-button"
                            disabled={upgradeLoadingId === String(n.id)}
                            onClick={() => triggerUpgrade(n)}
                          >
                            <ArrowUpCircle size={13} />
                            {upgradeLoadingId === String(n.id) ? "升级中…" : "一键升级"}
                          </button>
                        )}
                        {canManage(n) && !isDirect && n.status !== "revoked" && (
                          <button
                            type="button"
                            className="text-button"
                            onClick={() => openStorageConfig(n)}
                          >
                            <FolderOpen size={12} /> 修改路径
                          </button>
                        )}
                        {canManage(n) && !isDirect && n.status !== "revoked" && activated && (
                          <button
                            type="button"
                            className="text-button"
                            onClick={() => deactivateNodeOnly(n)}
                          >
                            <Power size={12} /> 停用
                          </button>
                        )}
                        {isAdmin && n.status !== "revoked" && !n.is_default && (
                          <button
                            type="button"
                            className="text-button"
                            onClick={() => setDefaultNode(n.id, n.name)}
                          >
                            设为默认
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
                              }, "节点连接探测成功")
                            }
                          >
                            探测连接
                          </button>
                        )}
                        {canManage(n) && n.id !== "server-direct-default" && n.status !== "revoked" && (
                          <button
                            type="button"
                            className="text-button"
                            onClick={() =>
                              ctx.run(async () => {
                                await post(`/ops/nodes/${n.id}/revoke`, {});
                                fetchLatest();
                              }, "执行节点已吊销下线")
                            }
                          >
                            吊销下线
                          </button>
                        )}
                        {canManage(n) &&
                          n.id !== "server-direct-default" &&
                          ["revoked", "offline"].includes(n.status) && (
                            <button
                              type="button"
                              className="text-button"
                              onClick={() =>
                                ctx.run(async () => {
                                  await api(`/ops/nodes/${n.id}`, { method: "DELETE" });
                                  fetchLatest();
                                }, "离线节点已移除")
                              }
                            >
                              移除节点
                            </button>
                          )}
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="muted">暂无执行节点记录，请点击「部署 / 启动 Agent」或生成配对命令。</p>
      )}
      <Pagination label="执行节点" state={nodePage} />

      {deployOpen && (
        <AgentDeployModal ctx={ctx} onClose={() => setDeployOpen(false)} onDone={fetchLatest} />
      )}

      {storageNode && (
        <Modal title={`修改本机文件保存路径 · ${storageNode.name}`} onClose={() => setStorageNode(null)}>
          <div style={{ display: "grid", gap: 12 }}>
            <div className="schema-preview">
              <p style={{ margin: "0 0 4px" }}>
                <strong>当前保存路径：</strong>
                <code>{storageNode.mount_root || storageNode.capabilities?.asset_dir || "未上报（旧版 Agent）"}</code>
              </p>
              <small className="muted">
                操作系统：{storageNode.capabilities?.os_platform || "未知"}
                {storageNode.network_profile?.disk_free_bytes != null
                  ? ` · 当前目录可用空间 ${(Number(storageNode.network_profile.disk_free_bytes) / 1024 / 1024 / 1024).toFixed(1)} GB`
                  : ""}
              </small>
            </div>

            {!storageNode.supports_storage_config ? (
              <>
                <Notice>
                  当前节点运行的是旧版 Agent，尚不支持在线修改保存路径。请先点击下方按钮完成 Agent 升级，升级后即可随时在线修改路径。
                </Notice>
                <div className="button-row">
                  <button
                    type="button"
                    className="primary"
                    onClick={() => {
                      const target = storageNode;
                      setStorageNode(null);
                      triggerUpgrade(target);
                    }}
                  >
                    <ArrowUpCircle size={14} /> 立即升级此 Agent
                  </button>
                  <button type="button" onClick={() => setStorageNode(null)}>
                    关闭
                  </button>
                </div>
              </>
            ) : (
              <>
                <Field label="新的本机绝对路径（必须为该 Agent 所在机器上的绝对路径）">
                  <input
                    aria-label="本机保存绝对路径"
                    value={draftStoragePath}
                    onChange={(e) => setDraftStoragePath(e.target.value)}
                    placeholder="例如：/Users/kunnie/Videos/acquisition 或 D:\acquisition_videos"
                  />
                </Field>
                <label style={{ display: "flex", alignItems: "center", gap: 8, cursor: "pointer" }}>
                  <input
                    type="checkbox"
                    checked={migrateFiles}
                    onChange={(e) => setMigrateFiles(e.target.checked)}
                  />
                  <span>将当前目录下已有的受管视频文件一并迁移到新目录</span>
                </label>
                <small className="muted">
                  修改后会写入该机器的 <code>vcat_agent.env</code> 并立即生效，重启后不会丢失；禁止填写系统根目录（如 <code>/</code>、<code>/etc</code>、<code>C:\Windows</code>）。
                </small>
                <div className="button-row">
                  <button
                    type="button"
                    className="primary"
                    disabled={storageSaving || !draftStoragePath.trim()}
                    onClick={submitStorageConfig}
                  >
                    {storageSaving ? "正在应用…" : "保存并应用"}
                  </button>
                  <button type="button" onClick={() => setStorageNode(null)}>
                    取消
                  </button>
                </div>
              </>
            )}
          </div>
        </Modal>
      )}

      {upgradeModal && (
        <Modal
          title={`升级 Agent · ${upgradeModal.node_name || ""}`}
          onClose={() => setUpgradeModal(null)}
        >
          <div style={{ display: "grid", gap: 12 }}>
            <Notice>{upgradeModal.message}</Notice>
            <div style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" }}>
              <span className="badge warn">
                当前：{upgradeModal.previous_version ? `v${upgradeModal.previous_version}` : "历史旧版"}
              </span>
              <span>→</span>
              <span className="badge good">目标：v{upgradeModal.target_version}</span>
            </div>
            <Field label="目标电脑操作系统">
              <select
                aria-label="升级脚本操作系统"
                value={upgradeModal.os_key || "macos_arm64"}
                onChange={(e) => {
                  const nextOs = e.target.value;
                  if (upgradeModal._node) {
                    triggerUpgrade(upgradeModal._node, nextOs);
                  }
                }}
              >
                {OS_OPTIONS.map(([val, lbl]) => (
                  <option key={val} value={val}>
                    {lbl}
                  </option>
                ))}
              </select>
            </Field>
            <div>
              <strong>方式一：在该电脑终端执行一行原地升级命令（推荐）</strong>
              <pre style={{ marginTop: 6, whiteSpace: "pre-wrap", wordBreak: "break-all" }}>
                {upgradeModal.one_line_command}
              </pre>
              <div className="button-row" style={{ marginTop: 8 }}>
                <button type="button" className="primary" onClick={copyUpgradeCommand}>
                  <Copy size={14} /> {copiedCmd ? "已复制" : "一键复制升级命令"}
                </button>
                <button type="button" onClick={downloadUpgradeScript}>
                  <Download size={14} /> 下载升级脚本 ({upgradeModal.script_filename})
                </button>
              </div>
            </div>
            <small className="muted">
              原地升级不会删除 <code>node_credentials.json</code> 与 <code>VCAT_MCP_TOKEN</code>，无需重新配对；升级并自动重启守护进程后，节点版本将变为 v{upgradeModal.target_version}，后续更新可直接一键远程升级。
            </small>
            <div className="button-row">
              <button
                type="button"
                onClick={() => {
                  fetchLatest();
                  setUpgradeModal(null);
                }}
              >
                我已执行，刷新状态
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
      title={`执行节点实时状态 · Agent在线 ${agentOnlineCount}/${nodes.length} · MCP在线 ${mcpOnlineCount}/${nodes.length}`}
      subtitle={`当前模式：${EXECUTOR_MODES[currentMode] || currentMode}`}
      action={<Radio size={16} className="muted" />}
    >
      {body}
    </Card>
  );
}
