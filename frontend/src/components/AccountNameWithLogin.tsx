import type { MouseEvent } from "react";
import { KeyRound, QrCode, WifiOff } from "lucide-react";
import {
  formatExpiredDuration,
  formatRelativeAge,
  isLoginExpiredText,
  useAccountHealth,
} from "./AccountHealthContext";

export type AccountNameWithLoginProps = {
  accountId?: string | null;
  nickname?: string | null;
  platform?: string | null;
  platformName?: string | null;
  loginStatus?: string | null;
  availabilityStatus?: string | null;
  canOperateNode?: boolean;
  variant?: "inline" | "table" | "compact" | "pill";
  showPlatform?: boolean;
  strong?: boolean;
  emptyText?: string;
  onReloginSuccess?: (importedIds: string[]) => void;
  className?: string;
};

export default function AccountNameWithLogin({
  accountId,
  nickname,
  platform,
  platformName,
  loginStatus,
  availabilityStatus,
  canOperateNode,
  variant = "inline",
  showPlatform = false,
  strong = false,
  emptyText = "账号未记录",
  onReloginSuccess,
  className = "",
}: AccountNameWithLoginProps) {
  const { getAccountHealth, openRelogin, openWechatConfig, openLocalDeploy } = useAccountHealth();

  const live = getAccountHealth(accountId, { platform, platformName, nickname });
  const resolvedId = live?.id || accountId || "";
  const resolvedNick = (live?.nickname || nickname || "").trim();
  const resolvedPlatform = live?.platform || platform || "";
  const resolvedPlatformName = live?.platform_name || platformName || resolvedPlatform || "";
  const resolvedAvail = live?.availability_status || availabilityStatus || "";
  const resolvedLogin = live?.login_status || loginStatus || "";
  const resolvedCanOperate =
    live !== null ? live.can_operate_node : (canOperateNode ?? true);
  const isWechat = resolvedPlatform === "GongZhongHao" || resolvedPlatformName === "公众号";
  const isWechatApiError = Boolean(live?.wechat_api_error);

  const isInactive = ["disabled", "deleted", "removed", "promoter_disabled"].includes(resolvedAvail);
  const isNodeOffline = !isWechat && !isInactive && resolvedAvail === "node_offline";
  const isExpired =
    !isWechat &&
    !isInactive &&
    !isNodeOffline &&
    (resolvedAvail === "platform_expired" ||
      (!resolvedAvail && isLoginExpiredText(resolvedLogin)));

  if (!resolvedNick && !resolvedId) {
    return <span className={`acc-name-plain ${className}`}>{emptyText}</span>;
  }

  const displayName = resolvedNick || "未命名账号";
  const nameText =
    showPlatform && resolvedPlatformName ? `${resolvedPlatformName} · ${displayName}` : displayName;

  const expiredDuration = formatExpiredDuration(live?.login_expired_at);
  const checkedAge = formatRelativeAge(live?.login_checked_at);

  const expiredTooltip = [
    `账号「${displayName}」${resolvedLogin || "登录已失效"}`,
    expiredDuration,
    checkedAge ? `检测于 ${checkedAge}` : "",
    resolvedCanOperate
      ? "点击右侧角标立即扫码重登"
      : `归属${live?.owner_name ? `「${live.owner_name}」` : "其他成员"}，需由其重新扫码登录`,
  ]
    .filter(Boolean)
    .join(" · ");

  const offlineTooltip = [
    `账号「${displayName}」所属本机执行端离线`,
    live?.node_name ? `节点：${live.node_name}` : "",
    resolvedCanOperate ? "点击启动或配对本机执行端" : "",
  ]
    .filter(Boolean)
    .join(" · ");

  const handleReloginClick = (e: MouseEvent) => {
    e.stopPropagation();
    e.preventDefault();
    if (!resolvedId) return;
    openRelogin(
      live || {
        id: resolvedId,
        nickname: displayName,
        platform: resolvedPlatform,
        platform_name: resolvedPlatformName,
        login_status: resolvedLogin,
        availability_status: resolvedAvail || "platform_expired",
        can_operate_node: resolvedCanOperate,
      },
      { onSuccess: onReloginSuccess },
    );
  };

  const handleOfflineClick = (e: MouseEvent) => {
    e.stopPropagation();
    e.preventDefault();
    openLocalDeploy();
  };

  const handleWechatClick = (e: MouseEvent) => {
    e.stopPropagation();
    e.preventDefault();
    openWechatConfig(resolvedId || undefined);
  };

  if (isExpired) {
    return (
      <span
        className={`acc-name-wrap is-expired variant-${variant} ${className}`}
        data-account-id={resolvedId || undefined}
        data-account-expired="true"
        title={expiredTooltip}
      >
        <span className="acc-expired-dot" aria-hidden="true" />
        <span className={strong ? "acc-name-text strong" : "acc-name-text"}>{nameText}</span>
        {resolvedCanOperate && resolvedId ? (
          <button
            type="button"
            className="acc-login-badge"
            data-testid={`acc-login-badge-${resolvedId}`}
            aria-label={`重新登录 ${displayName}`}
            title={expiredTooltip}
            onClick={handleReloginClick}
          >
            <QrCode size={variant === "compact" ? 10 : 11} />
            <span>登录</span>
          </button>
        ) : (
          <span className="acc-login-badge readonly" title={expiredTooltip}>
            未登录
          </span>
        )}
      </span>
    );
  }

  if (isWechatApiError) {
    return (
      <span
        className={`acc-name-wrap is-expired variant-${variant} ${className}`}
        data-account-id={resolvedId || undefined}
        title={`公众号「${displayName}」官方 API 未配置或连通异常，点击前往配置`}
      >
        <span className="acc-expired-dot" aria-hidden="true" />
        <span className={strong ? "acc-name-text strong" : "acc-name-text"}>{nameText}</span>
        <button
          type="button"
          className="acc-login-badge wechat"
          aria-label={`配置公众号 ${displayName} API`}
          onClick={handleWechatClick}
        >
          <KeyRound size={variant === "compact" ? 10 : 11} />
          <span>配API</span>
        </button>
      </span>
    );
  }

  if (isNodeOffline) {
    return (
      <span
        className={`acc-name-wrap is-node-offline variant-${variant} ${className}`}
        data-account-id={resolvedId || undefined}
        title={offlineTooltip}
      >
        <span className={strong ? "acc-name-text strong" : "acc-name-text"}>{nameText}</span>
        {resolvedCanOperate ? (
          <button
            type="button"
            className="acc-login-badge offline"
            aria-label={`本机执行端离线，启动以使用 ${displayName}`}
            title={offlineTooltip}
            onClick={handleOfflineClick}
          >
            <WifiOff size={variant === "compact" ? 9 : 10} />
            <span>端离线</span>
          </button>
        ) : (
          <span className="acc-login-badge offline readonly" title={offlineTooltip}>
            端离线
          </span>
        )}
      </span>
    );
  }

  return (
    <span
      className={`acc-name-plain variant-${variant} ${strong ? "strong" : ""} ${className}`}
      data-account-id={resolvedId || undefined}
    >
      {nameText}
    </span>
  );
}
