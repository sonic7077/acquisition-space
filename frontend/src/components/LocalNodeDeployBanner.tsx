import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle, CheckCircle2, Download, Play, RefreshCw, Wrench } from "lucide-react";
import {
  api,
  getCachedLocalAgentProbe,
  getCandidateLocalPorts,
  getRememberedLocalAgentHint,
  isDifferentServerOrigin,
  post,
  probeLocalAgentHealth,
  rememberLocalAgentPort,
  subscribeLocalAgentProbe,
  type LocalAgentHealthProbe,
  type RememberedLocalAgentHint,
  type Row,
} from "../api";
import { type Ctx } from "../context";
import { isInsecurePublicHttp } from "../utils/agentDualMode";
import { Modal } from "./ui";
import AgentDeployModal from "./AgentDeployModal";
import VcatOnboardingCard from "./VcatOnboardingCard";

export type LocalNodeAvailability =
  | "checking"
  | "local_ready"
  | "local_mcp_error"
  | "local_unpaired"
  | "local_port_conflict"
  | "local_installed_stopped"
  | "no_local_node";

export type LocalNodeStatusResult = {
  status: LocalNodeAvailability;
  localProbe: LocalAgentHealthProbe | null;
  localNode: Row | null;
  matchedViaServerRelay: boolean;
  ownActiveNodes: Row[];
  otherOnlineNodesCount: number;
  rememberedHint: RememberedLocalAgentHint | null;
  preferredPort: number;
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

  const candidatePorts = useMemo(
    () => getCandidateLocalPorts(nodesInfo, currentUserId),
    [nodesInfo, currentUserId],
  );
  const candidatePortsKey = candidatePorts.join(",");

  const recheck = useCallback(async () => {
    setChecking(true);
    try {
      const p = await probeLocalAgentHealth(true, undefined, candidatePorts, currentUserId);
      setLocalProbe(p);
    } finally {
      setChecking(false);
    }
  }, [candidatePortsKey, currentUserId]);

  const rememberedHint = getRememberedLocalAgentHint(currentUserId);
  const hasVisibleActiveNode = useMemo(() => {
    const allNodes: Row[] = Array.isArray(nodesInfo?.nodes) ? nodesInfo!.nodes : [];
    return allNodes.some((n) => n.status !== "revoked");
  }, [nodesInfo]);
  const shouldProbeOnLoad = Boolean(
    hasVisibleActiveNode || rememberedHint?.installed || localProbe?.reachable,
  );
  const shouldPollLocalHealth = pollIntervalMs > 0 && shouldProbeOnLoad;

  useEffect(() => {
    const unsub = subscribeLocalAgentProbe((p) => {
      setLocalProbe(p);
      setChecking(false);
    });
    const cached = getCachedLocalAgentProbe();
    const shouldFreshProbe =
      !cached ||
      cached.probed_at === 0 ||
      (!cached.reachable && hasVisibleActiveNode);
    if (shouldFreshProbe) {
      if (shouldProbeOnLoad) {
        void probeLocalAgentHealth(false, undefined, candidatePorts, currentUserId).finally(() => setChecking(false));
      } else if (nodesInfo) {
        // Current user has no visible node and no local installation history: avoid noisy loopback errors.
        setChecking(false);
        setLocalProbe((prev) =>
          prev ?? {
            reachable: false,
            paired: false,
            node_id: null,
            node_name: null,
            server_url: null,
            mcp_ready: false,
            mcp_error: null,
            agent_version: null,
            local_port: candidatePorts[0] || 18899,
            probed_at: Date.now(),
          },
        );
      }
    }
    let timer: number | undefined;
    if (shouldPollLocalHealth) {
      timer = window.setInterval(() => {
        if (document.visibilityState === "visible") {
          void probeLocalAgentHealth(false, undefined, candidatePorts, currentUserId);
        }
      }, pollIntervalMs);
    }
    return () => {
      unsub();
      if (timer) window.clearInterval(timer);
    };
  }, [pollIntervalMs, shouldPollLocalHealth, shouldProbeOnLoad, hasVisibleActiveNode, nodesInfo, candidatePortsKey, currentUserId]);

  return useMemo(() => {
    const allNodes: Row[] = Array.isArray(nodesInfo?.nodes) ? nodesInfo!.nodes : [];
    const visibleActiveNodes = allNodes.filter((n) => n.status !== "revoked");
    const ownActiveNodes = visibleActiveNodes.filter(
      (n) => !currentUserId || n.owner_user_id === currentUserId,
    );
    const foreignServer = Boolean(
      localProbe?.reachable &&
        localProbe.paired &&
        isDifferentServerOrigin(localProbe.server_url),
    );
    const loopbackMatchedLocal =
      localProbe?.reachable && !foreignServer && localProbe.paired && localProbe.node_id
        ? ownActiveNodes.find((n) => n.id === localProbe.node_id) || null
        : null;
    const hint = getRememberedLocalAgentHint(currentUserId);
    const insecureHttp = isInsecurePublicHttp();
    const ownOnlineOrMcpErrNodes = ownActiveNodes.filter(
      (n) => n.agent_online === true || n.status === "online" || n.status === "mcp_error",
    );
    // When browser blocks direct loopback to http://127.0.0.1 (either non-HTTPS PNA or HTTPS mixed-content),
    // fall back to the current user's active online server node instead of falsely reporting "未部署节点 / 服务未启动".
    const serverFallbackLocal: Row | null =
      !localProbe?.reachable && ownOnlineOrMcpErrNodes.length > 0
        ? (hint?.last_node_id &&
            ownOnlineOrMcpErrNodes.find((n) => n.id === hint.last_node_id)) ||
          ownOnlineOrMcpErrNodes.find((n) => n.status === "online" && n.is_default) ||
          ownOnlineOrMcpErrNodes.find((n) => n.status === "online") ||
          ownOnlineOrMcpErrNodes.find((n) => n.is_default) ||
          ownOnlineOrMcpErrNodes[0] ||
          null
        : null;
    void insecureHttp;
    const matchedLocal = loopbackMatchedLocal || serverFallbackLocal;
    const matchedViaServerRelay = Boolean(!loopbackMatchedLocal && serverFallbackLocal);
    const otherOnlineNodesCount = ownActiveNodes.filter(
      (n) => n.status === "online" && n.id !== matchedLocal?.id,
    ).length;
    const preferredPort = Number(
      matchedLocal?.local_port ||
        localProbe?.local_port ||
        hint?.last_port ||
        candidatePorts[0] ||
        18899,
    );

    let status: LocalNodeAvailability = "checking";
    if (!localProbe) {
      status = "checking";
    } else if (!localProbe.reachable) {
      if (serverFallbackLocal) {
        status =
          serverFallbackLocal.status === "mcp_error" || serverFallbackLocal.mcp_online === false
            ? "local_mcp_error"
            : "local_ready";
      } else {
        // Only consider THIS user's own nodes & local install hint; never let teammates' offline nodes
        // falsely mark the current computer as "本机服务未启动".
        const likelyInstalledHere = Boolean(
          hint?.installed ||
            (ownActiveNodes.length > 0 && otherOnlineNodesCount === 0),
        );
        status = likelyInstalledHere ? "local_installed_stopped" : "no_local_node";
      }
    } else if (foreignServer) {
      status = "local_port_conflict";
    } else if (!localProbe.paired || !localProbe.node_id) {
      status = "local_unpaired";
    } else if (nodesInfo && !loopbackMatchedLocal) {
      // Running locally with a stale/revoked or other-user node_id
      status = "local_unpaired";
    } else if (!localProbe.mcp_ready || loopbackMatchedLocal?.status === "mcp_error") {
      status = "local_mcp_error";
    } else {
      status = "local_ready";
    }

    return {
      status,
      localProbe,
      localNode: matchedLocal,
      matchedViaServerRelay,
      ownActiveNodes,
      otherOnlineNodesCount,
      rememberedHint: hint,
      preferredPort,
      checking,
      recheck,
    };
  }, [nodesInfo, currentUserId, localProbe, checking, recheck, candidatePortsKey]);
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
  const [launchOpen, setLaunchOpen] = useState(false);
  const [launchPhase, setLaunchPhase] = useState<
    "idle" | "launching" | "started" | "port_occupied" | "timeout" | "failed"
  >("idle");
  const [launchMessage, setLaunchMessage] = useState<string>("");
  const [launchOccupier, setLaunchOccupier] = useState<Row | null>(null);
  const [launchPortInput, setLaunchPortInput] = useState<string>("18899");
  const [launchBusy, setLaunchBusy] = useState<boolean>(false);
  const launchPollTimerRef = useRef<number | null>(null);
  const [liveHealth, setLiveHealth] = useState<Row | null>(null);
  const [vcatDownloadUrl, setVcatDownloadUrl] = useState<string>("https://baoteyun.com/vcat");
  const [tokenInput, setTokenInput] = useState<string>("");
  const [tokenSaving, setTokenSaving] = useState<boolean>(false);
  const [vcatLaunching, setVcatLaunching] = useState<boolean>(false);
  const [repairFeedback, setRepairFeedback] = useState<string>("");

  const effectiveNodesInfo = nodesInfo !== undefined ? nodesInfo : selfNodesInfo;
  const hasExternalNodes = nodesInfo !== undefined;
  const onDeployedRef = useRef(onDeployed);
  onDeployedRef.current = onDeployed;
  const repairPollInflightRef = useRef(false);
  const repairSyncedReadyRef = useRef(false);
  const repairFollowupTimerRef = useRef<number | null>(null);

  const refreshNodes = useCallback(() => {
    if (hasExternalNodes) {
      onDeployedRef.current?.();
      return;
    }
    api<Row>("/ops/nodes")
      .then(setSelfNodesInfo)
      .catch(() => {});
    onDeployedRef.current?.();
  }, [hasExternalNodes]);

  useEffect(() => {
    if (!hasExternalNodes) {
      api<Row>("/ops/nodes")
        .then(setSelfNodesInfo)
        .catch(() => {});
    }
  }, [hasExternalNodes, ctx.version]);

  const {
    status,
    localProbe,
    localNode,
    otherOnlineNodesCount,
    preferredPort,
    checking,
    recheck,
  } = useLocalNodeStatus(effectiveNodesInfo, ctx.me?.id);

  const localPort = Number(localProbe?.local_port || localNode?.local_port || preferredPort || 18899);
  const localPortRef = useRef(localPort);
  localPortRef.current = localPort;
  const refreshNodesRef = useRef(refreshNodes);
  refreshNodesRef.current = refreshNodes;

  const stopLaunchPolling = useCallback(() => {
    if (launchPollTimerRef.current !== null) {
      window.clearInterval(launchPollTimerRef.current);
      launchPollTimerRef.current = null;
    }
  }, []);

  useEffect(() => () => stopLaunchPolling(), [stopLaunchPolling]);

  const startLocalAgentLaunch = useCallback(
    async (requestedPort?: number, isPortChange = false) => {
      stopLaunchPolling();
      const targetPort = Number(requestedPort || localPort || 18899);
      if (!Number.isInteger(targetPort) || targetPort < 1024 || targetPort > 65535) {
        setLaunchPhase("failed");
        setLaunchMessage("请输入有效的服务端口（1024 至 65535 之间）");
        return;
      }
      setLaunchOpen(true);
      setLaunchBusy(true);
      setLaunchPhase("launching");
      setLaunchOccupier(null);
      setLaunchMessage(
        isPortChange
          ? `正在尝试将本机执行端切换至端口 ${targetPort} 并启动… 如浏览器弹出确认框请点击「允许打开」。`
          : `正在尝试启动本机执行端（端口 ${targetPort}）… 如浏览器弹出确认框请点击「允许打开」。`,
      );
      try {
        const session = (await post("/ops/agent/launch-session", {
          port: targetPort,
          server_url: window.location.origin,
          action: isPortChange ? "change_port" : "start",
        })) as Row;
        const launchId = String(session.launch_id || "");
        const protoUrl = String(session.protocol_url || "");
        if (protoUrl) {
          window.location.href = protoUrl;
        }
        const startedAt = Date.now();
        const pollOnce = async () => {
          try {
            const [sessRes, probeRes] = await Promise.all([
              launchId ? api<Row>(`/ops/agent/launch-session/${launchId}`).catch(() => null) : Promise.resolve(null),
              probeLocalAgentHealth(true, targetPort).catch(() => null),
            ]);
            const probeMatchesEnv = Boolean(
              probeRes?.reachable &&
                probeRes.local_port === targetPort &&
                (!probeRes.paired || !isDifferentServerOrigin(probeRes.server_url)),
            );
            if (sessRes?.status === "started" || probeMatchesEnv) {
              const activePort = Number(sessRes?.active_port || probeRes?.local_port || targetPort);
              stopLaunchPolling();
              setLaunchBusy(false);
              setLaunchPhase("started");
              setLaunchMessage(
                String(sessRes?.message || `本机执行端已在端口 ${activePort} 启动成功！`),
              );
              rememberLocalAgentPort(activePort, {
                node_id: sessRes?.node_id || probeRes?.node_id || null,
                node_name: sessRes?.node_name || probeRes?.node_name || null,
                server_url: window.location.origin,
              });
              await recheck();
              refreshNodes();
              ctx.notify(`本机执行端已在端口 ${activePort} 启动`);
              return;
            }
            if (sessRes?.status === "port_occupied") {
              stopLaunchPolling();
              setLaunchBusy(false);
              setLaunchPhase("port_occupied");
              setLaunchOccupier(sessRes.occupier || null);
              const nextSuggested = Number(sessRes.suggested_port || (targetPort === 18899 ? 18900 : targetPort + 1));
              setLaunchPortInput(String(nextSuggested));
              setLaunchMessage(
                String(
                  sessRes.message ||
                    `启动失败：服务端口 ${targetPort} 已被其他服务占用，建议修改为 ${nextSuggested} 后重试`,
                ),
              );
              return;
            }
            if (sessRes?.status === "failed") {
              stopLaunchPolling();
              setLaunchBusy(false);
              setLaunchPhase("failed");
              setLaunchMessage(String(sessRes.message || "启动失败，请检查本机执行端状态或尝试修改端口"));
              return;
            }
            if (Date.now() - startedAt >= 9000) {
              stopLaunchPolling();
              setLaunchBusy(false);
              if (
                probeRes?.reachable &&
                probeRes.local_port === targetPort &&
                probeRes.paired &&
                isDifferentServerOrigin(probeRes.server_url)
              ) {
                const nextSuggested = targetPort === 18899 ? 18900 : targetPort + 1;
                setLaunchPhase("port_occupied");
                setLaunchOccupier({
                  kind: "other_agent",
                  port: targetPort,
                  server_url: probeRes.server_url,
                  node_name: probeRes.node_name,
                  summary: `另一套环境的执行端（连向 ${probeRes.server_url}）`,
                });
                setLaunchPortInput(String(nextSuggested));
                setLaunchMessage(
                  `启动失败：本机服务端口 ${targetPort} 已被另一套环境的执行端（连向 ${probeRes.server_url}）占用。您可以修改服务端口（如 ${nextSuggested}）重新启动，或先关闭冲突服务。`,
                );
              } else {
                const nextSuggested = targetPort === 18899 ? 18900 : targetPort + 1;
                setLaunchPhase("timeout");
                setLaunchPortInput(String(nextSuggested));
                setLaunchMessage(
                  `未能收到本机执行端启动回执：可能是端口 ${targetPort} 被其他服务占用且本机执行端尚未升级到最新版，或浏览器取消了协议打开 / 本机尚未安装执行端。您可以尝试修改端口重启，或下载最新安装包。`,
                );
              }
            }
          } catch {
            // keep polling until timeout
          }
        };
        launchPollTimerRef.current = window.setInterval(() => {
          void pollOnce();
        }, 1000);
        window.setTimeout(() => {
          void pollOnce();
        }, 1200);
      } catch (err: any) {
        stopLaunchPolling();
        setLaunchBusy(false);
        setLaunchPhase("failed");
        setLaunchMessage(`发起启动失败：${String(err?.message || err)}`);
      }
    },
    [ctx, localPort, recheck, refreshNodes, stopLaunchPolling],
  );

  const pollLocalHealthForRepair = useCallback(async () => {
    if (repairPollInflightRef.current) return null;
    repairPollInflightRef.current = true;
    const port = localPortRef.current;
    const ctrl = new AbortController();
    const timer = window.setTimeout(() => ctrl.abort(), 3000);
    try {
      const resp = await fetch(`http://127.0.0.1:${port}/health`, { signal: ctrl.signal });
      if (!resp.ok) return null;
      const data = (await resp.json()) as Row;
      setLiveHealth(data);
      if (data.mcp_ready) {
        if (!repairSyncedReadyRef.current) {
          repairSyncedReadyRef.current = true;
          void probeLocalAgentHealth(true, port);
          refreshNodesRef.current();
          if (repairFollowupTimerRef.current !== null) {
            window.clearTimeout(repairFollowupTimerRef.current);
          }
          repairFollowupTimerRef.current = window.setTimeout(() => {
            repairFollowupTimerRef.current = null;
            refreshNodesRef.current();
          }, 2000);
        }
      } else {
        repairSyncedReadyRef.current = false;
      }
      return data;
    } catch {
      return null;
    } finally {
      window.clearTimeout(timer);
      repairPollInflightRef.current = false;
    }
  }, []);

  useEffect(() => {
    if (!repairOpen) {
      repairSyncedReadyRef.current = false;
      if (repairFollowupTimerRef.current !== null) {
        window.clearTimeout(repairFollowupTimerRef.current);
        repairFollowupTimerRef.current = null;
      }
      return;
    }
    repairSyncedReadyRef.current = false;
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
    return () => {
      window.clearInterval(timer);
      if (repairFollowupTimerRef.current !== null) {
        window.clearTimeout(repairFollowupTimerRef.current);
        repairFollowupTimerRef.current = null;
      }
    };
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

  if ((status === "checking" || status === "local_ready") && !repairOpen && !deployOpen && !launchOpen) {
    return null;
  }

  let title = "当前电脑尚未部署本机执行端（Node）";
  let description = `缺少本机执行端时，${scene}无法执行；但原有业务账号、发布历史与作品数据仍可正常查看。`;
  let primaryLabel = "立即部署本机执行端";
  let primaryAction: () => void = () => setDeployOpen(true);

  if (status === "local_port_conflict") {
    const conflictPort = Number(localProbe?.local_port || 18899);
    const foreignSrv = localProbe?.server_url || "其他环境";
    title = `检测到本机已安装执行端，但服务端口 ${conflictPort} 正被其他服务占用`;
    description = `当前 127.0.0.1:${conflictPort} 正在运行连向「${foreignSrv}」的服务，导致当前环境无法直接连接。点击「确定，尝试启动」将检测冲突并支持修改服务端口。`;
    primaryLabel = "确定，尝试启动";
    primaryAction = () => {
      setLaunchPortInput(String(conflictPort === 18899 ? 18900 : conflictPort + 1));
      void startLocalAgentLaunch(conflictPort, false);
    };
  } else if (status === "local_installed_stopped") {
    title = "检测到本机已安装执行端，但服务未启动";
    description = `当前未检测到 127.0.0.1:${localPort} 运行中。点击「确定，启动服务」将尝试自动拉起本机执行端；若因端口被占用导致失败，将提示原因并支持修改服务端口。`;
    primaryLabel = "确定，启动服务";
    primaryAction = () => {
      setLaunchPortInput(String(localPort === 18899 ? 18900 : localPort + 1));
      void startLocalAgentLaunch(localPort, false);
    };
  } else if (status === "no_local_node" && otherOnlineNodesCount > 0) {
    title = "当前电脑未检测到本机执行端（Node）";
    description = `您已在其他电脑部署了 ${otherOnlineNodesCount} 个在线节点，但实时操作（${scene}）必须通过当前本机执行端完成；业务账号与历史数据可正常浏览。`;
    primaryLabel = "在本机部署执行端";
  } else if (status === "local_unpaired") {
    title = "当前电脑已启动执行端，但尚未配对到当前账号";
    description =
      localProbe?.gateway_mode === "multi_profile"
        ? `检测到本机多环境执行端（127.0.0.1:${localProbe?.local_port || 18899}）在线，一键配对即可接入当前环境与账号，不会影响本机其他已配对环境。`
        : `检测到本机执行端（127.0.0.1:${localProbe?.local_port || 18899}）在线，完成网页一键配对后即可执行${scene}。`;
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
              {status === "local_mcp_error" ? (
                <Wrench size={14} />
              ) : status === "local_installed_stopped" || status === "local_port_conflict" ? (
                <Play size={14} />
              ) : (
                <Download size={14} />
              )}
              {primaryLabel}
            </button>
            {(status === "local_installed_stopped" || status === "local_port_conflict") && (
              <button
                type="button"
                onClick={() => setDeployOpen(true)}
              >
                <Download size={13} />
                下载 / 重装
              </button>
            )}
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

      {launchOpen && (
        <Modal
          title="启动本机执行端与端口诊断"
          onClose={() => {
            stopLaunchPolling();
            setLaunchOpen(false);
          }}
        >
          <div style={{ display: "grid", gap: 12 }}>
            <div
              role="status"
              style={{
                padding: "12px 14px",
                borderRadius: 10,
                border:
                  launchPhase === "started"
                    ? "1px solid #86efac"
                    : launchPhase === "port_occupied" || launchPhase === "failed"
                      ? "1px solid #fca5a5"
                      : "1px solid #fcd34d",
                background:
                  launchPhase === "started"
                    ? "#f0fdf4"
                    : launchPhase === "port_occupied" || launchPhase === "failed"
                      ? "#fef2f2"
                      : "#fffbeb",
                color:
                  launchPhase === "started"
                    ? "#166534"
                    : launchPhase === "port_occupied" || launchPhase === "failed"
                      ? "#991b1b"
                      : "#92400e",
                display: "grid",
                gap: 6,
                fontSize: 13,
                lineHeight: 1.5,
              }}
            >
              <strong style={{ display: "flex", alignItems: "center", gap: 6 }}>
                {launchPhase === "started" ? (
                  <CheckCircle2 size={16} color="#16a34a" />
                ) : (
                  <AlertTriangle
                    size={16}
                    color={launchPhase === "port_occupied" || launchPhase === "failed" ? "#dc2626" : "#d97706"}
                  />
                )}
                {launchPhase === "launching"
                  ? "正在尝试启动本机执行端…"
                  : launchPhase === "started"
                    ? "本机执行端已启动成功"
                    : launchPhase === "port_occupied"
                      ? "启动失败：服务端口被其他服务占用"
                      : launchPhase === "timeout"
                        ? "暂未收到本机执行端启动响应"
                        : "启动未成功"}
              </strong>
              <span>{launchMessage}</span>
              {launchOccupier && (
                <small style={{ opacity: 0.9 }}>
                  占用详情：端口 <code>{launchOccupier.port || localPort}</code>
                  {launchOccupier.summary ? ` · ${launchOccupier.summary}` : ""}
                  {launchOccupier.pid ? ` · PID ${launchOccupier.pid}` : ""}
                </small>
              )}
            </div>

            {(launchPhase === "port_occupied" || launchPhase === "timeout" || launchPhase === "failed") && (
              <div
                style={{
                  display: "grid",
                  gap: 8,
                  padding: "12px 14px",
                  borderRadius: 10,
                  border: "1px solid #e2e8f0",
                  background: "#f8fafc",
                }}
              >
                <strong style={{ fontSize: 13 }}>修改服务端口并重新启动</strong>
                <span className="muted" style={{ fontSize: 12 }}>
                  输入一个未被占用的本地端口（1024–65535，推荐 {launchPortInput || "18900"}），执行端将自动持久化新端口并重新绑定。
                </span>
                <div className="button-row" style={{ flexWrap: "wrap", alignItems: "center" }}>
                  <input
                    type="number"
                    min={1024}
                    max={65535}
                    value={launchPortInput}
                    onChange={(e) => setLaunchPortInput(e.target.value)}
                    aria-label="新服务端口"
                    style={{ width: 120 }}
                  />
                  <button
                    type="button"
                    className="primary"
                    disabled={launchBusy}
                    onClick={() => void startLocalAgentLaunch(Number(launchPortInput), true)}
                  >
                    <Play size={14} />
                    {launchBusy ? "正在切换并启动…" : `修改为端口 ${launchPortInput || "18900"} 并启动`}
                  </button>
                  <button
                    type="button"
                    disabled={launchBusy}
                    onClick={() => void startLocalAgentLaunch(localPort, false)}
                  >
                    <RefreshCw size={13} />
                    重试原端口 ({localPort})
                  </button>
                </div>
              </div>
            )}

            <div
              style={{
                display: "flex",
                justifyContent: launchPhase === "started" ? "flex-end" : "space-between",
                alignItems: "center",
                flexWrap: "wrap",
                gap: 8,
                paddingTop: 6,
                borderTop: "1px solid #f1f5f9",
                fontSize: 12,
              }}
            >
              {launchPhase !== "started" && (
                <button
                  type="button"
                  className="text-button"
                  onClick={() => {
                    stopLaunchPolling();
                    setLaunchOpen(false);
                    setDeployOpen(true);
                  }}
                >
                  尚未安装或版本过旧？前往下载最新安装包 / 配对
                </button>
              )}
              <button
                type="button"
                className={launchPhase === "started" ? "primary" : undefined}
                onClick={() => {
                  stopLaunchPolling();
                  setLaunchOpen(false);
                }}
              >
                {launchPhase === "started" ? "完成" : "关闭"}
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
          }}
        />
      )}
    </>
  );
}
