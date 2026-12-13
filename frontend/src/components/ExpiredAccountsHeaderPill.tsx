import { useEffect, useRef, useState } from "react";
import { AlertTriangle, QrCode, RefreshCw } from "lucide-react";
import {
  formatExpiredDuration,
  useAccountHealth,
} from "./AccountHealthContext";

export default function ExpiredAccountsHeaderPill({
  onGoAccounts,
}: {
  onGoAccounts: () => void;
}) {
  const {
    expiredOperableAccounts,
    expiredReadonlyAccounts,
    openRelogin,
    refreshAccountHealth,
  } = useAccountHealth();
  const [open, setOpen] = useState(false);
  const wrapRef = useRef<HTMLDivElement>(null);

  const count = expiredOperableAccounts.length;
  const readonlyCount = expiredReadonlyAccounts.length;

  useEffect(() => {
    if (!open) return;
    const onDown = (event: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(event.target as Node)) {
        setOpen(false);
      }
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [open]);

  if (count === 0 && readonlyCount === 0) {
    return null;
  }

  return (
    <div className="acc-expired-pill-wrap" ref={wrapRef}>
      <button
        type="button"
        className={`acc-expired-pill ${count > 0 ? "operable" : "readonly"}`}
        data-testid="expired-accounts-header-pill"
        aria-label={count > 0 ? `${count} 个业务账号未登录，点击立即扫码登录` : `${readonlyCount} 个团队业务账号未登录`}
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
      >
        <AlertTriangle size={14} />
        <span>{count > 0 ? `${count} 个账号未登录` : `团队 ${readonlyCount} 账号未登录`}</span>
      </button>

      {open && (
        <div className="acc-expired-popover" role="dialog" aria-label="未登录业务账号快捷处理">
          <div className="acc-expired-popover-head">
            <div>
              <strong>未登录业务账号提醒</strong>
              <small className="muted">
                {count > 0
                  ? `${count} 个需立即扫码重登${readonlyCount > 0 ? ` · 另有 ${readonlyCount} 个他人账号` : ""}`
                  : `团队内 ${readonlyCount} 个他人账号当前未登录`}
              </small>
            </div>
            <div className="button-row" style={{ gap: 4 }}>
              <button
                type="button"
                className="text-button"
                title="立即刷新状态"
                onClick={() => refreshAccountHealth()}
              >
                <RefreshCw size={13} />
              </button>
              <button type="button" className="text-button" onClick={() => setOpen(false)}>
                关闭
              </button>
            </div>
          </div>

          <div className="acc-expired-popover-list">
            {expiredOperableAccounts.map((acc) => {
              const dur = formatExpiredDuration(acc.login_expired_at);
              return (
                <div className="acc-expired-popover-item" key={acc.id}>
                  <div className="acc-expired-popover-info">
                    <div className="acc-expired-popover-name">
                      <span className="acc-expired-dot" aria-hidden="true" />
                      <strong>{acc.nickname}</strong>
                      <span className="acc-expired-plat">{acc.platform_name}</span>
                    </div>
                    <small className="muted">
                      {acc.login_status || "登录失效"}
                      {dur ? ` · ${dur}` : ""}
                      {acc.node_name ? ` · ${acc.node_name}` : ""}
                    </small>
                  </div>
                  <button
                    type="button"
                    className="acc-login-badge"
                    onClick={() => {
                      setOpen(false);
                      openRelogin(acc);
                    }}
                  >
                    <QrCode size={11} />
                    <span>登录</span>
                  </button>
                </div>
              );
            })}

            {expiredReadonlyAccounts.map((acc) => (
              <div className="acc-expired-popover-item is-readonly" key={acc.id}>
                <div className="acc-expired-popover-info">
                  <div className="acc-expired-popover-name">
                    <span className="acc-expired-dot" aria-hidden="true" />
                    <strong>{acc.nickname}</strong>
                    <span className="acc-expired-plat">{acc.platform_name}</span>
                  </div>
                  <small className="muted">
                    归属：{acc.owner_name || "其他成员"} · 需由其本人扫码重登
                  </small>
                </div>
                <span className="acc-login-badge readonly">他人账号</span>
              </div>
            ))}
          </div>

          <div className="acc-expired-popover-foot">
            {count > 0 && (
              <button
                type="button"
                className="primary"
                style={{ padding: "5px 10px", fontSize: 12 }}
                onClick={() => {
                  setOpen(false);
                  openRelogin(expiredOperableAccounts[0]);
                }}
              >
                <QrCode size={13} />
                {count > 1 ? `立即逐个扫码登录（共 ${count} 个）` : "立即扫码登录"}
              </button>
            )}
            <button
              type="button"
              className="text-button"
              onClick={() => {
                setOpen(false);
                onGoAccounts();
              }}
            >
              前往账号与授权
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
