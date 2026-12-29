import { type Row } from "../api";

export function isInsecurePublicHttp(): boolean {
  if (typeof window === "undefined") return false;
  const { protocol, hostname } = window.location;
  if (protocol !== "http:") return false;
  return hostname !== "127.0.0.1" && hostname !== "localhost" && hostname !== "::1";
}

export function parseIsoTimestampMs(raw?: string | null): number {
  if (!raw) return 0;
  const ts = Date.parse(String(raw));
  return Number.isFinite(ts) ? ts : 0;
}

export function buildHealthFromServerNode(node: Row | null | undefined): Row | null {
  if (!node) return null;
  const caps = (node.capabilities && typeof node.capabilities === "object"
    ? node.capabilities
    : {}) as Row;
  const mcpReady = Boolean(node.mcp_ready || node.mcp_online || node.status === "online");
  const mcpError = String(node.mcp_error || caps.mcp_error || "").trim() || null;
  const mcpPortOpen =
    typeof node.mcp_port_open === "boolean"
      ? node.mcp_port_open
      : typeof caps.mcp_port_open === "boolean"
        ? caps.mcp_port_open
        : undefined;
  const mcpTokenConfigured =
    typeof node.mcp_token_configured === "boolean"
      ? node.mcp_token_configured
      : typeof caps.mcp_token_configured === "boolean"
        ? caps.mcp_token_configured
        : mcpReady;

  let vcat: Row | null =
    caps.vcat && typeof caps.vcat === "object" ? (caps.vcat as Row) : null;
  if (!vcat && !mcpReady && mcpError) {
    if (mcpError.includes("未安装")) {
      vcat = { status: "not_installed" };
    } else if (mcpError.includes("未启动")) {
      vcat = { status: "installed_not_running" };
    }
  }

  return {
    agent_online: Boolean(node.agent_online || node.status === "online" || node.status === "mcp_error"),
    paired: node.status !== "revoked",
    node_id: node.id,
    node_name: node.name,
    agent_version: node.agent_version || caps.agent_version || null,
    local_port: Number(node.local_port || caps.local_port || 18899),
    mcp_ready: mcpReady,
    mcp_error: mcpError,
    mcp_port_open: mcpPortOpen,
    mcp_token_configured: mcpTokenConfigured,
    mcp_tool_count: Number(caps.mcp_tool_count || caps.tool_count || 0),
    vcat,
  };
}

export function buildAgentProtocolUrl(
  action: "pair" | "repair",
  params: Record<string, string | undefined | null>,
  scheme = "acq-vcat-agent",
): string {
  const cleanScheme = String(scheme || "acq-vcat-agent").trim() || "acq-vcat-agent";
  const entries = Object.entries(params).filter(
    ([, val]) => val !== undefined && val !== null && String(val).trim() !== "",
  );
  const query = entries
    .map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(String(v).trim())}`)
    .join("&");
  return query ? `${cleanScheme}://${action}?${query}` : `${cleanScheme}://${action}`;
}
