/**
 * Route official Chanjing CDN preview URLs (`https://*.chanjing.cc/...`) through our
 * same-origin backend audio proxy (`/api/chanjing/preview-audio`) so browsers always get
 * reliable HTTPS streaming, HTTP Range / duration metadata, proper audio Content-Type,
 * disk caching, and automatic recovery if a Chanjing CDN URL expires or is slow over VPN.
 */
export function toChanjingPreviewProxyUrl(
  rawUrl: string | null | undefined,
  opts?: { voiceId?: string; voiceSource?: number; refresh?: boolean; nonce?: number },
): string {
  const trimmed = String(rawUrl || "").trim();
  if (!trimmed) return "";
  try {
    const parsed = new URL(trimmed);
    const host = parsed.hostname.toLowerCase();
    if (
      parsed.protocol === "https:" &&
      host.endsWith(".chanjing.cc") &&
      host !== "open-api.chanjing.cc" &&
      host !== "openapi.chanjing.cc"
    ) {
      const qs = new URLSearchParams({ url: trimmed });
      if (opts?.voiceId) qs.set("voice_id", opts.voiceId);
      if (opts?.voiceSource === 1) qs.set("voice_source", "1");
      if (opts?.refresh) qs.set("refresh", "1");
      if (opts?.nonce) qs.set("_r", String(opts.nonce));
      return `/api/chanjing/preview-audio?${qs.toString()}`;
    }
  } catch {
    // Keep relative paths, blob:, or data: URLs intact
  }
  return trimmed;
}
