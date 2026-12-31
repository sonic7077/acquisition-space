import { trackButtonApiRequest } from "./utils/buttonFeedback";

export type Row = Record<string, any>;

export type LocalAgentHealthProbe = {
  reachable: boolean;
  paired: boolean;
  gateway_mode?: string | null;
  shell_version?: string | null;
  profile_id?: string | null;
  owner_user_id?: string | null;
  other_profiles_count?: number;
  node_id: string | null;
  node_name: string | null;
  hostname?: string | null;
  machine_id?: string | null;
  server_url?: string | null;
  mcp_ready: boolean;
  mcp_error: string | null;
  agent_version: string | null;
  os_platform?: string | null;
  arch?: string | null;
  supports_workbuddy_bridge?: boolean;
  supports_workbuddy_mcp?: boolean;
  supports_crm_scheduler?: boolean;
  local_port: number;
  probed_at: number;
};

export type RememberedLocalAgentHint = {
  installed: boolean;
  last_port: number;
  last_node_id?: string | null;
  last_node_name?: string | null;
  last_server_url?: string | null;
  last_seen_at: number;
};

const LOCAL_PROBE_STORAGE_KEY = "acq_last_local_probe_v1";
const LOCAL_HINT_STORAGE_KEY = "acq_local_agent_hint_v1";

function _userScopedKey(base: string, userId?: string | null): string {
  const uid = String(userId || "").trim();
  return uid ? `${base}:${uid}` : base;
}

export function normalizeOriginUrl(raw?: string | null): string {
  const s = String(raw || "").trim().replace(/\/+$/, "");
  if (!s) return "";
  try {
    return new URL(s).origin.toLowerCase();
  } catch {
    return s.toLowerCase();
  }
}

export function isDifferentServerOrigin(serverUrl?: string | null): boolean {
  if (typeof window === "undefined") return false;
  const target = normalizeOriginUrl(serverUrl);
  const current = normalizeOriginUrl(window.location.origin);
  return Boolean(target && current && target !== current);
}

export function getRememberedLocalAgentHint(userId?: string | null): RememberedLocalAgentHint | null {
  try {
    if (typeof localStorage === "undefined") return null;
    const raw =
      localStorage.getItem(_userScopedKey(LOCAL_HINT_STORAGE_KEY, userId)) ||
      (userId ? null : localStorage.getItem(LOCAL_HINT_STORAGE_KEY));
    if (!raw) return null;
    const parsed = JSON.parse(raw) as RememberedLocalAgentHint;
    if (parsed && parsed.installed) {
      const port = Number(parsed.last_port);
      return {
        installed: true,
        last_port: Number.isInteger(port) && port >= 1024 && port <= 65535 ? port : 18899,
        last_node_id: parsed.last_node_id || null,
        last_node_name: parsed.last_node_name || null,
        last_server_url: parsed.last_server_url || null,
        last_seen_at: Number(parsed.last_seen_at || 0),
      };
    }
  } catch {
    // ignore storage errors
  }
  return null;
}

export function rememberLocalAgentPort(
  port: number,
  extra?: {
    node_id?: string | null;
    node_name?: string | null;
    server_url?: string | null;
    user_id?: string | null;
  },
): void {
  const validPort = Number.isInteger(port) && port >= 1024 && port <= 65535 ? port : 18899;
  try {
    if (typeof localStorage === "undefined") return;
    const scopedUid = extra?.user_id || activeProbeUserId || undefined;
    const prev = getRememberedLocalAgentHint(scopedUid);
    const next: RememberedLocalAgentHint = {
      installed: true,
      last_port: validPort,
      last_node_id: extra?.node_id !== undefined ? extra.node_id : (prev?.last_node_id ?? null),
      last_node_name: extra?.node_name !== undefined ? extra.node_name : (prev?.last_node_name ?? null),
      last_server_url:
        extra?.server_url !== undefined
          ? extra.server_url
          : (prev?.last_server_url ?? (typeof window !== "undefined" ? window.location.origin : null)),
      last_seen_at: Date.now(),
    };
    localStorage.setItem(_userScopedKey(LOCAL_HINT_STORAGE_KEY, scopedUid), JSON.stringify(next));
  } catch {
    // ignore storage errors
  }
}

export function getCandidateLocalPorts(
  nodesInfo?: Row | null,
  currentUserId?: string,
  extraPort?: number | null,
): number[] {
  const result: number[] = [];
  const pushPort = (raw: unknown) => {
    const n = Number(raw);
    if (Number.isInteger(n) && n >= 1024 && n <= 65535 && !result.includes(n)) {
      result.push(n);
    }
  };
  if (extraPort) pushPort(extraPort);
  const hint = getRememberedLocalAgentHint(currentUserId);
  if (hint?.last_port) pushPort(hint.last_port);
  const allNodes: Row[] = Array.isArray(nodesInfo?.nodes) ? nodesInfo!.nodes : [];
  const activeNodes = allNodes.filter((n) => n.status !== "revoked");
  if (currentUserId) {
    for (const n of activeNodes) {
      if (n.owner_user_id === currentUserId) pushPort(n.local_port);
    }
  }
  for (const n of activeNodes) {
    pushPort(n.local_port);
  }
  pushPort(18899);
  return result.slice(0, 4);
}

function loadPersistedLocalProbe(userId?: string | null): LocalAgentHealthProbe | null {
  try {
    if (typeof sessionStorage === "undefined") return null;
    const raw = sessionStorage.getItem(_userScopedKey(LOCAL_PROBE_STORAGE_KEY, userId));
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

function savePersistedLocalProbe(probe: LocalAgentHealthProbe, userId?: string | null): void {
  try {
    if (typeof sessionStorage === "undefined") return;
    const key = _userScopedKey(LOCAL_PROBE_STORAGE_KEY, userId);
    if (probe.reachable && probe.paired && probe.node_id) {
      sessionStorage.setItem(key, JSON.stringify(probe));
    } else {
      sessionStorage.removeItem(key);
    }
  } catch {
    // ignore storage errors
  }
}

let activeProbeUserId: string | null = null;
let cachedLocalProbe: LocalAgentHealthProbe | null = loadPersistedLocalProbe();
let consecutiveProbeFailures = 0;
let inflightLocalProbe: Promise<LocalAgentHealthProbe> | null = null;
const localProbeListeners = new Set<(probe: LocalAgentHealthProbe) => void>();
const executorNodesListeners = new Set<(nodesInfo: Row) => void>();

export function subscribeExecutorNodesUpdated(listener: (nodesInfo: Row) => void): () => void {
  executorNodesListeners.add(listener);
  return () => {
    executorNodesListeners.delete(listener);
  };
}

export function notifyExecutorNodesUpdated(nodesInfo: Row): void {
  if (!nodesInfo || typeof nodesInfo !== "object") return;
  executorNodesListeners.forEach((fn) => {
    try {
      fn(nodesInfo);
    } catch {
      // ignore subscriber errors
    }
  });
}

export function getCachedLocalAgentProbe(): LocalAgentHealthProbe | null {
  return cachedLocalProbe;
}

export function getCachedLocalNodeId(): string | null {
  if (
    cachedLocalProbe?.reachable &&
    cachedLocalProbe.paired &&
    cachedLocalProbe.node_id &&
    !isDifferentServerOrigin(cachedLocalProbe.server_url)
  ) {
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

function notifyLocalProbe(probe: LocalAgentHealthProbe, userId?: string | null) {
  cachedLocalProbe = probe;
  savePersistedLocalProbe(probe, userId ?? activeProbeUserId);
  localProbeListeners.forEach((fn) => {
    try {
      fn(probe);
    } catch {
      // ignore subscriber errors
    }
  });
}

async function probeSingleLocalPort(port: number, userId?: string | null): Promise<LocalAgentHealthProbe | null> {
  const ctrl = new AbortController();
  const timer = window.setTimeout(() => ctrl.abort(), 2400);
  try {
    const cleanUid = String(userId || "").trim();
    const qs = cleanUid ? `?user_id=${encodeURIComponent(cleanUid)}` : "";
    const resp = await fetch(`http://127.0.0.1:${port}/health${qs}`, {
      signal: ctrl.signal,
    });
    if (!resp.ok) return null;
    const data = (await resp.json().catch(() => null)) as Row | null;
    if (!data || typeof data !== "object" || data.agent_online !== true) {
      return null;
    }
    const nodeId = typeof data.node_id === "string" && data.node_id.trim() ? data.node_id.trim() : null;
    const paired = Boolean(data.paired ?? Boolean(nodeId));
    const resolvedPort = Number(data.local_port || port);
    const serverUrl = typeof data.server_url === "string" && data.server_url.trim() ? data.server_url.trim() : null;
    return {
      reachable: true,
      paired,
      gateway_mode: typeof data.gateway_mode === "string" && data.gateway_mode.trim() ? data.gateway_mode.trim() : null,
      shell_version: typeof data.shell_version === "string" && data.shell_version.trim() ? data.shell_version.trim() : null,
      profile_id: typeof data.profile_id === "string" && data.profile_id.trim() ? data.profile_id.trim() : null,
      owner_user_id: typeof data.owner_user_id === "string" && data.owner_user_id.trim() ? data.owner_user_id.trim() : null,
      other_profiles_count: typeof data.other_profiles_count === "number" ? data.other_profiles_count : undefined,
      node_id: paired ? nodeId : null,
      node_name: typeof data.node_name === "string" && data.node_name.trim() ? data.node_name.trim() : null,
      hostname: typeof data.hostname === "string" && data.hostname.trim() ? data.hostname.trim() : null,
      machine_id: typeof data.machine_id === "string" && data.machine_id.trim() ? data.machine_id.trim() : null,
      server_url: serverUrl,
      mcp_ready: Boolean(data.mcp_ready ?? data.mcp_online ?? true),
      mcp_error: typeof data.mcp_error === "string" && data.mcp_error.trim() ? data.mcp_error.trim() : null,
      agent_version:
        typeof data.agent_version === "string" && data.agent_version.trim()
          ? data.agent_version.trim()
          : null,
      os_platform:
        typeof data.os_platform === "string" && data.os_platform.trim()
          ? data.os_platform.trim()
          : null,
      arch:
        typeof data.arch === "string" && data.arch.trim()
          ? data.arch.trim()
          : null,
      supports_workbuddy_bridge: Boolean(data.supports_workbuddy_bridge),
      supports_workbuddy_mcp: Boolean(data.supports_workbuddy_mcp),
      supports_crm_scheduler: Boolean(data.supports_crm_scheduler),
      local_port: resolvedPort,
      probed_at: Date.now(),
    };
  } catch {
    return null;
  } finally {
    window.clearTimeout(timer);
  }
}

export async function probeLocalAgentHealth(
  force = false,
  port?: number,
  candidatePorts?: number[],
  userId?: string | null,
): Promise<LocalAgentHealthProbe> {
  const cleanUid = String(userId ?? activeProbeUserId ?? "").trim() || null;
  const userChanged = cleanUid !== activeProbeUserId;
  if (userChanged) {
    activeProbeUserId = cleanUid;
    cachedLocalProbe = loadPersistedLocalProbe(cleanUid);
    inflightLocalProbe = null;
  }
  const effectiveForce = force || userChanged;
  const nowMs = Date.now();
  const ports: number[] = [];
  const addPort = (p?: number) => {
    if (p && Number.isInteger(p) && p >= 1024 && p <= 65535 && !ports.includes(p)) {
      ports.push(p);
    }
  };
  if (port) addPort(port);
  if (Array.isArray(candidatePorts)) {
    for (const p of candidatePorts) addPort(p);
  }
  const hint = getRememberedLocalAgentHint(cleanUid);
  if (hint?.last_port) addPort(hint.last_port);
  if (cachedLocalProbe?.local_port) addPort(cachedLocalProbe.local_port);
  addPort(18899);

  if (!effectiveForce && cachedLocalProbe && cachedLocalProbe.probed_at > 0 && nowMs - cachedLocalProbe.probed_at < 5000) {
    if (!port || cachedLocalProbe.local_port === port) {
      return cachedLocalProbe;
    }
  }
  if (!effectiveForce && inflightLocalProbe) {
    return inflightLocalProbe;
  }
  const runProbe = (async (): Promise<LocalAgentHealthProbe> => {
    let fallbackForeign: LocalAgentHealthProbe | null = null;
    try {
      for (const p of ports) {
        const hit = await probeSingleLocalPort(p, cleanUid);
        if (!hit) continue;
        const foreign = hit.paired && isDifferentServerOrigin(hit.server_url);
        if (!foreign) {
          consecutiveProbeFailures = 0;
          rememberLocalAgentPort(hit.local_port, {
            node_id: hit.node_id,
            node_name: hit.node_name,
            server_url: hit.server_url,
            user_id: cleanUid,
          });
          notifyLocalProbe(hit, cleanUid);
          return hit;
        }
        if (!fallbackForeign) {
          fallbackForeign = hit;
        }
      }
      if (fallbackForeign) {
        consecutiveProbeFailures = 0;
        notifyLocalProbe(fallbackForeign, cleanUid);
        return fallbackForeign;
      }
      consecutiveProbeFailures += 1;
      // Debounce single transient timeout/jitter when we already have a confirmed reachable local agent
      if (cachedLocalProbe?.reachable && !effectiveForce && consecutiveProbeFailures < 2) {
        return cachedLocalProbe;
      }
      const probe: LocalAgentHealthProbe = {
        reachable: false,
        paired: false,
        node_id: null,
        node_name: null,
        hostname: null,
        server_url: null,
        mcp_ready: false,
        mcp_error: null,
        agent_version: null,
        local_port: ports[0] || 18899,
        probed_at: Date.now(),
      };
      notifyLocalProbe(probe, cleanUid);
      return probe;
    } finally {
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

export const AUTH_REQUIRED_EVENT = "acq-auth-required";

let lastAuthVerifiedAt = 0;
let lastAuthRequiredDispatchedAt = 0;

export function markAuthVerified(): void {
  lastAuthVerifiedAt = Date.now();
}

export function getLastAuthVerifiedAt(): number {
  return lastAuthVerifiedAt;
}

function isLoginOrPublicApiPath(rawUrlOrPath: string): boolean {
  const clean = String(rawUrlOrPath || "").split("?")[0].trim();
  return (
    clean === "/auth/login" ||
    clean === "/api/auth/login" ||
    clean === "/health" ||
    clean === "/api/health"
  );
}

export function notifyAuthRequired(message?: string): void {
  lastAuthVerifiedAt = 0;
  if (typeof window === "undefined") return;
  const now = Date.now();
  if (now - lastAuthRequiredDispatchedAt < 300) return;
  lastAuthRequiredDispatchedAt = now;
  window.dispatchEvent(
    new CustomEvent(AUTH_REQUIRED_EVENT, {
      detail: { message: message || "登录状态已失效，请重新登录" },
    }),
  );
}

function installGlobalAuthFetchInterceptor(): void {
  if (typeof window === "undefined" || typeof window.fetch !== "function") return;
  const w = window as unknown as Record<string, any>;
  if (w.__acqAuthFetchPatched) return;
  w.__acqAuthFetchPatched = true;
  const nativeFetch = window.fetch.bind(window);
  window.fetch = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const resp = await nativeFetch(input, init);
    try {
      const rawUrl =
        typeof input === "string"
          ? input
          : input instanceof URL
            ? input.toString()
            : input.url;
      const parsed = new URL(rawUrl, window.location.origin);
      if (
        parsed.origin === window.location.origin &&
        parsed.pathname.startsWith("/api/") &&
        !isLoginOrPublicApiPath(parsed.pathname)
      ) {
        if (resp.status === 401) {
          notifyAuthRequired("登录状态已失效，请重新登录");
        } else if (resp.ok) {
          markAuthVerified();
        }
      }
    } catch {
      // ignore URL parsing errors for non-standard inputs
    }
    return resp;
  };
}

installGlobalAuthFetchInterceptor();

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

  const releaseButtonBusy = trackButtonApiRequest(path, method);
  let response: Response | null = null;
  let lastNetError: unknown = null;
  try {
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
    if (response.status === 402 && data?.detail && typeof data.detail === "object" && data.detail.code === "INSUFFICIENT_CREDITS") {
      if (typeof window !== "undefined") {
        window.dispatchEvent(new CustomEvent("acq-insufficient-credits", { detail: data.detail }));
      }
      throw new Error(String(data.detail.message || "积分不足，请联系管理员充值或重置"));
    }
    if (!response.ok) {
      const message =
        typeof data.detail === "string"
          ? data.detail
          : typeof data.detail?.message === "string"
            ? data.detail.message
            : [502, 503, 504].includes(response.status)
              ? `服务正在重启或暂时繁忙（HTTP ${response.status}），请等待 5–10 秒后重试`
              : response.status >= 500
                ? `服务端异常（HTTP ${response.status}），请稍后重试或查看后端日志`
                : "请检查输入字段或重新登录";
      if (response.status === 401 && !isLoginOrPublicApiPath(path)) {
        notifyAuthRequired(message === "请先登录" ? "登录状态已失效，请重新登录" : message);
      }
      const err = new Error(message) as Error & { code?: string; status?: number };
      if (data?.detail && typeof data.detail === "object" && typeof data.detail.code === "string") {
        err.code = data.detail.code;
      }
      err.status = response.status;
      throw err;
    }
    if (!isLoginOrPublicApiPath(path)) {
      markAuthVerified();
    }
    return data;
  } finally {
    if (
      typeof window !== "undefined" &&
      !isIdempotentGet &&
      !path.startsWith("/auth/") &&
      !path.startsWith("/credits/my/")
    ) {
      window.dispatchEvent(new Event("acq-credits-updated"));
    }
    releaseButtonBusy?.();
  }
}
export const post = (path: string, data: any) =>
  api(path, { method: "POST", body: JSON.stringify(data) });
export const put = (path: string, data: any) =>
  api(path, { method: "PUT", body: JSON.stringify(data) });
export const patch = (path: string, data: any) =>
  api(path, { method: "PATCH", body: JSON.stringify(data) });
export const del = (path: string) =>
  api(path, { method: "DELETE" });

function uploadAssetViaServer(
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
        markAuthVerified();
        resolve(request.response);
      } else {
        const detail = request.response?.detail;
        if (request.status === 401) {
          notifyAuthRequired(
            typeof detail === "string" && detail !== "请先登录" ? detail : "登录状态已失效，请重新登录",
          );
        }
        reject(new Error(typeof detail === "string" ? detail : "上传未确认，请重新检查文件或登录状态"));
      }
    };
    request.onerror = () => reject(new Error("上传连接中断，请检查网络后重试"));
    request.onabort = () => reject(new Error("上传已中断"));
    request.send(form);
  });
}

function putFileToPresignedUrl(
  uploadUrl: string,
  file: File,
  contentType: string,
  onProgress: (percent: number) => void,
): Promise<{ ok: boolean; corsOrNetworkBlocked?: boolean; status: number }> {
  return new Promise((resolve) => {
    const xhr = new XMLHttpRequest();
    xhr.open("PUT", uploadUrl);
    if (contentType) {
      xhr.setRequestHeader("Content-Type", contentType);
    }
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable && event.total > 0) {
        onProgress(Math.min(98, Math.floor((event.loaded * 100) / event.total)));
      }
    };
    xhr.onload = () => {
      resolve({ ok: xhr.status >= 200 && xhr.status < 300, status: xhr.status });
    };
    xhr.onerror = () => {
      resolve({ ok: false, corsOrNetworkBlocked: true, status: xhr.status || 0 });
    };
    xhr.onabort = () => {
      resolve({ ok: false, status: 0 });
    };
    xhr.send(file);
  });
}

export async function uploadAsset(
  form: FormData,
  onProgress: (percent: number) => void,
  onTransferred: () => void,
): Promise<Row> {
  const rawFile = form.get("file");
  const draftId = String(form.get("draft_id") || "").trim();
  if (typeof File !== "undefined" && rawFile instanceof File && rawFile.size > 0 && draftId) {
    const rawVer = form.get("draft_version");
    const mediaRole = form.get("media_role");
    const assetType = form.get("asset_type");
    const sortOrder = form.get("sort_order");
    let ticket: Row | null = null;
    try {
      ticket = await post("/assets/upload-url", {
        draft_id: draftId,
        draft_version: rawVer != null && String(rawVer).trim() !== "" ? Number(rawVer) : undefined,
        media_role: mediaRole ? String(mediaRole) : undefined,
        asset_type: assetType ? String(assetType) : undefined,
        filename: rawFile.name,
        bytes: rawFile.size,
      });
    } catch (err: any) {
      if (err?.status && [403, 409, 422].includes(Number(err.status))) {
        throw err;
      }
      ticket = null;
    }

    if (ticket?.direct_upload_enabled && ticket.upload_url && ticket.asset_id) {
      const putRes = await putFileToPresignedUrl(
        String(ticket.upload_url),
        rawFile,
        String(ticket.content_type || rawFile.type || "application/octet-stream"),
        onProgress,
      );
      if (putRes.ok) {
        onTransferred();
        return await post("/assets/complete", {
          draft_id: draftId,
          draft_version: rawVer != null && String(rawVer).trim() !== "" ? Number(rawVer) : undefined,
          asset_id: String(ticket.asset_id),
          filename: rawFile.name,
          bytes: rawFile.size,
          media_role: mediaRole ? String(mediaRole) : undefined,
          asset_type: assetType ? String(assetType) : undefined,
          sort_order: sortOrder != null && String(sortOrder).trim() !== "" ? Number(sortOrder) : undefined,
        });
      }
      // Automatically fall back to server relay if Bucket CORS isn't configured yet
      onProgress(0);
    }
  }
  return uploadAssetViaServer(form, onProgress, onTransferred);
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
  path:
    | "/local/pick-file"
    | "/local/inspect-path"
    | "/local/reveal"
    | "/local/pick-directory"
    | "/local/open-dir"
    | "/local/workbuddy/status"
    | "/local/workbuddy/install-skills"
    | "/local/workbuddy/reload-rules"
    | "/local/workbuddy/run-export"
    | "/local/workbuddy/register-mcp"
    | "/local/workbuddy/launch"
    | "/local/workbuddy/scheduler-status"
    | "/local/workbuddy/read-export-dir",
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

export type WechatDailySyncProgress = {
  percent: number;
  stage: string;
  message: string;
  current_customer?: string;
  current_index?: number;
  total_customers?: number;
  completed_customers?: number;
  days_processed?: number;
  elapsed_sec?: number;
  done?: boolean;
};

async function waitForWechatDailySyncJob(
  initial: Row,
  onProgress?: (p: WechatDailySyncProgress) => void,
): Promise<Row> {
  if (!initial?.async_job || !initial?.job_id) {
    onProgress?.({
      percent: 100,
      stage: "done",
      message: initial?.message || "同步已完成",
      total_customers: initial?.customers_synced ?? 0,
      completed_customers: initial?.customers_synced ?? 0,
      done: true,
    });
    return initial;
  }

  const jobId = String(initial.job_id);
  let shownPct = Math.max(5, Number(initial.percent || 8));
  onProgress?.({
    percent: shownPct,
    stage: "queued",
    message: String(initial.message || "正在准备分析客户聊天记录…"),
    total_customers: Number(initial.total_customers || 0),
    completed_customers: 0,
  });

  const startedMs = Date.now();
  while (Date.now() - startedMs < 15 * 60 * 1000) {
    await new Promise((r) => window.setTimeout(r, 450));
    const snap = await api<Row>(`/crm/wechat-sync/sync-progress/${encodeURIComponent(jobId)}`);
    if (snap?.status === "failed") {
      throw new Error(String(snap.error || snap.message || "同步分析失败"));
    }
    const srvPct = Number(snap?.percent || 0);
    const tgtPct = Number(snap?.target_percent || srvPct);
    if (snap?.status === "succeeded") {
      onProgress?.({
        percent: 100,
        stage: "done",
        message: String(snap.message || "同步与客户意图分析已全部完成（100%）"),
        current_customer: "",
        current_index: Number(snap.total_customers || 0),
        total_customers: Number(snap.total_customers || 0),
        completed_customers: Number(snap.total_customers || 0),
        days_processed: Number(snap.days_processed || 0),
        elapsed_sec: Number(snap.elapsed_sec || 0),
        done: true,
      });
      return snap.result || snap;
    }

    if (srvPct > shownPct) {
      shownPct = srvPct;
    } else if (shownPct < Math.min(96, tgtPct - 1)) {
      shownPct += 1;
    }

    onProgress?.({
      percent: Math.min(99, shownPct),
      stage: String(snap?.stage || "analyzing"),
      message: String(snap?.message || "正在分析客户想法与沟通意图…"),
      current_customer: String(snap?.current_customer || ""),
      current_index: Number(snap?.current_index || 0),
      total_customers: Number(snap?.total_customers || 0),
      completed_customers: Number(snap?.completed_customers || 0),
      days_processed: Number(snap?.days_processed || 0),
      elapsed_sec: Number(snap?.elapsed_sec || 0),
      done: false,
    });
  }
  throw new Error("同步分析超时，请稍后刷新查看已导入的客户跟进记录");
}

export async function syncLocalWechatFolderDaily(
  opts?: {
    dir_path?: string;
    since_date?: string;
    contact_filter?: string;
    required_tags?: string[];
    strict_tag_only?: boolean;
    include_groups?: boolean;
    force?: boolean;
  },
  onProgress?: (p: WechatDailySyncProgress) => void,
): Promise<Row> {
  onProgress?.({
    percent: 4,
    stage: "reading_folder",
    message: "正在扫描本地导出文件夹并读取客户聊天文件…",
  });

  const includeGroups = Boolean(opts?.include_groups);
  let targetDir = String(opts?.dir_path || "").trim();
  if (!targetDir) {
    const cfg = await api<Row>("/crm/wechat-sync/config").catch(() => null);
    targetDir = String(cfg?.local_export_dir || "").trim();
  }

  let virtualFiles: Row[] | undefined;
  const isLoopback =
    typeof window !== "undefined" &&
    ["127.0.0.1", "localhost", "::1"].includes(window.location.hostname.toLowerCase());
  const probe = isLoopback ? null : await probeLocalAgentHealth(false).catch(() => null);
  if (!isLoopback && probe?.reachable && probe.paired && probe.supports_workbuddy_bridge) {
    try {
      if (!targetDir) {
        const st = await callLocalAgent<Row>("/local/workbuddy/status", {});
        targetDir = String(st?.saved_archive_dir || st?.default_suggested_dir || "").trim();
      }
      if (targetDir) {
        const readRes = await callLocalAgent<Row>("/local/workbuddy/read-export-dir", {
          dir_path: targetDir,
          include_groups: includeGroups,
        });
        if (Array.isArray(readRes?.files) && readRes.files.length > 0) {
          virtualFiles = readRes.files;
          onProgress?.({
            percent: 8,
            stage: "uploading",
            message: `已读取本地 ${readRes.files.length} 个客户会话文件，正在提交 AI 分析…`,
          });
        }
      }
    } catch {
      // Fall back to direct backend local path scan (e.g. local 127.0.0.1:8787 or agent < v3.6.0)
    }
  }

  const startRes = await post("/crm/wechat-sync/sync-daily", {
    dir_path: targetDir,
    files: virtualFiles,
    since_date: opts?.since_date || "",
    contact_filter: opts?.contact_filter || "",
    required_tags: opts?.required_tags || [],
    strict_tag_only: opts?.strict_tag_only ?? true,
    include_groups: includeGroups,
    force: Boolean(opts?.force),
    async_job: true,
  });
  return waitForWechatDailySyncJob(startRes, onProgress);
}

export async function uploadWechatDailyFilesWithProgress(
  fd: FormData,
  onProgress?: (p: WechatDailySyncProgress) => void,
): Promise<Row> {
  onProgress?.({
    percent: 5,
    stage: "uploading",
    message: "正在上传所选聊天文件并解析日期分段…",
  });
  fd.set("include_groups", fd.get("include_groups") ? String(fd.get("include_groups")) : "false");
  fd.set("async_job", "true");
  const startRes = await api<Row>("/crm/wechat-sync/import-daily-files", { method: "POST", body: fd });
  return waitForWechatDailySyncJob(startRes, onProgress);
}

export async function pickLocalDirectoryForKbSync(opts?: {
  prompt?: string;
  initial_dir?: string;
  save_to_config?: boolean;
  config_key?: string;
}): Promise<{ cancelled: boolean; path: string; fallback_browser?: boolean }> {
  const prompt = opts?.prompt || "请选择客户本地资料所在文件夹";
  const initialDir = opts?.initial_dir || "";
  const isLoopback =
    typeof window !== "undefined" &&
    ["127.0.0.1", "localhost", "::1"].includes(window.location.hostname.toLowerCase());
  const probe = isLoopback ? null : await probeLocalAgentHealth(false).catch(() => null);
  if (!isLoopback && probe?.reachable && probe.paired && probe.supports_workbuddy_bridge) {
    try {
      const res = await callLocalAgent<Row>("/local/pick-directory", {
        prompt,
        initial_dir: initialDir,
      });
      return {
        cancelled: Boolean(res?.cancelled),
        path: String(res?.path || "").trim(),
      };
    } catch {
      return { cancelled: true, path: "", fallback_browser: true };
    }
  }
  if (isLoopback) {
    const res = await post("/crm/wechat-sync/local-host/pick-directory", {
      prompt,
      initial_dir: initialDir,
      save_to_config: opts?.save_to_config ?? true,
      config_key: opts?.config_key || "local_kb_sync_dir",
    });
    return {
      cancelled: Boolean(res?.cancelled),
      path: String(res?.path || "").trim(),
    };
  }
  return { cancelled: true, path: "", fallback_browser: true };
}

export async function syncLocalCustomerFilesToKb(opts: {
  dir_path?: string;
  customer_id?: string;
  browser_files?: FileList | File[] | null;
  dir_label?: string;
}): Promise<Row> {
  const filesArr = opts.browser_files ? Array.from(opts.browser_files) : [];
  if (filesArr.length > 0) {
    const fd = new FormData();
    for (const f of filesArr) {
      const rel = (f as any).webkitRelativePath || f.name;
      fd.append("files", f);
      fd.append("rel_paths", String(rel || f.name));
    }
    if (opts.customer_id) fd.append("customer_id", opts.customer_id);
    if (opts.dir_label) fd.append("dir_label", opts.dir_label);
    return api<Row>("/crm/customers/sync-local-files-upload", { method: "POST", body: fd });
  }
  return post("/crm/customers/sync-local-files", {
    dir_path: String(opts.dir_path || "").trim(),
    customer_id: String(opts.customer_id || "").trim(),
    dir_label: String(opts.dir_label || opts.dir_path || "").trim(),
  });
}
