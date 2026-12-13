import { Pagination, usePagination } from "./Pagination";
import { useEffect, useMemo, useState } from "react";
import {
  RefreshCw,
  Radio,
  Pencil,
  Download,
  ArrowUpCircle,
  Copy,
  Check,
  Wrench,
  Trash2,
  AlertTriangle,
  CheckCircle2,
  ExternalLink,
} from "lucide-react";
import { api, post, probeLocalAgentHealth, rememberLocalAgentPort, type Row } from "../api";
import { Card, Field, Modal, Notice } from "./ui";
import AgentDeployModal from "./AgentDeployModal";
import NodeCommandsModal from "./NodeCommandsModal";
import VcatOnboardingCard from "./VcatOnboardingCard";
import { useLocalNodeStatus } from "./LocalNodeDeployBanner";
import { type Ctx } from "../context";

const OS_OPTIONS = [
  { key: "macos_arm64", label: "macOS (Apple Silicon / M系列)" },
  { key: "macos_x64", label: "macOS (Intel x64)" },
  { key: "windows_x64", label: "Windows 10/11 (x64)" },
];

function formatInstallerBytes(size?: number | null): string {
  if (!size || size <= 0) return "";
  const mb = size / (1024 * 1024);
  return mb >= 1 ? `${mb.toFixed(1)} MB` : `${Math.max(1, Math.round(size / 1024))} KB`;
}

function formatDeviceOs(osPlatform?: string | null, arch?: string | null): string {
  const plat = String(osPlatform || "").toLowerCase();
  const cpu = String(arch || "").toLowerCase();
  if (plat === "darwin" || plat.includes("mac")) {
    if (cpu.includes("arm") || cpu.includes("aarch")) return "macOS (Apple Silicon)";
    if (cpu.includes("x86") || cpu.includes("amd64") || cpu.includes("x64")) return "macOS (Intel)";
    return "macOS";
  }
  if (plat.startsWith("win")) return "Windows";
  if (plat.includes("linux")) return "Linux";
  return "桌面端";
}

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

function formatAbsoluteTime(iso?: string | null): string {
  if (!iso) return "暂无心跳记录";
  try {
    const dt = new Date(iso);
    if (Number.isNaN(dt.getTime())) return String(iso);
    return dt.toLocaleString("zh-CN", { hour12: false });
  } catch {
    return String(iso);
  }
}

function isInsecurePublicHttp(): boolean {
  if (typeof window === "undefined") return false;
  const { protocol, hostname } = window.location;
  if (protocol !== "http:") return false;
  return hostname !== "127.0.0.1" && hostname !== "localhost" && hostname !== "::1";
}

type LocalCheckState = {
  checking: boolean;
  checkedAt: string | null;
  pnaRisk: boolean;
  localReachable: boolean;
  health: Row | null;
  diagnose: Row | null;
  error: string | null;
  repairing: boolean;
  repairMessage: string | null;
  repairOk: boolean | null;
};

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
  const [commandsModalNode, setCommandsModalNode] = useState<{ id: string; name: string } | null>(null);
  const [upgradingId, setUpgradingId] = useState<string | null>(null);
  const [upgradeModal, setUpgradeModal] = useState<{ node: Row; plan: Row } | null>(null);
  const [viewScope, setViewScope] = useState<"mine" | "all">("mine");
  const [refreshing, setRefreshing] = useState(false);

  // Local check & one-click repair modal state
  const [repairNode, setRepairNode] = useState<Row | null>(null);
  const [repairMcpToken, setRepairMcpToken] = useState("");
  const [repairPortInput, setRepairPortInput] = useState("18899");
  const [localCheck, setLocalCheck] = useState<LocalCheckState>({
    checking: false,
    checkedAt: null,
    pnaRisk: false,
    localReachable: false,
    health: null,
    diagnose: null,
    error: null,
    repairing: false,
    repairMessage: null,
    repairOk: null,
  });

  // One-click uninstall modal state
  const [uninstallTarget, setUninstallTarget] = useState<Row | null>(null);
  const [uninstallRemoveRecord, setUninstallRemoveRecord] = useState(false);
  const [uninstallRevokeServer, setUninstallRevokeServer] = useState(true);
  const [uninstallingId, setUninstallingId] = useState<string | null>(null);
  const [uninstallResult, setUninstallResult] = useState<Row | null>(null);
  const [copiedUninstallCmd, setCopiedUninstallCmd] = useState(false);

  useEffect(() => {
    if (nodesInfo) setData(nodesInfo);
  }, [nodesInfo]);

  const fetchLatest = () => {
    return api<Row>("/ops/nodes")
      .then((res) => {
        setData(res);
        onChanged?.(res);
      })
      .catch(() => {});
  };

  const handleManualRefresh = async () => {
    setRefreshing(true);
    try {
      await Promise.all([probeLocalAgentHealth(true), fetchLatest()]);
    } finally {
      setRefreshing(false);
    }
  };

  useEffect(() => {
    void fetchLatest();
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") {
        void fetchLatest();
      }
    }, 60000);
    return () => window.clearInterval(timer);
  }, [ctx.version]);

  const nodes: Row[] = data?.nodes || [];
  const localNodeState = useLocalNodeStatus(data, ctx.me?.id);
  const localProbeId = localNodeState.localProbe?.node_id || null;
  const isAdmin = ctx.me?.role === "admin";
  const latestVersion = data?.latest_agent_version || "3.2.3";

  const myNodesCount = useMemo(
    () => nodes.filter((n) => n.owner_user_id === ctx.me?.id || (localProbeId && n.id === localProbeId)).length,
    [nodes, ctx.me?.id, localProbeId],
  );
  const hasOtherUsersNodes = isAdmin && nodes.length > myNodesCount;

  const sortedVisibleNodes = useMemo(() => {
    const filtered =
      hasOtherUsersNodes && viewScope === "mine"
        ? nodes.filter((n) => n.owner_user_id === ctx.me?.id || (localProbeId && n.id === localProbeId))
        : nodes;
    return [...filtered].sort((a, b) => {
      const aLocal = localProbeId && a.id === localProbeId ? 0 : 1;
      const bLocal = localProbeId && b.id === localProbeId ? 0 : 1;
      if (aLocal !== bLocal) return aLocal - bLocal;
      const aMine = a.owner_user_id === ctx.me?.id ? 0 : 1;
      const bMine = b.owner_user_id === ctx.me?.id ? 0 : 1;
      if (aMine !== bMine) return aMine - bMine;
      const aRev = a.status === "revoked" ? 1 : 0;
      const bRev = b.status === "revoked" ? 1 : 0;
      if (aRev !== bRev) return aRev - bRev;
      const aOn = a.status === "online" || a.status === "mcp_error" ? 0 : 1;
      const bOn = b.status === "online" || b.status === "mcp_error" ? 0 : 1;
      if (aOn !== bOn) return aOn - bOn;
      const aDef = a.is_default ? 0 : 1;
      const bDef = b.is_default ? 0 : 1;
      return aDef - bDef;
    });
  }, [nodes, hasOtherUsersNodes, viewScope, ctx.me?.id, localProbeId]);

  const nodePage = usePagination(sortedVisibleNodes);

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

  const getOptionalLocalTicket = async (nodeId?: string): Promise<string> => {
    try {
      const res = (await post(
        "/ops/my-agent/local-ticket",
        nodeId ? { node_id: nodeId } : {},
      )) as Row;
      return String(res?.ticket || "");
    } catch {
      return "";
    }
  };

  const runLocalCheck = async (targetNode: Row) => {
    const port = Number(targetNode.local_port || 18899);
    const pnaRisk = isInsecurePublicHttp();
    setLocalCheck((prev) => ({
      ...prev,
      checking: true,
      pnaRisk,
      error: null,
      repairMessage: null,
      repairOk: null,
    }));

    const ctrl = new AbortController();
    const timer = window.setTimeout(() => ctrl.abort(), 2200);
    try {
      const resp = await fetch(`http://127.0.0.1:${port}/health`, { signal: ctrl.signal });
      const health = (await resp.json()) as Row;
      let diagnose: Row | null = null;
      try {
        const ticket = await getOptionalLocalTicket();
        const headers: Record<string, string> = { "Content-Type": "application/json" };
        if (ticket) headers["X-Local-Ticket"] = ticket;
        const diagResp = await fetch(`http://127.0.0.1:${port}/local/diagnose`, {
          method: "POST",
          headers,
          body: "{}",
        });
        if (diagResp.ok) {
          diagnose = (await diagResp.json()) as Row;
        }
      } catch {
        // Fallback to /health data only
      }
      setLocalCheck({
        checking: false,
        checkedAt: new Date().toLocaleTimeString("zh-CN", { hour12: false }),
        pnaRisk,
        localReachable: true,
        health,
        diagnose,
        error: null,
        repairing: false,
        repairMessage: null,
        repairOk: null,
      });
    } catch {
      setLocalCheck({
        checking: false,
        checkedAt: new Date().toLocaleTimeString("zh-CN", { hour12: false }),
        pnaRisk,
        localReachable: false,
        health: null,
        diagnose: null,
        error: pnaRisk
          ? `无法直连本机 127.0.0.1:${port}：本机执行端可能未启动，或当前通过非 HTTPS 公网地址访问被浏览器拦截（可使用下方「协议拉起并修复」绕过）。`
          : `未检测到运行中的本机执行端（127.0.0.1:${port} 无响应），可能进程已退出、开机未自启或尚未安装。`,
        repairing: false,
        repairMessage: null,
        repairOk: null,
      });
    } finally {
      window.clearTimeout(timer);
    }
  };

  const openRepairModal = (n: Row) => {
    setRepairNode(n);
    setRepairMcpToken("");
    setRepairPortInput(String(Number(n.local_port || 18899)));
    void runLocalCheck(n);
  };

  const probeConnection = (n: Row) =>
    ctx.run(async () => {
      const res = (await post(`/ops/nodes/${n.id}/probe`, {})) as Row;
      fetchLatest();
      if (res?.ok) {
        ctx.notify(`本机执行端「${n.name}」与发布端连接正常`);
      } else {
        const errMsg = String(res?.error || "本机执行端离线或发布端未就绪");
        ctx.notify(`探测未连通：${errMsg}`);
        openRepairModal(res?.node || n);
      }
    });

  const executeLocalRepair = async (
    action: "reconnect_heartbeat" | "rebind_pair" | "update_mcp_token" | "ensure_daemon" | "launch_vcat" | "protocol_repair" | "change_port",
  ) => {
    if (!repairNode) return;
    const port = Number(localCheck.health?.local_port || repairNode.local_port || 18899);
    setLocalCheck((prev) => ({ ...prev, repairing: true, repairMessage: null, repairOk: null }));
    try {
      if (action === "change_port") {
        const nextPort = Number(repairPortInput);
        if (!Number.isInteger(nextPort) || nextPort < 1024 || nextPort > 65535) {
          throw new Error("请输入有效的服务端口（1024 至 65535 之间）");
        }
        const ticket = await getOptionalLocalTicket(repairNode.id);
        const headers: Record<string, string> = { "Content-Type": "application/json" };
        if (ticket) headers["X-Local-Ticket"] = ticket;
        const resp = await fetch(`http://127.0.0.1:${port}/local/repair`, {
          method: "POST",
          headers,
          body: JSON.stringify({
            action: "change_port",
            local_port: nextPort,
            server_url: window.location.origin,
          }),
        });
        const body = (await resp.json().catch(() => ({}))) as Row;
        if (!resp.ok) {
          if (body.suggested_port) {
            setRepairPortInput(String(body.suggested_port));
          }
          throw new Error(String(body.detail || `修改服务端口失败 (HTTP ${resp.status})`));
        }
        rememberLocalAgentPort(nextPort, {
          node_id: repairNode.id,
          node_name: repairNode.name,
          server_url: window.location.origin,
        });
        const updatedNode = { ...repairNode, local_port: nextPort };
        setRepairNode(updatedNode);
        await probeLocalAgentHealth(true, nextPort);
        fetchLatest();
        await runLocalCheck(updatedNode);
        setLocalCheck((prev) => ({
          ...prev,
          repairing: false,
          repairOk: true,
          repairMessage: `本机服务端口已成功修改为 ${nextPort} 并同步至服务端！`,
        }));
        ctx.notify(`本机执行端服务端口已切换为 ${nextPort}`);
        return;
      }
      if (action === "protocol_repair") {
        const pair = (await post("/ops/nodes/pair-code", { label: repairNode.name || "本机执行端" })) as Row;
        const url =
          `acq-vcat-agent://repair?server=${encodeURIComponent(window.location.origin)}` +
          `&code=${encodeURIComponent(String(pair.pair_code || ""))}` +
          `&name=${encodeURIComponent(String(repairNode.name || "本机执行端"))}` +
          `&action=rebind_pair`;
        window.location.href = url;
        setLocalCheck((prev) => ({
          ...prev,
          repairing: false,
          repairOk: true,
          repairMessage: "已尝试通过本机协议拉起并重新配对执行端，请在浏览器弹窗中点击「允许打开」，约 3~5 秒后自动刷新心跳状态。",
        }));
        window.setTimeout(() => {
          fetchLatest();
          if (repairNode) void runLocalCheck(repairNode);
        }, 3500);
        return;
      }

      if (action === "rebind_pair") {
        const pair = (await post("/ops/nodes/pair-code", { label: repairNode.name || "本机执行端" })) as Row;
        const ticket = await getOptionalLocalTicket();
        const headers: Record<string, string> = { "Content-Type": "application/json" };
        if (ticket) headers["X-Local-Ticket"] = ticket;
        const resp = await fetch(`http://127.0.0.1:${port}/local/pair`, {
          method: "POST",
          headers,
          body: JSON.stringify({
            server_url: window.location.origin,
            pair_code: pair.pair_code,
            node_name: repairNode.name || "本机执行端",
            mcp_token: repairMcpToken.trim() || undefined,
            force_rebind: true,
          }),
        });
        const body = (await resp.json().catch(() => ({}))) as Row;
        if (!resp.ok) {
          throw new Error(String(body.detail || `重新配对失败 (HTTP ${resp.status})`));
        }
        fetchLatest();
        await runLocalCheck(repairNode);
        setLocalCheck((prev) => ({
          ...prev,
          repairing: false,
          repairOk: true,
          repairMessage: body.heartbeat_ok
            ? "已一键重新配对并成功上报心跳，节点已恢复在线！"
            : `已完成重新配对，但首次心跳异常：${body.heartbeat_error || "请稍后重试"}`,
        }));
        ctx.notify("本机执行端已重新配对并恢复心跳");
        return;
      }

      const ticket = await getOptionalLocalTicket();
      const headers: Record<string, string> = { "Content-Type": "application/json" };
      if (ticket) headers["X-Local-Ticket"] = ticket;
      const resp = await fetch(`http://127.0.0.1:${port}/local/repair`, {
        method: "POST",
        headers,
        body: JSON.stringify({
          action,
          mcp_token: action === "update_mcp_token" ? repairMcpToken.trim() : "",
          server_url: window.location.origin,
        }),
      });
      const body = (await resp.json().catch(() => ({}))) as Row;
      if (!resp.ok) {
        throw new Error(String(body.detail || `本机修复失败 (HTTP ${resp.status})`));
      }
      fetchLatest();
      await runLocalCheck(repairNode);
      const summary = Array.isArray(body.actions_done) ? body.actions_done.join("；") : "";
      setLocalCheck((prev) => ({
        ...prev,
        repairing: false,
        repairOk: Boolean(body.ok),
        repairMessage: body.ok
          ? summary || "本机一键修复已完成，请查看最新状态。"
          : String(body.error || summary || "修复未完全成功，请查看诊断详情"),
      }));
      if (body.ok) {
        setRepairMcpToken("");
        ctx.notify(summary || "本机一键修复完成");
      }
    } catch (err: any) {
      setLocalCheck((prev) => ({
        ...prev,
        repairing: false,
        repairOk: false,
        repairMessage: String(err?.message || err || "一键修复执行失败"),
      }));
    }
  };

  const triggerUpgrade = (n: Row, osKey?: string) =>
    ctx.run(async () => {
      setUpgradingId(n.id);
      try {
        const res = (await post(`/ops/nodes/${n.id}/upgrade`, {
          ...(osKey ? { os_key: osKey } : {}),
          server_url: window.location.origin,
        })) as Row;
        if (res.mode === "gui_installer" || res.mode === "in_place_script") {
          setUpgradeModal({ node: n, plan: res });
        } else {
          setUpgradeModal(null);
          ctx.notify(res.message || `本机执行端「${n.name}」已完成远程自升级`);
          void fetchLatest();
          window.setTimeout(() => {
            void probeLocalAgentHealth(true);
            void fetchLatest();
          }, 4500);
        }
      } finally {
        setUpgradingId(null);
      }
    });

  const openUninstallModal = (n: Row) => {
    setUninstallTarget(n);
    setUninstallRemoveRecord(false);
    setUninstallRevokeServer(true);
    setUninstallResult(null);
    setCopiedUninstallCmd(false);
  };

  const executeUninstall = async (targetNode: Row, osKeyOverride?: string) => {
    setUninstallingId(targetNode.id);
    setCopiedUninstallCmd(false);
    try {
      const res = (await post(`/ops/nodes/${targetNode.id}/uninstall`, {
        ...(osKeyOverride ? { os_key: osKeyOverride } : {}),
        remove_record: uninstallRemoveRecord,
        revoke_server_node: uninstallRevokeServer,
      })) as Row;
      setUninstallResult(res);
      fetchLatest();
      if (res.mode === "remote_self_uninstall") {
        ctx.notify(res.message || `已向「${targetNode.name}」下发一键卸载`);
      }
    } catch (err: any) {
      ctx.notify(String(err?.message || "卸载请求失败"));
    } finally {
      setUninstallingId(null);
    }
  };

  const copyCommand = async (text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedUninstallCmd(true);
      ctx.notify("已复制一行全量卸载命令");
      window.setTimeout(() => setCopiedUninstallCmd(false), 2000);
    } catch {
      ctx.notify("复制失败，请手动选中命令复制");
    }
  };

  const downloadTextScript = (plan: Row, fallbackName: string) => {
    const blob = new Blob([String(plan.script_content || "")], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = String(plan.script_filename || fallbackName);
    a.click();
    URL.revokeObjectURL(url);
  };

  const fullyOnlineCount = nodes.filter((n) => n.status === "online").length;

  const body = (
    <div className="exec-panel-body">
      <div className="exec-live-bar">
        <div className="exec-live-left">
          <span className="exec-live-dot" />
          <span>用户多节点 · 实时操作走当前本机 · 服务端最新 Agent v{latestVersion} · 每 1 分钟自动刷新</span>
        </div>
        <div className="button-row" style={{ flexWrap: "wrap" }}>
          {hasOtherUsersNodes && (
            <div className="mode-switcher" role="group" aria-label="设备筛选">
              <button
                type="button"
                className={"mode-pill" + (viewScope === "mine" ? " active" : "")}
                onClick={() => setViewScope("mine")}
              >
                我的设备 ({myNodesCount})
              </button>
              <button
                type="button"
                className={"mode-pill" + (viewScope === "all" ? " active" : "")}
                onClick={() => setViewScope("all")}
              >
                全部团队 ({nodes.length})
              </button>
            </div>
          )}
          <button type="button" className="primary" onClick={() => setDeployOpen(true)}>
            <Download size={14} />
            部署 / 新增本机节点
          </button>
          <button type="button" disabled={refreshing} onClick={() => void handleManualRefresh()}>
            <RefreshCw size={14} />
            {refreshing ? "刷新中…" : "刷新状态"}
          </button>
        </div>
      </div>

      {sortedVisibleNodes.length > 0 ? (
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>执行端名称</th>
                <th>设备与系统</th>
                <th>实时状态与心跳</th>
                <th>通道与队列</th>
                <th>版本</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {nodePage.items.map((n: Row) => {
                const targetVer = n.latest_agent_version || latestVersion;
                const isUpgrading = upgradingId === n.id;
                const isCurrentLocal = Boolean(localProbeId && n.id === localProbeId);
                const isConfirmedOtherMachine = Boolean(localProbeId && n.id !== localProbeId);
                const agentOnline =
                  typeof n.agent_online === "boolean"
                    ? n.agent_online
                    : n.status === "online" || n.status === "mcp_error";
                const mcpOnline = typeof n.mcp_online === "boolean" ? n.mcp_online : n.status === "online";
                const isRevoked = n.status === "revoked";
                const needsRepair = !isRevoked && (!agentOnline || !mcpOnline);
                const deviceHost =
                  n.hostname ||
                  n.capabilities?.hostname ||
                  (isCurrentLocal ? localNodeState.localProbe?.hostname : null) ||
                  "";
                const deviceOs = formatDeviceOs(
                  n.os_platform || n.capabilities?.os_platform,
                  n.arch || n.capabilities?.arch,
                );
                return (
                  <tr
                    key={n.id}
                    style={isCurrentLocal ? { background: "#f0fdf4" } : undefined}
                  >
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
                          {isCurrentLocal && (
                            <span className="badge good">当前本机</span>
                          )}
                          {n.is_default && <span className="badge">默认定时</span>}
                          {n.owner_user_id === ctx.me?.id ? (
                            !isCurrentLocal && (
                              <span className="badge">
                                {isConfirmedOtherMachine ? "其他电脑" : "我的设备"}
                              </span>
                            )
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
                      <div className="exec-status-cell" style={{ gap: 2 }}>
                        <span>{deviceHost || "未上报设备名"}</span>
                        <small className="muted">
                          {deviceOs} · 端口 {n.local_port || 18899}
                        </small>
                      </div>
                    </td>
                    <td>
                      <div className="exec-status-cell" style={{ gap: 4 }}>
                        {isRevoked ? (
                          <span className="badge bad">已吊销</span>
                        ) : (
                          <>
                            <div style={{ display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
                              <span className={`badge ${agentOnline ? "good" : "bad"}`}>
                                {agentOnline ? "执行端在线" : "执行端离线"}
                              </span>
                              <span className={`badge ${mcpOnline ? "good" : agentOnline ? "warn" : "bad"}`}>
                                {mcpOnline ? "发布端就绪" : agentOnline ? "发布端异常" : "未连通"}
                              </span>
                            </div>
                            <small className="muted" title={`最近心跳时间：${formatAbsoluteTime(n.last_heartbeat_at)}`}>
                              {n.active_poll
                                ? `长轮询连线中 · ${formatHeartbeatAge(n.heartbeat_age_sec)}`
                                : formatHeartbeatAge(n.heartbeat_age_sec)}
                            </small>
                            {!mcpOnline && n.mcp_error && (
                              <small style={{ color: agentOnline ? "#b45309" : "#b91c1c" }}>
                                {n.mcp_error}
                              </small>
                            )}
                          </>
                        )}
                      </div>
                    </td>
                    <td>
                      <div className="exec-status-cell">
                        <span>{channelLabel(n.channel)}</span>
                        <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                          <small className="muted">
                            排队 {n.queued_commands ?? 0} · 执行中 {n.running_commands ?? 0}
                          </small>
                          {!isRevoked && (
                            <button
                              type="button"
                              className="text-button"
                              style={{ fontSize: 12, padding: "0 4px" }}
                              onClick={() => setCommandsModalNode({ id: String(n.id), name: String(n.name || "本机执行端") })}
                            >
                              队列明细
                            </button>
                          )}
                        </div>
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
                      <div className="button-row" style={{ flexWrap: "wrap" }}>
                        {canManage(n) && needsRepair && !isConfirmedOtherMachine && (
                          <button
                            type="button"
                            className="primary"
                            onClick={() => openRepairModal(n)}
                          >
                            <Wrench size={12} /> 本机检查与修复
                          </button>
                        )}
                        {canManage(n) && !isRevoked && (
                          <button
                            type="button"
                            className={n.upgrade_available && !needsRepair ? "primary" : "text-button"}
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
                        {canManage(n) && !isRevoked && !n.is_default && (
                          <button
                            type="button"
                            className="text-button"
                            title="设为后台定时发布与草稿推送的默认优先节点"
                            onClick={() =>
                              ctx.run(async () => {
                                await post(`/ops/nodes/${n.id}/set-default`, {});
                                fetchLatest();
                              }, `已将「${n.name}」设为默认定时执行节点`)
                            }
                          >
                            设为默认
                          </button>
                        )}
                        {canManage(n) && !isRevoked && (
                          <button
                            type="button"
                            className="text-button"
                            onClick={() => probeConnection(n)}
                          >
                            探测连接
                          </button>
                        )}
                        {canManage(n) && !isRevoked && (
                          <button
                            type="button"
                            className="text-button"
                            onClick={() => openUninstallModal(n)}
                          >
                            <Trash2 size={12} /> 一键卸载
                          </button>
                        )}
                        {canManage(n) && !isRevoked && (
                          <button
                            type="button"
                            className="text-button"
                            onClick={() =>
                              ctx.run(async () => {
                                await post(`/ops/nodes/${n.id}/revoke`, {});
                                void probeLocalAgentHealth(true);
                                fetchLatest();
                              }, "本机执行端已吊销下线（原有业务账号与历史数据不受影响）")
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
                                const res = (await api(`/ops/nodes/${n.id}`, { method: "DELETE" })) as Row;
                                void probeLocalAgentHealth(true);
                                fetchLatest();
                                if (res?.message) ctx.notify(String(res.message));
                              })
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
        <p className="muted">
          当前账号尚未配对任何本机执行端。您可以在常用电脑上部署多个执行端；实时操作（自有视频上传、发布、定时发布、草稿箱等）将走当前电脑的本机节点。
        </p>
      )}
      <Pagination label="本机执行端" state={nodePage} />
      {deployOpen && (
        <AgentDeployModal
          ctx={ctx}
          onClose={() => setDeployOpen(false)}
          onDone={() => {
            void probeLocalAgentHealth(true);
            fetchLatest();
          }}
        />
      )}

      {repairNode && (
        <Modal
          title={`本机检查与一键修复 · ${repairNode.name}`}
          onClose={() => setRepairNode(null)}
        >
          <div style={{ display: "grid", gap: 12 }}>
            <div className="schema-preview" style={{ display: "grid", gap: 8 }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                <strong>1. 服务端视角状态</strong>
                <button
                  type="button"
                  className="text-button"
                  disabled={localCheck.checking}
                  onClick={() => runLocalCheck(repairNode)}
                >
                  <RefreshCw size={12} /> {localCheck.checking ? "检查中…" : "重新检查本机"}
                </button>
              </div>
              <p className="muted" style={{ margin: 0 }}>
                服务端状态：<strong>{repairNode.status}</strong> · 最近心跳：{formatHeartbeatAge(repairNode.heartbeat_age_sec)}（{formatAbsoluteTime(repairNode.last_heartbeat_at)}）
              </p>
            </div>

            <div className="schema-preview" style={{ display: "grid", gap: 8 }}>
              <strong>
                2. 本机执行端检查（127.0.0.1:{repairNode.local_port || 18899}）
                {localCheck.checkedAt && <small className="muted"> · 检查于 {localCheck.checkedAt}</small>}
              </strong>

              {localCheck.checking ? (
                <p className="muted" style={{ margin: 0 }}>正在探测本机执行端与发布端端口…</p>
              ) : localCheck.localReachable && localCheck.health ? (
                <>
                  <div style={{ display: "grid", gap: 6, fontSize: 13 }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                      <CheckCircle2 size={14} color="#059669" />
                      <span>
                        本机执行端进程在线（v{localCheck.health.agent_version || "?"} · {localCheck.health.install_kind === "gui_app" ? "图形版" : "命令行版"}）
                      </span>
                    </div>
                    <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                      {localCheck.health.paired && localCheck.health.node_id === repairNode.id && localCheck.health.last_heartbeat_ok !== false ? (
                        <CheckCircle2 size={14} color="#059669" />
                      ) : (
                        <AlertTriangle size={14} color="#d97706" />
                      )}
                      <span>
                        {!localCheck.health.paired
                          ? `本机未配对或凭据失效：${localCheck.health.last_heartbeat_error || "需要一键重新配对"}`
                          : localCheck.health.node_id !== repairNode.id
                            ? `本机当前绑定节点 (${localCheck.health.node_id}) 与当前记录不一致，建议一键重新配对`
                            : localCheck.health.last_heartbeat_ok === false
                              ? `心跳上报异常：${localCheck.health.last_heartbeat_error || "网络或服务端异常"}`
                              : "配对凭据与心跳通道正常"}
                      </span>
                    </div>
                    <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                      {localCheck.health.mcp_ready ? (
                        <CheckCircle2 size={14} color="#059669" />
                      ) : (
                        <AlertTriangle size={14} color="#d97706" />
                      )}
                      <span>
                        本机发布端 (127.0.0.1:3199)：
                        {localCheck.health.mcp_ready
                          ? `就绪（${localCheck.health.mcp_tool_count || 0} 个工具）`
                          : localCheck.health.mcp_error || "未就绪"}
                      </span>
                    </div>
                    <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                      {localCheck.health.daemon_installed ? (
                        <CheckCircle2 size={14} color="#059669" />
                      ) : (
                        <AlertTriangle size={14} color="#64748b" />
                      )}
                      <span>
                        开机自启守护：{localCheck.health.daemon_installed ? "已配置" : "未检测到配置（可一键补齐）"}
                      </span>
                    </div>
                  </div>

                  {(!localCheck.health.mcp_token_configured || !localCheck.health.mcp_ready) && (
                    <VcatOnboardingCard
                      localHealth={localCheck.health}
                      stepTitle="本机渠道推广器连接与令牌引导"
                      launching={localCheck.repairing}
                      onLaunchVcat={() => executeLocalRepair("launch_vcat")}
                      tokenInput={repairMcpToken}
                      onTokenInputChange={setRepairMcpToken}
                      tokenSaving={localCheck.repairing}
                      onSaveToken={() => executeLocalRepair("update_mcp_token")}
                      disabled={localCheck.repairing}
                    />
                  )}

                  <div className="button-row" style={{ flexWrap: "wrap" }}>
                    <button
                      type="button"
                      className="primary"
                      disabled={localCheck.repairing}
                      onClick={() =>
                        executeLocalRepair(
                          !localCheck.health?.paired ||
                            localCheck.health?.credentials_invalid ||
                            localCheck.health?.node_id !== repairNode.id
                            ? "rebind_pair"
                            : "reconnect_heartbeat",
                        )
                      }
                    >
                      <Wrench size={13} />
                      {localCheck.repairing
                        ? "修复中…"
                        : !localCheck.health?.paired ||
                            localCheck.health?.credentials_invalid ||
                            localCheck.health?.node_id !== repairNode.id
                          ? "一键自动重新配对并恢复心跳"
                          : "一键强制重连并上报心跳"}
                    </button>
                    {localCheck.health.paired && localCheck.health.node_id === repairNode.id && (
                      <button
                        type="button"
                        disabled={localCheck.repairing}
                        onClick={() => executeLocalRepair("rebind_pair")}
                      >
                        重新下发配对
                      </button>
                    )}
                    {!localCheck.health.daemon_installed && (
                      <button
                        type="button"
                        disabled={localCheck.repairing}
                        onClick={() => executeLocalRepair("ensure_daemon")}
                      >
                        一键补齐开机自启
                      </button>
                    )}
                  </div>

                  <div
                    style={{
                      display: "flex",
                      alignItems: "center",
                      flexWrap: "wrap",
                      gap: 8,
                      padding: "8px 10px",
                      borderRadius: 8,
                      border: "1px solid #e2e8f0",
                      background: "#f8fafc",
                      fontSize: 12,
                    }}
                  >
                    <span>修改本机服务端口：</span>
                    <input
                      type="number"
                      min={1024}
                      max={65535}
                      value={repairPortInput}
                      onChange={(e) => setRepairPortInput(e.target.value)}
                      aria-label="本机服务端口"
                      style={{ width: 100 }}
                    />
                    <button
                      type="button"
                      disabled={localCheck.repairing}
                      onClick={() => executeLocalRepair("change_port")}
                    >
                      保存并切换端口
                    </button>
                  </div>

                  {Array.isArray(localCheck.diagnose?.log_tail) && localCheck.diagnose.log_tail.length > 0 && (
                    <details>
                      <summary style={{ cursor: "pointer", fontSize: 12 }}>查看最近本机日志（已脱敏）</summary>
                      <pre style={{ maxHeight: 160, overflow: "auto", fontSize: 11, marginTop: 6 }}>
                        {localCheck.diagnose.log_tail.join("\n")}
                      </pre>
                    </details>
                  )}
                </>
              ) : (
                <>
                  <Notice>{localCheck.error || "未能连接到本机执行端 (127.0.0.1:18899)"}</Notice>
                  {localCheck.pnaRisk && (
                    <p className="muted" style={{ margin: 0, fontSize: 12 }}>
                      提示：当前通过非 HTTPS 公网地址访问页面，新版 Chrome 可能限制网页直连本机 127.0.0.1 端口；可点击下方「协议拉起并修复」或切换 HTTPS 域名访问。
                    </p>
                  )}
                  <div className="button-row" style={{ flexWrap: "wrap" }}>
                    <button
                      type="button"
                      className="primary"
                      disabled={localCheck.repairing}
                      onClick={() => executeLocalRepair("protocol_repair")}
                    >
                      <ExternalLink size={13} /> 一键协议拉起并修复 (acq-vcat-agent://)
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        setRepairNode(null);
                        setDeployOpen(true);
                      }}
                    >
                      <Download size={13} /> 下载图形化安装包 / 重新配对
                    </button>
                  </div>
                </>
              )}
            </div>

            {localCheck.repairMessage && (
              <Notice>{localCheck.repairMessage}</Notice>
            )}
          </div>
        </Modal>
      )}

      {uninstallTarget && (
        <Modal
          title={`一键卸载执行端 · ${uninstallTarget.name}`}
          onClose={() => setUninstallTarget(null)}
        >
          <div style={{ display: "grid", gap: 12 }}>
            {!uninstallResult ? (
              <>
                <Notice>
                  将停止并彻底卸载本机执行端（<strong>同时兼容清理新版图形化安装包与历史命令行脚本安装的守护进程、状态目录与环境变量</strong>）。不会删除您的任何业务账号、发布历史、本地视频素材或渠道推广器（~/.vcat）数据。
                </Notice>
                <label style={{ display: "flex", gap: 8, alignItems: "center", cursor: "pointer" }}>
                  <input
                    type="checkbox"
                    checked={uninstallRevokeServer}
                    onChange={(e) => setUninstallRevokeServer(e.target.checked)}
                  />
                  <span>同时解除服务端节点绑定（吊销该执行端凭据，推荐保持勾选）</span>
                </label>
                <label style={{ display: "flex", gap: 8, alignItems: "center", cursor: "pointer" }}>
                  <input
                    type="checkbox"
                    checked={uninstallRemoveRecord}
                    onChange={(e) => setUninstallRemoveRecord(e.target.checked)}
                  />
                  <span>同步从列表移除该节点记录（所有业务账号及历史数据均完整保留）</span>
                </label>
                <div className="modal-actions">
                  <button type="button" onClick={() => setUninstallTarget(null)}>
                    取消
                  </button>
                  <button
                    type="button"
                    className="danger"
                    disabled={uninstallingId === uninstallTarget.id}
                    onClick={() => executeUninstall(uninstallTarget)}
                  >
                    <Trash2 size={13} />
                    {uninstallingId === uninstallTarget.id ? "正在执行卸载…" : "确认一键卸载"}
                  </button>
                </div>
              </>
            ) : uninstallResult.mode === "remote_self_uninstall" ? (
              <>
                <Notice>{uninstallResult.message}</Notice>
                {uninstallResult.delete_skipped_reason && (
                  <p className="muted" style={{ margin: 0 }}>
                    节点记录保留说明：{uninstallResult.delete_skipped_reason}
                  </p>
                )}
                <div className="modal-actions">
                  <button type="button" className="primary" onClick={() => setUninstallTarget(null)}>
                    完成
                  </button>
                </div>
              </>
            ) : (
              <>
                <Notice>{uninstallResult.message}</Notice>
                <Field label="选择该电脑的操作系统（生成对应全量卸载脚本，兼容老命令行安装）">
                  <select
                    value={uninstallResult.os_key || "macos_arm64"}
                    disabled={uninstallingId === uninstallTarget.id}
                    onChange={(e) => executeUninstall(uninstallTarget, e.target.value)}
                  >
                    {OS_OPTIONS.map((opt) => (
                      <option key={opt.key} value={opt.key}>
                        {opt.label}
                      </option>
                    ))}
                  </select>
                </Field>
                <Field label="一行全量卸载命令（同时清理图形化与老命令行残留）">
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
                    {uninstallResult.one_line_command}
                  </pre>
                </Field>
                <div className="modal-actions">
                  <button
                    type="button"
                    onClick={() => downloadTextScript(uninstallResult, "uninstall-vcat-agent.sh")}
                  >
                    <Download size={14} />
                    下载卸载脚本（{uninstallResult.script_filename}）
                  </button>
                  <button
                    type="button"
                    className="primary"
                    onClick={() => copyCommand(String(uninstallResult.one_line_command || ""))}
                  >
                    {copiedUninstallCmd ? <Check size={14} /> : <Copy size={14} />}
                    {copiedUninstallCmd ? "已复制" : "复制一行卸载命令"}
                  </button>
                </div>
              </>
            )}
          </div>
        </Modal>
      )}

      {upgradeModal && (() => {
        const currentOs =
          OS_OPTIONS.some((o) => o.key === upgradeModal.plan.os_key)
            ? String(upgradeModal.plan.os_key)
            : "macos_arm64";
        const installerMeta: Row | null =
          upgradeModal.plan.installer ||
          upgradeModal.plan.installers?.[currentOs] ||
          null;
        return (
          <Modal
            title={`升级本机执行端 · ${upgradeModal.node.name}`}
            onClose={() => setUpgradeModal(null)}
          >
            <div style={{ display: "grid", gap: 12 }}>
              <Notice>{upgradeModal.plan.message}</Notice>
              <Field label="目标操作系统">
                <select
                  value={currentOs}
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
              <div style={{ display: "grid", gap: 8 }}>
                {installerMeta?.available ? (
                  <>
                    <div className="button-row" style={{ flexWrap: "wrap" }}>
                      <a
                        className="button-link primary"
                        href={installerMeta.download_url}
                        download={installerMeta.filename || undefined}
                      >
                        <Download size={14} />
                        下载最新版安装包（{installerMeta.filename}
                        {installerMeta.size_bytes ? ` · ${formatInstallerBytes(installerMeta.size_bytes)}` : ""}）
                      </a>
                    </div>
                    <small className="muted">
                      目标版本 v{installerMeta.version || upgradeModal.plan.target_version || latestVersion} · 双击覆盖安装即可，自动保留原配对凭据与访问令牌，无需重新配对。
                    </small>
                  </>
                ) : (
                  <span className="badge warn">
                    当前服务端尚未同步 {installerMeta?.filename || "该系统新版图形安装包"}，请联系管理员完成部署同步后再下载安装
                  </span>
                )}
              </div>
              <div className="modal-actions">
                <button type="button" onClick={() => setUpgradeModal(null)}>
                  关闭
                </button>
              </div>
            </div>
          </Modal>
        );
      })()}
      {commandsModalNode && (
        <NodeCommandsModal
          nodeId={commandsModalNode.id}
          nodeName={commandsModalNode.name}
          notify={ctx.notify}
          onClose={() => setCommandsModalNode(null)}
          onChanged={() => {
            void api<Row>("/ops/nodes")
              .then((res) => {
                setData(res);
                onChanged?.(res);
              })
              .catch(() => {});
          }}
        />
      )}
    </div>
  );

  if (embedded) return body;

  return (
    <Card
      title={`本机执行端状态 · 在线 ${fullyOnlineCount}/${nodes.length}`}
      subtitle={`每位操作者 1:1 绑定当前电脑的轻量发布执行端（最新 Agent v${latestVersion}），支持零上传本机选片与自动发布`}
      action={<Radio size={16} className="muted" />}
    >
      {body}
    </Card>
  );
}
