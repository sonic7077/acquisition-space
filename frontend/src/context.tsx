import { useEffect, useState } from "react";
import { api, type Row } from "./api";
export type Ctx = {
  me: Row;
  ips: Row[];
  ip: string;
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
export function filterIp(rows: Row[], ip: string) {
  return ip ? rows.filter((r) => r.ip_id === ip) : rows;
}
export function verifiedKnowledge(rows: Row[]) {
  const today = new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Shanghai" });
  return rows.filter((row) => row.status === "verified" && (!row.valid_until || row.valid_until >= today));
}
export function IpSelect({
  ips,
  value,
  onChange,
  disabled = false,
}: {
  ips: Row[];
  value: string;
  onChange: (s: string) => void;
  disabled?: boolean;
}) {
  return (
    <select
      aria-label="目标IP"
      disabled={disabled}
      required
      value={value}
      onChange={(e) => onChange(e.target.value)}
    >
      <option value="">请选择目标IP</option>
      {ips.map((i) => (
        <option key={i.id} value={i.id}>
          {i.name}
        </option>
      ))}
    </select>
  );
}
