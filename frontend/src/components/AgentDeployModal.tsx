import { useEffect, useRef, useState, type FormEvent } from "react";
import {
  Download,
  Copy,
  Terminal,
  ShieldCheck,
  Activity,
  ExternalLink,
  CheckCircle2,
  ShieldAlert,
  Trash2,
  Sparkles,
} from "lucide-react";
import { api, post, probeLocalAgentHealth, type Row } from "../api";
import { Field, Modal, Notice } from "./ui";
import VcatOnboardingCard from "./VcatOnboardingCard";
import { type Ctx } from "../context";

function detectBrowserOsSync(): string {
  if (typeof navigator === "undefined") return "macos_arm64";
  const ua = `${navigator.userAgent} ${(navigator as any).platform || ""}`.toLowerCase();
  if (ua.includes("win")) return "windows_x64";
  if (ua.includes("linux")) return "linux_x64";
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

function formatBytes(size?: number | null): string {
  if (!size || size <= 0) return "";
  const mb = size / (1024 * 1024);
  return mb >= 1 ? `${mb.toFixed(1)} MB` : `${Math.max(1, Math.round(size / 1024))} KB`;
}

type Props = {
  ctx: Ctx;
  onClose: () => void;
  onDone?: () => void;
};

export default function AgentDeployModal({ ctx, onClose, onDone }: Props) {
  const [config, setConfig] = useState<Row | null>(null);
  const [osKey, setOsKey] = useState<string>(() => detectBrowserOsSync());
  const [label, setLabel] = useState<string>(() => `${ctx.me?.name || ctx.me?.username || "我的"}本机执行端`);
  const [downloadUrl, setDownloadUrl] = useState<string>("");
  const [urlDirty, setUrlDirty] = useState<boolean>(false);
  const [plan, setPlan] = useState<Row | null>(null);
  const [busy, setBusy] = useState<boolean>(false);
  const [healthResult, setHealthResult] = useState<string>("");

  // Live local detection & one-click web pairing state
  const [localHealth, setLocalHealth] = useState<Row | null>(null);
  const [localOnline, setLocalOnline] = useState<boolean>(false);
  const [pairingBusy, setPairingBusy] = useState<boolean>(false);
  const [pairMessage, setPairMessage] = useState<string>("");
  const [pairSucceeded, setPairSucceeded] = useState<boolean>(false);
  const [mcpTokenInput, setMcpTokenInput] = useState<string>("");
  const [tokenSaving, setTokenSaving] = useState<boolean>(false);
  const [vcatLaunching, setVcatLaunching] = useState<boolean>(false);
  const [vcatFeedback, setVcatFeedback] = useState<string>("");
  const autoPairedRef = useRef<boolean>(false);

  // Legacy / standalone uninstall plan state
  const [uninstallPlan, setUninstallPlan] = useState<Row | null>(null);
  const [uninstallLoading, setUninstallLoading] = useState<boolean>(false);

  useEffect(() => {
    // Refine macOS CPU architecture asynchronously via User-Agent Client Hints when supported (Chromium)
    const navAny = navigator as any;
    if (typeof navigator !== "undefined" && navAny?.userAgentData?.getHighEntropyValues) {
      navAny.userAgentData
        .getHighEntropyValues(["platform", "architecture"])
        .then((hints: any) => {
          const plat = String(hints?.platform || "").toLowerCase();
          const arch = String(hints?.architecture || "").toLowerCase();
          if (plat.includes("mac")) {
            if (arch.includes("arm")) setOsKey("macos_arm64");
            else if (arch.includes("x86")) setOsKey("macos_x64");
          }
        })
        .catch(() => {});
    }
  }, []);

  useEffect(() => {
    api<Row>("/ops/agent/deploy-config")
      .then((res) => {
        setConfig(res);
        const eff = res.effective_urls?.[osKey] || "";
        if (!urlDirty) setDownloadUrl(eff);
      })
      .catch(() => {});
  }, []);

  const probeLocalSilent = async (): Promise<Row | null> => {
    const ctrl = new AbortController();
    const timer = window.setTimeout(() => ctrl.abort(), 1400);
    try {
      const resp = await fetch("http://127.0.0.1:18899/health", { signal: ctrl.signal });
      if (!resp.ok) throw new Error("not ok");
      const data = (await resp.json()) as Row;
      setLocalHealth(data);
      setLocalOnline(true);
      return data;
    } catch {
      setLocalOnline(false);
      setLocalHealth(null);
      return null;
    } finally {
      window.clearTimeout(timer);
    }
  };

  useEffect(() => {
    void probeLocalSilent();
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") {
        void probeLocalSilent();
      }
    }, 2500);
    return () => window.clearInterval(timer);
  }, []);

  const handleOsChange = (nextOs: string) => {
    setOsKey(nextOs);
    setPlan(null);
    setUninstallPlan(null);
    if (!urlDirty && config?.effective_urls?.[nextOs]) {
      setDownloadUrl(config.effective_urls[nextOs]);
    }
  };

  const triggerWebDirectPair = async () => {
    setPairingBusy(true);
    setPairMessage("");
    try {
      const pair = (await post("/ops/nodes/pair-code", {
        label: label.trim() || "本机执行端",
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
      const resp = await fetch("http://127.0.0.1:18899/local/pair", {
        method: "POST",
        headers,
        body: JSON.stringify({
          server_url: window.location.origin,
          pair_code: pair.pair_code,
          node_name: label.trim() || "本机执行端",
          mcp_token: mcpTokenInput.trim() || undefined,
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
      setPairMessage(
        body.health?.mcp_ready
          ? `配对成功！执行端「${body.node_name || label}」与渠道推广器已全部就绪。`
          : `配对成功！执行端「${body.node_name || label}」已在线，请按下方第 4 步完成渠道推广器连接。`,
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
    try {
      const pair = (await post("/ops/nodes/pair-code", {
        label: label.trim() || "本机执行端",
      })) as Row;
      const scheme = String(config?.protocol_scheme || "acq-vcat-agent");
      const deepLink =
        `${scheme}://pair?server=${encodeURIComponent(window.location.origin)}` +
        `&code=${encodeURIComponent(String(pair.pair_code || ""))}` +
        `&name=${encodeURIComponent(label.trim() || "本机执行端")}` +
        (mcpTokenInput.trim() ? `&mcp_token=${encodeURIComponent(mcpTokenInput.trim())}` : "");
      window.location.href = deepLink;
      setPairMessage(
        "已通过本机协议发送一次性配对指令！请在浏览器弹出的确认框中点击「打开获客空间执行端」，3~5 秒后列表将自动显示在线。",
      );
      window.setTimeout(() => {
        onDone?.();
        void probeLocalSilent();
      }, 3500);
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
      const resp = await fetch("http://127.0.0.1:18899/local/repair", {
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
      const resp = await fetch("http://127.0.0.1:18899/local/repair", {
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

  async function generatePlan(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    await ctx.run(async () => {
      const next = await post("/ops/agent/deploy-plan", {
        os_key: osKey,
        label: label.trim() || "本机执行端",
        download_url: downloadUrl.trim() || null,
        server_url: window.location.origin,
      });
      setPlan(next);
      onDone?.();
    }, "已生成本机执行端一键安装与配对方案");
    setBusy(false);
  }

  const loadUninstallPlan = async () => {
    setUninstallLoading(true);
    try {
      const res = (await post("/ops/agent/uninstall-plan", { os_key: osKey })) as Row;
      setUninstallPlan(res);
    } catch (err: any) {
      ctx.notify(String(err?.message || "生成卸载脚本失败"));
    } finally {
      setUninstallLoading(false);
    }
  };

  const copyText = async (text: string, msg: string) => {
    try {
      await navigator.clipboard.writeText(text);
      ctx.notify(msg);
    } catch {
      ctx.notify("请手动选中下方命令复制");
    }
  };

  const downloadScriptFile = (targetPlan: Row | null, fallbackName: string) => {
    if (!targetPlan?.script_content) return;
    const blob = new Blob([targetPlan.script_content], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = targetPlan.script_filename || fallbackName;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  };

  const probeLocalHealth = async () => {
    setHealthResult("正在探测本机 http://127.0.0.1:18899/health ...");
    const data = await probeLocalSilent();
    if (data) {
      setHealthResult(
        `本机执行端在线（v${data.agent_version || "?"}）· ${data.paired ? `已配对(${data.node_name || "未命名"})` : "等待网页配对"} · 端口=${data.local_port || 18899} · 本机发布端=${data.mcp_ready ? "就绪" : data.mcp_error || "未连接"}`,
      );
    } else {
      setHealthResult("未检测到运行中的本机执行端（127.0.0.1:18899 无响应），请先安装并启动执行端，或尝试使用本机协议一键配对。");
    }
  };

  const osEntries: [string, Row][] = Object.entries(
    config?.supported_os || {
      macos_arm64: { label: "macOS (Apple Silicon / M系列)" },
      macos_x64: { label: "macOS (Intel x64)" },
      windows_x64: { label: "Windows 10/11 (x64)" },
      linux_x64: { label: "Linux (x64)" },
    },
  );

  const installerMeta: Row | null = config?.installers?.[osKey] || null;
  const isMac = osKey === "macos_arm64" || osKey === "macos_x64";
  const isWin = osKey === "windows_x64";

  return (
    <Modal title="部署 / 配对我的本机执行端" onClose={onClose}>
      <Notice>
        1:1 本机伴生模式：每位操作者只需在当前电脑安装 1 个轻量执行端（自动对接本机 127.0.0.1:3199 发布端并开启 127.0.0.1:18899 选片与诊断助手）。更换电脑重新配对时，旧电脑执行端会自动吊销。
      </Notice>

      <div className="deploy-tab-content" style={{ marginTop: 12, display: "grid", gap: 14 }}>
        <div className="field">
          <span>选择目标操作系统</span>
          <div className="mode-switcher" role="group" aria-label="目标操作系统">
            {osEntries.map(([k, meta]) => (
              <button
                key={k}
                type="button"
                className={"mode-pill" + (osKey === k ? " active" : "")}
                onClick={() => handleOsChange(k)}
              >
                {meta.label}
              </button>
            ))}
          </div>
          {isMac && (
            <small className="muted" style={{ marginTop: 4, display: "block" }}>
              不确定芯片类型？点击左上角 🍎 →「关于本机」，芯片显示 Apple M1/M2/M3/M4 请选 Apple Silicon，显示 Intel 请选 Intel x64。
            </small>
          )}
        </div>

        <Field label="本机执行端名称">
          <input
            aria-label="部署节点名称"
            value={label}
            onChange={(e) => setLabel(e.target.value)}
            maxLength={60}
            required
          />
        </Field>

        {/* 方式一：推荐图形化安装包 + 跳过拦截操作细节 + 网页自动下发配对 */}
        {(isMac || isWin) && (
          <div className="schema-preview" style={{ display: "grid", gap: 12 }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8 }}>
              <strong>
                <Sparkles size={14} /> 推荐方式：固定图形化安装包 + 网页自动下发配对（免命令行）
              </strong>
              <span className="badge good">零 Python 依赖 · 无黑框托盘常驻</span>
            </div>

            {/* Step 1: Download */}
            <div style={{ display: "grid", gap: 6 }}>
              <strong>第 1 步：下载固定图形化安装包</strong>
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
                    当前服务端尚未上传 {installerMeta?.filename || "该系统图形安装包"}（可先用下方脚本模式，或联系管理员上传构建包）
                  </span>
                )}
              </div>
              {installerMeta?.sha256 && (
                <small className="muted">
                  版本 v{installerMeta.version || config?.latest_agent_version || "3.1.0"} · SHA-256: <code>{String(installerMeta.sha256).slice(0, 16)}…</code>
                </small>
              )}
            </div>

            {/* Step 2: OS-specific bypass security gate instructions */}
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
                第 2 步：首次安装跳过系统安全拦截操作细节（{isMac ? "macOS" : "Windows"}）
              </strong>
              {isMac ? (
                <ol style={{ margin: 0, paddingLeft: 20, display: "grid", gap: 4 }}>
                  <li>
                    双击下载的 <code>{installerMeta?.filename || "AcquisitionAgent-macOS.pkg"}</code>，若提示
                    <strong>「无法打开…，因为 Apple 无法检查其是否包含恶意软件 / 无法验证开发者」</strong>，请点击
                    <strong>「完成 / 好」</strong>（<strong>不要点“移到废纸篓”</strong>）。
                  </li>
                  <li>
                    点击屏幕左上角 <strong>🍎 苹果菜单 → 系统设置（System Settings）→ 隐私与安全性（Privacy &amp; Security）</strong>。
                  </li>
                  <li>
                    向下滚动到 <strong>「安全性」</strong> 区域，找到提示
                    <code>已阻止使用“{installerMeta?.filename || "AcquisitionAgent-macOS.pkg"}”</code>，点击右侧的
                    <strong>「仍要打开（Open Anyway）」</strong>。
                  </li>
                  <li>
                    输入开机密码（或验证触控 ID），在二次弹窗中点 <strong>「打开」</strong>，按向导点「继续 → 安装」完成即可（安装后自动常驻顶部菜单栏）。
                  </li>
                </ol>
              ) : (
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
              )}
              {isMac && (
                <small style={{ color: "#92400e" }}>
                  提示：macOS 13/14 也可在访达（Finder）中右键安装包 →「打开」快速放行；若弹出「已添加后台登录项」通知，保持允许即可实现开机自启。
                </small>
              )}
            </div>

            {/* Step 3: Single-path auto-detect & pair */}
            <div style={{ display: "grid", gap: 8 }}>
              <strong>第 3 步：自动连接并配对本机执行端</strong>
              {localOnline ? (
                localHealth?.paired ? (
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
                      已连接本机执行端「{localHealth.node_name || "本机"}」（v{localHealth.agent_version || "?"}）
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
                ) : (
                  <div style={{ display: "grid", gap: 8 }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13 }}>
                      <CheckCircle2 size={15} color="#059669" />
                      <span>
                        已检测到本机执行端运行中（v{localHealth?.agent_version || "?"}），
                        {pairingBusy ? "正在自动完成配对…" : "请点击下方按钮完成配对"}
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
              {localOnline && (localHealth?.paired || pairSucceeded) && (
                <VcatOnboardingCard
                  localHealth={localHealth}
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
        )}

        {/* 方式二：高级 / 命令行脚本兜底（兼容 Linux 及自定义镜像地址） */}
        <form onSubmit={generatePlan} className="settings-form schema-preview">
          <strong>命令行脚本安装（Linux / 排障兜底 / 自定义镜像）</strong>
          <Field label="安装包下载地址（默认从当前服务自动打包，一般无需修改）">
            <div className="deploy-url-row">
              <input
                aria-label="Agent下载URL"
                value={downloadUrl}
                onChange={(e) => {
                  setDownloadUrl(e.target.value);
                  setUrlDirty(true);
                }}
                placeholder={config?.default_urls?.[osKey] || ""}
              />
              <button
                type="button"
                onClick={() => {
                  setUrlDirty(false);
                  setDownloadUrl(config?.effective_urls?.[osKey] || config?.default_urls?.[osKey] || "");
                }}
              >
                恢复默认
              </button>
            </div>
          </Field>

          <div className="button-row" style={{ flexWrap: "wrap" }}>
            <button className="primary" disabled={busy}>
              <Terminal size={14} />
              生成一键安装与配对命令
            </button>
            <button type="button" onClick={probeLocalHealth}>
              <Activity size={14} />
              检测本机执行端 (18899)
            </button>
            <button type="button" disabled={uninstallLoading} onClick={loadUninstallPlan}>
              <Trash2 size={14} />
              {uninstallLoading ? "生成中…" : "清理本机旧版 / 获取卸载命令"}
            </button>
          </div>
        </form>

        {healthResult && (
          <p className="muted" style={{ margin: 0 }}>
            {healthResult}
          </p>
        )}

        {plan && (
          <div className="schema-preview deploy-plan-box">
            <div className="button-row" style={{ marginBottom: 10, flexWrap: "wrap" }}>
              <button type="button" className="primary" onClick={() => downloadScriptFile(plan, "install-vcat-agent.sh")}>
                <Download size={14} />
                下载安装脚本 ({plan.script_filename})
              </button>
              <button
                type="button"
                onClick={() => copyText(plan.one_line_command, "已复制终端一键安装配对命令")}
              >
                <Copy size={14} />
                复制终端单行命令
              </button>
              <a className="button-link" href={plan.package_url}>
                下载压缩包
              </a>
            </div>
            <p className="muted" style={{ marginBottom: 8 }}>
              一次性配对码 30 分钟内有效，运行后将自动完成安装、注册配对与开机常驻守护。
            </p>
            <pre>{plan.one_line_command}</pre>
          </div>
        )}

        {uninstallPlan && (
          <div className="schema-preview deploy-plan-box">
            <strong>本机全量一键卸载（兼容新版图形化与历史命令行安装）</strong>
            <p className="muted" style={{ margin: "6px 0 8px" }}>
              {uninstallPlan.message}
            </p>
            <div className="button-row" style={{ marginBottom: 8, flexWrap: "wrap" }}>
              <button
                type="button"
                className="primary"
                onClick={() => copyText(uninstallPlan.one_line_command, "已复制一行全量卸载命令")}
              >
                <Copy size={14} />
                复制一行卸载命令
              </button>
              <button
                type="button"
                onClick={() => downloadScriptFile(uninstallPlan, "uninstall-vcat-agent.sh")}
              >
                <Download size={14} />
                下载卸载脚本 ({uninstallPlan.script_filename})
              </button>
            </div>
            <pre>{uninstallPlan.one_line_command}</pre>
          </div>
        )}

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
