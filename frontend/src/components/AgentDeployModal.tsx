import { useEffect, useRef, useState } from "react";
import {
  Download,
  ShieldCheck,
  ExternalLink,
  CheckCircle2,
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
import { Modal, Notice } from "./ui";
import MacInstallSecurityGuide from "./MacInstallSecurityGuide";
import VcatOnboardingCard from "./VcatOnboardingCard";
import { type Ctx } from "../context";

function detectBrowserOsSync(): string {
  if (typeof navigator === "undefined") return "macos_arm64";
  const ua = `${navigator.userAgent} ${(navigator as any).platform || ""}`.toLowerCase();
  if (ua.includes("win")) return "windows_x64";
  if (ua.includes("mac")) {
    // Safari & Chrome freeze UA to "Intel Mac OS X" on Apple Silicon.
    // Use WebGL renderer hint synchronously when available, defaulting to Apple Silicon on modern Macs.
    try {
      const canvas = document.createElement("canvas");
      const gl = canvas.getContext("webgl") || (canvas.getContext("experimental-webgl") as WebGLRenderingContext | null);
      if (gl) {
        const dbg = gl.getExtension("WEBGL_debug_renderer_info");
        const renderer = String(dbg ? gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER) || "").toLowerCase();
        if (renderer.includes("apple")) return "macos_arm64";
        if (renderer.includes("intel") || renderer.includes("amd") || renderer.includes("radeon")) return "macos_x64";
      }
    } catch {
      // ignore WebGL probe errors
    }
    return "macos_arm64";
  }
  return "macos_arm64";
}

function detectOsFromLocalHealth(health?: Row | null): string | null {
  if (!health) return null;
  const plat = String(health.os_platform || health.platform || "").toLowerCase();
  const cpu = String(health.arch || health.machine || "").toLowerCase();
  if (!plat) return null;
  if (plat.startsWith("win")) return "windows_x64";
  if (plat === "darwin" || plat.includes("mac")) {
    if (cpu.includes("arm") || cpu.includes("aarch")) return "macos_arm64";
    if (cpu.includes("x86") || cpu.includes("amd64") || cpu.includes("x64")) return "macos_x64";
    return "macos_arm64";
  }
  return null;
}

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

type Props = {
  ctx: Ctx;
  onClose: () => void;
  onDone?: () => void;
};

export default function AgentDeployModal({ ctx, onClose, onDone }: Props) {
  const [config, setConfig] = useState<Row | null>(null);
  const [detectedOs, setDetectedOs] = useState<string>(() => detectBrowserOsSync());
  const [osKey, setOsKey] = useState<string>(() => detectBrowserOsSync());

  // Live local detection & one-click web pairing state
  const [localHealth, setLocalHealth] = useState<Row | null>(null);
  const [localOnline, setLocalOnline] = useState<boolean>(false);
  const [activeLocalPort, setActiveLocalPort] = useState<number>(() => getCandidateLocalPorts()[0] || 18899);
  const [customPortInput, setCustomPortInput] = useState<string>(() => {
    const p = getCandidateLocalPorts()[0] || 18899;
    return String(p === 18899 ? 18900 : p + 1);
  });
  const [pairingBusy, setPairingBusy] = useState<boolean>(false);
  const [pairMessage, setPairMessage] = useState<string>("");
  const [pairSucceeded, setPairSucceeded] = useState<boolean>(false);
  const [mcpTokenInput, setMcpTokenInput] = useState<string>("");
  const [tokenSaving, setTokenSaving] = useState<boolean>(false);
  const [vcatLaunching, setVcatLaunching] = useState<boolean>(false);
  const [vcatFeedback, setVcatFeedback] = useState<string>("");
  const [serverPairedNode, setServerPairedNode] = useState<Row | null>(null);
  const insecureHttp = isInsecurePublicHttp();
  const autoPairedRef = useRef<boolean>(false);
  const mountedRef = useRef<boolean>(true);
  const inflightProbeRef = useRef<Promise<Row | null> | null>(null);
  const consecutiveProbeFailuresRef = useRef<number>(0);
  const localOnlineRef = useRef<boolean>(false);
  const localHealthRef = useRef<Row | null>(null);
  const protocolTriggeredAtRef = useRef<number>(0);
  const baselineNodeIdsRef = useRef<Set<string>>(new Set());
  const baselineNodeHbRef = useRef<Map<string, number>>(new Map());
  const latestServerNodesRef = useRef<Row[]>([]);
  const notifiedServerPairRef = useRef<boolean>(false);

  useEffect(() => {
    // Refine OS & CPU architecture asynchronously via User-Agent Client Hints when supported (Chromium)
    const navAny = navigator as any;
    if (typeof navigator !== "undefined" && navAny?.userAgentData?.getHighEntropyValues) {
      navAny.userAgentData
        .getHighEntropyValues(["platform", "architecture"])
        .then((hints: any) => {
          const plat = String(hints?.platform || "").toLowerCase();
          const arch = String(hints?.architecture || "").toLowerCase();
          if (plat.includes("win")) {
            setDetectedOs("windows_x64");
            setOsKey("windows_x64");
          } else if (plat.includes("mac")) {
            const resolved = arch.includes("x86") ? "macos_x64" : "macos_arm64";
            setDetectedOs(resolved);
            setOsKey(resolved);
          }
        })
        .catch(() => {});
    }
  }, []);

  useEffect(() => {
    const localDetected = detectOsFromLocalHealth(localHealth);
    if (localDetected) {
      setDetectedOs(localDetected);
      setOsKey(localDetected);
    }
  }, [localHealth]);

  useEffect(() => {
    api<Row>("/ops/agent/deploy-config")
      .then((res) => {
        setConfig(res);
      })
      .catch(() => {});
  }, []);

  const probeLocalSilent = async (): Promise<Row | null> => {
    if (inflightProbeRef.current) {
      return inflightProbeRef.current;
    }
    const run = (async (): Promise<Row | null> => {
      const candidates = getCandidateLocalPorts(undefined, undefined, activeLocalPort);
      let foreignFallback: { data: Row; port: number } | null = null;
      const curOrigin = typeof window !== "undefined" ? normalizeServerOrigin(window.location.origin) : "";
      try {
        for (const p of candidates) {
          const ctrl = new AbortController();
          const timer = window.setTimeout(() => ctrl.abort(), 2200);
          try {
            const uidQs = ctx.me?.id ? `?user_id=${encodeURIComponent(String(ctx.me.id))}` : "";
            const resp = await fetch(`http://127.0.0.1:${p}/health${uidQs}`, { signal: ctrl.signal });
            if (!resp.ok) continue;
            const data = (await resp.json()) as Row;
            if (!data || data.agent_online !== true) continue;
            const resolvedPort = Number(data.local_port || p);
            const srvOrigin = normalizeServerOrigin(data.server_url);
            const isForeign = Boolean(data.paired && srvOrigin && curOrigin && srvOrigin !== curOrigin);
            if (!isForeign) {
              consecutiveProbeFailuresRef.current = 0;
              localHealthRef.current = data;
              localOnlineRef.current = true;
              rememberLocalAgentPort(resolvedPort, {
                node_id: data.node_id || null,
                node_name: data.node_name || null,
                server_url: data.server_url || null,
              });
              if (mountedRef.current) {
                setActiveLocalPort(resolvedPort);
                setLocalHealth(data);
                setLocalOnline(true);
              }
              return data;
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
        if (foreignFallback) {
          consecutiveProbeFailuresRef.current = 0;
          localHealthRef.current = foreignFallback.data;
          localOnlineRef.current = true;
          if (mountedRef.current) {
            setActiveLocalPort(foreignFallback.port);
            setLocalHealth(foreignFallback.data);
            setLocalOnline(true);
          }
          return foreignFallback.data;
        }
        consecutiveProbeFailuresRef.current += 1;
        // Debounce single transient timeout/jitter when the local agent is already confirmed online
        if (localOnlineRef.current && consecutiveProbeFailuresRef.current < 2) {
          return localHealthRef.current;
        }
        localOnlineRef.current = false;
        localHealthRef.current = null;
        if (mountedRef.current) {
          setLocalOnline(false);
          setLocalHealth(null);
        }
        // Auto dual-mode: when loopback is blocked on non-HTTPS public address or after protocol pair,
        // poll same-origin /ops/nodes to detect newly connected/re-paired node heartbeat.
        if (insecureHttp || protocolTriggeredAtRef.current > 0) {
          const srvCtrl = new AbortController();
          const srvTimer = window.setTimeout(() => srvCtrl.abort(), 4500);
          try {
            const nodesRes = await api<Row>("/ops/nodes", {
              signal: srvCtrl.signal,
              retries: 0,
            });
            const list: Row[] = Array.isArray(nodesRes?.nodes) ? nodesRes.nodes : [];
            latestServerNodesRef.current = list;
            const currentUid = ctx.me?.id ? String(ctx.me.id) : "";
            const triggeredAt = protocolTriggeredAtRef.current;
            if (triggeredAt > 0) {
              const matched = list
                .filter((item) => {
                  if (!item || item.status === "revoked") return false;
                  const online = Boolean(
                    item.agent_online === true || item.status === "online" || item.status === "mcp_error",
                  );
                  if (!online) return false;
                  if (currentUid && item.owner_user_id && String(item.owner_user_id) !== currentUid) {
                    return false;
                  }
                  const id = String(item.id || "");
                  const hbMs = parseIsoTimestampMs(item.last_heartbeat_at);
                  const prevHbMs = baselineNodeHbRef.current.get(id) || 0;
                  const isNewId = !baselineNodeIdsRef.current.has(id);
                  const hasFreshHb = hbMs > 0 && (hbMs >= triggeredAt - 5000 || hbMs > prevHbMs);
                  return isNewId || hasFreshHb;
                })
                .sort(
                  (a, b) => parseIsoTimestampMs(b.last_heartbeat_at) - parseIsoTimestampMs(a.last_heartbeat_at),
                )[0];
              if (matched && mountedRef.current) {
                setServerPairedNode(matched);
                setPairSucceeded(true);
                notifyExecutorNodesUpdated(nodesRes);
                if (!notifiedServerPairRef.current) {
                  notifiedServerPairRef.current = true;
                  setPairMessage(
                    matched.mcp_ready || matched.mcp_online
                      ? `连接成功！服务端已收到「${matched.name || "本机"}」心跳且渠道推广器已就绪。`
                      : `连接成功！服务端已收到「${matched.name || "本机"}」心跳，请按下方第 4 步完成渠道推广器配置。`,
                  );
                  ctx.notify("本机执行端已通过服务端心跳确认上线");
                  onDone?.();
                }
              }
            }
          } catch {
            // ignore transient timeout or server poll error
          } finally {
            window.clearTimeout(srvTimer);
          }
        }
        return null;
      } finally {
        inflightProbeRef.current = null;
      }
    })();
    inflightProbeRef.current = run;
    return run;
  };

  useEffect(() => {
    mountedRef.current = true;
    void probeLocalSilent();
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") {
        void probeLocalSilent();
      }
    }, 2500);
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

  return () => {
      mountedRef.current = false;
      window.clearInterval(timer);
    };
  }, []);

  const handleOsChange = (nextOs: string) => {
    if (nextOs !== detectedOs) return;
    setOsKey(nextOs);
  };

  const resolveDeviceLabel = (): string => {
    const detectedHost = typeof localHealth?.hostname === "string" ? localHealth.hostname.trim() : "";
    return detectedHost;
  };

  const resolveReplaceNodeId = (): string | undefined => {
    const rawId = typeof localHealth?.node_id === "string" ? localHealth.node_id.trim() : "";
    if (!rawId) return undefined;
    const srvOrigin = normalizeServerOrigin(localHealth?.server_url);
    const curOrigin = typeof window !== "undefined" ? normalizeServerOrigin(window.location.origin) : "";
    if (srvOrigin && curOrigin && srvOrigin !== curOrigin) return undefined;
    return rawId;
  };

  const triggerWebDirectPair = async () => {
    setPairingBusy(true);
    setPairMessage("");
    const effectiveLabel = resolveDeviceLabel();
    const replaceNodeId = resolveReplaceNodeId();
    try {
      const pair = (await post("/ops/nodes/pair-code", {
        label: effectiveLabel,
      })) as Row;
      let ticket = "";
      try {
        const tRes = (await post(
          "/ops/my-agent/local-ticket",
          localHealth?.node_id ? { node_id: localHealth.node_id } : {},
        )) as Row;
        ticket = String(tRes?.ticket || "");
      } catch {
        // Optional when unpaired
      }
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
          user_id: ctx.me?.id || undefined,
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
      setLocalHealth(body.health || null);
      void probeLocalAgentHealth(true);
      const displayName = body.node_name || effectiveLabel || "当前电脑";
      setPairMessage(
        body.health?.mcp_ready
          ? `配对成功！执行端「${displayName}」与渠道推广器已全部就绪。`
          : `配对成功！执行端「${displayName}」已在线，请按下方第 4 步完成渠道推广器连接。`,
      );
      ctx.notify("本机执行端自动配对成功");
      onDone?.();
    } catch (err: any) {
      setPairMessage(`自动配对未完成：${String(err?.message || err)}`);
    } finally {
      setPairingBusy(false);
    }
  };

  useEffect(() => {
    if (localOnline && localHealth && !localHealth.paired && !pairingBusy && !autoPairedRef.current) {
      autoPairedRef.current = true;
      void triggerWebDirectPair();
    }
  }, [localOnline, localHealth, pairingBusy]);

  const triggerProtocolPair = async () => {
    setPairingBusy(true);
    setPairMessage("");
    const effectiveLabel = resolveDeviceLabel();
    const replaceNodeId = resolveReplaceNodeId();
    try {
      const bIds = new Set<string>();
      const bHb = new Map<string, number>();
      for (const item of latestServerNodesRef.current) {
        const id = String(item.id || "");
        if (!id) continue;
        bIds.add(id);
        bHb.set(id, parseIsoTimestampMs(item.last_heartbeat_at));
      }
      baselineNodeIdsRef.current = bIds;
      baselineNodeHbRef.current = bHb;
      protocolTriggeredAtRef.current = Date.now();
      notifiedServerPairRef.current = false;

      const pair = (await post("/ops/nodes/pair-code", {
        label: effectiveLabel,
      })) as Row;
      const scheme = String(config?.protocol_scheme || "acq-vcat-agent");
      const deepLink = buildAgentProtocolUrl(
        "pair",
        {
          server: window.location.origin,
          code: String(pair.pair_code || ""),
          name: effectiveLabel || undefined,
          replace_node_id: replaceNodeId || undefined,
          mcp_token: mcpTokenInput.trim() || undefined,
        },
        scheme,
      );
      window.location.href = deepLink;
      setPairMessage(
        "已通过本机协议发送一次性配对指令！请在浏览器弹出的确认框中点击「打开获客空间执行端」，3~5 秒后服务端将自动检测上线并更新状态。",
      );
      window.setTimeout(() => {
        onDone?.();
        void probeLocalSilent();
      }, 3000);
    } catch (err: any) {
      setPairMessage(`生成协议配对链接失败：${String(err?.message || err)}`);
    } finally {
      setPairingBusy(false);
    }
  };

  const submitQuickMcpToken = async () => {
    if (!mcpTokenInput.trim()) return;
    setTokenSaving(true);
    setVcatFeedback("");
    try {
      if (!localOnline) {
        const scheme = String(config?.protocol_scheme || "acq-vcat-agent");
        const deepLink = buildAgentProtocolUrl(
          "repair",
          {
            action: "update_mcp_token",
            mcp_token: mcpTokenInput.trim(),
            server: window.location.origin,
          },
          scheme,
        );
        window.location.href = deepLink;
        setMcpTokenInput("");
        setVcatFeedback(
          "已通过本机协议下发渠道推广器访问令牌！请在浏览器确认框中点击「打开」，约 3~5 秒后服务端将自动回显验证状态。",
        );
        window.setTimeout(() => {
          void probeLocalSilent();
        }, 3500);
        return;
      }
      let ticket = "";
      try {
        const tRes = (await post(
          "/ops/my-agent/local-ticket",
          localHealth?.node_id ? { node_id: localHealth.node_id } : {},
        )) as Row;
        ticket = String(tRes?.ticket || "");
      } catch {
        // ignore
      }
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
      if (body.diagnose) {
        setLocalHealth(body.diagnose);
      }
      await probeLocalSilent();
      void probeLocalAgentHealth(true);
      onDone?.();
      setVcatFeedback(
        body.diagnose?.mcp_ready
          ? "访问令牌已写入并验证通过，本机执行端与渠道推广器已全部就绪！"
          : `令牌已写入，但检测提示：${body.diagnose?.mcp_error || "请确认本机渠道推广器已登录会员账号并开启「MCP 接入」"}`,
      );
      ctx.notify("渠道推广器访问令牌已写入并立即生效");
    } catch (err: any) {
      setVcatFeedback(`写入令牌失败：${String(err?.message || err)}`);
    } finally {
      setTokenSaving(false);
    }
  };

  const triggerLaunchVcat = async () => {
    setVcatLaunching(true);
    setVcatFeedback("");
    try {
      if (!localOnline) {
        const scheme = String(config?.protocol_scheme || "acq-vcat-agent");
        const deepLink = buildAgentProtocolUrl(
          "repair",
          {
            action: "launch_vcat",
            server: window.location.origin,
          },
          scheme,
        );
        window.location.href = deepLink;
        setVcatFeedback(
          "已通过本机协议发送启动渠道推广器指令，请在浏览器确认框中点击「打开」，启动后系统会自动刷新状态。",
        );
        window.setTimeout(() => {
          void probeLocalSilent();
        }, 3000);
        return;
      }
      let ticket = "";
      try {
        const tRes = (await post(
          "/ops/my-agent/local-ticket",
          localHealth?.node_id ? { node_id: localHealth.node_id } : {},
        )) as Row;
        ticket = String(tRes?.ticket || "");
      } catch {
        // ignore
      }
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
      if (body.diagnose) {
        setLocalHealth(body.diagnose);
      }
      setVcatFeedback(
        body.ok
          ? (Array.isArray(body.actions_done) ? body.actions_done.join("；") : "已启动本机渠道推广器，正在等待就绪…")
          : String(body.error || "启动客户端未成功，请手动打开本机渠道推广器"),
      );
      window.setTimeout(() => {
        void probeLocalSilent();
      }, 2000);
    } catch (err: any) {
      setVcatFeedback(`启动渠道推广器失败：${String(err?.message || err)}`);
    } finally {
      setVcatLaunching(false);
    }
  };

  const osEntries: [string, Row][] = [
    ["macos_arm64", config?.supported_os?.macos_arm64 || { label: "macOS (Apple Silicon / M系列)" }],
    ["macos_x64", config?.supported_os?.macos_x64 || { label: "macOS (Intel x64)" }],
    ["windows_x64", config?.supported_os?.windows_x64 || { label: "Windows 10/11 (x64)" }],
  ];

  const installerMeta: Row | null = config?.installers?.[osKey] || null;
  const isMac = osKey === "macos_arm64" || osKey === "macos_x64";
  const detectedLabel =
    osEntries.find(([k]) => k === detectedOs)?.[1]?.label || "当前操作系统";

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

  return (
    <Modal title="部署 / 配对我的本机执行端" onClose={onClose}>
      <Notice>
        1:1 本机伴生模式：每位操作者只需在当前电脑安装 1 个轻量执行端（自动对接本机 127.0.0.1:3199 发布端并开启 127.0.0.1:18899 选片与诊断助手）。更换电脑重新配对时，旧电脑执行端会自动吊销。
      </Notice>

      <div className="deploy-tab-content" style={{ marginTop: 12, display: "grid", gap: 14 }}>
        <div className="field">
          <span>当前操作系统（已自动检测）</span>
          <div className="mode-switcher" role="group" aria-label="目标操作系统">
            {osEntries.map(([k, meta]) => {
              const isMatched = k === detectedOs;
              return (
                <button
                  key={k}
                  type="button"
                  className={"mode-pill" + (isMatched ? " active" : "")}
                  disabled={!isMatched}
                  aria-disabled={!isMatched}
                  title={
                    isMatched
                      ? `已自动检测当前电脑为 ${meta.label}`
                      : `当前电脑已检测为 ${detectedLabel}，不可选择其他系统`
                  }
                  onClick={() => handleOsChange(k)}
                >
                  {meta.label}
                </button>
              );
            })}
          </div>
          <small className="muted" style={{ marginTop: 4, display: "block" }}>
            已自动检测当前设备为「{detectedLabel}」，其他不匹配的系统选项已置灰不可选。
          </small>
        </div>

        {/* 图形化安装包 + 跳过拦截操作细节 + 网页自动下发配对 + 客户端连接 */}
        <div className="schema-preview" style={{ display: "grid", gap: 12 }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8 }}>
              <strong>
                <Sparkles size={14} /> 图形化安装包 + 网页自动配对（免命令行）
              </strong>
              <span className="badge good">零 Python 依赖 · 无黑框托盘常驻</span>
            </div>

            {/* Step 1: Download */}
            <div style={{ display: "grid", gap: 6 }}>
              <strong>第 1 步：下载图形化安装包</strong>
              <div className="button-row" style={{ flexWrap: "wrap" }}>
                {installerMeta?.available ? (
                  <a
                    className="button-link primary"
                    href={installerMeta.download_url}
                    download={installerMeta.filename || undefined}
                  >
                    <Download size={14} />
                    下载安装包（{installerMeta.filename}
                    {installerMeta.size_bytes ? ` · ${formatBytes(installerMeta.size_bytes)}` : ""}）
                  </a>
                ) : (
                  <span className="badge warn">
                    当前服务端尚未同步 {installerMeta?.filename || "该系统图形安装包"}，请联系管理员完成部署同步后再下载
                  </span>
                )}
              </div>
              {installerMeta?.sha256 && (
                <small className="muted">
                  版本 v{installerMeta.version || config?.latest_agent_version || "3.6.1"} · SHA-256: <code>{String(installerMeta.sha256).slice(0, 16)}…</code>
                </small>
              )}
            </div>

            {/* Step 2: OS-specific bypass security gate instructions */}
            {isMac ? (
              <MacInstallSecurityGuide
                filename={installerMeta?.filename}
                title="第 2 步：首次安装跳过系统安全拦截操作细节（macOS）"
              />
            ) : (
              <div
                style={{
                  border: "1px solid #f59e0b",
                  background: "#fffbeb",
                  borderRadius: 10,
                  padding: "10px 12px",
                  color: "#78350f",
                  display: "grid",
                  gap: 6,
                  fontSize: 13,
                }}
              >
                <strong style={{ display: "flex", alignItems: "center", gap: 6 }}>
                  <ShieldAlert size={15} />
                  第 2 步：首次安装跳过系统安全拦截操作细节（Windows）
                </strong>
                <ol style={{ margin: 0, paddingLeft: 20, display: "grid", gap: 4 }}>
                  <li>
                    <strong>浏览器下载拦截</strong>：若 Edge / Chrome 下载栏提示「通常不会下载… / 已阻止」，点击右侧 <code>···</code> → 选择
                    <strong>「保留」→「仍然保留」</strong>。
                  </li>
                  <li>
                    <strong>Windows SmartScreen 蓝屏提示</strong>：双击运行 <code>.exe</code> 若弹出
                    <strong>「Windows 已保护你的电脑」</strong>，先点击左侧链接 <strong>「更多信息（More info）」</strong>，再点击底部按钮
                    <strong>「仍要运行（Run anyway）」</strong>。
                  </li>
                  <li>
                    <strong>安全软件提示</strong>：若 360 / 火绒 / 电脑管家弹窗提醒，选择 <strong>「信任此程序 / 允许运行」</strong>（安装到当前用户目录，<strong>无需管理员权限</strong>）。
                  </li>
                </ol>
              </div>
            )}

            {/* Step 3: Single-path auto-detect & pair */}
            <div style={{ display: "grid", gap: 8 }}>
              <strong>第 3 步：自动连接并配对本机执行端</strong>
              {localOnline ? (
                pairedToCurrentServer ? (
                  <div
                    style={{
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                      flexWrap: "wrap",
                      gap: 8,
                      padding: "8px 12px",
                      borderRadius: 8,
                      border: "1px solid #86efac",
                      background: "#f0fdf4",
                      color: "#166534",
                      fontSize: 13,
                    }}
                  >
                    <span style={{ display: "flex", alignItems: "center", gap: 6 }}>
                      <CheckCircle2 size={15} color="#16a34a" />
                      已连接本机执行端「{localHealth?.node_name || "本机"}」（v{localHealth?.agent_version || "?"}）
                    </span>
                    <button
                      type="button"
                      disabled={pairingBusy}
                      onClick={triggerWebDirectPair}
                      style={{
                        background: "transparent",
                        border: "none",
                        color: "#15803d",
                        textDecoration: "underline",
                        padding: "2px 4px",
                        fontSize: 12,
                        cursor: "pointer",
                      }}
                    >
                      {pairingBusy ? "配对中…" : "重新配对"}
                    </button>
                  </div>
                ) : pairedToDifferentServer ? (
                  <div
                    style={{
                      display: "grid",
                      gap: 8,
                      padding: "10px 12px",
                      borderRadius: 8,
                      border: "1px solid #fcd34d",
                      background: "#fffbeb",
                      color: "#92400e",
                      fontSize: 13,
                    }}
                  >
                    <span style={{ display: "flex", alignItems: "center", gap: 6 }}>
                      <ShieldAlert size={15} color="#d97706" />
                      <strong>
                        本机执行端当前配对的是另一套服务（{localHealth?.server_url}），尚未配对到当前环境（{window.location.origin}）
                      </strong>
                    </span>
                    <span style={{ fontSize: 12 }}>
                      当前端口 {activeLocalPort} 已被另一套环境占用；如需保留原环境同时启动当前环境，或避免端口冲突，请修改服务端口并启动：
                    </span>
                    <div className="button-row" style={{ flexWrap: "wrap", alignItems: "center" }}>
                      <input
                        type="number"
                        min={1024}
                        max={65535}
                        value={customPortInput}
                        onChange={(e) => setCustomPortInput(e.target.value)}
                        aria-label="新服务端口"
                        style={{ width: 110 }}
                      />
                      <button
                        type="button"
                        className="primary"
                        disabled={pairingBusy}
                        onClick={async () => {
                          const nextPort = Number(customPortInput);
                          if (!Number.isInteger(nextPort) || nextPort < 1024 || nextPort > 65535) {
                            setPairMessage("请输入有效的服务端口（1024-65535）");
                            return;
                          }
                          setPairingBusy(true);
                          setPairMessage("");
                          try {
                            const sess = (await post("/ops/agent/launch-session", {
                              port: nextPort,
                              server_url: window.location.origin,
                              action: "change_port",
                            })) as Row;
                            rememberLocalAgentPort(nextPort, { server_url: window.location.origin });
                            setActiveLocalPort(nextPort);
                            window.location.href = String(sess.protocol_url || "");
                            setPairMessage(
                              `已尝试以新端口 ${nextPort} 唤起本机执行端，请在浏览器弹窗中点击「允许打开」，约 3~5 秒后自动检测连通。`,
                            );
                            window.setTimeout(() => {
                              void probeLocalSilent();
                              void probeLocalAgentHealth(true, nextPort);
                              onDone?.();
                            }, 3500);
                          } catch (err: any) {
                            setPairMessage(`切换端口唤起失败：${String(err?.message || err)}`);
                          } finally {
                            setPairingBusy(false);
                          }
                        }}
                      >
                        <ExternalLink size={13} />
                        改用端口 {customPortInput || "18900"} 启动当前环境
                      </button>
                      <button
                        type="button"
                        disabled={pairingBusy}
                        onClick={triggerProtocolPair}
                      >
                        唤起并重新配对
                      </button>
                    </div>
                  </div>
                ) : (
                  <div style={{ display: "grid", gap: 8 }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13 }}>
                      <CheckCircle2 size={15} color="#059669" />
                      <span>
                        {localHealth?.gateway_mode === "multi_profile" && (localHealth?.other_profiles_count || 0) > 0
                          ? `已检测到本机多环境执行端运行中（另有 ${localHealth.other_profiles_count} 个环境保持独立在线），点击下方按钮接入当前环境与账号（互不影响）`
                          : `已检测到本机执行端运行中（v${localHealth?.agent_version || "?"}），${pairingBusy ? "正在自动完成配对…" : "请点击下方按钮完成配对"}`}
                      </span>
                    </div>
                    <div className="button-row" style={{ flexWrap: "wrap" }}>
                      <button
                        type="button"
                        className="primary"
                        disabled={pairingBusy}
                        onClick={triggerWebDirectPair}
                      >
                        <Sparkles size={13} />
                        {pairingBusy ? "正在自动配对…" : "一键配对本机"}
                      </button>
                    </div>
                  </div>
                )
              ) : serverPairedNode ? (
                <div
                  style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    flexWrap: "wrap",
                    gap: 8,
                    padding: "8px 12px",
                    borderRadius: 8,
                    border: "1px solid #86efac",
                    background: "#f0fdf4",
                    color: "#166534",
                    fontSize: 13,
                  }}
                >
                  <span style={{ display: "flex", alignItems: "center", gap: 6 }}>
                    <CheckCircle2 size={15} color="#16a34a" />
                    已连接本机执行端「{serverPairedNode.name || "本机"}」（v{serverPairedNode.agent_version || "?"} · 服务端心跳模式）
                  </span>
                  <button
                    type="button"
                    disabled={pairingBusy}
                    onClick={triggerProtocolPair}
                    style={{
                      background: "transparent",
                      border: "none",
                      color: "#15803d",
                      textDecoration: "underline",
                      padding: "2px 4px",
                      fontSize: 12,
                      cursor: "pointer",
                    }}
                  >
                    {pairingBusy ? "配对中…" : "重新配对"}
                  </button>
                </div>
              ) : insecureHttp ? (
                <div
                  data-testid="deploy-server-relay-notice"
                  style={{
                    display: "grid",
                    gap: 10,
                    padding: "14px 16px",
                    borderRadius: 12,
                    border: "2px solid #2563eb",
                    borderLeft: "6px solid #1d4ed8",
                    background: "linear-gradient(135deg, #eff6ff 0%, #dbeafe 100%)",
                    boxShadow: "0 6px 18px rgba(37, 99, 235, 0.16)",
                    color: "#1e3a8a",
                    fontSize: 13,
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", flexWrap: "wrap", gap: 8 }}>
                    <strong style={{ fontSize: 14 }}>
                      安装完成后，请点击下方按钮确认连接并配对本机
                    </strong>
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
                      测试环境必点步骤
                    </span>
                  </div>
                  <div className="button-row" style={{ flexWrap: "wrap" }}>
                    <button
                      type="button"
                      className="primary"
                      disabled={pairingBusy}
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
                      {pairingBusy ? "正在唤起本机执行端…" : "安装完成后点此连接并配对本机"}
                    </button>
                  </div>
                  <small style={{ color: "#1d4ed8", lineHeight: 1.5 }}>
                    说明：仅当前<strong>非 HTTPS 测试地址</strong>因浏览器安全限制无法直连本机，需要点击此按钮（浏览器弹出提示时点「打开」即可）完成连接；
                    <strong>线上 HTTPS 环境会自动识别并配对，无需点击此按钮</strong>。
                  </small>
                </div>
              ) : (
                <div style={{ display: "grid", gap: 8 }}>
                  <span className="muted" style={{ fontSize: 13 }}>
                    正在每 2.5 秒自动监测本机执行端（完成上方安装后会自动连通并配对）…
                  </span>
                  <div className="button-row" style={{ flexWrap: "wrap" }}>
                    <button
                      type="button"
                      disabled={pairingBusy}
                      onClick={triggerProtocolPair}
                      title="仅当已安装执行端但浏览器拦截本机回环连接时使用"
                    >
                      <ExternalLink size={13} />
                      已安装但未自动连通？唤起本机执行端配对
                    </button>
                  </div>
                </div>
              )}

              {pairMessage && <Notice>{pairMessage}</Notice>}

              {/* Step 4: Single-path Xiaovmao detection -> download / launch -> guide & token */}
              {((localOnline && (pairedToCurrentServer || pairSucceeded)) || serverPairedNode) && (
                <VcatOnboardingCard
                  localHealth={localOnline ? localHealth : buildHealthFromServerNode(serverPairedNode)}
                  vcatDownloadUrl={config?.vcat_download_url || "https://baoteyun.com/vcat"}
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
        </div>

        <div className="deploy-keepalive-card">
          <strong>
            <ShieldCheck size={14} /> 本机常驻保活机制
          </strong>
          <ul>
            {(config?.keepalive_summary || []).map((item: string) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </div>
      </div>
    </Modal>
  );
}
