import { useEffect, useState } from "react";
import { api, type Row } from "./api";
export type Ctx = {
  me: Row;
  version: number;
  run: (fn: () => Promise<any>, success?: string) => Promise<any>;
  go: (p: string, selectedId?: string) => void;
  notify: (s: string) => void;
  can: (feature: string) => boolean;
};
export function canUseFeature(user: Row | null, feature: string) {
  if (!user) return false;
  return user.role === "admin" || (feature === "users" && user.role === "leader") ||
    (Array.isArray(user.features) && user.features.includes(feature));
}

export function useRows(path: string, version: number) {
  const [loaded, setLoaded] = useState<{ path: string; rows: Row[] }>();
  useEffect(() => {
    if (!path) return;
    let active = true;
    api<Row[]>(path)
      .then(rows => {
        if (active) setLoaded({ path, rows });
      })
      .catch(() => {
        if (active) setLoaded({ path, rows: [] });
      });
    return () => {
      active = false;
    };
  }, [path, version]);
  return loaded?.path === path ? loaded.rows : [];
}
export function verifiedKnowledge(rows: Row[]) {
  const today = new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Shanghai" });
  return rows.filter((row) => row.status === "verified" && (!row.valid_until || row.valid_until >= today));
}
