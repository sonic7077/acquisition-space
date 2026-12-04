export type Row = Record<string, any>;
export async function api<T = any>(
  path: string,
  options: RequestInit = {},
): Promise<T> {
  const headers: Record<string, string> =
    options.body instanceof FormData
      ? {}
      : { "Content-Type": "application/json" };
  const response = await fetch("/api" + path, {
    ...options,
    headers: { ...headers, ...options.headers },
    credentials: "same-origin",
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok)
    throw new Error(
      typeof data.detail === "string"
        ? data.detail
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
    request.upload.onprogress = (event) => {
      if (event.lengthComputable && event.total > 0) {
        onProgress(Math.min(99, Math.floor(event.loaded * 100 / event.total)));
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

// ---------- Agent Direct Media Upload & Smart Route Selection ----------

export type AgentEndpoint = {
  url: string;
  kind: string;
  scheme?: string;
  cidr?: string;
};

export type UploadCandidate = {
  node_id: string;
  node_name: string;
  storage_pool_id: string;
  tier: number;
  lan_hint: string;
  account_affinity: boolean;
  active_uploads: number;
  max_concurrent_uploads: number;
  default_speed_mbps: number;
  cached_ema_mbps: number | null;
  cached_endpoint_url: string | null;
  effective_score: number;
  fast_path_eligible: boolean;
  endpoints: AgentEndpoint[];
  probe_ticket: string;
  upload_ticket: string;
};

export type LocalForwarder = {
  node_id: string;
  url: string;
  forward_ticket: string;
};

export type UploadPlanResponse = {
  upload_mode_config: string;
  routing_policy: string;
  resolved_mode: "server" | "agent";
  asset_id?: string;
  asset_type: "video" | "cover";
  fallback_applied?: boolean;
  fallback_reason?: string | null;
  net_fingerprint?: string;
  client_network_key?: string;
  fast_path_node_id?: string | null;
  local_forwarder?: LocalForwarder | null;
  has_public_https_candidate?: boolean;
  cross_network_hint?: string | null;
  candidates: UploadCandidate[];
  config_summary: {
    hot_standby_replicas: number;
    replication_mode: string;
    min_success_replicas?: number;
    prefer_lan: boolean;
    lan_min_speed_mbps?: number;
    unreachable_upload_policy?: string;
    route_cache_ttl_minutes: number;
  };
};

type CachedMediaRoute = {
  net_fingerprint: string;
  node_id: string;
  endpoint_url: string;
  endpoint_kind: string;
  via_forwarder: boolean;
  observed_mbps: number;
  saved_at: number;
};

const ROUTE_CACHE_KEY = "acq_media_route_v1";
let _browserNetEpoch = 0;
let _netListenersBound = false;

function _bindNetChangeListeners() {
  if (_netListenersBound || typeof window === "undefined") return;
  _netListenersBound = true;
  const bump = () => {
    _browserNetEpoch += 1;
    try {
      window.localStorage.removeItem(ROUTE_CACHE_KEY);
    } catch {
      // ignore storage quota/privacy errors
    }
  };
  window.addEventListener("online", bump);
  window.addEventListener("offline", bump);
  const navConn = (navigator as unknown as { connection?: EventTarget }).connection;
  if (navConn && typeof navConn.addEventListener === "function") {
    navConn.addEventListener("change", bump);
  }
}

export function getBrowserNetEpoch(): number {
  _bindNetChangeListeners();
  return _browserNetEpoch;
}

function _loadCachedRoute(netFingerprint: string, ttlMinutes: number): CachedMediaRoute | null {
  try {
    const raw = window.localStorage.getItem(ROUTE_CACHE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as CachedMediaRoute;
    if (!parsed || parsed.net_fingerprint !== netFingerprint) return null;
    if (Date.now() - Number(parsed.saved_at || 0) > ttlMinutes * 60 * 1000) return null;
    return parsed;
  } catch {
    return null;
  }
}

function _saveCachedRoute(entry: CachedMediaRoute): void {
  try {
    window.localStorage.setItem(ROUTE_CACHE_KEY, JSON.stringify(entry));
  } catch {
    // ignore storage errors
  }
}

export async function probeLocalAgentHealth(timeoutMs = 350): Promise<Row | null> {
  const ctrl = new AbortController();
  const timer = window.setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const res = await fetch("http://127.0.0.1:18899/health", {
      method: "GET",
      signal: ctrl.signal,
      cache: "no-store",
    });
    if (!res.ok) return null;
    return await res.json();
  } catch {
    return null;
  } finally {
    window.clearTimeout(timer);
  }
}

export const getAssetStoragePolicy = () => api<Row>("/assets/storage-policy");

export const requestAssetUploadPlan = (payload: {
  draft_id: string;
  filename: string;
  file_bytes: number;
  local_agent_node_id?: string;
  browser_net_epoch?: number;
  page_scheme?: string;
}) => post("/assets/upload-plan", payload) as Promise<UploadPlanResponse>;

export const commitAgentAsset = (payload: {
  asset_id: string;
  draft_id: string;
  receipts: Row[];
  observed_mbps?: number;
  endpoint_kind?: string;
  endpoint_url?: string;
  client_network_key?: string;
}) => post("/assets/commit", payload) as Promise<Row>;

export const requestAssetDownloadTicket = (assetId: string) =>
  api<Row>(`/assets/${assetId}/download-ticket`);

export const syncAssetReplicas = (assetId: string) =>
  post(`/assets/${assetId}/sync-replicas`, {});

export const probeNodeLinks = () => post("/ops/nodes/probe-links", {});

export type NetworkConnectivityCheck = {
  url: string;
  reachable: boolean;
  rtt_ms: number | null;
  tls_valid: boolean;
  matched_node: boolean;
  status_code?: number | null;
  error?: string | null;
};

export const updateExecutorNodeNetworkConfig = (
  nodeId: string,
  payload: {
    advertise_urls?: string[];
    lan_zone?: string | null;
    cpolar_api_url?: string | null;
    install_cpolar?: boolean;
    cpolar_enabled?: boolean;
    cpolar_authtoken?: string;
    cpolar_subdomain?: string | null;
    cpolar_region?: string | null;
    verify_connectivity?: boolean;
  },
) => post(`/ops/nodes/${nodeId}/network-config`, payload) as Promise<Row>;

export const AGENT_CHUNK_THRESHOLD_BYTES = 32 * 1024 * 1024;
export const AGENT_CHUNK_SIZE_BYTES = 16 * 1024 * 1024;
const AGENT_CHUNK_MAX_RETRIES = 2;

function _resolveChunkSettings(): { thresholdBytes: number; chunkSizeBytes: number } {
  if (typeof window !== "undefined") {
    const win = window as unknown as {
      __ACQ_AGENT_CHUNK_THRESHOLD_BYTES?: number;
      __ACQ_AGENT_CHUNK_SIZE_BYTES?: number;
    };
    const customThreshold = Number(win.__ACQ_AGENT_CHUNK_THRESHOLD_BYTES);
    const customSize = Number(win.__ACQ_AGENT_CHUNK_SIZE_BYTES);
    return {
      thresholdBytes: Number.isFinite(customThreshold) && customThreshold > 0 ? customThreshold : AGENT_CHUNK_THRESHOLD_BYTES,
      chunkSizeBytes: Number.isFinite(customSize) && customSize > 0 ? customSize : AGENT_CHUNK_SIZE_BYTES,
    };
  }
  return {
    thresholdBytes: AGENT_CHUNK_THRESHOLD_BYTES,
    chunkSizeBytes: AGENT_CHUNK_SIZE_BYTES,
  };
}

type ReachableTarget = {
  candidate: UploadCandidate;
  endpoint: AgentEndpoint;
  viaForwarder: boolean;
  rttMs: number;
  probeMbps: number | null;
};

function _resolveEndpointAccess(
  ep: AgentEndpoint,
  isHttpsPage: boolean,
  localForwarder?: LocalForwarder | null,
): { callable: boolean; viaForwarder: boolean } {
  const scheme = (ep.scheme || (ep.url.startsWith("https://") ? "https" : "http")).toLowerCase();
  if (ep.kind === "loopback" || scheme === "https") {
    return { callable: true, viaForwarder: false };
  }
  if (!isHttpsPage) {
    return { callable: true, viaForwarder: false };
  }
  if (localForwarder?.url && localForwarder?.forward_ticket) {
    return { callable: true, viaForwarder: true };
  }
  return { callable: false, viaForwarder: false };
}

async function _pingAgentEndpoint(
  ep: AgentEndpoint,
  probeTicket: string,
  viaForwarder: boolean,
  localForwarder: LocalForwarder | null | undefined,
  timeoutMs: number,
): Promise<{ ok: boolean; rttMs: number }> {
  const ctrl = new AbortController();
  const timer = window.setTimeout(() => ctrl.abort(), timeoutMs);
  const t0 = performance.now();
  try {
    let resp: Response;
    if (viaForwarder && localForwarder) {
      resp = await fetch(`${localForwarder.url.replace(/\/$/, "")}/agent-media/lan-forward-ping`, {
        method: "POST",
        headers: {
          "X-Forward-Ticket": localForwarder.forward_ticket,
          "X-Target-Url": `${ep.url.replace(/\/$/, "")}/agent-media/ping`,
          "X-Target-Probe-Ticket": probeTicket,
        },
        signal: ctrl.signal,
        cache: "no-store",
      });
    } else {
      resp = await fetch(`${ep.url.replace(/\/$/, "")}/agent-media/ping`, {
        method: "GET",
        headers: { "X-Probe-Ticket": probeTicket },
        signal: ctrl.signal,
        cache: "no-store",
      });
    }
    const rttMs = Math.max(0.5, performance.now() - t0);
    return { ok: resp.ok, rttMs };
  } catch {
    return { ok: false, rttMs: Number.POSITIVE_INFINITY };
  } finally {
    window.clearTimeout(timer);
  }
}

async function _probeAgentBandwidthMbps(
  target: ReachableTarget,
  probeBytes = 256 * 1024,
  timeoutMs = 3000,
): Promise<number | null> {
  // Bandwidth probe directly hits /agent-media/probe when not forwarded; for forwarded targets rely on RTT + baseline
  if (target.viaForwarder) {
    return target.candidate.cached_ema_mbps || target.candidate.default_speed_mbps || 30;
  }
  const ctrl = new AbortController();
  const timer = window.setTimeout(() => ctrl.abort(), timeoutMs);
  const payload = new Uint8Array(probeBytes);
  const t0 = performance.now();
  try {
    const resp = await fetch(`${target.endpoint.url.replace(/\/$/, "")}/agent-media/probe`, {
      method: "POST",
      headers: {
        "Content-Type": "application/octet-stream",
        "X-Probe-Ticket": target.candidate.probe_ticket,
      },
      body: payload,
      signal: ctrl.signal,
      cache: "no-store",
    });
    if (!resp.ok) return null;
    const sec = Math.max(0.005, (performance.now() - t0) / 1000);
    return Number(((probeBytes / (1024 * 1024)) / sec).toFixed(2));
  } catch {
    return null;
  } finally {
    window.clearTimeout(timer);
  }
}

class AgentUploadHttpError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

function _sendAgentUploadXhr(
  body: Blob,
  fileName: string,
  target: ReachableTarget,
  localForwarder: LocalForwarder | null | undefined,
  extraHeaders: Record<string, string>,
  onProgress: (loaded: number, total: number) => void,
): Promise<Row> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    const targetUrl = `${target.endpoint.url.replace(/\/$/, "")}/agent-media/upload`;
    if (target.viaForwarder && localForwarder) {
      xhr.open("POST", `${localForwarder.url.replace(/\/$/, "")}/agent-media/lan-forward`);
      xhr.setRequestHeader("X-Forward-Ticket", localForwarder.forward_ticket);
      xhr.setRequestHeader("X-Target-Url", targetUrl);
      xhr.setRequestHeader("X-Target-Upload-Ticket", target.candidate.upload_ticket);
    } else {
      xhr.open("POST", targetUrl);
      xhr.setRequestHeader("X-Upload-Ticket", target.candidate.upload_ticket);
    }
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    xhr.setRequestHeader("X-Filename", encodeURIComponent(fileName));
    for (const [k, v] of Object.entries(extraHeaders)) {
      xhr.setRequestHeader(k, v);
    }
    xhr.responseType = "json";
    xhr.upload.onprogress = (ev) => {
      if (ev.lengthComputable && ev.total > 0) {
        onProgress(ev.loaded, ev.total);
      }
    };
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300 && xhr.response) {
        resolve(xhr.response);
      } else {
        const detail = xhr.response?.detail;
        reject(
          new AgentUploadHttpError(
            typeof detail === "string" ? detail : `Agent 直传失败 (HTTP ${xhr.status})`,
            xhr.status,
          ),
        );
      }
    };
    xhr.onerror = () => reject(new AgentUploadHttpError(`直连节点「${target.candidate.node_name}」网络中断`, 0));
    xhr.onabort = () => reject(new AgentUploadHttpError("上传已中断", 0));
    xhr.send(body);
  });
}

async function _uploadBinaryToAgent(
  file: File,
  target: ReachableTarget,
  localForwarder: LocalForwarder | null | undefined,
  onProgress: (percent: number) => void,
  onChunkStage?: (chunkNo: number, totalChunks: number) => void,
): Promise<{ receipt: Row; observedMbps: number }> {
  const { thresholdBytes, chunkSizeBytes } = _resolveChunkSettings();
  const t0 = performance.now();

  if (file.size <= thresholdBytes) {
    const resp = await _sendAgentUploadXhr(file, file.name, target, localForwarder, {}, (loaded, total) => {
      onProgress(Math.min(99, Math.floor((loaded * 100) / total)));
    });
    if (!resp?.sig) {
      throw new Error("Agent 直传未返回有效签名回执");
    }
    const sec = Math.max(0.01, (performance.now() - t0) / 1000);
    const mbps = Number(((file.size / (1024 * 1024)) / sec).toFixed(2));
    return { receipt: resp, observedMbps: mbps };
  }

  // Automatic chunked upload for large files (>32 MB default, 16 MB/chunk) to bypass tunnel body limits
  const totalChunks = Math.max(1, Math.ceil(file.size / chunkSizeBytes));
  const uploadId = `u_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`;
  let finalReceipt: Row | null = null;
  let completedBytes = 0;

  for (let idx = 0; idx < totalChunks; idx += 1) {
    const start = idx * chunkSizeBytes;
    const end = Math.min(file.size, start + chunkSizeBytes);
    const chunkBlob = file.slice(start, end);
    const chunkLen = end - start;
    onChunkStage?.(idx + 1, totalChunks);

    let chunkResp: Row | null = null;
    let lastErr: unknown = null;
    for (let attempt = 0; attempt <= AGENT_CHUNK_MAX_RETRIES; attempt += 1) {
      try {
        chunkResp = await _sendAgentUploadXhr(
          chunkBlob,
          file.name,
          target,
          localForwarder,
          {
            "X-Upload-Id": uploadId,
            "X-Chunk-Index": String(idx),
            "X-Total-Chunks": String(totalChunks),
          },
          (loaded) => {
            const totalLoaded = completedBytes + Math.min(loaded, chunkLen);
            onProgress(Math.min(99, Math.floor((totalLoaded * 100) / file.size)));
          },
        );
        break;
      } catch (err) {
        lastErr = err;
        // Fail fast on 4xx client/validation/ticket errors; retry only network (0) or 5xx
        if (err instanceof AgentUploadHttpError && err.status >= 400 && err.status < 500) {
          throw err;
        }
        if (attempt < AGENT_CHUNK_MAX_RETRIES) {
          await new Promise((r) => window.setTimeout(r, 400 * (attempt + 1)));
        }
      }
    }
    if (!chunkResp) {
      throw lastErr instanceof Error ? lastErr : new Error(`分片 ${idx + 1}/${totalChunks} 上传失败`);
    }
    completedBytes += chunkLen;
    onProgress(Math.min(99, Math.floor((completedBytes * 100) / file.size)));
    if (idx === totalChunks - 1) {
      finalReceipt = chunkResp;
    }
  }

  if (!finalReceipt?.sig) {
    throw new Error("分片直传已完成但未收到节点签名回执");
  }
  const sec = Math.max(0.01, (performance.now() - t0) / 1000);
  const mbps = Number(((file.size / (1024 * 1024)) / sec).toFixed(2));
  return { receipt: finalReceipt, observedMbps: mbps };
}

export async function uploadFileToAgentPlan(
  file: File,
  draftId: string,
  plan: UploadPlanResponse,
  callbacks: {
    onStage: (status: string) => void;
    onProgress: (percent: number) => void;
  },
): Promise<Row> {
  const isHttpsPage = typeof window !== "undefined" && window.location.protocol === "https:";
  const forwarder = plan.local_forwarder || null;
  const ttlMin = plan.config_summary?.route_cache_ttl_minutes ?? 60;
  const preferLan = plan.config_summary?.prefer_lan ?? true;
  const lanMinSpeed = plan.config_summary?.lan_min_speed_mbps ?? 0.5;
  const replicationMode = plan.config_summary?.replication_mode || "async_primary_first";
  const desiredReplicas = plan.config_summary?.hot_standby_replicas ?? 2;
  const minSuccess = plan.config_summary?.min_success_replicas ?? 1;
  const netFp = plan.net_fingerprint || "";

  let orderedTargets: ReachableTarget[] = [];

  // 1. Fast Path: check cached route for current net_fingerprint (1x 300ms ping, zero bandwidth probe)
  const cached = netFp ? _loadCachedRoute(netFp, ttlMin) : null;
  const fastNodeId = cached?.node_id || plan.fast_path_node_id || null;
  if (fastNodeId && replicationMode !== "sync_all") {
    const fastCand = plan.candidates.find((c) => c.node_id === fastNodeId);
    if (fastCand) {
      const preferUrl = cached?.endpoint_url || fastCand.cached_endpoint_url || "";
      const ep =
        fastCand.endpoints.find((e) => e.url === preferUrl) ||
        fastCand.endpoints.find((e) => _resolveEndpointAccess(e, isHttpsPage, forwarder).callable);
      if (ep) {
        const access = _resolveEndpointAccess(ep, isHttpsPage, forwarder);
        if (access.callable) {
          callbacks.onStage(`复用局域网/历史路由，快速校验节点「${fastCand.node_name}」…`);
          const ping = await _pingAgentEndpoint(ep, fastCand.probe_ticket, access.viaForwarder, forwarder, 350);
          if (ping.ok) {
            orderedTargets = [
              {
                candidate: fastCand,
                endpoint: ep,
                viaForwarder: access.viaForwarder,
                rttMs: ping.rttMs,
                probeMbps: cached?.observed_mbps || fastCand.cached_ema_mbps || fastCand.default_speed_mbps,
              },
            ];
          }
        }
      }
    }
  }

  // 2. Slow Path: parallel ping + LAN priority + optional 256KB bandwidth probe among top candidates
  if (orderedTargets.length === 0) {
    callbacks.onStage("正在探测可达 Agent 节点与局域网优先级…");
    const pingJobs = plan.candidates.map(async (cand): Promise<ReachableTarget | null> => {
      const callableEps = cand.endpoints
        .map((ep) => ({ ep, access: _resolveEndpointAccess(ep, isHttpsPage, forwarder) }))
        .filter((x) => x.access.callable);
      for (const { ep, access } of callableEps) {
        const res = await _pingAgentEndpoint(ep, cand.probe_ticket, access.viaForwarder, forwarder, 1200);
        if (res.ok) {
          return {
            candidate: cand,
            endpoint: ep,
            viaForwarder: access.viaForwarder,
            rttMs: res.rttMs,
            probeMbps: null,
          };
        }
      }
      return null;
    });
    const reachable = (await Promise.all(pingJobs)).filter((x): x is ReachableTarget => x !== null);
    if (reachable.length === 0) {
      if (plan.cross_network_hint) {
        throw new Error(`当前浏览器无法直连任何在线 Agent 媒体端口：${plan.cross_network_hint}`);
      }
      if (isHttpsPage) {
        const hasPublic =
          Boolean(plan.has_public_https_candidate) ||
          plan.candidates.some((c) => c.endpoints.some((e) => e.kind === "wan" && e.url.startsWith("https://")));
        if (hasPublic) {
          throw new Error(
            "当前浏览器无法直连任何在线 Agent 媒体端口（公网穿透 HTTPS 探测失败，请检查穿透服务是否在线或域名是否可用）",
          );
        }
        throw new Error(
          "当前浏览器无法直连任何在线 Agent 媒体端口：若在 Agent 本机上传请允许浏览器的「本地网络访问」权限；若跨公网异地上传请前往「账号与授权」为节点配置公网 HTTPS 穿透地址",
        );
      }
      throw new Error("当前浏览器无法直连任何在线 Agent 媒体端口");
    }

    // Group by tier (LAN first if prefer_lan)
    reachable.sort((a, b) => {
      const ta = preferLan ? a.candidate.tier : Math.min(a.candidate.tier, 2);
      const tb = preferLan ? b.candidate.tier : Math.min(b.candidate.tier, 2);
      if (ta !== tb) return ta - tb;
      return a.rttMs - b.rttMs;
    });

    // Run 256KB bandwidth probe on top 3 reachable candidates if >1 candidate exists
    if (reachable.length > 1) {
      callbacks.onStage("正在测速选择传输最快的 Agent 节点…");
      const toProbe = reachable.slice(0, 3);
      await Promise.all(
        toProbe.map(async (t) => {
          t.probeMbps = await _probeAgentBandwidthMbps(t);
        }),
      );
      reachable.sort((a, b) => {
        const aSpeed = a.probeMbps ?? a.candidate.effective_score ?? 10;
        const bSpeed = b.probeMbps ?? b.candidate.effective_score ?? 10;
        const aTier = preferLan && aSpeed >= lanMinSpeed ? a.candidate.tier : 2;
        const bTier = preferLan && bSpeed >= lanMinSpeed ? b.candidate.tier : 2;
        if (aTier !== bTier) return aTier - bTier;
        const aAdj = aSpeed * (a.candidate.account_affinity ? 1.15 : 1.0);
        const bAdj = bSpeed * (b.candidate.account_affinity ? 1.15 : 1.0);
        if (Math.abs(aAdj - bAdj) > 0.5) return bAdj - aAdj;
        return a.rttMs - b.rttMs;
      });
    }
    orderedTargets = reachable;
  }

  // 3. Direct upload (async_primary_first -> 1 primary with failover; sync_all -> up to K independent pools)
  const receipts: Row[] = [];
  let primaryWinner: { target: ReachableTarget; observedMbps: number } | null = null;

  if (replicationMode === "sync_all" && desiredReplicas > 1) {
    const usedPools = new Set<string>();
    const poolTargets = orderedTargets.filter((t) => {
      if (usedPools.has(t.candidate.storage_pool_id)) return false;
      usedPools.add(t.candidate.storage_pool_id);
      return true;
    }).slice(0, desiredReplicas);

    let done = 0;
    for (const target of poolTargets) {
      callbacks.onStage(`同步直传热备节点 (${done + 1}/${poolTargets.length})「${target.candidate.node_name}」…`);
      try {
        const res = await _uploadBinaryToAgent(
          file,
          target,
          forwarder,
          (p) => {
            callbacks.onProgress(Math.min(99, Math.floor(((done + p / 100) / poolTargets.length) * 100)));
          },
          (chunkNo, totalChunks) => {
            callbacks.onStage(
              `同步直传热备节点 (${done + 1}/${poolTargets.length})「${target.candidate.node_name}」· 分片 ${chunkNo}/${totalChunks}…`,
            );
          },
        );
        receipts.push(res.receipt);
        if (!primaryWinner) primaryWinner = { target, observedMbps: res.observedMbps };
        done += 1;
      } catch {
        // continue to remaining replicas
      }
    }
    if (receipts.length < Math.min(minSuccess, poolTargets.length)) {
      throw new Error(`同步热备未达到最小成功副本数要求（成功 ${receipts.length}/${minSuccess}）`);
    }
  } else {
    let lastErr: unknown = null;
    for (const target of orderedTargets) {
      const viaLabel = target.viaForwarder
        ? "经本机安全跳板直传"
        : target.candidate.tier === 0
          ? "本机直传"
          : target.candidate.tier === 1
            ? "局域网直传"
            : "公网穿透直传";
      callbacks.onStage(`${viaLabel}至「${target.candidate.node_name}」…`);
      try {
        const res = await _uploadBinaryToAgent(
          file,
          target,
          forwarder,
          callbacks.onProgress,
          (chunkNo, totalChunks) => {
            callbacks.onStage(`${viaLabel}至「${target.candidate.node_name}」· 分片 ${chunkNo}/${totalChunks}…`);
          },
        );
        receipts.push(res.receipt);
        primaryWinner = { target, observedMbps: res.observedMbps };
        break;
      } catch (err) {
        lastErr = err;
      }
    }
    if (!primaryWinner || receipts.length === 0) {
      throw lastErr instanceof Error ? lastErr : new Error("所有候选 Agent 节点直传均失败");
    }
  }

  // 4. Persist Fast Path route cache & commit signed receipts to control plane
  if (!primaryWinner || receipts.length === 0) {
    throw new Error("未获得任何有效 Agent 上传回执");
  }
  if (netFp) {
    _saveCachedRoute({
      net_fingerprint: netFp,
      node_id: primaryWinner.target.candidate.node_id,
      endpoint_url: primaryWinner.target.endpoint.url,
      endpoint_kind: primaryWinner.target.endpoint.kind,
      via_forwarder: primaryWinner.target.viaForwarder,
      observed_mbps: primaryWinner.observedMbps,
      saved_at: Date.now(),
    });
  }

  callbacks.onProgress(100);
  callbacks.onStage("服务端验签并调度多节点热备…");
  return commitAgentAsset({
    asset_id: plan.asset_id!,
    draft_id: draftId,
    receipts,
    observed_mbps: primaryWinner.observedMbps,
    endpoint_kind: primaryWinner.target.endpoint.kind,
    endpoint_url: primaryWinner.target.endpoint.url,
    client_network_key: plan.client_network_key || "",
  });
}
