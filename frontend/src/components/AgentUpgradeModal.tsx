import { useCallback, useEffect, useRef, useState } from "react";
import {
  CheckCircle2,
  Download,
  ExternalLink,
  RefreshCw,
  ShieldAlert,
  Sparkles,
} from "lucide-react";
import {
  api,
  getCandidateLocalPorts,
  notifyExecutorNodesUpdated,
  post,
  probeLocalAgentHealth,
  rememberLocalAgentPort,
  type Row,
} from "../api";
import {
  buildAgentProtocolUrl,
  buildHealthFromServerNode,
  isInsecurePublicHttp,
  parseIsoTimestampMs,
} from "../utils/agentDualMode";
import { Field, Modal, Notice } from "./ui";
import MacInstallSecurityGuide from "./MacInstallSecurityGuide";
import VcatOnboardingCard, { resolveVcatStatus } from "./VcatOnboardingCard";

const UPGRADE_OS_OPTIONS = [
  { key: "macos_arm64", label: "macOS (Apple Silicon / M系列)" },
  { key: "macos_x64", label: "macOS (Intel x64)" },
  { key: "windows_x64", label: "Windows 10/11 (x64)" },
];

function formatBytes(size?: number | null): string {
  if (!size || size <= 0) return "";
  const mb = size / (1024 * 1024);
  return mb >= 1 ? `${mb.toFixed(1)} MB` : `${Math.max(1, Math.round(size / 1024))} KB`;
}

function normalizeServerOrigin(raw?: string | null): string {
  const s = String(raw || "").trim().replace(/\/+$/, "");
  if (!s) return "";
  try {
    return new URL(s).origin.toLowerCase();
  } catch {
    return s.toLowerCase();
  }
}

function parseVersionParts(raw?: string | null): number[] {
  const cleaned = String(raw || "").trim().replace(/^v/i, "");
  if (!cleaned) return [];
  return cleaned
    .split(/[^0-9]+/)
    .filter(Boolean)
    .map((n) => Number.parseInt(n, 10))
    .filter((n) => Number.isFinite(n));
}

function isVersionAtLeast(current?: string | null, target?: string | null): boolean {
  const cur = parseVersionParts(current);
  const tgt = parseVersionParts(target);
  if (cur.length === 0 || tgt.length === 0) return false;
  const len = Math.max(cur.length, tgt.length);
  for (let i = 0; i < len; i += 1) {
    const a = cur[i] ?? 0;
    const b = tgt[i] ?? 0;
    if (a > b) return true;
    if (a < b) return false;
  }
  return true;
}

function isServerNodeOnline(n: Row | null | undefined): boolean {
  if (!n || n.status === "revoked") return false;
  return Boolean(n.agent_online === true || n.status === "online" || n.status === "mcp_error");
}

type Props = {
  node: Row;
  plan: Row;
  currentUserId?: string;
  latestVersion?: string;
  switchingOs?: boolean;
  onChangeOs: (nextOsKey: string) => void;
  onClose: () => void;
  onNotify?: (msg: string) => void;
  onUpgraded?: (nodesInfo?: Row) => void;
};

export default function AgentUpgradeModal({
  node,
  plan,
  currentUserId,
  latestVersion = "",
  switchingOs = false,
  onChangeOs,
  onClose,
  onNotify,
  onUpgraded,
}: Props) {
  const currentOs = UPGRADE_OS_OPTIONS.some((o) => o.key === plan.os_key)
    ? String(plan.os_key)
    : "macos_arm64";
  const isMac = currentOs === "macos_arm64" || currentOs === "macos_x64";
  const installerMeta: Row | null =
    plan.installer || plan.installers?.[currentOs] || null;
  const targetVersion = String(
    installerMeta?.version || plan.target_version || latestVersion || "",
  ).trim();
  const insecureHttp = isInsecurePublicHttp();

  const [vcatDownloadUrl, setVcatDownloadUrl] = useState<string>("https://baoteyun.com/vcat");
  const [protocolScheme, setProtocolScheme] = useState<string>("acq-vcat-agent");
  const [localHealth, setLocalHealth] = useState<Row | null>(null);
  const [localOnline, setLocalOnline] = useState<boolean>(false);
  const [activeLocalPort, setActiveLocalPort] = useState<number>(
    () => Number(node.local_port || getCandidateLocalPorts()[0] || 18899),
  );
  const [serverNode, setServerNode] = useState<Row | null>(null);
  const [protocolPairedNode, setProtocolPairedNode] = useState<Row | null>(null);
  const [manualChecking, setManualChecking] = useState<boolean>(false);
  const [checkedAt, setCheckedAt] = useState<string>("");

  const [pairingBusy, setPairingBusy] = useState<boolean>(false);
  const [pairMessage, setPairMessage] = useState<string>("");
  const [pairSucceeded, setPairSucceeded] = useState<boolean>(false);
  const [mcpTokenInput, setMcpTokenInput] = useState<string>("");
  const [tokenSaving, setTokenSaving] = useState<boolean>(false);
  const [vcatLaunching, setVcatLaunching] = useState<boolean>(false);
  const [vcatFeedback, setVcatFeedback] = useState<string>("");
  const [downloadedOnce, setDownloadedOnce] = useState<boolean>(false);

  const mountedRef = useRef(true);
  const inflightRef = useRef<Promise<void> | null>(null);
  const notifiedUpgradeRef = useRef(false);
  const protocolTriggeredAtRef = useRef<number>(0);
  const protocolBaselineIdsRef = useRef<Set<string>>(new Set());
  const protocolBaselineHbRef = useRef<Map<string, number>>(new Map());
  const latestNodesListRef = useRef<Row[]>([]);
  const activePortRef = useRef(activeLocalPort);
  activePortRef.current = activeLocalPort;
  const onNotifyRef = useRef(onNotify);
  onNotifyRef.current = onNotify;
  const onUpgradedRef = useRef(onUpgraded);
  onUpgradedRef.current = onUpgraded;

  useEffect(() => {
    api<Row>("/ops/agent/deploy-config")
      .then((res) => {
        if (!mountedRef.current) return;
        if (res?.vcat_download_url) setVcatDownloadUrl(String(res.vcat_download_url));
        if (res?.protocol_scheme) setProtocolScheme(String(res.protocol_scheme));
      })
      .catch(() => {});
  }, []);

  const checkStatus = useCallback(
    async (includeServer: boolean, isManual = false) => {
      if (inflightRef.current) return inflightRef.current;
      const run = (async () => {
        if (mountedRef.current && isManual) setManualChecking(true);
        const curOrigin =
          typeof window !== "undefined" ? normalizeServerOrigin(window.location.origin) : "";
        const preferredPort = Number(activePortRef.current || node.local_port || 18899);
        const candidates = getCandidateLocalPorts(undefined, undefined, preferredPort);
        let matchedData: Row | null = null;
        let matchedPort = preferredPort;
        let foreignFallback: { data: Row; port: number } | null = null;

        for (const p of candidates) {
          const ctrl = new AbortController();
          const timer = window.setTimeout(() => ctrl.abort(), 1600);
          try {
            const uidQs = currentUserId ? `?user_id=${encodeURIComponent(currentUserId)}` : "";
            const resp = await fetch(`http://127.0.0.1:${p}/health${uidQs}`, { signal: ctrl.signal });
            if (!resp.ok) continue;
            const data = (await resp.json()) as Row;
            if (!data || data.agent_online !== true) continue;
            const resolvedPort = Number(data.local_port || p);
            const srvOrigin = normalizeServerOrigin(data.server_url);
            const isForeign = Boolean(data.paired && srvOrigin && curOrigin && srvOrigin !== curOrigin);
            if (!isForeign) {
              matchedData = data;
              matchedPort = resolvedPort;
              rememberLocalAgentPort(resolvedPort, {
                node_id: data.node_id || null,
                node_name: data.node_name || null,
                server_url: data.server_url || null,
              });
              break;
            }
            if (!foreignFallback) {
              foreignFallback = { data, port: resolvedPort };
            }
          } catch {
            // try next candidate port
          } finally {
            window.clearTimeout(timer);
          }
        }

        const effectiveLocal = matchedData || foreignFallback?.data || null;
        const effectivePort = matchedData ? matchedPort : foreignFallback?.port || preferredPort;
        const matchedAppliesToTarget = Boolean(
          matchedData &&
            (!matchedData.paired ||
              !matchedData.node_id ||
              String(matchedData.node_id) === String(node.id)),
        );
        const localReached = Boolean(
          matchedAppliesToTarget &&
            targetVersion &&
            isVersionAtLeast(matchedData?.agent_version, targetVersion),
        );

        // Immediately flush local loopback probe result to UI (~2ms) before any remote server call.
        if (mountedRef.current) {
          setActiveLocalPort(effectivePort);
          setLocalHealth(effectiveLocal);
          setLocalOnline(Boolean(effectiveLocal));
          setCheckedAt(new Date().toLocaleTimeString("zh-CN", { hour12: false }));
        }

        // Notify parent immediately when local probe already confirms target version reached.
        if (localReached && !notifiedUpgradeRef.current) {
          notifiedUpgradeRef.current = true;
          void probeLocalAgentHealth(true, effectivePort);
          const finalVer = String(matchedData?.agent_version || targetVersion);
          onNotifyRef.current?.(`已检测到本机执行端升级至 v${finalVer}`);
          const bgCtrl = new AbortController();
          const bgTimer = window.setTimeout(() => bgCtrl.abort(), 4500);
          api<Row>("/ops/nodes", { signal: bgCtrl.signal, retries: 0 })
            .then((fresh) => {
              notifyExecutorNodesUpdated(fresh);
              onUpgradedRef.current?.(fresh);
            })
            .catch(() => {
              onUpgradedRef.current?.();
            })
            .finally(() => window.clearTimeout(bgTimer));
        }

        let latestServerNode: Row | null = null;
        let latestProtocolNode: Row | null = null;
        let latestNodesPayload: Row | null = null;

        // Only poll remote /ops/nodes synchronously when local probe did not already confirm target version.
        const needServerPoll =
          !localReached &&
          (includeServer ||
            (!effectiveLocal && insecureHttp) ||
            protocolTriggeredAtRef.current > 0);

        if (needServerPoll) {
          const srvCtrl = new AbortController();
          const srvTimer = window.setTimeout(() => srvCtrl.abort(), 4500);
          try {
            const nodesRes = await api<Row>("/ops/nodes", {
              signal: srvCtrl.signal,
              retries: 0,
            });
            latestNodesPayload = nodesRes;
            const list: Row[] = Array.isArray(nodesRes?.nodes) ? nodesRes.nodes : [];
            latestNodesListRef.current = list;
            latestServerNode = list.find((item) => String(item.id) === String(node.id)) || null;

            const triggeredAt = protocolTriggeredAtRef.current;
            if (triggeredAt > 0) {
              const ownCandidates = list.filter((item) => {
                if (!isServerNodeOnline(item)) return false;
                if (currentUserId && item.owner_user_id && String(item.owner_user_id) !== String(currentUserId)) {
                  return false;
                }
                if (targetVersion && !isVersionAtLeast(item.agent_version, targetVersion)) {
                  return false;
                }
                const id = String(item.id || "");
                const hbMs = parseIsoTimestampMs(item.last_heartbeat_at);
                const prevHbMs = protocolBaselineHbRef.current.get(id) || 0;
                const isNewId = !protocolBaselineIdsRef.current.has(id);
                const hasFreshHb = hbMs > 0 && (hbMs >= triggeredAt - 5000 || hbMs > prevHbMs);
                return isNewId || hasFreshHb;
              });
              if (ownCandidates.length > 0) {
                ownCandidates.sort(
                  (a, b) => parseIsoTimestampMs(b.last_heartbeat_at) - parseIsoTimestampMs(a.last_heartbeat_at),
                );
                latestProtocolNode = ownCandidates[0];
              }
            }
          } catch {
            // ignore transient timeout or server error so polling never hangs
          } finally {
            window.clearTimeout(srvTimer);
          }
        }

        if (!mountedRef.current) return;
        if (latestServerNode) setServerNode(latestServerNode);
        if (latestProtocolNode) setProtocolPairedNode(latestProtocolNode);
        setCheckedAt(new Date().toLocaleTimeString("zh-CN", { hour12: false }));

        const targetServerReached = Boolean(
          latestServerNode &&
            isServerNodeOnline(latestServerNode) &&
            targetVersion &&
            isVersionAtLeast(latestServerNode.agent_version, targetVersion),
        );
        const protocolServerReached = Boolean(
          latestProtocolNode &&
            isServerNodeOnline(latestProtocolNode) &&
            targetVersion &&
            isVersionAtLeast(latestProtocolNode.agent_version, targetVersion),
        );

        if ((targetServerReached || protocolServerReached) && !notifiedUpgradeRef.current) {
          notifiedUpgradeRef.current = true;
          void probeLocalAgentHealth(true, effectivePort);
          if (latestNodesPayload) {
            notifyExecutorNodesUpdated(latestNodesPayload);
            onUpgradedRef.current?.(latestNodesPayload);
          } else {
            onUpgradedRef.current?.();
          }
          const finalVer = String(
            latestServerNode?.agent_version ||
              latestProtocolNode?.agent_version ||
              targetVersion,
          );
          onNotifyRef.current?.(`已检测到本机执行端升级至 v${finalVer}`);
        }
      })().finally(() => {
        inflightRef.current = null;
        if (mountedRef.current && isManual) setManualChecking(false);
      });
      inflightRef.current = run;
      return run;
    },
    [currentUserId, insecureHttp, node.id, node.local_port, targetVersion],
  );

  useEffect(() => {
    mountedRef.current = true;
    let tick = 0;
    void checkStatus(true);
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") {
        tick += 1;
        void checkStatus(tick % 2 === 0);
      }
    }, 2500);
    return () => {
      mountedRef.current = false;
      window.clearInterval(timer);
    };
  }, [checkStatus]);

  const pairedServerOrigin = normalizeServerOrigin(localHealth?.server_url);
  const currentPageOrigin =
    typeof window !== "undefined" ? normalizeServerOrigin(window.location.origin) : "";
  const pairedToDifferentServer = Boolean(
    localHealth?.paired &&
      pairedServerOrigin &&
      currentPageOrigin &&
      pairedServerOrigin !== currentPageOrigin,
  );
  const pairedToCurrentServer = Boolean(localHealth?.paired && !pairedToDifferentServer);
  const localIsOtherNode = Boolean(
    localOnline &&
      pairedToCurrentServer &&
      localHealth?.node_id &&
      String(localHealth.node_id) !== String(node.id),
  );
  const localMatchesTargetNode = Boolean(
    localOnline &&
      pairedToCurrentServer &&
      (!localHealth?.node_id || String(localHealth.node_id) === String(node.id)),
  );
  const localAppliesToUpgrade = Boolean(
    localOnline && !pairedToDifferentServer && !localIsOtherNode,
  );
  const serverRelayMode = Boolean(!localOnline && insecureHttp);

  const localVersion = String(localHealth?.agent_version || "").trim();
  const targetServerVersion = String(serverNode?.agent_version || "").trim();
  const localVersionReached = Boolean(
    localAppliesToUpgrade && targetVersion && isVersionAtLeast(localVersion, targetVersion),
  );
  const targetServerVersionReached = Boolean(
    serverNode &&
      isServerNodeOnline(serverNode) &&
      targetVersion &&
      isVersionAtLeast(targetServerVersion, targetVersion),
  );
  const protocolServerVersionReached = Boolean(
    protocolPairedNode &&
      isServerNodeOnline(protocolPairedNode) &&
      targetVersion &&
      isVersionAtLeast(protocolPairedNode.agent_version, targetVersion),
  );
  const activeServerNode: Row | null = targetServerVersionReached
    ? serverNode
    : protocolServerVersionReached
      ? protocolPairedNode
      : serverNode;
  const serverVersionReached = targetServerVersionReached || protocolServerVersionReached;
  const isUpgraded = localVersionReached || serverVersionReached;
  const detectedVersion =
    (localVersionReached ? localVersion : "") ||
    (targetServerVersionReached ? targetServerVersion : "") ||
    (protocolServerVersionReached ? String(protocolPairedNode?.agent_version || "").trim() : "") ||
    (localAppliesToUpgrade ? localVersion : "") ||
    targetServerVersion ||
    String(plan.previous_version || node.agent_version || "").trim();

  const fetchOptionalLocalTicket = async (): Promise<string> => {
    try {
      const targetNodeId = localHealth?.node_id || activeServerNode?.id || node.id;
      const tRes = (await post(
        "/ops/my-agent/local-ticket",
        targetNodeId ? { node_id: targetNodeId } : {},
      )) as Row;
      return String(tRes?.ticket || "");
    } catch {
      return "";
    }
  };

  const triggerWebDirectPair = async () => {
    setPairingBusy(true);
    setPairMessage("");
    const effectiveLabel =
      (typeof localHealth?.hostname === "string" && localHealth.hostname.trim()) ||
      String(node.name || "").trim();
    const replaceNodeId =
      typeof localHealth?.node_id === "string" &&
      localHealth.node_id.trim() &&
      !pairedToDifferentServer
        ? localHealth.node_id.trim()
        : undefined;
    try {
      const pair = (await post("/ops/nodes/pair-code", {
        label: effectiveLabel,
      })) as Row;
      const ticket = await fetchOptionalLocalTicket();
      const headers: Record<string, string> = { "Content-Type": "application/json" };
      if (ticket) headers["X-Local-Ticket"] = ticket;
      const targetPort = Number(localHealth?.local_port || activeLocalPort || 18899);
      const resp = await fetch(`http://127.0.0.1:${targetPort}/local/pair`, {
        method: "POST",
        headers,
        body: JSON.stringify({
          server_url: window.location.origin,
          pair_code: pair.pair_code,
          node_name: effectiveLabel,
          user_id: currentUserId || undefined,
          mcp_token: mcpTokenInput.trim() || undefined,
          replace_node_id: replaceNodeId,
          force_rebind: true,
        }),
      });
      const body = (await resp.json().catch(() => ({}))) as Row;
      if (!resp.ok) {
        throw new Error(String(body.detail || `自动下发配对失败 (HTTP ${resp.status})`));
      }
      setPairSucceeded(true);
      if (body.health) setLocalHealth(body.health);
      void probeLocalAgentHealth(true, targetPort);
      await checkStatus(true);
      const displayName = body.node_name || effectiveLabel || "当前电脑";
      setPairMessage(
        body.health?.mcp_ready
          ? `配对成功！执行端「${displayName}」与渠道推广器已全部就绪。`
          : `配对成功！执行端「${displayName}」已在线，请按下方引导完成渠道推广器连接。`,
      );
      onNotify?.("本机执行端配对成功");
    } catch (err: any) {
      setPairMessage(`自动配对未完成：${String(err?.message || err)}`);
    } finally {
      setPairingBusy(false);
    }
  };

  const triggerProtocolPair = async () => {
    setPairingBusy(true);
    setPairMessage("");
    try {
      const baselineIds = new Set<string>();
      const baselineHb = new Map<string, number>();
      for (const item of latestNodesListRef.current) {
        const id = String(item.id || "");
        if (!id) continue;
        baselineIds.add(id);
        baselineHb.set(id, parseIsoTimestampMs(item.last_heartbeat_at));
      }
      protocolBaselineIdsRef.current = baselineIds;
      protocolBaselineHbRef.current = baselineHb;
      protocolTriggeredAtRef.current = Date.now();

      const pair = (await post("/ops/nodes/pair-code", {
        label: "",
      })) as Row;
      const deepLink = buildAgentProtocolUrl(
        "pair",
        {
          server: window.location.origin,
          code: String(pair.pair_code || ""),
          mcp_token: mcpTokenInput.trim() || undefined,
        },
        protocolScheme,
      );
      window.location.href = deepLink;
      setPairMessage(
        "已通过本机协议发送连接与配对指令！请在浏览器弹出的确认框中点击「打开获客空间执行端」，3~5 秒内服务端将自动收到新版心跳并更新本弹窗。",
      );
      window.setTimeout(() => {
        void checkStatus(true);
      }, 3000);
    } catch (err: any) {
      setPairMessage(`生成本机协议连接链接失败：${String(err?.message || err)}`);
    } finally {
      setPairingBusy(false);
    }
  };

  const triggerLaunchVcat = async () => {
    setVcatLaunching(true);
    setVcatFeedback("");
    try {
      if (!localAppliesToUpgrade) {
        const deepLink = buildAgentProtocolUrl(
          "repair",
          {
            action: "launch_vcat",
            server: window.location.origin,
          },
          protocolScheme,
        );
        window.location.href = deepLink;
        setVcatFeedback(
          "已通过本机协议发送启动渠道推广器指令，请在浏览器确认框中点击「打开」，启动后系统会自动刷新状态。",
        );
        window.setTimeout(() => {
          void checkStatus(true);
        }, 3000);
        return;
      }
      const ticket = await fetchOptionalLocalTicket();
      const headers: Record<string, string> = { "Content-Type": "application/json" };
      if (ticket) headers["X-Local-Ticket"] = ticket;
      const targetPort = Number(localHealth?.local_port || activeLocalPort || 18899);
      const resp = await fetch(`http://127.0.0.1:${targetPort}/local/repair`, {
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
      if (body.diagnose) setLocalHealth(body.diagnose);
      setVcatFeedback(
        body.ok
          ? (Array.isArray(body.actions_done) ? body.actions_done.join("；") : "已启动本机渠道推广器，正在等待就绪…")
          : String(body.error || "启动客户端未成功，请手动打开本机渠道推广器"),
      );
      window.setTimeout(() => {
        void checkStatus(true);
      }, 2000);
    } catch (err: any) {
      setVcatFeedback(`启动渠道推广器失败：${String(err?.message || err)}`);
    } finally {
      setVcatLaunching(false);
    }
  };

  const submitQuickMcpToken = async () => {
    if (!mcpTokenInput.trim()) return;
    setTokenSaving(true);
    setVcatFeedback("");
    try {
      if (!localAppliesToUpgrade) {
        const deepLink = buildAgentProtocolUrl(
          "repair",
          {
            action: "update_mcp_token",
            mcp_token: mcpTokenInput.trim(),
            server: window.location.origin,
          },
          protocolScheme,
        );
        window.location.href = deepLink;
        setMcpTokenInput("");
        setVcatFeedback(
          "已通过本机协议下发渠道推广器访问令牌！请在浏览器确认框中点击「打开」，约 3~5 秒后将自动回显验证结果。",
        );
        window.setTimeout(() => {
          void checkStatus(true);
        }, 3500);
        return;
      }
      const ticket = await fetchOptionalLocalTicket();
      const headers: Record<string, string> = { "Content-Type": "application/json" };
      if (ticket) headers["X-Local-Ticket"] = ticket;
      const targetPort = Number(localHealth?.local_port || activeLocalPort || 18899);
      const resp = await fetch(`http://127.0.0.1:${targetPort}/local/repair`, {
        method: "POST",
        headers,
        body: JSON.stringify({
          action: "update_mcp_token",
          mcp_token: mcpTokenInput.trim(),
          server_url: window.location.origin,
        }),
      });
      const body = (await resp.json().catch(() => ({}))) as Row;
      if (!resp.ok) {
        throw new Error(String(body.detail || `令牌写入失败 (HTTP ${resp.status})`));
      }
      setMcpTokenInput("");
      if (body.diagnose) setLocalHealth(body.diagnose);
      await checkStatus(true);
      void probeLocalAgentHealth(true, targetPort);
      setVcatFeedback(
        body.diagnose?.mcp_ready
          ? "访问令牌已写入并验证通过，本机执行端与渠道推广器已全部就绪！"
          : `令牌已写入，但检测提示：${body.diagnose?.mcp_error || "请确认本机渠道推广器已登录会员账号并开启「MCP 接入」"}`,
      );
      onNotify?.("渠道推广器访问令牌已写入并立即生效");
    } catch (err: any) {
      setVcatFeedback(`写入令牌失败：${String(err?.message || err)}`);
    } finally {
      setTokenSaving(false);
    }
  };

  const serverBasedHealth = serverVersionReached ? buildHealthFromServerNode(activeServerNode) : null;
  const effectiveVcatHealth: Row | null =
    localAppliesToUpgrade && (pairedToCurrentServer || pairSucceeded)
      ? localHealth
      : serverBasedHealth;
  const effectiveVcatStatus = effectiveVcatHealth ? resolveVcatStatus(effectiveVcatHealth) : null;
  const showVcatCard = Boolean(
    effectiveVcatHealth && (isUpgraded || effectiveVcatStatus !== "ready"),
  );
  const allReady = Boolean(isUpgraded && effectiveVcatStatus === "ready");
  const upgradedDisplayName = String(
    (localAppliesToUpgrade && localHealth?.node_name) ||
      activeServerNode?.name ||
      node.name ||
      "本机",
  );

  return (
    <Modal title={`升级本机执行端 · ${node.name}`} onClose={onClose}>
      <div style={{ display: "grid", gap: 12 }}>
        {!isUpgraded && (
          <>
            <Notice>{plan.message}</Notice>

            <Field label="目标操作系统">
              <select
                value={currentOs}
                disabled={switchingOs}
                onChange={(e) => onChangeOs(e.target.value)}
              >
                {UPGRADE_OS_OPTIONS.map((opt) => (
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
                      onClick={() => setDownloadedOnce(true)}
                    >
                      <Download size={14} />
                      下载最新版安装包（{installerMeta.filename}
                      {installerMeta.size_bytes ? ` · ${formatBytes(installerMeta.size_bytes)}` : ""}）
                    </a>
                  </div>
                  <small className="muted">
                    目标版本 v{targetVersion} · 双击覆盖安装即可，自动保留原配对凭据与访问令牌，无需重新配对。
                  </small>
                </>
              ) : (
                <span className="badge warn">
                  当前服务端尚未同步 {installerMeta?.filename || "该系统新版图形安装包"}，请联系管理员完成部署同步后再下载安装
                </span>
              )}
            </div>
          </>
        )}

        {/* Live installation & post-install check panel (Auto Dual-Mode) */}
        <div
          data-testid="upgrade-live-check-panel"
          style={{
            border: isUpgraded
              ? "1px solid #86efac"
              : serverRelayMode
                ? "2px solid #2563eb"
                : "1px solid #cbd5e1",
            borderLeft: !isUpgraded && serverRelayMode ? "6px solid #1d4ed8" : undefined,
            background: isUpgraded
              ? "#f0fdf4"
              : serverRelayMode
                ? "linear-gradient(135deg, #eff6ff 0%, #dbeafe 100%)"
                : "#f8fafc",
            boxShadow:
              !isUpgraded && serverRelayMode
                ? "0 6px 18px rgba(37, 99, 235, 0.16)"
                : undefined,
            borderRadius: 12,
            padding: !isUpgraded && serverRelayMode ? "14px 16px" : "12px 14px",
            display: "grid",
            gap: 10,
            fontSize: 13,
          }}
        >
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 8 }}>
            <strong style={{ display: "flex", alignItems: "center", gap: 6, color: isUpgraded ? "#166534" : serverRelayMode ? "#1e3a8a" : "#0f172a", fontSize: !isUpgraded && serverRelayMode ? 14 : 13 }}>
              {isUpgraded ? (
                <CheckCircle2 size={16} color="#16a34a" />
              ) : (
                <RefreshCw size={15} color="#2563eb" />
              )}
              <span>
                {isUpgraded
                  ? `安装完成！执行端「${upgradedDisplayName}」已升级至 v${detectedVersion}`
                  : serverRelayMode
                    ? "安装完成后需点此确认连接（非 HTTPS 测试环境自动切换）"
                    : "安装进度自动检测（每 2.5 秒刷新）"}
              </span>
              {!isUpgraded && serverRelayMode && (
                <span
                  style={{
                    fontSize: 11,
                    fontWeight: 700,
                    background: "#1d4ed8",
                    color: "#ffffff",
                    padding: "2px 7px",
                    borderRadius: 999,
                  }}
                >
                  {downloadedOnce ? "请安装后点击下方按钮" : "测试环境必看"}
                </span>
              )}
            </strong>
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              {checkedAt && <small className="muted">检测于 {checkedAt}</small>}
              <button
                type="button"
                className="text-button"
                disabled={manualChecking}
                onClick={() => void checkStatus(true, true)}
                style={{ fontSize: 12, padding: "2px 6px" }}
              >
                <RefreshCw size={12} /> {manualChecking ? "检测中…" : "立即检测"}
              </button>
            </div>
          </div>

          {!isUpgraded && (
            <div style={{ display: "grid", gap: 8, color: "#334155", lineHeight: 1.5 }}>
              {localAppliesToUpgrade ? (
                <span>
                  当前检测到本机执行端版本为 <strong>v{localVersion || "旧版"}</strong>，目标版本为{" "}
                  <strong>v{targetVersion}</strong>。完成上方安装后，此处将自动识别新版上线并检查渠道推广器状态。
                </span>
              ) : localIsOtherNode ? (
                <span>
                  正在等待「{node.name}」在目标电脑完成安装并上报新版心跳（目标版本{" "}
                  <strong>v{targetVersion}</strong>，当前服务端记录为{" "}
                  <strong>{targetServerVersion ? `v${targetServerVersion}` : "旧版"}</strong>）。
                </span>
              ) : pairedToDifferentServer ? (
                <div style={{ display: "grid", gap: 8 }}>
                  <span style={{ color: "#92400e", display: "flex", alignItems: "center", gap: 6 }}>
                    <ShieldAlert size={14} color="#d97706" style={{ flexShrink: 0 }} />
                    检测到本机当前运行的执行端配对的是另一套服务（{localHealth?.server_url}），尚未配对到当前环境。
                  </span>
                  <div className="button-row" style={{ flexWrap: "wrap" }}>
                    <button
                      type="button"
                      className="primary"
                      disabled={pairingBusy}
                      data-testid="upgrade-switch-env-pair-btn"
                      onClick={triggerProtocolPair}
                    >
                      <ExternalLink size={13} />
                      {pairingBusy ? "正在唤起配对…" : "切换到当前环境并配对"}
                    </button>
                  </div>
                  <small className="muted">
                    提示：升级安装多环境隔离版执行端（v3.9.0+）后，线上与测试环境及不同账号可同时在线，互不覆盖。
                  </small>
                  {pairMessage && <Notice>{pairMessage}</Notice>}
                </div>
              ) : serverRelayMode ? (
                <>
                  <div data-testid="server-relay-mode-notice" style={{ display: "grid", gap: 6, color: "#1e3a8a" }}>
                    <span style={{ fontSize: 13.5, fontWeight: 600 }}>
                      下载并完成安装包安装后，请点击下方蓝色按钮唤起本机执行端并确认在线（浏览器弹出提示框时点「打开」即可）：
                    </span>
                    <div className="button-row" style={{ flexWrap: "wrap", marginTop: 2 }}>
                      <button
                        type="button"
                        className="primary"
                        disabled={pairingBusy}
                        data-testid="upgrade-protocol-pair-btn"
                        onClick={triggerProtocolPair}
                        style={{
                          fontSize: 14.5,
                          fontWeight: 700,
                          padding: "11px 20px",
                          borderRadius: 9,
                          boxShadow: "0 4px 12px rgba(37, 99, 235, 0.32)",
                          display: "inline-flex",
                          alignItems: "center",
                          gap: 7,
                        }}
                      >
                        <ExternalLink size={16} />
                        {pairingBusy ? "正在唤起本机执行端…" : "安装完成后点此连接本机执行端"}
                      </button>
                    </div>
                    <small style={{ color: "#1d4ed8", lineHeight: 1.5 }}>
                      说明：仅当前<strong>非 HTTPS 测试地址</strong>因浏览器安全策略限制直连本机，需要手动点此按钮确认连接（已配对老电脑覆盖升级也会自动检测心跳）；
                      <strong>线上 HTTPS 环境会自动直连检测，无需点击此按钮</strong>。
                    </small>
                  </div>
                  {pairMessage && <Notice>{pairMessage}</Notice>}
                </>
              ) : (
                <div style={{ display: "grid", gap: 8 }}>
                  <span>
                    暂未检测到新版执行端运行（目标版本 <strong>v{targetVersion}</strong>）。完成下载并安装后无需刷新页面，此处将自动更新状态并检查渠道推广器连接。
                  </span>
                  <div className="button-row" style={{ flexWrap: "wrap" }}>
                    <button
                      type="button"
                      disabled={pairingBusy}
                      data-testid="upgrade-protocol-pair-btn"
                      onClick={triggerProtocolPair}
                    >
                      <ExternalLink size={13} />
                      已安装但未自动连通？通过本机协议唤起连接
                    </button>
                  </div>
                  {pairMessage && <Notice>{pairMessage}</Notice>}
                </div>
              )}
            </div>
          )}

          {isUpgraded && !localAppliesToUpgrade && serverVersionReached && (
            <div style={{ display: "grid", gap: 4, color: "#166534", fontSize: 12.5 }}>
              <span>
                服务端已收到「{upgradedDisplayName}」新版（v{detectedVersion}）实时心跳并确认在线
                {serverRelayMode ? "（已通过服务端心跳模式自动核验）" : ""}。
              </span>
            </div>
          )}

          {localOnline && !localHealth?.paired && (
            <div
              style={{
                display: "grid",
                gap: 8,
                padding: "10px 12px",
                borderRadius: 8,
                border: "1px solid #fcd34d",
                background: "#fffbeb",
                color: "#78350f",
              }}
            >
              <span>
                已检测到本机执行端运行中（v{localVersion || "?"}），但当前电脑尚未配对到您的账号（如为新安装设备，请点击下方一键配对）：
              </span>
              <div className="button-row" style={{ flexWrap: "wrap" }}>
                <button
                  type="button"
                  className="primary"
                  disabled={pairingBusy}
                  onClick={triggerWebDirectPair}
                >
                  <Sparkles size={13} />
                  {pairingBusy ? "正在配对…" : "一键配对本机"}
                </button>
              </div>
              {pairMessage && <Notice>{pairMessage}</Notice>}
            </div>
          )}

          {showVcatCard && (
            <VcatOnboardingCard
              localHealth={effectiveVcatHealth}
              vcatDownloadUrl={vcatDownloadUrl}
              stepTitle={
                localMatchesTargetNode || pairSucceeded || serverVersionReached
                  ? "本机渠道推广器与 MCP 接入检查"
                  : "当前电脑渠道推广器与 MCP 接入检查"
              }
              launching={vcatLaunching}
              onLaunchVcat={triggerLaunchVcat}
              tokenInput={mcpTokenInput}
              onTokenInputChange={setMcpTokenInput}
              tokenSaving={tokenSaving}
              onSaveToken={submitQuickMcpToken}
              feedback={vcatFeedback}
            />
          )}
        </div>

        {!isUpgraded && isMac && (
          <MacInstallSecurityGuide
            filename={installerMeta?.filename}
            title="macOS 安装提示：下载后需在「隐私与安全性」中确认放行才能正常安装"
          />
        )}

        {isUpgraded && (
          <details style={{ fontSize: 12.5, color: "#475569" }}>
            <summary style={{ cursor: "pointer", userSelect: "none" }}>
              如需重新下载安装包{isMac ? "或查看 macOS 隐私与安全性放行说明" : ""}，点击展开
            </summary>
            <div style={{ display: "grid", gap: 10, marginTop: 10 }}>
              <Field label="目标操作系统">
                <select
                  value={currentOs}
                  disabled={switchingOs}
                  onChange={(e) => onChangeOs(e.target.value)}
                >
                  {UPGRADE_OS_OPTIONS.map((opt) => (
                    <option key={opt.key} value={opt.key}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </Field>
              {installerMeta?.available && (
                <div className="button-row" style={{ flexWrap: "wrap" }}>
                  <a
                    className="button-link"
                    href={installerMeta.download_url}
                    download={installerMeta.filename || undefined}
                  >
                    <Download size={14} />
                    重新下载安装包（{installerMeta.filename}
                    {installerMeta.size_bytes ? ` · ${formatBytes(installerMeta.size_bytes)}` : ""}）
                  </a>
                </div>
              )}
              {isMac && (
                <MacInstallSecurityGuide
                  filename={installerMeta?.filename}
                  title="macOS 安装提示：下载后需在「隐私与安全性」中确认放行才能正常安装"
                />
              )}
            </div>
          </details>
        )}

        <div className="modal-actions">
          <button
            type="button"
            className={allReady ? "primary" : undefined}
            onClick={onClose}
          >
            {allReady ? "完成并关闭" : "关闭"}
          </button>
        </div>
      </div>
    </Modal>
  );
}
