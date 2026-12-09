import { useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Download,
  KeyRound,
  Play,
  ZoomIn,
  X,
} from "lucide-react";
import { type Row } from "../api";
import { Notice } from "./ui";
import vcatGuideImg from "../assets/vcat-mcp-token-guide.png";

export type VcatOnboardingStatus =
  | "ready"
  | "not_installed"
  | "installed_not_running"
  | "running_mcp_disabled"
  | "need_token";

type Props = {
  localHealth: Row | null;
  vcatDownloadUrl?: string;
  launching?: boolean;
  onLaunchVcat?: () => void;
  tokenInput: string;
  onTokenInputChange: (val: string) => void;
  tokenSaving?: boolean;
  onSaveToken: () => void;
  feedback?: string;
  stepTitle?: string;
  disabled?: boolean;
};

export function resolveVcatStatus(localHealth: Row | null): VcatOnboardingStatus {
  const vcat = (localHealth?.vcat || null) as Row | null;
  if (localHealth?.mcp_ready || vcat?.status === "ready") return "ready";
  const raw = String(vcat?.status || "");
  if (
    raw === "not_installed" ||
    raw === "installed_not_running" ||
    raw === "running_mcp_disabled" ||
    raw === "need_token"
  ) {
    return raw;
  }
  // Fallback for legacy v3.1.0 agent that does not expose `vcat` object yet
  if (localHealth && localHealth.mcp_port_open === false) {
    return "running_mcp_disabled";
  }
  return "need_token";
}

export default function VcatOnboardingCard({
  localHealth,
  vcatDownloadUrl = "https://baoteyun.com/vcat",
  launching = false,
  onLaunchVcat,
  tokenInput,
  onTokenInputChange,
  tokenSaving = false,
  onSaveToken,
  feedback = "",
  stepTitle = "第 4 步：连接本机渠道推广器（获取访问令牌）",
  disabled = false,
}: Props) {
  const [zoomOpen, setZoomOpen] = useState(false);

  const status = resolveVcatStatus(localHealth);
  const vcat = (localHealth?.vcat || {}) as Row;
  const missingLabels: string[] = Array.isArray(vcat.missing_write_module_labels)
    ? vcat.missing_write_module_labels.map(String)
    : [];
  const effectiveDownloadUrl = (vcatDownloadUrl || "https://baoteyun.com/vcat").trim();

  return (
    <div
      style={{
        display: "grid",
        gap: 10,
        borderTop: "1px solid #e2e8f0",
        paddingTop: 12,
        marginTop: 4,
      }}
    >
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 8 }}>
        <strong>{stepTitle}</strong>
        {status === "ready" ? (
          <span className="badge good">已连接就绪</span>
        ) : status === "not_installed" ? (
          <span className="badge warn">未安装渠道推广器</span>
        ) : status === "installed_not_running" ? (
          <span className="badge warn">已安装 · 未启动</span>
        ) : status === "running_mcp_disabled" ? (
          <span className="badge warn">已启动 · 待开启 MCP</span>
        ) : (
          <span className="badge warn">待填写访问令牌</span>
        )}
      </div>

      {status === "ready" && (
        <div
          style={{
            display: "grid",
            gap: 6,
            padding: "10px 12px",
            borderRadius: 10,
            border: "1px solid #86efac",
            background: "#f0fdf4",
            color: "#166534",
            fontSize: 13,
          }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <CheckCircle2 size={16} color="#16a34a" />
            <span>
              本机执行端与渠道推广器已全部就绪
              {localHealth?.mcp_tool_count ? `（已联通 ${localHealth.mcp_tool_count} 项能力）` : ""}，可以直接在获客空间使用发布、同步与选片功能！
            </span>
          </div>
          {missingLabels.length > 0 && (
            <div style={{ display: "flex", alignItems: "center", gap: 6, color: "#92400e", fontSize: 12 }}>
              <AlertTriangle size={14} color="#d97706" />
              <span>
                提醒：检测到渠道推广器「MCP 接入」页尚未勾选以下写权限：{missingLabels.join("、")}，建议顺手勾选以免影响发布或同步。
              </span>
            </div>
          )}
        </div>
      )}

      {status === "not_installed" && (
        <div
          style={{
            display: "grid",
            gap: 10,
            padding: "12px 14px",
            borderRadius: 10,
            border: "1px solid #fcd34d",
            background: "#fffbeb",
            color: "#78350f",
            fontSize: 13,
          }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <AlertTriangle size={16} color="#d97706" />
            <strong>未在本机检测到渠道推广器客户端</strong>
          </div>
          <p style={{ margin: 0 }}>
            请先前往官网下载并安装桌面客户端、登录会员账号。安装完成后无需刷新，本页面每 2.5 秒会自动检测并进入下一步。
          </p>
          <div className="button-row" style={{ flexWrap: "wrap" }}>
            <a
              className="button-link primary"
              href={effectiveDownloadUrl}
              target="_blank"
              rel="noopener noreferrer"
            >
              <Download size={14} />
              前往官网下载客户端
            </a>
          </div>
          <small style={{ color: "#92400e" }}>官网地址：{effectiveDownloadUrl}</small>
        </div>
      )}

      {status === "installed_not_running" && (
        <div
          style={{
            display: "grid",
            gap: 10,
            padding: "12px 14px",
            borderRadius: 10,
            border: "1px solid #fcd34d",
            background: "#fffbeb",
            color: "#78350f",
            fontSize: 13,
          }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <AlertTriangle size={16} color="#d97706" />
            <strong>已检测到本机已安装渠道推广器，但当前尚未启动</strong>
          </div>
          <p style={{ margin: 0 }}>
            点击下方按钮即可直接启动渠道推广器；启动并登录会员账号后，本页面会自动检测并引导获取访问令牌。
          </p>
          <div className="button-row" style={{ flexWrap: "wrap" }}>
            <button
              type="button"
              className="primary"
              disabled={disabled || launching || !onLaunchVcat}
              onClick={onLaunchVcat}
            >
              <Play size={14} />
              {launching ? "正在启动客户端…" : "一键启动渠道推广器"}
            </button>
          </div>
        </div>
      )}

      {(status === "running_mcp_disabled" || status === "need_token") && (
        <div
          style={{
            display: "grid",
            gap: 10,
            padding: "12px 14px",
            borderRadius: 10,
            border: "1px solid #cbd5e1",
            background: "#f8fafc",
            fontSize: 13,
          }}
        >
          <div style={{ display: "flex", alignItems: "flex-start", gap: 8, color: status === "running_mcp_disabled" ? "#92400e" : "#1e3a8a" }}>
            <AlertTriangle
              size={16}
              color={status === "running_mcp_disabled" ? "#d97706" : "#2563eb"}
              style={{ flexShrink: 0, marginTop: 2 }}
            />
            <span>
              {status === "running_mcp_disabled"
                ? "检测到渠道推广器已启动，但尚未开启「MCP 接入」服务。请先按图示开启 MCP 开关并复制访问令牌："
                : localHealth?.mcp_token_configured
                  ? `${localHealth?.mcp_error || "当前访问令牌校验未通过"}，请按图示重新复制访问令牌并写入：`
                  : "渠道推广器 MCP 服务已运行！只需按图示复制访问令牌粘贴到下方，即可永久生效（以后无需再填）："}
            </span>
          </div>

          <ol style={{ margin: 0, paddingLeft: 20, display: "grid", gap: 4, color: "#334155" }}>
            <li>
              在渠道推广器客户端登录会员账号后，点击顶部右上角 <strong>「设置」</strong>；
            </li>
            <li>
              在左侧菜单点击 <strong>「MCP 接入」</strong>；
            </li>
            <li>
              打开 <strong>「启用 MCP」</strong> 开关（确认显示绿色 <strong>运行中</strong>）；
            </li>
            <li>
              点击访问令牌右侧的 <strong>「复制令牌」</strong>，粘贴到下方输入框并点击 <strong>「一键写入并验证」</strong>。
            </li>
          </ol>

          <div style={{ position: "relative" }}>
            <img
              src={vcatGuideImg}
              alt="获取 MCP 访问令牌操作图示：右上角设置 → 左侧 MCP 接入 → 启用 MCP → 复制令牌"
              onClick={() => setZoomOpen(true)}
              style={{
                width: "100%",
                display: "block",
                borderRadius: 8,
                border: "1px solid #cbd5e1",
                cursor: "zoom-in",
                background: "#ffffff",
              }}
            />
            <button
              type="button"
              onClick={() => setZoomOpen(true)}
              style={{
                position: "absolute",
                right: 8,
                bottom: 8,
                padding: "4px 8px",
                fontSize: 12,
                background: "rgba(15, 23, 42, 0.78)",
                color: "#ffffff",
                border: "none",
                borderRadius: 6,
                display: "inline-flex",
                alignItems: "center",
                gap: 4,
                cursor: "pointer",
              }}
            >
              <ZoomIn size={12} /> 点击放大看清步骤
            </button>
          </div>

          <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
            <input
              type="password"
              aria-label="快捷写入发布端令牌"
              value={tokenInput}
              onChange={(e) => onTokenInputChange(e.target.value)}
              placeholder="粘贴从渠道推广器复制的访问令牌（vcat_mcp_...）"
              style={{ flex: 1 }}
            />
            <button
              type="button"
              className="primary"
              disabled={disabled || tokenSaving || !tokenInput.trim()}
              onClick={onSaveToken}
            >
              <KeyRound size={13} /> {tokenSaving ? "验证写入中…" : "一键写入并验证"}
            </button>
          </div>

          {missingLabels.length > 0 && (
            <small style={{ color: "#92400e" }}>
              提示：在「MCP 接入」页面向下滚动，请确认已勾选：{missingLabels.join("、")}。
            </small>
          )}
        </div>
      )}

      {feedback && <Notice>{feedback}</Notice>}

      {zoomOpen && (
        <div
          role="dialog"
          aria-label="渠道推广器操作步骤大图"
          onClick={() => setZoomOpen(false)}
          style={{
            position: "fixed",
            inset: 0,
            zIndex: 9999,
            background: "rgba(15, 23, 42, 0.75)",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            padding: 20,
          }}
        >
          <div
            onClick={(e) => e.stopPropagation()}
            style={{
              position: "relative",
              maxWidth: "95vw",
              maxHeight: "90vh",
              background: "#ffffff",
              borderRadius: 12,
              padding: 12,
              boxShadow: "0 20px 50px rgba(0,0,0,0.35)",
            }}
          >
            <button
              type="button"
              aria-label="关闭大图"
              onClick={() => setZoomOpen(false)}
              style={{
                position: "absolute",
                top: -12,
                right: -12,
                width: 30,
                height: 30,
                borderRadius: "50%",
                border: "none",
                background: "#0f172a",
                color: "#ffffff",
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
                cursor: "pointer",
              }}
            >
              <X size={16} />
            </button>
            <img
              src={vcatGuideImg}
              alt="获取 MCP 访问令牌大图"
              style={{ maxWidth: "90vw", maxHeight: "82vh", display: "block", borderRadius: 8 }}
            />
          </div>
        </div>
      )}
    </div>
  );
}
