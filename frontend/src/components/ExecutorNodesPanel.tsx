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
  Globe,
} from "lucide-react";
import { api, post, updateExecutorNodeNetworkConfig, type NetworkConnectivityCheck, type Row } from "../api";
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

  // Public network / tunnel address modal state
  const [networkNode, setNetworkNode] = useState<Row | null>(null);
  const [draftAdvertiseUrls, setDraftAdvertiseUrls] = useState("");
  const [draftLanZone, setDraftLanZone] = useState("");
  const [draftCpolarApiUrl, setDraftCpolarApiUrl] = useState("");
  const [draftCpolarEnabled, setDraftCpolarEnabled] = useState(false);
  const [draftCpolarAuthtoken, setDraftCpolarAuthtoken] = useState("");
  const [draftCpolarSubdomain, setDraftCpolarSubdomain] = useState("");
  const [draftCpolarRegion, setDraftCpolarRegion] = useState("");
  const [cpolarInstalling, setCpolarInstalling] = useState(false);
  const [networkSaving, setNetworkSaving] = useState(false);
  const [networkChecks, setNetworkChecks] = useState<NetworkConnectivityCheck[] | null>(null);
  const [networkGuideOpen, setNetworkGuideOpen] = useState(false);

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

  const openNetworkConfig = (n: Row) => {
    setNetworkNode(n);
    const curUrls: string[] = Array.isArray(n.advertise_urls)
      ? n.advertise_urls
      : Array.isArray(n.network_profile?.advertise_urls)
        ? n.network_profile.advertise_urls
        : [];
    const cp = n.cpolar || n.network_profile?.cpolar || {};
    setDraftAdvertiseUrls(curUrls.join("\n"));
    setDraftLanZone(String(n.lan_zone || ""));
    setDraftCpolarApiUrl(String(n.cpolar_api_url || n.network_profile?.cpolar_api_url || ""));
    setDraftCpolarEnabled(Boolean(cp?.enabled));
    setDraftCpolarAuthtoken("");
    setDraftCpolarSubdomain(String(cp?.subdomain || ""));
    setDraftCpolarRegion(String(cp?.region || ""));
    setNetworkChecks(null);
    setNetworkGuideOpen(curUrls.length === 0 && !cp?.running);
  };

  const installNodeCpolar = async () => {
    if (!networkNode) return;
    setCpolarInstalling(true);
    try {
      const res = await ctx.run(
        async () =>
          updateExecutorNodeNetworkConfig(String(networkNode.id), {
            install_cpolar: true,
            verify_connectivity: false,
          }),
        "",
      );
      if (res) {
        if (res.node) setNetworkNode(res.node);
        ctx.notify(
          res.cpolar_newly_installed
            ? "已在节点机器自动安装 cpolar 客户端（免 Homebrew / 免管理员权限）"
            : "节点机器已安装 cpolar 客户端",
        );
        fetchLatest();
      }
    } finally {
      setCpolarInstalling(false);
    }
  };

  const submitNetworkConfig = async (verifyConnectivity: boolean) => {
    if (!networkNode) return;
    setNetworkSaving(true);
    setNetworkChecks(null);
    try {
      const parsedUrls = draftAdvertiseUrls
        .split(/[\n,]+/)
        .map((s) => s.trim())
        .filter(Boolean);
      const payload: Parameters<typeof updateExecutorNodeNetworkConfig>[1] = {
        advertise_urls: parsedUrls,
        lan_zone: draftLanZone.trim() || null,
        cpolar_api_url: draftCpolarApiUrl.trim() || null,
        cpolar_enabled: draftCpolarEnabled,
        cpolar_subdomain: draftCpolarSubdomain.trim() || null,
        cpolar_region: draftCpolarRegion.trim() || null,
        verify_connectivity: verifyConnectivity,
      };
      if (draftCpolarAuthtoken.trim()) {
        payload.cpolar_authtoken = draftCpolarAuthtoken.trim();
      }
      const res = await ctx.run(
        async () => updateExecutorNodeNetworkConfig(String(networkNode.id), payload),
        "",
      );
      if (res) {
        const checks: NetworkConnectivityCheck[] = Array.isArray(res.connectivity_checks)
          ? res.connectivity_checks
          : [];
        setNetworkChecks(checks);
        setDraftCpolarAuthtoken("");
        if (res.node) {
          setNetworkNode(res.node);
        }
        if (checks.length > 0) {
          const okCount = checks.filter((c) => c.reachable).length;
          ctx.notify(
            okCount === checks.length
              ? `公网直连地址已保存，全部 ${okCount} 个地址 HTTPS 自检通过`
              : `公网直连地址已保存，但 ${checks.length - okCount}/${checks.length} 个地址公网探测未通过，请查看下方诊断结果`,
          );
        } else if (draftCpolarEnabled && res.cpolar?.public_url) {
          ctx.notify(`内置 cpolar 隧道已启动：${res.cpolar.public_url}`);
        } else if (parsedUrls.length === 0 && !draftCpolarEnabled) {
          ctx.notify("已清空公网直连地址，当前节点恢复为仅内网直传模式");
        } else {
          ctx.notify("公网直连地址已保存并同步至 Agent");
        }
        fetchLatest();
      }
    } finally {
      setNetworkSaving(false);
    }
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
            install_cpolar: true,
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
                                  {n.has_public_https || (Array.isArray(n.wan_https_urls) && n.wan_https_urls.length > 0) ? (
                                    <span
                                      className="badge good"
                                      title={
                                        [
                                          ...(n.cpolar?.running && n.cpolar?.public_url
                                            ? [`cpolar 托管运行中: ${n.cpolar.public_url}`]
                                            : []),
                                          ...(Array.isArray(n.wan_https_urls) ? n.wan_https_urls : []),
                                        ].join("\n")
                                      }
                                    >
                                      公网 HTTPS
                                    </span>
                                  ) : (
                                    <span
                                      className="badge"
                                      title="当前仅支持本机/同局域网直传，跨公网请点击「公网地址」启用内置 cpolar 或配置穿透地址"
                                    >
                                      仅内网
                                    </span>
                                  )}
                                  {n.cpolar?.enabled && !n.cpolar?.running && n.cpolar?.last_error && (
                                    <span className="badge warn" title={String(n.cpolar.last_error)}>
                                      cpolar 异常
                                    </span>
                                  )}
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
                        {canManage(n) && !isDirect && n.status !== "revoked" && (
                          <button
                            type="button"
                            className="text-button"
                            onClick={() => openNetworkConfig(n)}
                          >
                            <Globe size={12} /> 公网地址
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

      {networkNode && (
        <Modal
          title={`配置公网直连地址（内网穿透） · ${networkNode.name}`}
          onClose={() => setNetworkNode(null)}
        >
          <div style={{ display: "grid", gap: 12 }}>
            <div className="schema-preview">
              <p style={{ margin: "0 0 6px" }}>
                <strong>当前已上报端点（媒体端口 :{networkNode.network_profile?.upload_port || 18900}）：</strong>
              </p>
              {Array.isArray(networkNode.network_profile?.endpoints) &&
              networkNode.network_profile.endpoints.length > 0 ? (
                <ul style={{ margin: 0, paddingLeft: 18, display: "grid", gap: 4 }}>
                  {networkNode.network_profile.endpoints.map((ep: Row, idx: number) => (
                    <li key={`${ep.url}-${idx}`} style={{ fontSize: 12 }}>
                      <span
                        className={`badge ${
                          ep.kind === "wan" && String(ep.url || "").startsWith("https://")
                            ? "good"
                            : ""
                        }`}
                        style={{ marginRight: 6 }}
                      >
                        {ep.kind === "loopback"
                          ? "本机"
                          : String(ep.kind || "").startsWith("lan")
                            ? "局域网"
                            : ep.kind === "wan"
                              ? "公网穿透"
                              : ep.kind}
                      </span>
                      <code>{ep.url}</code>
                      {ep.source === "cpolar_managed" && (
                        <small className="muted" style={{ marginLeft: 6 }}>
                          (内置 cpolar 托管)
                        </small>
                      )}
                      {ep.source === "cpolar_api" && (
                        <small className="muted" style={{ marginLeft: 6 }}>
                          (cpolar 自动发现)
                        </small>
                      )}
                    </li>
                  ))}
                </ul>
              ) : (
                <small className="muted">暂未上报端点（请确认 Agent 在线且已启用媒体直传）</small>
              )}
            </div>

            {!networkNode.supports_network_config ? (
              <>
                <Notice>
                  当前节点运行的是旧版 Agent（{networkNode.agent_version ? `v${networkNode.agent_version}` : "历史版本"}），尚不支持在线下发公网直连地址与内置 cpolar 托管。请先点击下方按钮一键升级至 v{networkNode.latest_agent_version || "2.1.0"}（升级时会自动补装 cpolar 客户端）。
                </Notice>
                <div className="button-row">
                  <button
                    type="button"
                    className="primary"
                    onClick={() => {
                      const target = networkNode;
                      setNetworkNode(null);
                      triggerUpgrade(target);
                    }}
                  >
                    <ArrowUpCircle size={14} /> 立即升级此 Agent
                  </button>
                  <button type="button" onClick={() => setNetworkNode(null)}>
                    关闭
                  </button>
                </div>
              </>
            ) : (
              <>
                {(() => {
                  const cp = networkNode.cpolar || networkNode.network_profile?.cpolar || {};
                  return (
                    <div className="schema-preview" style={{ display: "grid", gap: 10 }}>
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                        <strong>内置 cpolar 内网穿透托管（随 Agent 部署 / 一键升级自动安装）</strong>
                        <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                          <span className={`badge ${cp.installed ? "good" : "warn"}`}>
                            {cp.installed ? `已安装${cp.version ? ` v${cp.version}` : ""}` : "未安装"}
                          </span>
                          <span className={`badge ${cp.running ? "good" : ""}`}>
                            {cp.running ? "隧道运行中" : "隧道未启动"}
                          </span>
                          <span className={`badge ${cp.token_configured ? "good" : ""}`}>
                            {cp.token_configured ? "Token 已配置" : "未配 Token"}
                          </span>
                        </div>
                      </div>
                      {cp.public_url && (
                        <div style={{ fontSize: 12 }}>
                          当前自动捕获公网地址：<code>{cp.public_url}</code>
                          <small className="muted" style={{ marginLeft: 6 }}>（重启自动刷新上报，无需手工复制）</small>
                        </div>
                      )}
                      {cp.last_error && <p className="error-text" style={{ margin: 0 }}>{cp.last_error}</p>}
                      {!cp.installed && (
                        <div className="button-row">
                          <button
                            type="button"
                            disabled={cpolarInstalling || networkSaving}
                            onClick={installNodeCpolar}
                          >
                            <Download size={13} />
                            {cpolarInstalling ? "正在节点机器下载安装 cpolar…" : "一键远程安装 cpolar（约 7 MB）"}
                          </button>
                        </div>
                      )}
                      <label style={{ display: "flex", alignItems: "center", gap: 8, cursor: "pointer" }}>
                        <input
                          type="checkbox"
                          aria-label="启用内置 cpolar 隧道托管"
                          checked={draftCpolarEnabled}
                          onChange={(e) => setDraftCpolarEnabled(e.target.checked)}
                        />
                        <span>启用 Agent 内置 cpolar 隧道托管（保存后若未安装会自动补装并拉起公网 HTTPS 隧道）</span>
                      </label>
                      <Field label="cpolar Authtoken（写入该机器 0600 私有配置，不落库不回显）">
                        <input
                          type="password"
                          aria-label="节点 cpolar Authtoken"
                          value={draftCpolarAuthtoken}
                          onChange={(e) => setDraftCpolarAuthtoken(e.target.value)}
                          placeholder={
                            cp.token_configured
                              ? "已配置（留空保持不变，输入新值可覆盖）"
                              : "登录 cpolar 后台 → 左侧「验证」复制 Authtoken"
                          }
                          maxLength={256}
                        />
                      </Field>
                      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
                        <Field label="固定子域名（付费版可选）">
                          <input
                            aria-label="节点 cpolar 固定子域名"
                            value={draftCpolarSubdomain}
                            onChange={(e) => setDraftCpolarSubdomain(e.target.value)}
                            placeholder="留空则使用随机域名"
                            maxLength={63}
                          />
                        </Field>
                        <Field label="节点区域（可选）">
                          <input
                            aria-label="节点 cpolar 区域"
                            value={draftCpolarRegion}
                            onChange={(e) => setDraftCpolarRegion(e.target.value)}
                            placeholder="留空自动分配（如 cn_top / cn_vip）"
                            maxLength={32}
                          />
                        </Field>
                      </div>
                    </div>
                  );
                })()}

                <Field label="手动公网 HTTPS 穿透地址（可选，一行一个；兼容花生壳 / SakuraFrp / 自建 frpc）">
                  <textarea
                    aria-label="公网 HTTPS 穿透地址"
                    rows={2}
                    value={draftAdvertiseUrls}
                    onChange={(e) => setDraftAdvertiseUrls(e.target.value)}
                    placeholder={"例如：\nhttps://abc123.r9.cpolar.top\nhttps://media.example.com"}
                  />
                </Field>
                <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
                  <Field label="局域网区域标识（可选，同标识机器优先局域网互联）">
                    <input
                      aria-label="局域网区域标识"
                      value={draftLanZone}
                      onChange={(e) => setDraftLanZone(e.target.value)}
                      placeholder="例如：office-bj"
                      maxLength={64}
                    />
                  </Field>
                  <Field label="cpolar 本机状态接口（可选，免费版自动跟域名）">
                    <input
                      aria-label="cpolar 本机状态接口"
                      value={draftCpolarApiUrl}
                      onChange={(e) => setDraftCpolarApiUrl(e.target.value)}
                      placeholder="http://127.0.0.1:4040/api/tunnels"
                      maxLength={300}
                    />
                  </Field>
                </div>

                <div>
                  <button
                    type="button"
                    className="text-button"
                    onClick={() => setNetworkGuideOpen((v) => !v)}
                  >
                    {networkGuideOpen ? "收起" : "展开"}国内内网穿透配置指引（cpolar / 花生壳 / SakuraFrp）
                  </button>
                  {networkGuideOpen && (
                    <div className="schema-preview" style={{ marginTop: 6, fontSize: 12, lineHeight: 1.6 }}>
                      <p style={{ margin: "0 0 6px" }}>
                        在 Agent 所在电脑上启动任意国内 HTTPS 内网穿透，将公网隧道转发到本机{" "}
                        <code>http://127.0.0.1:{networkNode.network_profile?.upload_port || 18900}</code>，再把分配的{" "}
                        <code>https://...</code> 域名粘贴到上方即可：
                      </p>
                      <ul style={{ margin: 0, paddingLeft: 18 }}>
                        <li>
                          <strong>cpolar（免备案域名，推荐）</strong>：执行 <code>cpolar http {networkNode.network_profile?.upload_port || 18900}</code> 或在 Web 后台建 HTTP 隧道指向 <code>{networkNode.network_profile?.upload_port || 18900}</code>，复制生成的 <code>https://*.cpolar.top</code> 地址。
                        </li>
                        <li>
                          <strong>花生壳（Oray）</strong>：新建 HTTPS 映射指向 <code>127.0.0.1:{networkNode.network_profile?.upload_port || 18900}</code>，填入分配的 <code>https://</code> 域名。
                        </li>
                        <li>
                          <strong>SakuraFrp / 自建 frpc</strong>：创建 HTTPS 隧道指向 <code>127.0.0.1:{networkNode.network_profile?.upload_port || 18900}</code>，填入已配置正式证书的 <code>https://</code> 域名。
                        </li>
                      </ul>
                      <p className="muted" style={{ margin: "6px 0 0" }}>
                        同局域网仍优先走局域网直传，跨公网自动走上述 HTTPS 隧道；大于 32 MB 的视频前端会自动按 16 MB 分片上传，且视频数据完全不经业务服务器。
                      </p>
                    </div>
                  )}
                </div>

                {networkChecks && networkChecks.length > 0 && (
                  <div className="schema-preview" aria-label="公网连通性自检结果">
                    <strong style={{ display: "block", marginBottom: 6 }}>服务端公网 HTTPS 连通性自检结果：</strong>
                    <div style={{ display: "grid", gap: 6 }}>
                      {networkChecks.map((item) => (
                        <div
                          key={item.url}
                          style={{ display: "flex", flexDirection: "column", gap: 2, fontSize: 12 }}
                        >
                          <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                            <span className={`badge ${item.reachable ? "good" : "bad"}`}>
                              {item.reachable
                                ? `连通正常 · ${item.rtt_ms ?? "-"} ms`
                                : "探测失败"}
                            </span>
                            <code>{item.url}</code>
                            {item.reachable && (
                              <small className="muted">TLS 证书有效 · 节点签名匹配</small>
                            )}
                          </div>
                          {item.error && <span className="error-text">{item.error}</span>}
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                <small className="muted">
                  保存后会立即写入该节点机器的 <code>vcat_agent.env</code> 并即时生效（无需重启 Agent）；只允许填写带有效正式证书的公网 <code>https://</code> 地址。
                </small>
                <div className="button-row">
                  <button
                    type="button"
                    className="primary"
                    disabled={networkSaving}
                    onClick={() => submitNetworkConfig(true)}
                  >
                    {networkSaving ? "正在保存并自检…" : "保存并测试连通性"}
                  </button>
                  <button
                    type="button"
                    disabled={networkSaving}
                    onClick={() => submitNetworkConfig(false)}
                  >
                    仅保存
                  </button>
                  <button type="button" onClick={() => setNetworkNode(null)}>
                    关闭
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
              原地升级不会删除 <code>node_credentials.json</code> 与 <code>VCAT_MCP_TOKEN</code>，无需重新配对；脚本同时会自动检测并补装 cpolar 绿色客户端（至 <code>~/.acquisition-vcat-agent/bin</code>）。升级并自动重启守护进程后，节点版本将变为 v{upgradeModal.target_version}，后续更新可直接一键远程升级。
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
