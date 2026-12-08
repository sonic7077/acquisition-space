import { useCallback, useEffect, useMemo, useState } from "react";
import { AlertTriangle, Download, RefreshCw, Wrench } from "lucide-react";
import {
  api,
  getCachedLocalAgentProbe,
  probeLocalAgentHealth,
  subscribeLocalAgentProbe,
  type LocalAgentHealthProbe,
  type Row,
} from "../api";
import { type Ctx } from "../context";
import AgentDeployModal from "./AgentDeployModal";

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

  useEffect(() => {
    const unsub = subscribeLocalAgentProbe((p) => {
      setLocalProbe(p);
      setChecking(false);
    });
    if (!getCachedLocalAgentProbe()) {
      void probeLocalAgentHealth(false).finally(() => setChecking(false));
    }
    let timer: number | undefined;
    if (pollIntervalMs > 0) {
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
  }, [pollIntervalMs]);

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
    otherOnlineNodesCount,
    checking,
    recheck,
  } = useLocalNodeStatus(effectiveNodesInfo, ctx.me?.id);

  if (status === "checking" || status === "local_ready") {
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
    primaryAction = () => ctx.go("ops-accounts");
  }

  return (
    <>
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
