import { useCallback, useEffect, useState } from "react";
import { api, type Row } from "./api";
export type Ctx = {
  me: Row;
  version: number;
  run: (fn: () => Promise<any>, success?: string) => Promise<any>;
  go: (p: string, selectedId?: string) => void;
  notify: (s: string) => void;
  can: (feature: string) => boolean;
  refresh?: () => void;
};
export function canUseFeature(user: Row | null, feature: string) {
  if (!user) return false;
  if (feature === "workshop-create") return true;
  if (feature === "my-settings") return true;
  if (feature === "my-credits") return user.role !== "admin";
  if (feature === "credits" || feature === "ai-usage" || feature === "local-workshop" || feature === "skill-studio") return user.role === "admin";
  if (feature === "pending-materials") return canUseFeature(user, "materials");
  return user.role === "admin" || (feature === "users" && user.role === "leader") ||
    (Array.isArray(user.features) && user.features.includes(feature));
}

const rowsCache = new Map<string, Row[]>();

export function clearRowsCache() {
  rowsCache.clear();
}

export function useRowsState(path: string, version: number) {
  const [nonce, setNonce] = useState(0);
  const [state, setState] = useState<{
    path: string;
    rows: Row[];
    loading: boolean;
    error: string;
  }>(() => ({
    path,
    rows: path && rowsCache.has(path) ? rowsCache.get(path)! : [],
    loading: Boolean(path) && !rowsCache.has(path),
    error: "",
  }));

  const reload = useCallback(() => setNonce((n) => n + 1), []);

  useEffect(() => {
    if (!path) {
      setState({ path: "", rows: [], loading: false, error: "" });
      return;
    }
    let active = true;
    const cached = rowsCache.get(path);
    setState((prev) => ({
      path,
      rows: cached ?? (prev.path === path ? prev.rows : []),
      loading: true,
      error: "",
    }));

    let timer: number | undefined;
    let controller: AbortController | null = null;
    const fetchWithRetry = async (attempt: number) => {
      controller?.abort();
      controller = new AbortController();
      try {
        const rows = await api<Row[]>(path, { cache: "no-store", signal: controller.signal, retries: 0 });
        if (!active) return;
        const list = Array.isArray(rows) ? rows : [];
        rowsCache.set(path, list);
        setState({ path, rows: list, loading: false, error: "" });
      } catch (err) {
        if (!active || (err instanceof DOMException && err.name === "AbortError")) return;
        if (attempt < 2) {
          timer = window.setTimeout(() => void fetchWithRetry(attempt + 1), attempt === 0 ? 500 : 1200);
          return;
        }
        const message = err instanceof Error ? err.message : "数据加载失败，请重试";
        setState((prev) => ({
          path,
          rows: cached ?? (prev.path === path ? prev.rows : []),
          loading: false,
          error: message,
        }));
      }
    };
    void fetchWithRetry(0);
    return () => {
      active = false;
      controller?.abort();
      window.clearTimeout(timer);
    };
  }, [path, version, nonce]);

  if (!path) {
    return { rows: [] as Row[], loading: false, error: "", reload };
  }
  const matched = state.path === path;
  return {
    rows: matched ? state.rows : (rowsCache.get(path) ?? []),
    loading: matched ? state.loading : !rowsCache.has(path),
    error: matched ? state.error : "",
    reload,
  };
}

export function useRows(path: string, version: number) {
  return useRowsState(path, version).rows;
}
export function verifiedKnowledge(rows: Row[]) {
  const today = new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Shanghai" });
  return rows.filter((row) => row.status === "verified" && (!row.valid_until || row.valid_until >= today));
}
