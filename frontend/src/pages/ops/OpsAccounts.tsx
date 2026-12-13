import { Pagination, usePagination } from "../../components/Pagination";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import {
  RefreshCw,
  ShieldCheck,
  QrCode,
  Trash2,
  MessageSquarePlus,
  Plus,
  Download,
  ExternalLink,
  CheckCircle2,
  AlertTriangle,
} from "lucide-react";
import { api, post, type Row } from "../../api";
import { Badge, Card, Empty, Field, Modal, Notice, getError, safeHttpUrl } from "../../components/ui";
import ExecutorNodesPanel from "../../components/ExecutorNodesPanel";
import AgentDeployModal from "../../components/AgentDeployModal";
import LocalNodeDeployBanner, { useLocalNodeStatus } from "../../components/LocalNodeDeployBanner";
import { type Ctx } from "../../context";

const PLATFORMS = [
  ["抖音", "Douyin"],
  ["小红书", "XiaoHongShu"],
  ["视频号", "Channels"],
  ["哔哩哔哩", "Bili"],
];

const isLoginExpired = (status?: string) =>
  /失效|过期|未登录|离线|移除|invalid|expired/i.test(String(status || ""));

export default function OpsAccounts(c: Ctx) {
  const [accounts, setAccounts] = useState<Row[]>([]),
    [nodesInfo, setNodesInfo] = useState<Row | null>(null),
    [includeRemoved, setIncludeRemoved] = useState(false),
    [filterAvailability, setFilterAvailability] = useState(""),
    [deployOpen, setDeployOpen] = useState(false),
    [loginModal, setLoginModal] = useState(false),
    [reloginAccount, setReloginAccount] = useState<Row | null>(null),
    [selectedPlatform, setSelectedPlatform] = useState("抖音"),
    [channelsSubType, setChannelsSubType] = useState("1"),
    [challenge, setChallenge] = useState<Row | null>(null),
    [creatingLogin, setCreatingLogin] = useState(false),
    [iframeLoaded, setIframeLoaded] = useState(false),
    [scanSuccessBanner, setScanSuccessBanner] = useState(""),
    [elapsedSec, setElapsedSec] = useState(0),
    [pollCount, setPollCount] = useState(0),
    [pollStatusText, setPollStatusText] = useState(""),
    [pollingNow, setPollingNow] = useState(false),
    [highlightedAccountIds, setHighlightedAccountIds] = useState<string[]>([]),
    [removeTarget, setRemoveTarget] = useState<Row | null>(null),
    [removeError, setRemoveError] = useState(""),
    [removingAccount, setRemovingAccount] = useState(false),
    [remarkTarget, setRemarkTarget] = useState<Row | null>(null),
    [dupData, setDupData] = useState<Row | null>(null),
    [offlineAccountTarget, setOfflineAccountTarget] = useState<Row | null>(null),
    [softDeleteTarget, setSoftDeleteTarget] = useState<Row | null>(null),
    [hardDeleteTarget, setHardDeleteTarget] = useState<Row | null>(null),
    [wechatModal, setWechatModal] = useState<{ mode: "create" | "edit"; account?: Row } | null>(null),
    [wxName, setWxName] = useState(""),
    [wxCredMode, setWxCredMode] = useState<"system" | "custom">("custom"),
    [wxAppId, setWxAppId] = useState(""),
    [wxAppSecret, setWxAppSecret] = useState(""),
    [wxAuthor, setWxAuthor] = useState(""),
    [wxCertified, setWxCertified] = useState(false),
    [wxComment, setWxComment] = useState(false),
    [wxRemark, setWxRemark] = useState(""),
    [wxVerifyNow, setWxVerifyNow] = useState(true),
    [wxError, setWxError] = useState(""),
    [wxSaving, setWxSaving] = useState(false),
    [busy, setBusy] = useState(false);
  const pollInflightRef = useRef(false);
  const loginReqSeqRef = useRef(0);
  const loadSeqRef = useRef(0);

  const load = useCallback(
    (
      showRemoved = includeRemoved,
      avail = filterAvailability,
    ) => {
      const seq = ++loadSeqRef.current;
      const params = new URLSearchParams();
      if (showRemoved) params.set("include_removed", "true");
      if (avail) params.set("availability_status", avail);
      const q = params.toString() ? `?${params.toString()}` : "";
      api<Row[]>(`/ops/accounts${q}`)
        .then((rows) => {
          if (loadSeqRef.current === seq) setAccounts(rows);
        })
        .catch(() => {});
      api<Row>("/ops/nodes")
        .then((info) => {
          if (loadSeqRef.current === seq) setNodesInfo(info);
        })
        .catch(() => {});
    },
    [includeRemoved, filterAvailability],
  );

  const handleDeployed = useCallback(() => {
    load();
  }, [load]);

  useEffect(() => {
    load(includeRemoved, filterAvailability);
  }, [c.version, includeRemoved, filterAvailability, load]);

  const localState = useLocalNodeStatus(nodesInfo, c.me?.id);
  const myNode: Row | null = localState.localNode || nodesInfo?.my_node || null;
  const allowHardDelete = Boolean(nodesInfo?.allow_account_hard_delete) && c.me.role === "admin";
  const localReady = localState.status === "local_ready" || Boolean(myNode && myNode.status === "online");

  async function syncMyAccounts() {
    setBusy(true);
    await c.run(async () => {
      const res = await post("/ops/accounts/sync", {
        ...(localState.localNode?.id ? { node_id: localState.localNode.id } : {}),
      });
      setAccounts(res.accounts || []);
      load();
    }, "已从本机发布端同步业务账号");
    setBusy(false);
  }

  async function openChannelScan(
    plat: string,
    opts?: { subType?: string; relogin?: Row | null; cancelPrevious?: boolean },
  ) {
    const reqSeq = ++loginReqSeqRef.current;
    const prevChallenge = challenge;
    const nextSubType = opts?.subType ?? channelsSubType ?? "1";
    const targetRelogin = opts?.relogin ?? null;
    const isChannels = targetRelogin ? targetRelogin.platform === "Channels" : plat === "视频号";

    setReloginAccount(targetRelogin);
    setSelectedPlatform(plat);
    setChannelsSubType(nextSubType);
    setLoginModal(true);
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
      const ch = targetRelogin
        ? await post(
            `/ops/accounts/${targetRelogin.id}/login-link`,
            isChannels ? { sub_type: Number(nextSubType) } : {},
          )
        : await post("/ops/login-links", {
            platform: plat,
            ...(localState.localNode?.id ? { node_id: localState.localNode.id } : {}),
            ...(isChannels ? { sub_type: Number(nextSubType) } : {}),
          });
      if (loginReqSeqRef.current !== reqSeq) return;
      setChallenge(ch);
      setPollStatusText("");
    } catch (err: any) {
      if (loginReqSeqRef.current !== reqSeq) return;
      setPollStatusText(String(err?.message || "生成扫码登录页失败，请确认本机执行端在线后重试"));
    } finally {
      if (loginReqSeqRef.current === reqSeq) {
        setCreatingLogin(false);
      }
    }
  }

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
        const importedIds = imported.map((a) => String(a.id || "")).filter(Boolean);
        const msg = String(res.message || "已成功加入新业务账号");
        setScanSuccessBanner(msg);
        c.notify(msg);
        load();
        if (importedIds.length > 0) {
          setHighlightedAccountIds(importedIds);
          window.setTimeout(() => {
            setHighlightedAccountIds((prev) => prev.filter((id) => !importedIds.includes(id)));
          }, 5000);
        }
        window.setTimeout(() => {
          setLoginModal(false);
          setChallenge(null);
          setReloginAccount(null);
          setScanSuccessBanner("");
          setPollStatusText("");
        }, 700);
        return;
      }
      if (res?.status === "CANCELLED" || res?.status === "EXPIRED") {
        setPollStatusText(String(res.message || "本次登录链接已失效，请重新生成"));
        setChallenge((prev) => (prev && prev.id === ch.id ? { ...prev, status: res.status } : prev));
        return;
      }
      if (opts?.manual) {
        setPollStatusText(String(res?.message || "暂未检测到新授权账号，请先在上方页面完成手机扫码确认"));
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
    if (!loginModal || !challenge?.id || challenge.status !== "WAITING_SCAN" || scanSuccessBanner) return;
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
  }, [loginModal, challenge?.id, challenge?.status, scanSuccessBanner]);

  async function submitRemoveAccount(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!removeTarget || removingAccount) return;
    const f = new FormData(e.currentTarget);
    setRemoveError("");
    setRemovingAccount(true);
    try {
      const res = (await post(`/ops/accounts/${removeTarget.id}/remove`, {
        confirm: true,
        confirm_nickname: String(f.get("confirm_nickname") || ""),
        cancel_pending: f.get("cancel_pending") === "on",
      })) as Row;
      setRemoveTarget(null);
      setRemoveError("");
      c.notify(
        res?.already_missing_on_client
          ? "本机执行端已无该账号，已同步标记为已移除（历史记录已保留）"
          : "已从本机执行端移除该账号托管（历史记录已保留）",
      );
      load();
    } catch (err) {
      setRemoveError(getError(err));
    } finally {
      setRemovingAccount(false);
    }
  }

  async function submitRemark(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!remarkTarget) return;
    const f = new FormData(e.currentTarget);
    await c.run(async () => {
      await post(`/ops/accounts/${remarkTarget.id}/remark`, {
        remark: String(f.get("remark") || ""),
      });
      setRemarkTarget(null);
      load();
    }, "账号备注已更新");
  }

  function openWechatModal(account?: Row) {
    setWxError("");
    if (account) {
      setWechatModal({ mode: "edit", account });
      setWxName(String(account.nickname || ""));
      const isCustom = account.wechat_cred_source === "account";
      setWxCredMode(isCustom ? "custom" : "system");
      setWxAppId(isCustom && account.vendor_uid && !String(account.vendor_uid).startsWith("wxmp_") ? String(account.vendor_uid) : "");
      setWxAppSecret("");
      setWxAuthor(String(account.wechat_author || ""));
      setWxCertified(Boolean(account.wechat_certified));
      setWxComment(Boolean(account.wechat_need_open_comment));
      setWxRemark(String(account.remark || ""));
      setWxVerifyNow(true);
    } else {
      setWechatModal({ mode: "create" });
      setWxName("");
      setWxCredMode("custom");
      setWxAppId("");
      setWxAppSecret("");
      setWxAuthor("");
      setWxCertified(false);
      setWxComment(false);
      setWxRemark("");
      setWxVerifyNow(true);
    }
  }

  async function submitWechatAccount(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!wechatModal || wxSaving) return;
    setWxSaving(true);
    setWxError("");
    try {
      const payload = {
        nickname: wxName.trim(),
        app_id: wxCredMode === "custom" ? wxAppId.trim() : "",
        app_secret: wxCredMode === "custom" ? wxAppSecret.trim() : "",
        author: wxAuthor.trim(),
        certified: wxCertified,
        need_open_comment: wxComment,
        remark: wxRemark.trim(),
        verify: wxVerifyNow,
      };
      const res = await c.run(async () => {
        try {
          if (wechatModal.mode === "edit" && wechatModal.account) {
            return await api<Row>(`/ops/accounts/${wechatModal.account.id}/wechat`, {
              method: "PUT",
              body: JSON.stringify(payload),
            });
          }
          return await post("/ops/accounts/wechat", payload);
        } catch (err) {
          setWxError(getError(err));
          throw err;
        }
      });
      if (res) {
        if (res.verify_warning) {
          c.notify(`公众号已保存，但连通测试未通过：${res.verify_warning}`);
        } else {
          c.notify(wechatModal.mode === "edit" ? `公众号「${res.nickname}」配置已更新` : `公众号「${res.nickname}」已接入`);
        }
        setWechatModal(null);
        load();
      }
    } finally {
      setWxSaving(false);
    }
  }

  const accountPage = usePagination(accounts, JSON.stringify([includeRemoved, filterAvailability]));

  return (
    <>
      <LocalNodeDeployBanner
        ctx={c}
        scene="同步业务账号、扫码新增账号与账号诊断"
        nodesInfo={nodesInfo}
        onDeployed={handleDeployed}
      />
      <Notice>
        业务账号归属于当前登录用户而非单个执行节点：移除或卸载节点不会删除任何业务账号与发布历史；您可在多台电脑部署本机执行端，实时操作将自动通过当前电脑的本机节点完成。
      </Notice>

      <Card
        title="我的本机执行端"
        subtitle={
          localState.localNode
            ? `当前本机：${localState.localNode.name} · 127.0.0.1:${localState.localNode.local_port || 18899} · 状态：${localState.localNode.status === "online" ? "在线就绪" : "当前异常/离线"}`
            : localState.status === "local_port_conflict"
              ? `本机服务端口 ${localState.localProbe?.local_port || 18899} 正被其他服务占用（${localState.localProbe?.server_url || "其他环境"}），请在上方点击「确定，尝试启动」或修改端口`
              : localState.status === "local_installed_stopped"
                ? `检测到本机已安装执行端，但服务（端口 ${localState.preferredPort}）未启动，请在上方点击「确定，启动服务」`
                : myNode
                  ? `当前电脑未部署本机节点（其他设备节点：${myNode.name}）`
                  : "尚未部署本机执行端，请先安装并配对以启用同步账号、零上传选片与自动发布"
        }
        action={
          <div className="button-row">
            <button type="button" onClick={() => setDeployOpen(true)}>
              <Download size={15} />
              {localState.localNode ? "管理 / 重新配对本机" : "立即部署本机执行端"}
            </button>
            <button
              type="button"
              className="primary"
              disabled={busy || !localReady}
              onClick={syncMyAccounts}
            >
              <RefreshCw size={15} />
              同步业务账号
            </button>
          </div>
        }
      >
        <div className="button-row" style={{ alignItems: "center", flexWrap: "wrap" }}>
          <Badge value={myNode?.status || "offline"} />
          {myNode ? (
            <small className="muted">
              版本 {myNode.vcat_version || "—"} · 排队 {myNode.queued_commands ?? 0} · 执行中 {myNode.running_commands ?? 0}
            </small>
          ) : (
            <small className="muted">完成本机配对后即可在此一键同步业务账号。</small>
          )}
        </div>
      </Card>

      <Card
        title={`平台业务账号 · ${accounts.length}`}
        subtitle="账号就绪后，可在「发布任务」中选择对应账号"
        action={
          <div className="button-row" style={{ flexWrap: "wrap", gap: 6 }}>
            <span className="muted" style={{ fontSize: 12, marginRight: 2 }}>扫码新增：</span>
            {PLATFORMS.map(([cn]) => (
              <button
                key={cn}
                type="button"
                disabled={busy || creatingLogin || !myNode || myNode.status !== "online"}
                onClick={() => void openChannelScan(cn, { subType: "1" })}
                style={{ padding: "5px 10px", fontSize: 13 }}
              >
                <Plus size={13} />
                {cn}
              </button>
            ))}
            <button
              type="button"
              className="primary"
              disabled={busy}
              onClick={() => openWechatModal()}
              style={{ padding: "5px 10px", fontSize: 13 }}
            >
              <Plus size={13} />
              接入公众号（官方API）
            </button>
            {c.me.role === "admin" && (
              <button
                type="button"
                onClick={() =>
                  c.run(async () => {
                    setDupData(await api("/ops/accounts/duplicates"));
                  })
                }
              >
                重复账号检查
              </button>
            )}
          </div>
        }
      >
        <div className="ops-filter-bar" style={{ marginBottom: 12 }}>
          <select
            aria-label="按可用态筛选"
            value={filterAvailability}
            onChange={(e) => setFilterAvailability(e.target.value)}
          >
            <option value="">全部可用态</option>
            <option value="ready">就绪可发</option>
            <option value="platform_expired">平台登录失效</option>
            <option value="node_offline">执行端离线</option>
            <option value="disabled">已下线禁用</option>
          </select>
          <label className="check-row">
            <input
              type="checkbox"
              checked={includeRemoved}
              onChange={(e) => setIncludeRemoved(e.target.checked)}
            />
            显示已移除/逻辑删除
          </label>
          {(filterAvailability || includeRemoved) && (
            <button
              type="button"
              className="text-button"
              onClick={() => {
                setFilterAvailability("");

                setIncludeRemoved(false);
              }}
            >
              重置筛选
            </button>
          )}
        </div>

        {accounts.length ? (
          <div className="table-scroll">
            <table className="ops-accounts-table">
              <colgroup>
                <col style={{ width: "17%" }} />
                <col style={{ width: "7%" }} />
                <col style={{ width: "14%" }} />
                <col style={{ width: "9%" }} />
                <col style={{ width: "20%" }} />
                <col style={{ width: "11%" }} />
                <col style={{ width: "22%" }} />
              </colgroup>
              <thead>
                <tr>
                  <th>账号昵称 / UID</th>
                  <th>平台</th>
                  <th>当前执行端</th>
                  <th>登录状态</th>
                  <th>综合可用态</th>
                  <th>诊断/验证</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {accountPage.items.map((a) => {
                  const avail = String(a.availability_status || "ready");
                  const isDimmed = avail === "node_offline" || avail === "disabled";
                  const liveDisabled = !["ready", "platform_expired"].includes(avail);
                  const canManage = a.can_manage !== false;
                  const canOperateNode = a.can_operate_node !== false;
                  const canRemove = a.can_remove !== false;
                  const isHighlighted = highlightedAccountIds.includes(String(a.id || ""));
                  return (
                    <tr
                      key={a.id}
                      className={isDimmed ? "ops-row-dimmed" : undefined}
                      style={{
                        background: isHighlighted ? "#f0fdf4" : undefined,
                        transition: "background 0.4s ease",
                      }}
                    >
                      <td>
                        <strong>{a.nickname}</strong>
                        {isHighlighted && (
                          <span
                            className="badge good"
                            style={{ marginLeft: 6, fontSize: 11, padding: "1px 6px" }}
                          >
                            刚刚加入
                          </span>
                        )}
                        <small style={{ display: "block" }}>{a.vendor_uid}</small>
                        {a.remark && <small className="muted">备注：{a.remark}</small>}
                      </td>
                      <td>{a.platform_name}</td>
                      <td>
                        <div>{a.node_name || "本机执行端"}</div>
                        <small className="muted">
                          {a.node_status === "online" ? "在线" : a.node_status || "离线"}
                          {a.owner_name && ` · 归属：${a.owner_name}`}
                        </small>
                      </td>
                      <td>
                        <Badge value={a.login_status} />
                      </td>
                      <td>
                        <div className="exec-status-cell">
                          <Badge value={avail} />
                          {a.availability_reason && (
                            <small className="muted">{a.availability_reason}</small>
                          )}
                        </div>
                      </td>
                      <td>
                        {a.platform === "Channels" ? (
                          <small>{a.is_verified ? "已诊断" : "未诊断"}</small>
                        ) : a.platform === "GongZhongHao" ? (
                          <div>
                            <small>
                              {a.wechat_configured
                                ? (a.wechat_certified ? "官方API · 已认证可发表" : "官方API · 推草稿箱")
                                : "未配置密钥"}
                            </small>
                            {a.wechat_cred_source && a.wechat_cred_source !== "none" && (
                              <small className="muted" style={{ display: "block" }}>
                                {a.wechat_cred_source === "personal"
                                  ? `个人配置密钥 ${a.wechat_app_id_masked || ""}`
                                  : a.wechat_cred_source === "system"
                                    ? "系统默认密钥"
                                    : `独立密钥 ${a.wechat_app_id_masked || ""}`}
                              </small>
                            )}
                          </div>
                        ) : (
                          <small className="muted">—</small>
                        )}
                      </td>
                      <td>
                        {a.active ? (
                          <div className="button-row">
                            {canManage && (
                              <button className="text-button" onClick={() => setRemarkTarget(a)}>
                                <MessageSquarePlus size={14} />
                                备注
                              </button>
                            )}
                            {canManage && a.platform === "GongZhongHao" && (
                              <>
                                <button className="text-button" disabled={busy} onClick={() => openWechatModal(a)}>
                                  配置API
                                </button>
                                <button
                                  className="text-button"
                                  disabled={busy || !a.wechat_configured}
                                  onClick={() =>
                                    c.run(async () => {
                                      const res = await post(`/ops/accounts/${a.id}/wechat/verify`, {});
                                      load();
                                      return res;
                                    }, `公众号「${a.nickname}」官方接口连通正常`)
                                  }
                                >
                                  <ShieldCheck size={14} />
                                  测试连通
                                </button>
                              </>
                            )}
                            {canOperateNode && a.platform !== "GongZhongHao" && (
                              <button
                                className="text-button"
                                disabled={busy || liveDisabled}
                                title={liveDisabled ? a.availability_reason || "当前不可实时执行" : undefined}
                                onClick={() =>
                                  void openChannelScan(a.platform_name || "视频号", {
                                    subType: "1",
                                    relogin: a,
                                  })
                                }
                              >
                                <QrCode size={14} />
                                {avail === "platform_expired" || isLoginExpired(a.login_status) ? "扫码重登" : "获取登录链接"}
                              </button>
                            )}
                            {canManage &&
                              (a.account_status === "disabled" ? (
                                <button
                                  className="text-button primary-text"
                                  onClick={() =>
                                    c.run(async () => {
                                      await post(`/ops/accounts/${a.id}/online`, {});
                                      load();
                                    }, `已恢复上线「${a.nickname}」`)
                                  }
                                >
                                  上线启用
                                </button>
                              ) : (
                                <button
                                  className="text-button"
                                  onClick={() => setOfflineAccountTarget(a)}
                                >
                                  下线禁用
                                </button>
                              ))}
                            {canOperateNode && a.platform === "Channels" && (
                              <>
                                <button
                                  className="text-button"
                                  disabled={liveDisabled}
                                  onClick={() =>
                                    c.run(async () => {
                                      await post(`/ops/accounts/${a.id}/verify`, {});
                                      load();
                                    }, "已完成视频号账号诊断")
                                  }
                                >
                                  <ShieldCheck size={14} />
                                  诊断
                                </button>
                                <button
                                  className="text-button"
                                  disabled={liveDisabled || avail === "platform_expired" || isLoginExpired(a.login_status)}
                                  onClick={() =>
                                    c.run(async () => {
                                      await post(`/ops/accounts/${a.id}/verify-link`, {});
                                      c.go("ops-challenges");
                                    }, "已生成视频号验证二维码，请在授权中心扫码")
                                  }
                                >
                                  扫脸验证
                                </button>
                              </>
                            )}
                            {canRemove && a.platform !== "GongZhongHao" && (
                              <button
                                className="text-button"
                                disabled={liveDisabled}
                                onClick={() => {
                                  setRemoveError("");
                                  setRemoveTarget(a);
                                }}
                              >
                                <Trash2 size={14} />
                                从执行端移除
                              </button>
                            )}
                            {canManage && (
                              <button
                                className="text-button danger-text"
                                onClick={() => setSoftDeleteTarget(a)}
                              >
                                逻辑删除
                              </button>
                            )}
                            {allowHardDelete && (
                              <button
                                className="text-button danger-text"
                                onClick={() => setHardDeleteTarget(a)}
                              >
                                物理删除(测试)
                              </button>
                            )}
                            {!canManage && !canOperateNode && !canRemove && !allowHardDelete && (
                              <small className="muted">只读</small>
                            )}
                          </div>
                        ) : (
                          <div className="button-row">
                            <small className="muted">
                              {a.account_status === "deleted"
                                ? "已逻辑删除（保留历史发布）"
                                : "已移除（保留审计）"}
                            </small>
                            {allowHardDelete && (
                              <button
                                className="text-button danger-text"
                                onClick={() => setHardDeleteTarget(a)}
                              >
                                物理删除(测试)
                              </button>
                            )}
                          </div>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty
            title="暂无已同步的平台账号"
            body="请先配对并启动本机执行端，然后点击上方「同步业务账号」或「扫码新增账号」。"
          />
        )}
        <Pagination label="平台账号与授权" state={accountPage} />
      </Card>

      <ExecutorNodesPanel ctx={c} nodesInfo={nodesInfo} onChanged={setNodesInfo} />

      {deployOpen && (
        <AgentDeployModal ctx={c} onClose={() => setDeployOpen(false)} onDone={handleDeployed} />
      )}

      {loginModal && (
        <Modal
          title={reloginAccount ? `扫码重登 · ${reloginAccount.nickname}` : `扫码新增业务账号 · ${selectedPlatform}`}
          onClose={() => {
            loginReqSeqRef.current += 1;
            setLoginModal(false);
            setReloginAccount(null);
            setChallenge(null);
            setCreatingLogin(false);
            setIframeLoaded(false);
            setScanSuccessBanner("");
            setPollStatusText("");
          }}
        >
          <div>
            {!reloginAccount && (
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
                          void openChannelScan(cn, { subType: "1", cancelPrevious: true });
                        }}
                        style={{ padding: "5px 12px", fontSize: 13 }}
                      >
                        {cn}
                      </button>
                    );
                  })}
                </div>
                {selectedPlatform === "视频号" && (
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
                          void openChannelScan("视频号", { subType: val, cancelPrevious: true });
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
                <strong>1. 点击获取二维码</strong>
                <div className="muted" style={{ fontSize: 11 }}>约 3~5 秒生成官方码</div>
              </div>
              <div>
                <strong>2. 手机 App 扫码确认</strong>
                <div className="muted" style={{ fontSize: 11 }}>用「{challenge?.platform_name || selectedPlatform}」直接扫</div>
              </div>
              <div>
                <strong>3. 自动关闭并入库</strong>
                <div className="muted" style={{ fontSize: 11 }}>确认后约 5~10 秒仅加此号</div>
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
                  <span style={{ fontSize: 13 }}>即将自动关闭窗口并定位新账号…</span>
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
                      <span className="muted" style={{ fontSize: 12 }}>通常需要 1~3 秒，请稍候</span>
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
                            void openChannelScan(selectedPlatform, {
                              subType: channelsSubType,
                              relogin: reloginAccount,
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
                  {challenge.status === "WAITING_SCAN" && (
                    <RefreshCw size={13} className="ops-spin" />
                  )}
                  {pollStatusText ||
                    `正在持续监听「${challenge.platform_name || selectedPlatform}」授权结果 · 已等待 ${elapsedSec}s（第 ${pollCount} 次检测，手机确认后约 5~10 秒自动关闭并入库）`}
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
                提示：哔哩哔哩在执行端后台取码偶发延迟或长时间停留在加载中；如超过 15 秒未出码，建议直接在本机发布端客户端内登录哔哩哔哩账号，再点页面「同步业务账号」导入。
              </div>
            )}

            <div className="modal-actions">
              {challenge && (
                <button
                  type="button"
                  onClick={() =>
                    c.run(async () => {
                      await post(`/ops/auth-challenges/${challenge.id}/cancel`, {});
                      setChallenge(null);
                      setReloginAccount(null);
                      setPollStatusText("");
                      setScanSuccessBanner("");
                      setLoginModal(false);
                    }, "已取消待办并回收上号链接")
                  }
                >
                  取消并回收链接
                </button>
              )}
              {challenge && (
                <button
                  type="button"
                  disabled={pollingNow || challenge.status !== "WAITING_SCAN"}
                  onClick={() => void pollChallengeOnce(challenge, { manual: true })}
                >
                  <RefreshCw size={14} className={pollingNow ? "ops-spin" : undefined} />
                  {pollingNow ? "检测中…" : "立即检测授权结果"}
                </button>
              )}
              {challenge && reloginAccount && (
                <button
                  type="button"
                  className="primary"
                  disabled={pollingNow || challenge.status !== "WAITING_SCAN"}
                  onClick={() => void pollChallengeOnce(challenge, { confirmRelogin: true, manual: true })}
                >
                  我已完成重登 · 刷新该账号
                </button>
              )}
            </div>
          </div>
        </Modal>
      )}

      {removeTarget && (
        <Modal
          title={`从本机执行端移除账号 · ${removeTarget.nickname}`}
          onClose={() => {
            setRemoveTarget(null);
            setRemoveError("");
          }}
        >
          <Notice>
            此操作会从本机执行端软件中移除对该账号的托管（不会注销平台账号本身；如仅需在获客空间停用/隐藏且保留本机执行端账号，请使用「下线禁用」或「逻辑删除」）；获客空间历史作品与审计记录仍会保留。
          </Notice>
          <form onSubmit={submitRemoveAccount}>
            <Field label={`请输入账号昵称「${removeTarget.nickname}」以确认移除`}>
              <input name="confirm_nickname" required placeholder={removeTarget.nickname} />
            </Field>
            <label className="check-row">
              <input type="checkbox" name="cancel_pending" />
              若存在排队中的待发任务，同时取消后再移除
            </label>
            {removeError && (
              <p className="error-text" role="alert" style={{ marginTop: 8 }}>
                {removeError}
              </p>
            )}
            <div className="modal-actions">
              <button className="primary" disabled={removingAccount}>
                {removingAccount ? "移除中…" : "确认移除"}
              </button>
            </div>
          </form>
        </Modal>
      )}

      {remarkTarget && (
        <Modal title={`设置账号备注 · ${remarkTarget.nickname}`} onClose={() => setRemarkTarget(null)}>
          <form onSubmit={submitRemark}>
            <Field label="备注内容（留空清除）">
              <input name="remark" maxLength={200} placeholder="例如：核心主号-华东区" />
            </Field>
            <div className="modal-actions">
              <button className="primary">保存备注</button>
            </div>
          </form>
        </Modal>
      )}

      {dupData && (
        <Modal title="重复账号检查与去重" onClose={() => setDupData(null)}>
          <pre>{JSON.stringify(dupData, null, 2)}</pre>
          <div className="modal-actions">
            <button
              className="primary"
              onClick={() =>
                c.run(async () => {
                  await post("/ops/accounts/dedupe", { confirm: true });
                  setDupData(null);
                  load();
                }, "已执行账号去重")
              }
            >
              确认执行去重
            </button>
          </div>
        </Modal>
      )}

      {offlineAccountTarget && (
        <Modal
          title={`下线禁用业务账号 · ${offlineAccountTarget.nickname}`}
          onClose={() => setOfflineAccountTarget(null)}
        >
          <Notice>
            仅在获客空间内下线禁用该业务账号：待执行队列任务将暂停、不可再派发新发布；不会影响本机发布端状态，可随时恢复「上线启用」。
          </Notice>
          <div className="modal-actions">
            <button type="button" onClick={() => setOfflineAccountTarget(null)}>
              取消
            </button>
            <button
              type="button"
              className="primary"
              onClick={() =>
                c.run(async () => {
                  await post(`/ops/accounts/${offlineAccountTarget.id}/offline`, {});
                  setOfflineAccountTarget(null);
                  load();
                }, `已下线禁用业务账号「${offlineAccountTarget.nickname}」`)
              }
            >
              确认下线禁用
            </button>
          </div>
        </Modal>
      )}

      {softDeleteTarget && (
        <Modal
          title={`逻辑删除业务账号 · ${softDeleteTarget.nickname}`}
          onClose={() => setSoftDeleteTarget(null)}
        >
          <Notice>
            逻辑删除会停用该业务账号，但完整保留所有历史发布任务、作品快照、指标与审计记录；后续常规同步不会静默恢复该账号。
          </Notice>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              const f = new FormData(e.currentTarget);
              void c.run(async () => {
                await post(`/ops/accounts/${softDeleteTarget.id}/soft-delete`, {
                  confirm: true,
                  cancel_pending: f.get("cancel_pending") === "on",
                });
                setSoftDeleteTarget(null);
                load();
              }, `已逻辑删除业务账号「${softDeleteTarget.nickname}」（历史发布与数据已保留）`);
            }}
          >
            <label className="check-row" style={{ marginBottom: 14 }}>
              <input type="checkbox" name="cancel_pending" />
              若存在排队中的待发任务，同时取消后再逻辑删除
            </label>
            <div className="modal-actions">
              <button type="button" onClick={() => setSoftDeleteTarget(null)}>
                取消
              </button>
              <button className="danger">确认逻辑删除</button>
            </div>
          </form>
        </Modal>
      )}

      {hardDeleteTarget && (
        <Modal
          title={`物理删除业务账号（测试期专用） · ${hardDeleteTarget.nickname}`}
          onClose={() => setHardDeleteTarget(null)}
        >
          <div className="ops-danger-box">
            <strong>高危操作警告：</strong>
            物理删除仅用于测试期间清理测试数据，将永久删除该业务账号及其关联的发布任务、作品快照、统计指标与验证记录，且不可恢复！
          </div>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              const f = new FormData(e.currentTarget);
              void c.run(async () => {
                await post(`/ops/accounts/${hardDeleteTarget.id}/hard-delete`, {
                  confirm: true,
                  confirm_nickname: String(f.get("confirm_nickname") || ""),
                });
                setHardDeleteTarget(null);
                load();
              }, `已物理删除业务账号「${hardDeleteTarget.nickname}」及关联测试记录`);
            }}
          >
            <Field label={`请输入账号昵称「${hardDeleteTarget.nickname}」以确认物理删除`}>
              <input name="confirm_nickname" required placeholder={hardDeleteTarget.nickname} />
            </Field>
            <div className="modal-actions">
              <button type="button" onClick={() => setHardDeleteTarget(null)}>
                取消
              </button>
              <button className="danger">确认永久物理删除</button>
            </div>
          </form>
        </Modal>
      )}
      {wechatModal && (
        <Modal
          title={wechatModal.mode === "edit" ? `配置公众号官方 API · ${wechatModal.account?.nickname}` : "接入微信公众号（官方 API）"}
          onClose={() => !wxSaving && setWechatModal(null)}
        >
          <Notice>
            微信公众号由服务端直接调用微信官方 REST API，无需本机桌面执行端在线。
            请在微信公众平台「设置与开发 → 基本配置」获取 AppID / AppSecret，并将服务器出口 IP 加入 IP 白名单。
          </Notice>
          <form onSubmit={submitWechatAccount} style={{ display: "grid", gap: 10 }}>
            <Field label="公众号名称（必填）">
              <input
                required
                maxLength={80}
                value={wxName}
                disabled={wxSaving}
                placeholder="例如：张伟保险规划笔记"
                onChange={(e) => setWxName(e.target.value)}
              />
            </Field>
            <Field label="接口密钥来源">
              <select
                value={wxCredMode}
                disabled={wxSaving}
                onChange={(e) => setWxCredMode(e.target.value as "system" | "custom")}
              >
                <option value="custom">为此公众号单独填写 AppID / AppSecret（多号推荐）</option>
                <option value="system">
                  {c.me.role === "admin" ? "继承「系统设置 → 微信公众号」默认配置" : "继承我的「个人配置 → 微信公众号」密钥"}
                </option>
              </select>
            </Field>
            {wxCredMode === "custom" && (
              <div className="ai-media-grid">
                <Field label="公众号 AppID">
                  <input
                    maxLength={64}
                    value={wxAppId}
                    disabled={wxSaving}
                    placeholder="wx..."
                    onChange={(e) => setWxAppId(e.target.value)}
                  />
                </Field>
                <Field label={wechatModal.mode === "edit" ? "AppSecret（留空保留原值）" : "公众号 AppSecret"}>
                  <input
                    type="password"
                    autoComplete="new-password"
                    maxLength={128}
                    value={wxAppSecret}
                    disabled={wxSaving}
                    placeholder={wechatModal.mode === "edit" ? "留空保持已保存密钥" : "请输入 AppSecret"}
                    onChange={(e) => setWxAppSecret(e.target.value)}
                  />
                </Field>
              </div>
            )}
            <div className="ai-media-grid">
              <Field label="默认文章作者（最多 8 字）">
                <input
                  maxLength={8}
                  value={wxAuthor}
                  disabled={wxSaving}
                  placeholder="可选，如：张伟"
                  onChange={(e) => setWxAuthor(e.target.value)}
                />
              </Field>
              <Field label="备注">
                <input
                  maxLength={200}
                  value={wxRemark}
                  disabled={wxSaving}
                  placeholder="例如：主号 / 服务号"
                  onChange={(e) => setWxRemark(e.target.value)}
                />
              </Field>
            </div>
            <label className="check-row" style={{ margin: 0 }}>
              <input
                type="checkbox"
                checked={wxCertified}
                disabled={wxSaving}
                onChange={(e) => setWxCertified(e.target.checked)}
              />
              该公众号已通过微信认证（开启后支持定时自动正式发表 freepublish）
            </label>
            <label className="check-row" style={{ margin: 0 }}>
              <input
                type="checkbox"
                checked={wxComment}
                disabled={wxSaving}
                onChange={(e) => setWxComment(e.target.checked)}
              />
              默认开启文章留言功能
            </label>
            <label className="check-row" style={{ margin: 0 }}>
              <input
                type="checkbox"
                checked={wxVerifyNow}
                disabled={wxSaving}
                onChange={(e) => setWxVerifyNow(e.target.checked)}
              />
              保存时立即测试微信接口连通性
            </label>
            {wxError && <p className="error-text" role="alert">{wxError}</p>}
            <div className="modal-actions">
              <button type="button" disabled={wxSaving} onClick={() => setWechatModal(null)}>
                取消
              </button>
              <button className="primary" disabled={wxSaving || !wxName.trim()}>
                {wxSaving ? "正在保存…" : wechatModal.mode === "edit" ? "保存修改" : "保存并接入"}
              </button>
            </div>
          </form>
        </Modal>
      )}
    </>
  );
}
