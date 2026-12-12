export type Row = Record<string, any>;

export type LocalAgentHealthProbe = {
  reachable: boolean;
  paired: boolean;
  node_id: string | null;
  node_name: string | null;
  hostname?: string | null;
  mcp_ready: boolean;
  mcp_error: string | null;
  agent_version: string | null;
  local_port: number;
  probed_at: number;
};

const LOCAL_PROBE_STORAGE_KEY = "acq_last_local_probe_v1";

function loadPersistedLocalProbe(): LocalAgentHealthProbe | null {
  try {
    if (typeof sessionStorage === "undefined") return null;
    const raw = sessionStorage.getItem(LOCAL_PROBE_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as LocalAgentHealthProbe;
    if (parsed && parsed.reachable && parsed.paired && parsed.node_id) {
      return { ...parsed, probed_at: 0 };
    }
  } catch {
    // ignore storage errors
  }
  return null;
}

function savePersistedLocalProbe(probe: LocalAgentHealthProbe): void {
  try {
    if (typeof sessionStorage === "undefined") return;
    if (probe.reachable && probe.paired && probe.node_id) {
      sessionStorage.setItem(LOCAL_PROBE_STORAGE_KEY, JSON.stringify(probe));
    } else {
      sessionStorage.removeItem(LOCAL_PROBE_STORAGE_KEY);
    }
  } catch {
    // ignore storage errors
  }
}

let cachedLocalProbe: LocalAgentHealthProbe | null = loadPersistedLocalProbe();
let consecutiveProbeFailures = 0;
let inflightLocalProbe: Promise<LocalAgentHealthProbe> | null = null;
const localProbeListeners = new Set<(probe: LocalAgentHealthProbe) => void>();

export function getCachedLocalAgentProbe(): LocalAgentHealthProbe | null {
  return cachedLocalProbe;
}

export function getCachedLocalNodeId(): string | null {
  if (cachedLocalProbe?.reachable && cachedLocalProbe.paired && cachedLocalProbe.node_id) {
    return cachedLocalProbe.node_id;
  }
  return null;
}

export function subscribeLocalAgentProbe(
  listener: (probe: LocalAgentHealthProbe) => void,
): () => void {
  localProbeListeners.add(listener);
  return () => {
    localProbeListeners.delete(listener);
  };
}

function notifyLocalProbe(probe: LocalAgentHealthProbe) {
  cachedLocalProbe = probe;
  savePersistedLocalProbe(probe);
  localProbeListeners.forEach((fn) => {
    try {
      fn(probe);
    } catch {
      // ignore subscriber errors
    }
  });
}

export async function probeLocalAgentHealth(
  force = false,
  port = 18899,
): Promise<LocalAgentHealthProbe> {
  const nowMs = Date.now();
  if (!force && cachedLocalProbe && cachedLocalProbe.probed_at > 0 && nowMs - cachedLocalProbe.probed_at < 5000) {
    return cachedLocalProbe;
  }
  if (!force && inflightLocalProbe) {
    return inflightLocalProbe;
  }
  const runProbe = (async (): Promise<LocalAgentHealthProbe> => {
    const ctrl = new AbortController();
    const timer = window.setTimeout(() => ctrl.abort(), 3000);
    try {
      const resp = await fetch(`http://127.0.0.1:${port}/health`, {
        signal: ctrl.signal,
      });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = (await resp.json().catch(() => ({}))) as Row;
      const nodeId = typeof data.node_id === "string" && data.node_id.trim() ? data.node_id.trim() : null;
      const paired = Boolean(data.paired ?? Boolean(nodeId));
      consecutiveProbeFailures = 0;
      const probe: LocalAgentHealthProbe = {
        reachable: true,
        paired,
        node_id: paired ? nodeId : null,
        node_name: typeof data.node_name === "string" && data.node_name.trim() ? data.node_name.trim() : null,
        hostname: typeof data.hostname === "string" && data.hostname.trim() ? data.hostname.trim() : null,
        mcp_ready: Boolean(data.mcp_ready ?? data.mcp_online ?? true),
        mcp_error: typeof data.mcp_error === "string" && data.mcp_error.trim() ? data.mcp_error.trim() : null,
        agent_version:
          typeof data.agent_version === "string" && data.agent_version.trim()
            ? data.agent_version.trim()
            : null,
        local_port: Number(data.local_port || port),
        probed_at: Date.now(),
      };
      notifyLocalProbe(probe);
      return probe;
    } catch {
      consecutiveProbeFailures += 1;
      // Debounce single transient timeout/jitter when we already have a confirmed reachable local agent
      if (cachedLocalProbe?.reachable && consecutiveProbeFailures < 2) {
        return cachedLocalProbe;
      }
      const probe: LocalAgentHealthProbe = {
        reachable: false,
        paired: false,
        node_id: null,
        node_name: null,
        hostname: null,
        mcp_ready: false,
        mcp_error: null,
        agent_version: null,
        local_port: port,
        probed_at: Date.now(),
      };
      notifyLocalProbe(probe);
      return probe;
    } finally {
      window.clearTimeout(timer);
      inflightLocalProbe = null;
    }
  })();
  inflightLocalProbe = runProbe;
  return runProbe;
}

export type ApiRequestInit = RequestInit & {
  /** Override automatic retry count for transient 502/503/504/network errors on idempotent GET requests. */
  retries?: number;
};

const RETRYABLE_GATEWAY_STATUSES = new Set([502, 503, 504]);

function waitWithSignal(ms: number, signal?: AbortSignal | null): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException("Aborted", "AbortError"));
      return;
    }
    const timer = window.setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      window.clearTimeout(timer);
      reject(new DOMException("Aborted", "AbortError"));
    };
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

export async function api<T = any>(
  path: string,
  options: ApiRequestInit = {},
): Promise<T> {
  const { retries, ...fetchOptions } = options;
  const method = String(fetchOptions.method || "GET").toUpperCase();
  const isIdempotentGet = method === "GET" || method === "HEAD";
  const maxRetries = isIdempotentGet ? Math.max(0, retries ?? 2) : 0;

  const headers: Record<string, string> =
    fetchOptions.body instanceof FormData
      ? {}
      : { "Content-Type": "application/json" };
  const localNodeId = getCachedLocalNodeId();
  if (localNodeId) {
    headers["X-Local-Node-Id"] = localNodeId;
  }

  let response: Response | null = null;
  let lastNetError: unknown = null;
  for (let attempt = 0; attempt <= maxRetries; attempt++) {
    try {
      response = await fetch("/api" + path, {
        ...fetchOptions,
        headers: { ...headers, ...fetchOptions.headers },
        credentials: "same-origin",
      });
      if (RETRYABLE_GATEWAY_STATUSES.has(response.status) && attempt < maxRetries) {
        await waitWithSignal(attempt === 0 ? 700 : 1600, fetchOptions.signal);
        continue;
      }
      lastNetError = null;
      break;
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") {
        throw err;
      }
      lastNetError = err;
      if (attempt < maxRetries) {
        await waitWithSignal(attempt === 0 ? 700 : 1600, fetchOptions.signal);
        continue;
      }
      throw new Error("网络连接异常或服务正在重启，请稍后重试");
    }
  }
  if (!response) {
    throw lastNetError instanceof Error
      ? lastNetError
      : new Error("网络连接异常或服务正在重启，请稍后重试");
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok)
    throw new Error(
      typeof data.detail === "string"
        ? data.detail
        : [502, 503, 504].includes(response.status)
          ? `服务正在重启或暂时繁忙（HTTP ${response.status}），请等待 5–10 秒后重试`
          : response.status >= 500
            ? `服务端异常（HTTP ${response.status}），请稍后重试或查看后端日志`
            : "请检查输入字段或重新登录",
    );
  return data;
}
export const post = (path: string, data: any) =>
  api(path, { method: "POST", body: JSON.stringify(data) });
export const patch = (path: string, data: any) =>
  api(path, { method: "PATCH", body: JSON.stringify(data) });

export function uploadAsset(
  form: FormData,
  onProgress: (percent: number) => void,
  onTransferred: () => void,
): Promise<Row> {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open("POST", "/api/assets");
    request.responseType = "json";
    const localNodeId = getCachedLocalNodeId();
    if (localNodeId) {
      request.setRequestHeader("X-Local-Node-Id", localNodeId);
    }
    request.upload.onprogress = (event) => {
      if (event.lengthComputable && event.total > 0) {
        onProgress(Math.min(99, Math.floor((event.loaded * 100) / event.total)));
      }
    };
    request.upload.onload = onTransferred;
    request.onload = () => {
      if (request.status >= 200 && request.status < 300 && request.response?.id) {
        resolve(request.response);
      } else {
        const detail = request.response?.detail;
        reject(new Error(typeof detail === "string" ? detail : "上传未确认，请重新检查文件或登录状态"));
      }
    };
    request.onerror = () => reject(new Error("上传连接中断，请检查网络后重试"));
    request.onabort = () => reject(new Error("上传已中断"));
    request.send(form);
  });
}

export function saveText(name: string, text: string) {
  const url = URL.createObjectURL(
    new Blob([text], { type: "text/plain;charset=utf-8" }),
  );
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  URL.revokeObjectURL(url);
}

export type LocalAgentTicket = {
  ticket: string;
  node_id: string;
  node_name: string;
  local_port: number;
  expires_at: string;
};

export async function issueLocalAgentTicket(
  nodeId?: string | null,
): Promise<LocalAgentTicket> {
  const targetNodeId = nodeId ?? getCachedLocalNodeId();
  return await post(
    "/ops/my-agent/local-ticket",
    targetNodeId ? { node_id: targetNodeId } : {},
  );
}

export async function callLocalAgent<T = Row>(
  path: "/local/pick-file" | "/local/inspect-path" | "/local/reveal",
  body: Record<string, any>,
  existingTicket?: LocalAgentTicket,
): Promise<T> {
  let targetNodeId = existingTicket?.node_id || getCachedLocalNodeId();
  if (!existingTicket && !targetNodeId) {
    const probed = await probeLocalAgentHealth(true);
    if (probed.reachable && probed.paired && probed.node_id) {
      targetNodeId = probed.node_id;
    }
  }
  const tk = existingTicket || (await issueLocalAgentTicket(targetNodeId));
  const port = Number(tk.local_port || 18899);
  const url = `http://127.0.0.1:${port}${path}`;
  let resp: Response;
  try {
    resp = await fetch(url, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Local-Ticket": tk.ticket,
      },
      body: JSON.stringify(body),
    });
  } catch {
    throw new Error(
      `无法连接本机执行端（127.0.0.1:${port}）。请确认当前电脑已部署并启动本机执行端；若浏览器拦截了本地请求，请允许访问本地网络或使用下方「粘贴本机绝对路径」方式。`,
    );
  }
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(
      typeof data.detail === "string"
        ? data.detail
        : `本机执行端返回错误（HTTP ${resp.status}）`,
    );
  }
  return data as T;
}
