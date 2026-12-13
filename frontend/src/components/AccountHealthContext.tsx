import { createContext, useCallback, useContext, useMemo, useRef, useState, type ReactNode } from "react";
import { api, type Row } from "../api";
import GlobalReloginModal, { type GlobalScanSession } from "./GlobalReloginModal";

export type AccountHealthItem = {
  id: string;
  nickname: string;
  platform: string;
  platform_name: string;
  login_status: string;
  availability_status: string;
  availability_reason?: string;
  can_operate_node: boolean;
  can_manage?: boolean;
  owner_name?: string;
  node_name?: string;
  node_status?: string;
  wechat_api_error?: boolean;
  wechat_configured?: boolean | null;
  last_login_sub_type?: number | null;
  login_checked_at?: string | null;
  login_expired_at?: string | null;
  login_status_source?: string;
};

export type AccountHealthSummary = {
  revision: string;
  expired_operable_count: number;
  expired_readonly_count: number;
  node_offline_count: number;
  accounts: AccountHealthItem[];
};

export const EMPTY_ACCOUNT_HEALTH: AccountHealthSummary = {
  revision: "",
  expired_operable_count: 0,
  expired_readonly_count: 0,
  node_offline_count: 0,
  accounts: [],
};

export function isLoginExpiredText(status?: string | null): boolean {
  return /失效|过期|未登录|离线|移除|invalid|expired/i.test(String(status || ""));
}

export function formatRelativeAge(iso?: string | null): string {
  if (!iso) return "";
  const ts = Date.parse(iso);
  if (!Number.isFinite(ts)) return "";
  const diffSec = Math.max(0, Math.floor((Date.now() - ts) / 1000));
  if (diffSec < 60) return "刚刚";
  const mins = Math.floor(diffSec / 60);
  if (mins < 60) return `${mins} 分钟前`;
  const hours = Math.floor(mins / 60);
  if (hours < 24) return `${hours} 小时前`;
  const days = Math.floor(hours / 24);
  return `${days} 天前`;
}

export function formatExpiredDuration(iso?: string | null): string {
  if (!iso) return "";
  const ts = Date.parse(iso);
  if (!Number.isFinite(ts)) return "";
  const diffSec = Math.max(0, Math.floor((Date.now() - ts) / 1000));
  if (diffSec < 60) return "刚掉线";
  const mins = Math.floor(diffSec / 60);
  if (mins < 60) return `已掉线 ${mins} 分钟`;
  const hours = Math.floor(mins / 60);
  const remMins = mins % 60;
  if (hours < 24) return remMins ? `已掉线 ${hours} 小时 ${remMins} 分` : `已掉线 ${hours} 小时`;
  const days = Math.floor(hours / 24);
  return `已掉线 ${days} 天`;
}

export type AccountHealthCtxValue = {
  summary: AccountHealthSummary;
  accounts: AccountHealthItem[];
  expiredOperableAccounts: AccountHealthItem[];
  expiredReadonlyAccounts: AccountHealthItem[];
  getAccountHealth: (
    accountId?: string | null,
    fallback?: { platform?: string | null; platformName?: string | null; nickname?: string | null },
  ) => AccountHealthItem | null;
  openRelogin: (
    target: string | Partial<AccountHealthItem>,
    opts?: { subType?: string; onSuccess?: (importedIds: string[]) => void },
  ) => void;
  openNewAccountScan: (
    platformCn: string,
    opts?: { subType?: string; nodeId?: string; onSuccess?: (importedIds: string[]) => void },
  ) => void;
  openWechatConfig: (accountId?: string) => void;
  openLocalDeploy: () => void;
  refreshAccountHealth: () => void;
};

const AccountHealthContext = createContext<AccountHealthCtxValue>({
  summary: EMPTY_ACCOUNT_HEALTH,
  accounts: [],
  expiredOperableAccounts: [],
  expiredReadonlyAccounts: [],
  getAccountHealth: () => null,
  openRelogin: () => {},
  openNewAccountScan: () => {},
  openWechatConfig: () => {},
  openLocalDeploy: () => {},
  refreshAccountHealth: () => {},
});

export function useAccountHealth() {
  return useContext(AccountHealthContext);
}

export function AccountHealthProvider({
  summary,
  localNodeId,
  localNodeReady,
  meRole,
  onNotify,
  onRefresh,
  onNavigate,
  onOpenDeploy,
  children,
}: {
  summary: AccountHealthSummary;
  localNodeId?: string | null;
  localNodeReady: boolean;
  meRole?: string;
  onNotify: (msg: string) => void;
  onRefresh: () => void;
  onNavigate: (page: string, selectedId?: string) => void;
  onOpenDeploy: () => void;
  children: ReactNode;
}) {
  const [optimisticMap, setOptimisticMap] = useState<Record<string, Partial<AccountHealthItem>>>({});
  const [scanSession, setScanSession] = useState<GlobalScanSession | null>(null);
  const lastRevisionRef = useRef(summary.revision);

  // Clear optimistic overrides once fresh server revision arrives
  if (summary.revision && summary.revision !== lastRevisionRef.current) {
    lastRevisionRef.current = summary.revision;
    if (Object.keys(optimisticMap).length > 0) {
      setOptimisticMap({});
    }
  }

  const mergedAccounts = useMemo(() => {
    const base = Array.isArray(summary.accounts) ? summary.accounts : [];
    if (!Object.keys(optimisticMap).length) return base;
    return base.map((acc) => (optimisticMap[acc.id] ? { ...acc, ...optimisticMap[acc.id] } : acc));
  }, [summary.accounts, optimisticMap]);

  const byId = useMemo(() => {
    const m = new Map<string, AccountHealthItem>();
    for (const acc of mergedAccounts) {
      if (acc.id) m.set(acc.id, acc);
    }
    return m;
  }, [mergedAccounts]);

  const byPlatNick = useMemo(() => {
    const m = new Map<string, AccountHealthItem>();
    for (const acc of mergedAccounts) {
      const nick = (acc.nickname || "").trim().toLowerCase();
      if (!nick) continue;
      if (acc.platform) m.set(`${acc.platform.toLowerCase()}::${nick}`, acc);
      if (acc.platform_name) m.set(`${acc.platform_name.toLowerCase()}::${nick}`, acc);
      if (!m.has(`*::${nick}`)) m.set(`*::${nick}`, acc);
    }
    return m;
  }, [mergedAccounts]);

  const expiredOperableAccounts = useMemo(
    () =>
      mergedAccounts.filter(
        (a) => a.availability_status === "platform_expired" && a.can_operate_node,
      ),
    [mergedAccounts],
  );

  const expiredReadonlyAccounts = useMemo(
    () =>
      mergedAccounts.filter(
        (a) => a.availability_status === "platform_expired" && !a.can_operate_node,
      ),
    [mergedAccounts],
  );

  const effectiveSummary = useMemo<AccountHealthSummary>(
    () => ({
      ...summary,
      accounts: mergedAccounts,
      expired_operable_count: expiredOperableAccounts.length,
      expired_readonly_count: expiredReadonlyAccounts.length,
    }),
    [summary, mergedAccounts, expiredOperableAccounts.length, expiredReadonlyAccounts.length],
  );

  const getAccountHealth = useCallback(
    (
      accountId?: string | null,
      fallback?: { platform?: string | null; platformName?: string | null; nickname?: string | null },
    ): AccountHealthItem | null => {
      if (accountId && byId.has(accountId)) {
        return byId.get(accountId)!;
      }
      const nick = (fallback?.nickname || "").trim().toLowerCase();
      if (nick) {
        const p1 = (fallback?.platform || "").trim().toLowerCase();
        if (p1 && byPlatNick.has(`${p1}::${nick}`)) return byPlatNick.get(`${p1}::${nick}`)!;
        const p2 = (fallback?.platformName || "").trim().toLowerCase();
        if (p2 && byPlatNick.has(`${p2}::${nick}`)) return byPlatNick.get(`${p2}::${nick}`)!;
        if (byPlatNick.has(`*::${nick}`)) return byPlatNick.get(`*::${nick}`)!;
      }
      return null;
    },
    [byId, byPlatNick],
  );

  const openWechatConfig = useCallback(
    (_accountId?: string) => {
      if (meRole === "admin") {
        onNavigate("ops-accounts");
      } else {
        onNavigate("my-settings");
      }
    },
    [meRole, onNavigate],
  );

  const openRelogin = useCallback(
    (
      target: string | Partial<AccountHealthItem>,
      opts?: { subType?: string; onSuccess?: (importedIds: string[]) => void },
    ) => {
      const targetId = typeof target === "string" ? target : String(target.id || "");
      const resolved = (targetId ? byId.get(targetId) : null) || (typeof target === "object" ? target : null);
      if (!resolved || !resolved.id) {
        onNotify("未找到对应业务账号，请前往「账号与授权」刷新后再试");
        return;
      }
      if (resolved.platform === "GongZhongHao") {
        openWechatConfig(resolved.id);
        return;
      }
      if (resolved.can_operate_node === false) {
        onNotify(
          `账号「${resolved.nickname || "该账号"}」归属${resolved.owner_name ? `「${resolved.owner_name}」` : "其他成员"}的本机执行端，需由其重新扫码登录`,
        );
        return;
      }
      const defaultSub =
        opts?.subType ||
        (resolved.last_login_sub_type === 2 ? "2" : "1");
      setScanSession({
        mode: "relogin",
        account: resolved as AccountHealthItem,
        platformCn: resolved.platform_name || resolved.platform || "抖音",
        subType: defaultSub,
        nodeId: localNodeId || undefined,
        onSuccess: opts?.onSuccess,
      });
    },
    [byId, localNodeId, onNotify, openWechatConfig],
  );

  const openNewAccountScan = useCallback(
    (
      platformCn: string,
      opts?: { subType?: string; nodeId?: string; onSuccess?: (importedIds: string[]) => void },
    ) => {
      setScanSession({
        mode: "new",
        account: null,
        platformCn: platformCn || "抖音",
        subType: opts?.subType || "1",
        nodeId: opts?.nodeId || localNodeId || undefined,
        onSuccess: opts?.onSuccess,
      });
    },
    [localNodeId],
  );

  const refreshAccountHealth = useCallback(() => {
    onRefresh();
  }, [onRefresh]);

  const handleScanSuccess = useCallback(
    (importedAccounts: Row[], session: GlobalScanSession) => {
      const importedIds = importedAccounts.map((a) => String(a.id || "")).filter(Boolean);
      const patchIds = new Set<string>(importedIds);
      if (session.mode === "relogin" && session.account?.id) {
        patchIds.add(session.account.id);
      }
      if (patchIds.size > 0) {
        const nowIso = new Date().toISOString();
        setOptimisticMap((prev) => {
          const next = { ...prev };
          for (const id of patchIds) {
            const matched = importedAccounts.find((a) => String(a.id || "") === id);
            next[id] = {
              login_status: String(matched?.login_status || "登录有效"),
              availability_status: String(matched?.availability_status || "ready"),
              availability_reason: String(matched?.availability_reason || "本机执行端在线且平台账号登录有效"),
              login_checked_at: nowIso,
              login_expired_at: null,
            };
          }
          return next;
        });
      }
      // Also kick a background refresh of /ops/accounts if needed + global version bump
      void api("/notifications?limit=10", { cache: "no-store" }).catch(() => {});
      onRefresh();
      session.onSuccess?.(importedIds);
    },
    [onRefresh],
  );

  const value = useMemo<AccountHealthCtxValue>(
    () => ({
      summary: effectiveSummary,
      accounts: mergedAccounts,
      expiredOperableAccounts,
      expiredReadonlyAccounts,
      getAccountHealth,
      openRelogin,
      openNewAccountScan,
      openWechatConfig,
      openLocalDeploy: onOpenDeploy,
      refreshAccountHealth,
    }),
    [
      effectiveSummary,
      mergedAccounts,
      expiredOperableAccounts,
      expiredReadonlyAccounts,
      getAccountHealth,
      openRelogin,
      openNewAccountScan,
      openWechatConfig,
      onOpenDeploy,
      refreshAccountHealth,
    ],
  );

  return (
    <AccountHealthContext.Provider value={value}>
      {children}
      {scanSession && (
        <GlobalReloginModal
          session={scanSession}
          localNodeReady={localNodeReady}
          remainingExpiredAccounts={expiredOperableAccounts.filter(
            (a) => a.id !== scanSession.account?.id,
          )}
          onNotify={onNotify}
          onOpenDeploy={() => {
            setScanSession(null);
            onOpenDeploy();
          }}
          onSuccess={(imported) => handleScanSuccess(imported, scanSession)}
          onSwitchToNext={(nextAcc) => {
            setScanSession({
              mode: "relogin",
              account: nextAcc,
              platformCn: nextAcc.platform_name || nextAcc.platform || "抖音",
              subType: nextAcc.last_login_sub_type === 2 ? "2" : "1",
              nodeId: localNodeId || undefined,
              onSuccess: scanSession.onSuccess,
            });
          }}
          onClose={() => setScanSession(null)}
        />
      )}
    </AccountHealthContext.Provider>
  );
}
