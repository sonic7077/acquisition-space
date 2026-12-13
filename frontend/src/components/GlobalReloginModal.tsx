import { useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Download,
  ExternalLink,
  RefreshCw,
} from "lucide-react";
import { post, type Row } from "../api";
import { Modal, safeHttpUrl } from "./ui";
import type { AccountHealthItem } from "./AccountHealthContext";

const PLATFORMS = [
  ["抖音", "Douyin"],
  ["小红书", "XiaoHongShu"],
  ["视频号", "Channels"],
  ["哔哩哔哩", "Bili"],
];

export type GlobalScanSession = {
  mode: "relogin" | "new";
  account: AccountHealthItem | null;
  platformCn: string;
  subType: string;
  nodeId?: string;
  onSuccess?: (importedIds: string[]) => void;
};

export default function GlobalReloginModal({
  session,
  localNodeReady,
  remainingExpiredAccounts,
  onNotify,
  onOpenDeploy,
  onSuccess,
  onSwitchToNext,
  onClose,
}: {
  session: GlobalScanSession;
  localNodeReady: boolean;
  remainingExpiredAccounts: AccountHealthItem[];
  onNotify: (msg: string) => void;
  onOpenDeploy: () => void;
  onSuccess: (importedAccounts: Row[]) => void;
  onSwitchToNext: (nextAccount: AccountHealthItem) => void;
  onClose: () => void;
}) {
  const reloginAccount = session.mode === "relogin" ? session.account : null;
  const [selectedPlatform, setSelectedPlatform] = useState(session.platformCn || "抖音");
  const [channelsSubType, setChannelsSubType] = useState(session.subType || "1");
  const [challenge, setChallenge] = useState<Row | null>(null);
  const [creatingLogin, setCreatingLogin] = useState(false);
  const [iframeLoaded, setIframeLoaded] = useState(false);
  const [scanSuccessBanner, setScanSuccessBanner] = useState("");
  const [elapsedSec, setElapsedSec] = useState(0);
  const [pollCount, setPollCount] = useState(0);
  const [pollStatusText, setPollStatusText] = useState("");
  const [pollingNow, setPollingNow] = useState(false);

  const pollInflightRef = useRef(false);
  const loginReqSeqRef = useRef(0);
  const autoCloseTimerRef = useRef<number | null>(null);
  const latestChallengeRef = useRef<Row | null>(null);
  latestChallengeRef.current = challenge;

  const isNodeOffline =
    !localNodeReady ||
    (reloginAccount?.availability_status === "node_offline" && !localNodeReady);
  const isChannels = reloginAccount
    ? reloginAccount.platform === "Channels"
    : selectedPlatform === "视频号";

  const clearAutoClose = () => {
    if (autoCloseTimerRef.current !== null) {
      window.clearTimeout(autoCloseTimerRef.current);
      autoCloseTimerRef.current = null;
    }
  };

  async function requestLoginLink(
    plat: string,
    opts?: { subType?: string; forceNew?: boolean; cancelPrevious?: boolean },
  ) {
    clearAutoClose();
    const reqSeq = ++loginReqSeqRef.current;
    const prevChallenge = latestChallengeRef.current;
    const nextSubType = opts?.subType ?? channelsSubType ?? "1";
    const targetIsChannels = reloginAccount
      ? reloginAccount.platform === "Channels"
      : plat === "视频号";

    setSelectedPlatform(plat);
    setChannelsSubType(nextSubType);
    setChallenge(null);
    setCreatingLogin(true);
    setIframeLoaded(false);
    setScanSuccessBanner("");
    setElapsedSec(0);
    setPollCount(0);
    setPollStatusText("");

    if (opts?.cancelPrevious && prevChallenge?.id && prevChallenge.status === "WAITING_SCAN") {
      void post(`/ops/auth-challenges/${prevChallenge.id}/cancel`, {}).catch(() => {});
    }

    try {
      const ch = reloginAccount
        ? await post(`/ops/accounts/${reloginAccount.id}/login-link`, {
            ...(targetIsChannels ? { sub_type: Number(nextSubType) } : {}),
            ...(opts?.forceNew ? { force_new: true } : {}),
          })
        : await post("/ops/login-links", {
            platform: plat,
            ...(session.nodeId ? { node_id: session.nodeId } : {}),
            ...(targetIsChannels ? { sub_type: Number(nextSubType) } : {}),
          });
      if (loginReqSeqRef.current !== reqSeq) return;
      setChallenge(ch);
      setPollStatusText("");
    } catch (err: any) {
      if (loginReqSeqRef.current !== reqSeq) return;
      setPollStatusText(
        String(err?.message || "生成扫码登录页失败，请确认本机执行端与渠道推广器在线后重试"),
      );
    } finally {
      if (loginReqSeqRef.current === reqSeq) {
        setCreatingLogin(false);
      }
    }
  }

  // Trigger link fetch whenever the session target changes
  useEffect(() => {
    if (isNodeOffline) {
      setChallenge(null);
      setCreatingLogin(false);
      setScanSuccessBanner("");
      return;
    }
    void requestLoginLink(session.platformCn || "抖音", {
      subType: session.subType || "1",
    });
    return () => {
      loginReqSeqRef.current += 1;
      clearAutoClose();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [session.mode, session.account?.id, session.platformCn, session.subType, isNodeOffline]);

  async function pollChallengeOnce(
    ch: Row,
    opts?: { confirmRelogin?: boolean; manual?: boolean },
  ) {
    if (!ch?.id || pollInflightRef.current) return;
    pollInflightRef.current = true;
    if (opts?.manual) setPollingNow(true);
    try {
      const res = (await post(
        `/ops/auth-challenges/${ch.id}/poll`,
        opts?.confirmRelogin ? { confirm_relogin: true } : {},
      )) as Row;
      setPollCount((n) => n + 1);
      if (res?.detected) {
        const imported: Row[] = Array.isArray(res.imported_accounts) ? res.imported_accounts : [];
        const msg = String(
          res.message || (reloginAccount ? `已完成「${reloginAccount.nickname}」重登` : "已成功加入新业务账号"),
        );
        setScanSuccessBanner(msg);
        onNotify(msg);
        onSuccess(imported);
        // Auto-close quickly if no other expired accounts wait in queue; otherwise let operator continue batch relogin
        if (!reloginAccount || remainingExpiredAccounts.length === 0) {
          clearAutoClose();
          autoCloseTimerRef.current = window.setTimeout(() => {
            onClose();
          }, 900);
        }
        return;
      }
      if (res?.status === "CANCELLED" || res?.status === "EXPIRED") {
        setPollStatusText(String(res.message || "本次登录链接已失效，请重新生成"));
        setChallenge((prev) => (prev && prev.id === ch.id ? { ...prev, status: res.status } : prev));
        return;
      }
      if (opts?.manual) {
        setPollStatusText(
          String(res?.message || "暂未检测到新授权账号，请先在上方页面完成手机扫码确认"),
        );
      }
    } catch {
      if (opts?.manual) {
        setPollStatusText("检测本机授权状态失败，请确认本机执行端与渠道推广器在线后重试");
      }
    } finally {
      pollInflightRef.current = false;
      if (opts?.manual) setPollingNow(false);
    }
  }

  useEffect(() => {
    if (!challenge?.id || challenge.status !== "WAITING_SCAN" || scanSuccessBanner) return;
    const activeChallenge = challenge;
    const pollTimer = window.setInterval(() => {
      if (document.visibilityState === "visible") {
        void pollChallengeOnce(activeChallenge);
      }
    }, 1500);
    const secTimer = window.setInterval(() => {
      setElapsedSec((s) => s + 1);
    }, 1000);
    return () => {
      window.clearInterval(pollTimer);
      window.clearInterval(secTimer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [challenge?.id, challenge?.status, scanSuccessBanner]);

  const handleClose = () => {
    loginReqSeqRef.current += 1;
    clearAutoClose();
    onClose();
  };

  const nextExpired = remainingExpiredAccounts[0] || null;

  return (
    <Modal
      title={
        reloginAccount
          ? `扫码重登 · ${reloginAccount.nickname}（${reloginAccount.platform_name || selectedPlatform}）`
          : `扫码新增业务账号 · ${selectedPlatform}`
      }
      onClose={handleClose}
    >
      {isNodeOffline ? (
        <div
          style={{
            display: "flex",
            flexDirection: "column",
            alignItems: "center",
            gap: 12,
            padding: "22px 16px",
            textAlign: "center",
          }}
        >
          <AlertTriangle size={34} color="#d97706" />
          <strong style={{ fontSize: 15 }}>当前电脑的本机执行端未在线</strong>
          <p className="muted" style={{ margin: 0, maxWidth: 420, fontSize: 13, lineHeight: 1.55 }}>
            生成「{reloginAccount ? reloginAccount.nickname : selectedPlatform}」扫码登录页需要本机执行端与渠道推广器保持在线。请先启动或配对本机执行端，再一键扫码重登。
          </p>
          <div className="modal-actions" style={{ justifyContent: "center", marginTop: 6 }}>
            <button type="button" onClick={handleClose}>
              稍后再说
            </button>
            <button type="button" className="primary" onClick={onOpenDeploy}>
              <Download size={14} />
              启动 / 配对本机执行端
            </button>
          </div>
        </div>
      ) : (
        <div>
          {/* Platform selector (for new account) or Channels subType switcher (for both new & relogin) */}
          {(!reloginAccount || isChannels) && (
            <div
              style={{
                display: "flex",
                alignItems: "center",
                justifyContent: "space-between",
                flexWrap: "wrap",
                gap: 8,
                marginBottom: 10,
              }}
            >
              {!reloginAccount ? (
                <div className="button-row" style={{ gap: 6, flexWrap: "wrap" }}>
                  {PLATFORMS.map(([cn]) => {
                    const active = selectedPlatform === cn;
                    return (
                      <button
                        key={cn}
                        type="button"
                        className={active ? "primary" : undefined}
                        disabled={creatingLogin && active}
                        onClick={() => {
                          if (active && challenge) return;
                          void requestLoginLink(cn, { subType: "1", cancelPrevious: true });
                        }}
                        style={{ padding: "5px 12px", fontSize: 13 }}
                      >
                        {cn}
                      </button>
                    );
                  })}
                </div>
              ) : (
                <span className="muted" style={{ fontSize: 12 }}>
                  登录方式：
                </span>
              )}
              {isChannels && (
                <div className="button-row" style={{ gap: 4 }}>
                  {(
                    [
                      ["1", "视频号助手"],
                      ["2", "带货助手"],
                    ] as const
                  ).map(([val, label]) => (
                    <button
                      key={val}
                      type="button"
                      className={channelsSubType === val ? "primary" : undefined}
                      onClick={() => {
                        if (channelsSubType === val && challenge) return;
                        void requestLoginLink("视频号", {
                          subType: val,
                          forceNew: true,
                          cancelPrevious: true,
                        });
                      }}
                      style={{ padding: "3px 9px", fontSize: 12 }}
                    >
                      {label}
                    </button>
                  ))}
                </div>
              )}
            </div>
          )}

          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(3, minmax(0, 1fr))",
              gap: 8,
              padding: "8px 10px",
              borderRadius: 10,
              background: "#f8fafc",
              border: "1px solid #e2e8f0",
              fontSize: 12,
              color: "#334155",
              marginBottom: 10,
            }}
          >
            <div>
              <strong>1. 加载官方扫码页</strong>
              <div className="muted" style={{ fontSize: 11 }}>
                {challenge?.reused ? "已秒速复用有效码" : "约 1~3 秒生成"}
              </div>
            </div>
            <div>
              <strong>2. 手机 App 扫码确认</strong>
              <div className="muted" style={{ fontSize: 11 }}>
                用「{challenge?.platform_name || selectedPlatform}」直接扫
              </div>
            </div>
            <div>
              <strong>3. 自动刷新全站状态</strong>
              <div className="muted" style={{ fontSize: 11 }}>
                确认后约 5~10 秒自动生效
              </div>
            </div>
          </div>

          <div
            style={{
              position: "relative",
              height: 310,
              overflow: "hidden",
              border: "1px solid #e2e8f0",
              borderRadius: 12,
              background: "#fff",
              margin: "8px 0",
            }}
          >
            {scanSuccessBanner ? (
              <div
                style={{
                  position: "absolute",
                  inset: 0,
                  display: "flex",
                  flexDirection: "column",
                  alignItems: "center",
                  justifyContent: "center",
                  gap: 10,
                  background: "#f0fdf4",
                  color: "#166534",
                  padding: 20,
                  textAlign: "center",
                }}
              >
                <CheckCircle2 size={42} color="#16a34a" />
                <strong style={{ fontSize: 16 }}>{scanSuccessBanner}</strong>
                {reloginAccount && nextExpired ? (
                  <>
                    <span style={{ fontSize: 13 }}>
                      还有 <strong>{remainingExpiredAccounts.length}</strong> 个账号未登录，可直接连续扫码：
                    </span>
                    <div className="button-row" style={{ marginTop: 4 }}>
                      <button type="button" onClick={handleClose}>
                        完成并关闭
                      </button>
                      <button
                        type="button"
                        className="primary"
                        onClick={() => onSwitchToNext(nextExpired)}
                      >
                        继续登录「{nextExpired.nickname}」
                        <ArrowRight size={14} />
                      </button>
                    </div>
                  </>
                ) : (
                  <span style={{ fontSize: 13 }}>全站状态已刷新，即将自动关闭窗口…</span>
                )}
              </div>
            ) : (
              <>
                {(creatingLogin || (challenge?.iframe_url && !iframeLoaded)) && (
                  <div
                    style={{
                      position: "absolute",
                      inset: 0,
                      zIndex: 2,
                      display: "flex",
                      flexDirection: "column",
                      alignItems: "center",
                      justifyContent: "center",
                      gap: 10,
                      background: "rgba(255, 255, 255, 0.94)",
                      color: "#334155",
                      fontSize: 13,
                    }}
                  >
                    <RefreshCw size={24} className="ops-spin" color="#2563eb" />
                    <strong>
                      {creatingLogin
                        ? `正在向本机执行端申请「${selectedPlatform}」专属扫码页…`
                        : `正在加载「${challenge?.platform_name || selectedPlatform}」扫码页面…`}
                    </strong>
                    <span className="muted" style={{ fontSize: 12 }}>
                      通常需要 1~3 秒，请稍候
                    </span>
                  </div>
                )}
                {safeHttpUrl(challenge?.iframe_url) ? (
                  <iframe
                    key={challenge?.id}
                    src={safeHttpUrl(challenge?.iframe_url)}
                    title={`${challenge?.platform_name || selectedPlatform}扫码登录`}
                    referrerPolicy="no-referrer"
                    onLoad={() => setIframeLoaded(true)}
                    style={{
                      width: "58.82%",
                      height: 300,
                      margin: "-82px auto 0",
                      display: "block",
                      border: "none",
                      transform: "scale(1.7)",
                      transformOrigin: "top center",
                      background: "#fff",
                    }}
                  />
                ) : (
                  !creatingLogin && (
                    <div
                      style={{
                        height: "100%",
                        display: "flex",
                        flexDirection: "column",
                        alignItems: "center",
                        justifyContent: "center",
                        gap: 10,
                        padding: 20,
                        color: "#92400e",
                        textAlign: "center",
                      }}
                    >
                      <AlertTriangle size={24} color="#d97706" />
                      <span>{pollStatusText || "未能获取扫码登录页，请重试"}</span>
                      <button
                        type="button"
                        className="primary"
                        onClick={() =>
                          void requestLoginLink(selectedPlatform, {
                            subType: channelsSubType,
                            forceNew: true,
                          })
                        }
                      >
                        重新获取扫码页
                      </button>
                    </div>
                  )
                )}
              </>
            )}
          </div>

          {challenge && !scanSuccessBanner && (
            <div
              style={{
                display: "flex",
                alignItems: "center",
                justifyContent: "space-between",
                flexWrap: "wrap",
                gap: 8,
                padding: "8px 12px",
                borderRadius: 8,
                background: "#eff6ff",
                border: "1px solid #bfdbfe",
                fontSize: 12,
                color: "#1e40af",
              }}
            >
              <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                {challenge.status === "WAITING_SCAN" && <RefreshCw size={13} className="ops-spin" />}
                {pollStatusText ||
                  `正在持续监听「${challenge.platform_name || selectedPlatform}」授权结果 · 已等待 ${elapsedSec}s（第 ${pollCount} 次检测）`}
              </span>
              {safeHttpUrl(challenge.iframe_url) && (
                <a
                  href={safeHttpUrl(challenge.iframe_url)}
                  target="_blank"
                  rel="noreferrer"
                  style={{ display: "inline-flex", alignItems: "center", gap: 4, whiteSpace: "nowrap" }}
                >
                  <ExternalLink size={12} />
                  新标签页打开
                </a>
              )}
            </div>
          )}

          {(challenge?.platform === "Bili" || selectedPlatform === "哔哩哔哩") && (
            <div
              style={{
                marginTop: 8,
                padding: "8px 12px",
                borderRadius: 8,
                background: "#fffbeb",
                border: "1px solid #fde68a",
                color: "#92400e",
                fontSize: 12,
              }}
            >
              提示：哔哩哔哩在执行端后台取码偶发延迟；如超过 15 秒未出码，可直接在本机发布端内登录，1 分钟内心跳会自动同步恢复状态。
            </div>
          )}

          {!scanSuccessBanner && (
            <div className="modal-actions">
              {challenge && (
                <button
                  type="button"
                  onClick={async () => {
                    try {
                      await post(`/ops/auth-challenges/${challenge.id}/cancel`, {});
                      onNotify("已取消待办并回收上号链接");
                    } catch {
                      // ignore cancel failure on close
                    }
                    handleClose();
                  }}
                >
                  取消并回收链接
                </button>
              )}
              {challenge && reloginAccount && (
                <button
                  type="button"
                  disabled={creatingLogin}
                  onClick={() =>
                    void requestLoginLink(selectedPlatform, {
                      subType: channelsSubType,
                      forceNew: true,
                      cancelPrevious: true,
                    })
                  }
                >
                  刷新二维码
                </button>
              )}
              {challenge && (
                <button
                  type="button"
                  disabled={pollingNow || challenge.status !== "WAITING_SCAN"}
                  onClick={() => void pollChallengeOnce(challenge, { manual: true })}
                >
                  <RefreshCw size={14} className={pollingNow ? "ops-spin" : undefined} />
                  {pollingNow ? "检测中…" : "立即检测"}
                </button>
              )}
              {challenge && reloginAccount && (
                <button
                  type="button"
                  className="primary"
                  disabled={pollingNow || challenge.status !== "WAITING_SCAN"}
                  onClick={() =>
                    void pollChallengeOnce(challenge, { confirmRelogin: true, manual: true })
                  }
                >
                  我已完成重登 · 刷新状态
                </button>
              )}
            </div>
          )}
        </div>
      )}
    </Modal>
  );
}
