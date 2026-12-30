import { Loader2, RefreshCw } from "lucide-react";
import { useEffect, useRef, useState, type CSSProperties } from "react";
import { toChanjingPreviewProxyUrl } from "../utils/chanjingPreviewUrl";

type PreviewOpts = {
  voiceId?: string;
  voiceSource?: number;
};

// Module-level blob URL cache + in-flight dedupe + bounded concurrency queue (max 3)
// Voice preview clips are ~20-60 KB transcoded MP3s; serving via local blob: URL guarantees
// Chrome/Safari decode real duration immediately (e.g. 0:00 / 0:02) and never show 0:00 / 0:00.
const MAX_CACHED_BLOBS = 80;
const MAX_CONCURRENT_FETCHES = 3;
const blobCache = new Map<string, string>();
const inflightMap = new Map<string, Promise<string>>();
let activeFetches = 0;
const fetchQueue: Array<() => void> = [];

function cacheKey(rawUrl: string, opts?: PreviewOpts): string {
  return toChanjingPreviewProxyUrl(rawUrl, {
    voiceId: opts?.voiceId,
    voiceSource: opts?.voiceSource,
  });
}

function runQueued<T>(task: () => Promise<T>): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const start = () => {
      activeFetches += 1;
      task()
        .then(resolve, reject)
        .finally(() => {
          activeFetches = Math.max(0, activeFetches - 1);
          const next = fetchQueue.shift();
          if (next) next();
        });
    };
    if (activeFetches < MAX_CONCURRENT_FETCHES) {
      start();
    } else {
      fetchQueue.push(start);
    }
  });
}

async function fetchAudioBlob(proxyUrl: string): Promise<Blob> {
  const resp = await fetch(proxyUrl, { credentials: "same-origin" });
  if (!resp.ok) {
    throw new Error(`HTTP ${resp.status}`);
  }
  const blob = await resp.blob();
  if (!blob || blob.size < 16) {
    throw new Error("empty audio");
  }
  return blob;
}

export function preloadChanjingPreview(
  rawUrl: string | null | undefined,
  opts?: PreviewOpts & { forceRefresh?: boolean },
): Promise<string> {
  const trimmed = String(rawUrl || "").trim();
  if (!trimmed) return Promise.resolve("");
  // Pass blob:/data: URLs directly without proxying
  if (trimmed.startsWith("blob:") || trimmed.startsWith("data:")) {
    return Promise.resolve(trimmed);
  }
  const key = cacheKey(trimmed, opts);
  if (!key) return Promise.resolve("");

  if (!opts?.forceRefresh) {
    const cached = blobCache.get(key);
    if (cached) return Promise.resolve(cached);
    const pending = inflightMap.get(key);
    if (pending) return pending;
  } else {
    const existing = blobCache.get(key);
    if (existing) {
      URL.revokeObjectURL(existing);
      blobCache.delete(key);
    }
  }

  const promise = runQueued(async () => {
    let blob: Blob;
    const primaryUrl = opts?.forceRefresh
      ? toChanjingPreviewProxyUrl(trimmed, {
          voiceId: opts?.voiceId,
          voiceSource: opts?.voiceSource,
          refresh: true,
          nonce: Date.now(),
        })
      : key;
    try {
      blob = await fetchAudioBlob(primaryUrl);
    } catch {
      // Auto-heal once via refresh=1 in case upstream Chanjing CDN link expired or transiently stalled
      if (opts?.forceRefresh) throw new Error("试听音频加载失败");
      const refreshUrl = toChanjingPreviewProxyUrl(trimmed, {
        voiceId: opts?.voiceId,
        voiceSource: opts?.voiceSource,
        refresh: true,
        nonce: Date.now(),
      });
      blob = await fetchAudioBlob(refreshUrl);
    }

    const typedBlob = blob.type && blob.type.startsWith("audio/")
      ? blob
      : new Blob([blob], { type: "audio/mpeg" });
    const objectUrl = URL.createObjectURL(typedBlob);
    if (blobCache.size >= MAX_CACHED_BLOBS) {
      const oldestKey = blobCache.keys().next().value;
      if (oldestKey) {
        const oldUrl = blobCache.get(oldestKey);
        if (oldUrl) URL.revokeObjectURL(oldUrl);
        blobCache.delete(oldestKey);
      }
    }
    blobCache.set(key, objectUrl);
    return objectUrl;
  }).finally(() => {
    inflightMap.delete(key);
  });

  inflightMap.set(key, promise);
  return promise;
}

export default function ChanjingAudioPlayer({
  url,
  voiceId,
  voiceSource,
  ariaLabel,
  style,
  lazy = false,
  compact = false,
  onReady,
  onError,
}: {
  url: string | null | undefined;
  voiceId?: string;
  voiceSource?: number;
  ariaLabel?: string;
  style?: CSSProperties;
  lazy?: boolean;
  compact?: boolean;
  onReady?: (durationSec: number) => void;
  onError?: (message: string) => void;
}) {
  const key = cacheKey(String(url || ""), { voiceId, voiceSource });
  const initialBlob = key
    ? (String(url || "").startsWith("blob:") || String(url || "").startsWith("data:")
        ? String(url)
        : blobCache.get(key) || "")
    : "";

  const hostRef = useRef<HTMLDivElement | null>(null);
  const [visible, setVisible] = useState(!lazy || Boolean(initialBlob));
  const [blobUrl, setBlobUrl] = useState<string>(initialBlob);
  const [loading, setLoading] = useState<boolean>(Boolean(key && !initialBlob && !lazy));
  const [failed, setFailed] = useState<boolean>(false);
  const [retryCount, setRetryCount] = useState<number>(0);

  useEffect(() => {
    if (!lazy || visible) return;
    const node = hostRef.current;
    if (!node || typeof IntersectionObserver === "undefined") {
      setVisible(true);
      return;
    }
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) {
          setVisible(true);
          observer.disconnect();
        }
      },
      { rootMargin: "120px" },
    );
    observer.observe(node);
    return () => observer.disconnect();
  }, [lazy, visible]);

  useEffect(() => {
    const trimmed = String(url || "").trim();
    if (!trimmed) {
      setBlobUrl("");
      setLoading(false);
      setFailed(false);
      return;
    }
    if (trimmed.startsWith("blob:") || trimmed.startsWith("data:")) {
      setBlobUrl(trimmed);
      setLoading(false);
      setFailed(false);
      return;
    }
    if (!visible) return;

    const cached = retryCount === 0 ? blobCache.get(key) : undefined;
    if (cached) {
      setBlobUrl(cached);
      setLoading(false);
      setFailed(false);
      return;
    }

    let cancelled = false;
    setLoading(true);
    setFailed(false);
    preloadChanjingPreview(trimmed, {
      voiceId,
      voiceSource,
      forceRefresh: retryCount > 0,
    })
      .then((resolved) => {
        if (cancelled) return;
        setBlobUrl(resolved);
        setLoading(false);
        setFailed(false);
      })
      .catch(() => {
        if (cancelled) return;
        setBlobUrl("");
        setLoading(false);
        setFailed(true);
        onError?.("试听音频加载失败，请点击「重新加载试听」重试");
      });

    return () => {
      cancelled = true;
    };
  }, [url, voiceId, voiceSource, key, visible, retryCount]);

  if (!url) return null;

  return (
    <div
      ref={hostRef}
      style={{
        display: "inline-flex",
        alignItems: "center",
        gap: 8,
        minHeight: compact ? 30 : 36,
        maxWidth: "100%",
      }}
    >
      {blobUrl ? (
        <audio
          key={blobUrl}
          aria-label={ariaLabel}
          controls
          preload="auto"
          src={blobUrl}
          style={style}
          onLoadedMetadata={(e) => {
            const dur = e.currentTarget.duration;
            if (Number.isFinite(dur) && dur > 0) {
              onReady?.(dur);
            }
          }}
          onError={() => {
            setFailed(true);
            setBlobUrl("");
            if (key) {
              const old = blobCache.get(key);
              if (old) URL.revokeObjectURL(old);
              blobCache.delete(key);
            }
            onError?.("试听音频解码失败，请点击重试");
          }}
        />
      ) : failed ? (
        <button
          type="button"
          className="text-button"
          style={{ display: "inline-flex", alignItems: "center", gap: 4, fontSize: 12.5 }}
          onClick={() => setRetryCount((c) => c + 1)}
        >
          <RefreshCw size={13} />
          重新加载试听
        </button>
      ) : (
        <span
          className="muted"
          style={{
            display: "inline-flex",
            alignItems: "center",
            gap: 6,
            fontSize: 12,
            padding: compact ? "4px 10px" : "6px 12px",
            borderRadius: 999,
            background: "#f1f5f9",
            color: "#475569",
          }}
        >
          <Loader2 size={13} className="spin" />
          {loading ? "正在加载试听时长…" : "准备试听…"}
        </span>
      )}
    </div>
  );
}
