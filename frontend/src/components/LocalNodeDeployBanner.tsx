import { useCallback, useEffect, useMemo, useState } from "react";
import { AlertTriangle, Download, RefreshCw, Wrench } from "lucide-react";
import {
  api,
  getCachedLocalAgentProbe,
  post,
  probeLocalAgentHealth,
  subscribeLocalAgentProbe,
  type LocalAgentHealthProbe,
  type Row,
} from "../api";
import { type Ctx } from "../context";
import { Modal } from "./ui";
import AgentDeployModal from "./AgentDeployModal";
import VcatOnboardingCard from "./VcatOnboardingCard";

export type LocalNodeAvailability =
  | "checking"
  | "local_ready"
  | "local_mcp_error"
  | "local_unpaired"
  | "no_local_node";

export type LocalNodeStatusResult = {
  status: LocalNodeAvailability;
  localProbe: LocalAgentHealthProbe | null;
  localNode: Row | null;
  ownActiveNodes: Row[];
  otherOnlineNodesCount: number;
  checking: boolean;
  recheck: () => Promise<void>;
};

export function useLocalNodeStatus(
  nodesInfo: Row | null | undefined,
  currentUserId?: string,
  pollIntervalMs = 0,
): LocalNodeStatusResult {
  const [localProbe, setLocalProbe] = useState<LocalAgentHealthProbe | null>(() =>
    getCachedLocalAgentProbe(),
  );
  const [checking, setChecking] = useState<boolean>(!getCachedLocalAgentProbe());

  const recheck = useCallback(async () => {
    setChecking(true);
    try {
      const p = await probeLocalAgentHealth(true);
      setLocalProbe(p);
    } finally {
      setChecking(false);
    }
  }, []);

  const hasRegisteredOwnNode = useMemo(() => {
    const allNodes: Row[] = Array.isArray(nodesInfo?.nodes) ? nodesInfo!.nodes : [];
    return allNodes.some(
      (n) => n.status !== "revoked" && (!currentUserId || n.owner_user_id === currentUserId),
    );
  }, [nodesInfo, currentUserId]);
  const shouldPollLocalHealth =
    pollIntervalMs > 0 && (hasRegisteredOwnNode || Boolean(localProbe?.reachable));

  useEffect(() => {
    const unsub = subscribeLocalAgentProbe((p) => {
      setLocalProbe(p);
      setChecking(false);
    });
    const cached = getCachedLocalAgentProbe();
    if (!cached || cached.probed_at === 0) {
      if (hasRegisteredOwnNode || cached?.reachable) {
        void probeLocalAgentHealth(false).finally(() => setChecking(false));
      } else if (nodesInfo) {
        // Current user has no registered local node yet: avoid firing repeated 127.0.0.1:18899/health errors in DevTools.
        setChecking(false);
        setLocalProbe((prev) =>
          prev ?? {
            reachable: false,
            paired: false,
            node_id: null,
            node_name: null,
            mcp_ready: false,
            mcp_error: null,
            agent_version: null,
            local_port: 18899,
            probed_at: Date.now(),
          },
        );
      }
    }
    let timer: number | undefined;
    if (shouldPollLocalHealth) {
      timer = window.setInterval(() => {
        if (document.visibilityState === "visible") {
          void probeLocalAgentHealth(true);
        }
      }, pollIntervalMs);
    }
    return () => {
      unsub();
      if (timer) window.clearInterval(timer);
    };
  }, [pollIntervalMs, shouldPollLocalHealth, hasRegisteredOwnNode, nodesInfo]);

  return useMemo(() => {
    const allNodes: Row[] = Array.isArray(nodesInfo?.nodes) ? nodesInfo!.nodes : [];
    const ownActiveNodes = allNodes.filter(
      (n) =>
        n.status !== "revoked" &&
        (!currentUserId || n.owner_user_id === currentUserId),
    );
    const matchedLocal =
      localProbe?.reachable && localProbe.paired && localProbe.node_id
        ? allNodes.find((n) => n.id === localProbe.node_id && n.status !== "revoked") || null
        : null;
    const otherOnlineNodesCount = ownActiveNodes.filter(
      (n) => n.status === "online" && n.id !== matchedLocal?.id,
    ).length;

    let status: LocalNodeAvailability = "checking";
    if (!localProbe) {
      status = "checking";
    } else if (!localProbe.reachable) {
      status = "no_local_node";
    } else if (!localProbe.paired || !localProbe.node_id) {
      status = "local_unpaired";
    } else if (nodesInfo && !matchedLocal) {
      // Running locally with a stale/revoked or other-user node_id
      status = "local_unpaired";
    } else if (!localProbe.mcp_ready || matchedLocal?.status === "mcp_error") {
      status = "local_mcp_error";
    } else {
      status = "local_ready";
    }

    return {
      status,
      localProbe,
      localNode: matchedLocal,
      ownActiveNodes,
      otherOnlineNodesCount,
      checking,
      recheck,
    };
  }, [nodesInfo, currentUserId, localProbe, checking, recheck]);
}

type BannerProps = {
  ctx: Ctx;
  scene: string;
  nodesInfo?: Row | null;
  onDeployed?: () => void;
  compact?: boolean;
};

export default function LocalNodeDeployBanner({
  ctx,
  scene,
  nodesInfo,
  onDeployed,
  compact = false,
}: BannerProps) {
  const [selfNodesInfo, setSelfNodesInfo] = useState<Row | null>(null);
  const [deployOpen, setDeployOpen] = useState(false);
  const [repairOpen, setRepairOpen] = useState(false);
  const [liveHealth, setLiveHealth] = useState<Row | null>(null);
  const [vcatDownloadUrl, setVcatDownloadUrl] = useState<string>("https://baoteyun.com/vcat");
  const [tokenInput, setTokenInput] = useState<string>("");
  const [tokenSaving, setTokenSaving] = useState<boolean>(false);
  const [vcatLaunching, setVcatLaunching] = useState<boolean>(false);
  const [repairFeedback, setRepairFeedback] = useState<string>("");

  const effectiveNodesInfo = nodesInfo !== undefined ? nodesInfo : selfNodesInfo;

  const refreshNodes = useCallback(() => {
    if (nodesInfo !== undefined) {
      onDeployed?.();
      return;
    }
    api<Row>("/ops/nodes")
      .then(setSelfNodesInfo)
      .catch(() => {});
  }, [nodesInfo, onDeployed]);

  useEffect(() => {
    if (nodesInfo === undefined) {
      api<Row>("/ops/nodes")
        .then(setSelfNodesInfo)
        .catch(() => {});
    }
  }, [nodesInfo, ctx.version]);

  const {
    status,
    localProbe,
    localNode,
    otherOnlineNodesCount,
    checking,
    recheck,
  } = useLocalNodeStatus(effectiveNodesInfo, ctx.me?.id);

  const localPort = Number(localProbe?.local_port || localNode?.local_port || 18899);

  const pollLocalHealthForRepair = useCallback(async () => {
    const ctrl = new AbortController();
    const timer = window.setTimeout(() => ctrl.abort(), 1400);
    try {
      const resp = await fetch(`http://127.0.0.1:${localPort}/health`, { signal: ctrl.signal });
      if (!resp.ok) return null;
      const data = (await resp.json()) as Row;
      setLiveHealth(data);
      if (data.mcp_ready) {
        void probeLocalAgentHealth(true);
        refreshNodes();
      }
      return data;
    } catch {
      return null;
    } finally {
      window.clearTimeout(timer);
    }
  }, [localPort, refreshNodes]);

  useEffect(() => {
    if (!repairOpen) return;
    setRepairFeedback("");
    void pollLocalHealthForRepair();
    api<Row>("/ops/agent/deploy-config")
      .then((res) => {
        if (res?.vcat_download_url) {
          setVcatDownloadUrl(String(res.vcat_download_url));
        }
      })
      .catch(() => {});
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") {
        void pollLocalHealthForRepair();
      }
    }, 2500);
    return () => window.clearInterval(timer);
  }, [repairOpen, pollLocalHealthForRepair]);

  const fetchOptionalLocalTicket = async (): Promise<string> => {
    try {
      const targetNodeId = liveHealth?.node_id || localProbe?.node_id || localNode?.id;
      const tRes = (await post(
        "/ops/my-agent/local-ticket",
        targetNodeId ? { node_id: targetNodeId } : {},
      )) as Row;
      return String(tRes?.ticket || "");
    } catch {
      return "";
    }
  };

  const handleLaunchVcat = async () => {
    setVcatLaunching(true);
    setRepairFeedback("");
    try {
      const ticket = await fetchOptionalLocalTicket();
      const headers: Record<string, string> = { "Content-Type": "application/json" };
      if (ticket) headers["X-Local-Ticket"] = ticket;
      const resp = await fetch(`http://127.0.0.1:${localPort}/local/repair`, {
        method: "POST",
        headers,
        body: JSON.stringify({
          action: "launch_vcat",
          server_url: window.location.origin,
        }),
      });
      const body = (await resp.json().catch(() => ({}))) as Row;
      if (!resp.ok) {
        throw new Error(String(body.detail || `启动渠道推广器失败 (HTTP ${resp.status})`));
      }
      if (body.diagnose) setLiveHealth(body.diagnose);
      setRepairFeedback(
        body.ok
          ? (Array.isArray(body.actions_done) ? body.actions_done.join("；") : "已启动本机渠道推广器，正在等待就绪…")
          : String(body.error || "启动未成功，请手动打开本机渠道推广器"),
      );
      window.setTimeout(() => {
        void pollLocalHealthForRepair();
      }, 2000);
    } catch (err: any) {
      setRepairFeedback(`启动渠道推广器失败：${String(err?.message || err)}`);
    } finally {
      setVcatLaunching(false);
    }
  };

  const handleSaveMcpToken = async () => {
    if (!tokenInput.trim()) return;
    setTokenSaving(true);
    setRepairFeedback("");
    try {
      const ticket = await fetchOptionalLocalTicket();
      const headers: Record<string, string> = { "Content-Type": "application/json" };
      if (ticket) headers["X-Local-Ticket"] = ticket;
      const resp = await fetch(`http://127.0.0.1:${localPort}/local/repair`, {
        method: "POST",
        headers,
        body: JSON.stringify({
          action: "update_mcp_token",
          mcp_token: tokenInput.trim(),
          server_url: window.location.origin,
        }),
      });
      const body = (await resp.json().catch(() => ({}))) as Row;
      if (!resp.ok) {
        throw new Error(String(body.detail || `令牌写入失败 (HTTP ${resp.status})`));
      }
      setTokenInput("");
      if (body.diagnose) setLiveHealth(body.diagnose);
      await recheck();
      refreshNodes();
      onDeployed?.();
      setRepairFeedback(
        body.diagnose?.mcp_ready
          ? "访问令牌已写入并验证通过，本机执行端与渠道推广器已全部就绪！"
          : `令牌已写入，但检测提示：${body.diagnose?.mcp_error || "请确认本机渠道推广器已登录会员账号并开启「MCP 接入」"}`,
      );
      ctx.notify("渠道推广器访问令牌已写入并立即生效");
    } catch (err: any) {
      setRepairFeedback(`写入令牌失败：${String(err?.message || err)}`);
    } finally {
      setTokenSaving(false);
    }
  };

  if ((status === "checking" || status === "local_ready") && !repairOpen && !deployOpen) {
    return null;
  }

  let title = "当前电脑尚未部署本机执行端（Node）";
  let description = `缺少本机执行端时，${scene}无法执行；但原有业务账号、发布历史与作品数据仍可正常查看。`;
  let primaryLabel = "立即部署本机执行端";
  let primaryAction: () => void = () => setDeployOpen(true);

  if (status === "no_local_node" && otherOnlineNodesCount > 0) {
    title = "当前电脑未检测到本机执行端（Node）";
    description = `您已在其他电脑部署了 ${otherOnlineNodesCount} 个在线节点，但实时操作（${scene}）必须通过当前本机执行端完成；业务账号与历史数据可正常浏览。`;
    primaryLabel = "在本机部署执行端";
  } else if (status === "local_unpaired") {
    title = "当前电脑已启动执行端，但尚未配对到当前账号";
    description = `检测到本机执行端（127.0.0.1:${localProbe?.local_port || 18899}）在线，完成网页一键配对后即可执行${scene}。`;
    primaryLabel = "立即配对本机";
  } else if (status === "local_mcp_error") {
    title = "本机执行端已在线，但发布端服务暂未就绪";
    description = `${localProbe?.mcp_error || "请确认本机发布端已打开且会员登录有效"}；修复前暂不可执行${scene}，原有数据可正常查看。`;
    primaryLabel = "去检查与修复";
    primaryAction = () => setRepairOpen(true);
  }

  const effectiveRepairHealth: Row | null =
    liveHealth ||
    (localProbe
      ? {
          mcp_ready: localProbe.mcp_ready,
          mcp_error: localProbe.mcp_error,
          mcp_token_configured: Boolean(localProbe.mcp_ready),
          node_id: localProbe.node_id,
          node_name: localProbe.node_name,
        }
      : null);

  return (
    <>
      {status !== "checking" && status !== "local_ready" && (
        <div
          role="status"
          style={{
            display: "flex",
            flexWrap: "wrap",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 10,
            padding: compact ? "10px 12px" : "12px 16px",
            marginBottom: compact ? 8 : 14,
            borderRadius: 10,
            border: "1px solid #f59e0b",
            background: "#fffbeb",
            color: "#92400e",
          }}
        >
          <div style={{ display: "flex", alignItems: "flex-start", gap: 10, flex: "1 1 320px" }}>
            <AlertTriangle size={18} style={{ flexShrink: 0, marginTop: 2, color: "#d97706" }} />
            <div style={{ display: "grid", gap: 2 }}>
              <strong style={{ fontSize: compact ? 13 : 14, color: "#78350f" }}>{title}</strong>
              <span style={{ fontSize: compact ? 12 : 13, lineHeight: 1.45 }}>{description}</span>
            </div>
          </div>
          <div className="button-row" style={{ flexWrap: "wrap", flexShrink: 0 }}>
            <button
              type="button"
              className="primary"
              onClick={primaryAction}
            >
              {status === "local_mcp_error" ? <Wrench size={14} /> : <Download size={14} />}
              {primaryLabel}
            </button>
            <button
              type="button"
              className="text-button"
              disabled={checking}
              onClick={async () => {
                await recheck();
                refreshNodes();
              }}
            >
              <RefreshCw size={13} />
              {checking ? "检测中…" : "重新检测本机"}
            </button>
          </div>
        </div>
      )}

      {repairOpen && (
        <Modal title="连接与修复本机渠道推广器" onClose={() => setRepairOpen(false)}>
          <div style={{ display: "grid", gap: 12 }}>
            <VcatOnboardingCard
              localHealth={effectiveRepairHealth}
              vcatDownloadUrl={vcatDownloadUrl}
              stepTitle="检查本机渠道推广器并配置访问令牌"
              launching={vcatLaunching}
              onLaunchVcat={handleLaunchVcat}
              tokenInput={tokenInput}
              onTokenInputChange={setTokenInput}
              tokenSaving={tokenSaving}
              onSaveToken={handleSaveMcpToken}
              feedback={repairFeedback}
            />
            <div
              style={{
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
                flexWrap: "wrap",
                gap: 8,
                paddingTop: 6,
                borderTop: "1px solid #f1f5f9",
                fontSize: 12,
              }}
            >
              <button
                type="button"
                className="text-button"
                onClick={() => {
                  setRepairOpen(false);
                  setDeployOpen(true);
                }}
              >
                需要重新安装或重新配对本机执行端？
              </button>
              <button type="button" onClick={() => setRepairOpen(false)}>
                关闭
              </button>
            </div>
          </div>
        </Modal>
      )}

      {deployOpen && (
        <AgentDeployModal
          ctx={ctx}
          onClose={() => setDeployOpen(false)}
          onDone={async () => {
            await recheck();
            refreshNodes();
            onDeployed?.();
          }}
        />
      )}
    </>
  );
}
