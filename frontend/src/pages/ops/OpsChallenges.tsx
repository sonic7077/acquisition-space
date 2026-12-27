import { Pagination, usePagination } from "../../components/Pagination";
import { useEffect, useRef, useState } from "react";
import { RefreshCw, QrCode, CheckCircle2, XCircle, ExternalLink } from "lucide-react";
import { api, post, type Row } from "../../api";
import { Badge, Card, Empty, Modal, Notice, fmt, safeHttpUrl } from "../../components/ui";
import AccountNameWithLogin from "../../components/AccountNameWithLogin";
import { type Ctx } from "../../context";

function opsPlatformPillClass(platform?: string, platformName?: string): string {
  const code = String(platform || "").toLowerCase();
  const name = String(platformName || "");
  if (code === "gongzhonghao" || name.includes("公众号")) return "is-wechat";
  if (code === "xiaohongshu" || name.includes("小红书")) return "is-xhs";
  if (code === "channels" || name.includes("视频号")) return "is-channels";
  if (code === "douyin" || name.includes("抖音")) return "is-douyin";
  if (code === "bili" || name.includes("哔哩") || name.includes("B站")) return "is-bili";
  return "is-default";
}

const challengeTypeLabel = (type?: string) =>
  type === "channels_face_verify"
    ? "视频号发布扫脸（仅已登录核验）"
    : type === "account_relogin"
      ? "账号重登链接（登录助手）"
      : "新号上号链接（登录助手）";

export default function OpsChallenges(c: Ctx) {
  const [challenges, setChallenges] = useState<Row[]>([]),
    [offlineTasks, setOfflineTasks] = useState<Row[]>([]),
    [qrItem, setQrItem] = useState<Row | null>(null),
    [iframeReady, setIframeReady] = useState(false),
    [elapsedSec, setElapsedSec] = useState(0),
    [pollCount, setPollCount] = useState(0),
    [pollHint, setPollHint] = useState(""),
    [polling, setPolling] = useState(false);
  const pollBusyRef = useRef(false);

  const load = () => {
    api<Row[]>("/ops/auth-challenges").then(setChallenges).catch(() => {});
    if (!c.can("ops-tasks")) { setOfflineTasks([]); return; }
    api<Row[]>("/ops/publish-tasks")
      .then((rows) => setOfflineTasks(rows.filter((r) => r.state === "WAITING_CLIENT_ONLINE")))
      .catch(() => {});
  };

  useEffect(() => {
    load();
  }, [c.version, c.can("ops-tasks")]);

  const pollChallengeItem = async (
    item: Row,
    opts?: { confirmRelogin?: boolean; manual?: boolean },
  ) => {
    if (!item?.id || pollBusyRef.current) return;
    pollBusyRef.current = true;
    if (opts?.manual) setPolling(true);
    try {
      const res = (await post(
        `/ops/auth-challenges/${item.id}/poll`,
        opts?.confirmRelogin ? { confirm_relogin: true } : {},
      )) as Row;
      setPollCount((n) => n + 1);
      if (res?.detected) {
        setQrItem(null);
        setPollHint("");
        c.notify(String(res.message || "已完成扫码授权并更新账号"));
        load();
        return;
      }
      if (opts?.manual) {
        setPollHint(String(res?.message || "暂未检测到新授权账号，请先完成手机扫码确认"));
      }
    } catch {
      if (opts?.manual) setPollHint("检测授权状态失败，请确认本机执行端在线后重试");
    } finally {
      pollBusyRef.current = false;
      if (opts?.manual) setPolling(false);
    }
  };

  useEffect(() => {
    if (!qrItem?.id || qrItem.challenge_type === "channels_face_verify" || qrItem.status !== "WAITING_SCAN") {
      return;
    }
    const active = qrItem;
    setIframeReady(false);
    setElapsedSec(0);
    setPollCount(0);
    setPollHint("");
    const pollTimer = window.setInterval(() => {
      if (document.visibilityState === "visible") {
        void pollChallengeItem(active);
      }
    }, 1500);
    const secTimer = window.setInterval(() => {
      setElapsedSec((s) => s + 1);
    }, 1000);
    return () => {
      window.clearInterval(pollTimer);
      window.clearInterval(secTimer);
    };
  }, [qrItem?.id, qrItem?.challenge_type, qrItem?.status]);

  const offlinePage = usePagination(offlineTasks);
  const challengePage = usePagination(challenges);
  return (
    <>
      <Notice>
        授权中心集中处理视频号云端扫脸验证二维码、Web 上号待办，以及「Web前端+本机渠道推广器」离线挂起任务的上线续跑；无需使用的待办可直接取消并回收登录链接。
      </Notice>

      {offlineTasks.length > 0 && (
        <Card title={`等待本机上线续跑的任务 · ${offlineTasks.length}`} subtitle="操作者电脑开机并启动本机渠道推广器代理后，可一键继续执行">
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>内容标题</th>
                  <th>平台 / 账号</th>
                  <th>计划时间</th>
                  <th>状态</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {offlinePage.items.map((t) => (
                  <tr key={t.id}>
                    <td>{t.title || "未命名稿件"}</td>
                    <td>
                      <AccountNameWithLogin
                        accountId={t.account_id}
                        nickname={t.account_nickname}
                        platform={t.platform}
                        showPlatform
                        variant="table"
                        onReloginSuccess={() => load()}
                      />
                    </td>
                    <td>{fmt(t.planned_at_utc)}</td>
                    <td>
                      <Badge value={t.state} />
                    </td>
                    <td>
                      <button
                        className="primary"
                        onClick={() =>
                          c.run(async () => {
                            await post(`/ops/publish-tasks/${t.id}/retry`, {});
                            load();
                          }, "已重新派发到本机渠道推广器")
                        }
                      >
                        本机已在线 · 立即续跑
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <Pagination label="待处理任务" state={offlinePage} />
        </Card>
      )}

      <Card
        title={`授权与验证挑战 · ${challenges.length}`}
        action={
          <button onClick={load}>
            <RefreshCw size={15} />
            刷新列表
          </button>
        }
      >
        {challenges.length ? (
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>类型</th>
                  <th>平台</th>
                  <th>关联账号</th>
                  <th>状态</th>
                  <th>过期时间</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {challengePage.items.map((ch) => (
                  <tr key={ch.id}>
                    <td><strong>{challengeTypeLabel(ch.challenge_type)}</strong></td>
                    <td>
                      <span className={`ops-platform-pill ${opsPlatformPillClass(ch.platform, ch.platform_name)}`}>
                        {ch.platform_name}
                      </span>
                    </td>
                    <td>
                      {ch.account_id || ch.account_nickname ? (
                        <AccountNameWithLogin
                          accountId={ch.account_id}
                          nickname={ch.account_nickname}
                          platform={ch.platform}
                          platformName={ch.platform_name}
                          variant="table"
                          emptyText="新账号"
                          onReloginSuccess={() => load()}
                        />
                      ) : (
                        "新账号"
                      )}
                    </td>
                    <td>
                      <Badge value={ch.status} />
                    </td>
                    <td>{fmt(ch.expires_at)}</td>
                    <td>
                      <div className="button-row">
                        {!["CANCELLED", "EXPIRED"].includes(ch.status) && (
                          <button className="text-button" onClick={() => setQrItem(ch)}>
                            <QrCode size={14} />
                            {ch.challenge_type === "channels_face_verify" ? "展示二维码" : "打开扫码登录"}
                          </button>
                        )}
                        {!["VERIFIED", "CANCELLED", "EXPIRED"].includes(ch.status) && (
                          <>
                            <button
                              className="text-button"
                              onClick={() =>
                                c.run(async () => {
                                  await post(`/ops/auth-challenges/${ch.id}/complete`, {});
                                  load();
                                }, "已标记为已验证")
                              }
                            >
                              <CheckCircle2 size={14} />
                              标记完成
                            </button>
                            <button
                              className="text-button"
                              onClick={() =>
                                c.run(async () => {
                                  await post(`/ops/auth-challenges/${ch.id}/cancel`, {});
                                  load();
                                }, "已取消待办并清理关联链接")
                              }
                            >
                              <XCircle size={14} />
                              取消待办
                            </button>
                          </>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty title="暂无待处理的授权挑战" body="当触发视频号扫脸验证或新增上号时，会在这里展示对应二维码。" />
        )}
        <Pagination label="授权挑战" state={challengePage} />
      </Card>

      {qrItem && (
        <Modal
          title={`${qrItem.platform_name}${qrItem.account_nickname ? ` · ${qrItem.account_nickname}` : ""} · ${qrItem.challenge_type === "channels_face_verify" ? "发布扫脸核验二维码" : "平台扫码登录"}`}
          onClose={() => {
            setQrItem(null);
            setPollHint("");
          }}
        >
          {qrItem.challenge_type === "channels_face_verify" ? (
            <>
              <div className="ops-qr-wrap">
                <img
                  src={`${qrItem.qr_endpoint}?v=${qrItem.id}`}
                  alt="授权验证二维码"
                  className="ops-qr-img"
                />
                <p className="muted">
                  请使用微信扫描上方二维码完成视频号发布扫脸核验（仅适用于当前登录仍有效的视频号账号）。
                </p>
              </div>
              <div className="modal-actions">
                <button
                  className="primary"
                  onClick={() =>
                    c.run(async () => {
                      await post(`/ops/auth-challenges/${qrItem.id}/complete`, {});
                      setQrItem(null);
                      load();
                    }, "已确认完成验证")
                  }
                >
                  我已完成手机确认
                </button>
              </div>
            </>
          ) : (
            <>
              <Notice>
                请在下方页面点击「获取登录二维码」，再用手机「{qrItem.platform_name}」App 直接扫码；授权成功后将自动关闭窗口，仅导入或更新本次扫码账号。
              </Notice>
              {safeHttpUrl(qrItem.iframe_url) ? (
                <div style={{ margin: "10px 0" }}>
                  <div
                    style={{
                      position: "relative",
                      height: 310,
                      overflow: "hidden",
                      border: "1px solid #e2e8f0",
                      borderRadius: 12,
                      background: "#fff",
                    }}
                  >
                    {!iframeReady && (
                      <div
                        style={{
                          position: "absolute",
                          inset: 0,
                          zIndex: 2,
                          display: "flex",
                          flexDirection: "column",
                          alignItems: "center",
                          justifyContent: "center",
                          gap: 8,
                          background: "rgba(255,255,255,0.94)",
                          color: "#334155",
                          fontSize: 13,
                        }}
                      >
                        <RefreshCw size={22} className="ops-spin" color="#2563eb" />
                        <span>正在加载「{qrItem.platform_name}」扫码页面…</span>
                      </div>
                    )}
                    <iframe
                      key={qrItem.id}
                      src={safeHttpUrl(qrItem.iframe_url)}
                      title={`${qrItem.platform_name}扫码登录`}
                      referrerPolicy="no-referrer"
                      onLoad={() => setIframeReady(true)}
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
                  </div>
                  <div
                    style={{
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                      flexWrap: "wrap",
                      gap: 8,
                      marginTop: 8,
                      padding: "8px 12px",
                      borderRadius: 8,
                      background: "#eff6ff",
                      border: "1px solid #bfdbfe",
                      fontSize: 12,
                      color: "#1e40af",
                    }}
                  >
                    <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                      {qrItem.status === "WAITING_SCAN" && <RefreshCw size={13} className="ops-spin" />}
                      {pollHint || `正在持续监听「${qrItem.platform_name}」授权结果 · 已等待 ${elapsedSec}s（第 ${pollCount} 次检测）`}
                    </span>
                    <a
                      href={safeHttpUrl(qrItem.iframe_url)}
                      target="_blank"
                      rel="noreferrer"
                      style={{ display: "inline-flex", alignItems: "center", gap: 4, whiteSpace: "nowrap" }}
                    >
                      <ExternalLink size={12} />
                      新标签页打开
                    </a>
                  </div>
                </div>
              ) : (
                <Notice>未能获取登录页地址，请取消后重新发起扫码。</Notice>
              )}
              <div className="modal-actions">
                <button
                  type="button"
                  disabled={polling || qrItem.status !== "WAITING_SCAN"}
                  onClick={() => void pollChallengeItem(qrItem, { manual: true })}
                >
                  <RefreshCw size={14} />
                  {polling ? "检测中…" : "立即检测授权结果"}
                </button>
                {qrItem.challenge_type === "account_relogin" && (
                  <button
                    type="button"
                    className="primary"
                    disabled={polling || qrItem.status !== "WAITING_SCAN"}
                    onClick={() => void pollChallengeItem(qrItem, { confirmRelogin: true, manual: true })}
                  >
                    我已完成重登 · 刷新该账号
                  </button>
                )}
              </div>
            </>
          )}
        </Modal>
      )}
    </>
  );
}