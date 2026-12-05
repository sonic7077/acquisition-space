import { useEffect, useState, type FormEvent } from "react";
import { Download, Copy, Terminal, ShieldCheck, Activity } from "lucide-react";
import { api, post, type Row } from "../api";
import { Field, Modal, Notice } from "./ui";
import { type Ctx } from "../context";

function detectBrowserOs(): string {
  if (typeof navigator === "undefined") return "macos_arm64";
  const ua = `${navigator.userAgent} ${(navigator as any).platform || ""}`.toLowerCase();
  if (ua.includes("win")) return "windows_x64";
  if (ua.includes("linux")) return "linux_x64";
  if (ua.includes("mac")) {
    return ua.includes("intel") ? "macos_x64" : "macos_arm64";
  }
  return "macos_arm64";
}

type Props = {
  ctx: Ctx;
  onClose: () => void;
  onDone?: () => void;
};

export default function AgentDeployModal({ ctx, onClose, onDone }: Props) {
  const [config, setConfig] = useState<Row | null>(null);
  const [osKey, setOsKey] = useState<string>(() => detectBrowserOs());
  const [label, setLabel] = useState<string>(() => `${ctx.me?.name || ctx.me?.username || "我的"}本机执行端`);
  const [downloadUrl, setDownloadUrl] = useState<string>("");
  const [urlDirty, setUrlDirty] = useState<boolean>(false);
  const [plan, setPlan] = useState<Row | null>(null);
  const [busy, setBusy] = useState<boolean>(false);
  const [healthResult, setHealthResult] = useState<string>("");

  useEffect(() => {
    api<Row>("/ops/agent/deploy-config")
      .then((res) => {
        setConfig(res);
        const eff = res.effective_urls?.[osKey] || "";
        if (!urlDirty) setDownloadUrl(eff);
      })
      .catch(() => {});
  }, []);

  const handleOsChange = (nextOs: string) => {
    setOsKey(nextOs);
    setPlan(null);
    if (!urlDirty && config?.effective_urls?.[nextOs]) {
      setDownloadUrl(config.effective_urls[nextOs]);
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

  const copyText = async (text: string, msg: string) => {
    try {
      await navigator.clipboard.writeText(text);
      ctx.notify(msg);
    } catch {
      ctx.notify("请手动选中下方命令复制");
    }
  };

  const downloadScriptFile = () => {
    if (!plan?.script_content) return;
    const blob = new Blob([plan.script_content], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = plan.script_filename || "install-vcat-agent.sh";
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  };

  const probeLocalHealth = async () => {
    setHealthResult("正在探测本机 http://127.0.0.1:18899/health ...");
    const ctrl = new AbortController();
    const timer = window.setTimeout(() => ctrl.abort(), 1800);
    try {
      const resp = await fetch("http://127.0.0.1:18899/health", { signal: ctrl.signal });
      const data = await resp.json();
      setHealthResult(
        `本机执行端在线 · 名称=${data.node_name || "未命名"} · 端口=${data.local_port || 18899} · 本机发布端=${data.mcp_ready ? "就绪" : "未连接"}`,
      );
    } catch {
      setHealthResult("未检测到运行中的本机执行端（127.0.0.1:18899 无响应），请先运行下方安装命令。");
    } finally {
      window.clearTimeout(timer);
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

  return (
    <Modal title="部署 / 配对我的本机执行端" onClose={onClose}>
      <Notice>
        1:1 本机伴生模式：每位操作者只需在当前电脑部署 1 个轻量执行端（自动对接本机 127.0.0.1:3199 发布端并开启 127.0.0.1:18899 本机选片助手）。更换电脑重新配对时，旧电脑执行端会自动吊销。
      </Notice>

      <div className="deploy-tab-content" style={{ marginTop: 12 }}>
        <form onSubmit={generatePlan} className="settings-form">
          <div className="field">
            <span>目标操作系统</span>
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

          <div className="button-row">
            <button className="primary" disabled={busy}>
              <Terminal size={14} />
              生成一键安装与配对命令
            </button>
            <button type="button" onClick={probeLocalHealth}>
              <Activity size={14} />
              检测本机执行端 (18899)
            </button>
          </div>
        </form>

        {healthResult && (
          <p className="muted" style={{ marginTop: 10 }}>
            {healthResult}
          </p>
        )}

        {plan && (
          <div className="schema-preview deploy-plan-box" style={{ marginTop: 12 }}>
            <div className="button-row" style={{ marginBottom: 10 }}>
              <button type="button" className="primary" onClick={downloadScriptFile}>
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

        <div className="deploy-keepalive-card" style={{ marginTop: 12 }}>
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
