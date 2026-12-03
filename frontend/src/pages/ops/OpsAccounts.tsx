import { Pagination, usePagination } from "../../components/Pagination";
import { useEffect, useState, type FormEvent } from "react";
import {
  RefreshCw,
  Link2,
  ShieldCheck,
  QrCode,
  Trash2,
  Unlink,
  MessageSquarePlus,
  Plus,
  Pencil,
  AlertTriangle,
  CheckCircle2,
  XCircle,
  Loader2,
  Circle,
  MinusCircle,
} from "lucide-react";
import { api, patch, post, type Row } from "../../api";
import { Badge, Card, Empty, Field, Modal, Notice } from "../../components/ui";
import ExecutorNodesPanel from "../../components/ExecutorNodesPanel";
import { type Ctx } from "../../context";

const PLATFORMS = [
  ["抖音", "Douyin"],
  ["小红书", "XiaoHongShu"],
  ["视频号", "Channels"],
  ["哔哩哔哩", "Bili"],
];

const isLoginExpired = (status?: string) =>
  /失效|过期|未登录|离线|移除|invalid|expired/i.test(String(status || ""));

function formatTime(iso?: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? String(iso) : d.toLocaleString("zh-CN", { hour12: false });
}

export default function OpsAccounts(c: Ctx) {
  const [accounts, setAccounts] = useState<Row[]>([]),
    [nodesInfo, setNodesInfo] = useState<Row | null>(null),
    [promoterData, setPromoterData] = useState<Row>({ items: [], pending_activations: [] }),
    [includeRemoved, setIncludeRemoved] = useState(false),
    [filterPromoterId, setFilterPromoterId] = useState(""),
    [filterAvailability, setFilterAvailability] = useState(""),
    [unboundOnly, setUnboundOnly] = useState(false),
    [loginModal, setLoginModal] = useState(false),
    [reloginAccount, setReloginAccount] = useState<Row | null>(null),
    [selectedPlatform, setSelectedPlatform] = useState("抖音"),
    [channelsSubType, setChannelsSubType] = useState("1"),
    [challenge, setChallenge] = useState<Row | null>(null),
    [bindTarget, setBindTarget] = useState<Row | null>(null),
    [removeTarget, setRemoveTarget] = useState<Row | null>(null),
    [remarkTarget, setRemarkTarget] = useState<Row | null>(null),
    [dupData, setDupData] = useState<Row | null>(null),
    [pairResult, setPairResult] = useState<Row | null>(null),
    [activateOpen, setActivateOpen] = useState(false),
    [activateNodeId, setActivateNodeId] = useState(""),
    [previewData, setPreviewData] = useState<Row | null>(null),
    [previewLoading, setPreviewLoading] = useState(false),
    [previewError, setPreviewError] = useState(""),
    [activateSubmitting, setActivateSubmitting] = useState(false),
    [activateJob, setActivateJob] = useState<Row | null>(null),
    [activateError, setActivateError] = useState(""),
    [lastImportBanner, setLastImportBanner] = useState<Row | null>(null),
    [editPromoter, setEditPromoter] = useState<Row | null>(null),
    [offlinePromoterTarget, setOfflinePromoterTarget] = useState<Row | null>(null),
    [deletePromoterTarget, setDeletePromoterTarget] = useState<Row | null>(null),
    [transferTarget, setTransferTarget] = useState<Row | null>(null),
    [offlineAccountTarget, setOfflineAccountTarget] = useState<Row | null>(null),
    [softDeleteTarget, setSoftDeleteTarget] = useState<Row | null>(null),
    [hardDeleteTarget, setHardDeleteTarget] = useState<Row | null>(null),
    [busy, setBusy] = useState(false);

  const load = (
    showRemoved = includeRemoved,
    pId = filterPromoterId,
    avail = filterAvailability,
    onlyUnbound = unboundOnly,
  ) => {
    const params = new URLSearchParams();
    if (c.ip) params.set("ip_id", c.ip);
    if (showRemoved) params.set("include_removed", "true");
    if (pId) params.set("promoter_account_id", pId);
    if (avail) params.set("availability_status", avail);
    if (onlyUnbound) params.set("unbound_only", "true");
    const q = params.toString() ? `?${params.toString()}` : "";
    api<Row[]>(`/ops/accounts${q}`)
      .then(setAccounts)
      .catch(() => {});
    api<Row>("/ops/nodes").then(setNodesInfo).catch(() => {});
    api<Row>("/ops/promoter-accounts").then(setPromoterData).catch(() => {});
  };

  useEffect(() => {
    load(includeRemoved, filterPromoterId, filterAvailability, unboundOnly);
  }, [c.version, c.ip, includeRemoved, filterPromoterId, filterAvailability, unboundOnly]);

  const fetchPreview = async (nodeId: string) => {
    if (!nodeId) {
      setPreviewData(null);
      setPreviewError("");
      return;
    }
    setPreviewLoading(true);
    setPreviewError("");
    try {
      const res = await post("/ops/promoter-accounts/preview-import", { node_id: nodeId });
      setPreviewData(res);
    } catch (err: any) {
      setPreviewData(null);
      setPreviewError(err?.message || "无法获取该节点的渠道推广器账号预览");
    } finally {
      setPreviewLoading(false);
    }
  };

  const openActivateModal = (nodeId?: string) => {
    const availableNodes: Row[] = (nodesInfo?.nodes || []).filter((n: Row) => n.status !== "revoked");
    const preferred =
      nodeId ||
      promoterData?.pending_activations?.[0]?.node_id ||
      availableNodes.find((n: Row) => n.status === "online")?.id ||
      availableNodes[0]?.id ||
      "";
    setActivateNodeId(preferred);
    setPreviewData(null);
    setPreviewError("");
    setActivateJob(null);
    setActivateError("");
    setActivateSubmitting(false);
    setActivateOpen(true);
    if (preferred) {
      void fetchPreview(preferred);
    }
  };

  const applyCompletedActivateJob = (job: Row) => {
    const imp = job?.result?.import_summary || job?.counts || {};
    const promoter = job?.result?.promoter_account || null;
    const label = promoter?.display_label || job?.node_name || "渠道推广器";
    const cnt = imp.accounts_imported ?? 0;
    const postCnt = imp.posts_imported ?? 0;
    const verifyCnt = imp.verify_imported ?? 0;
    const statsCnt = imp.stats_imported ?? 0;
    const warnings: string[] = Array.isArray(imp.warnings)
      ? imp.warnings
      : Array.isArray(job?.warnings)
        ? job.warnings
        : [];
    const summaryText = `已激活渠道推广器「${label}」并导入 ${cnt} 个业务账号（作品快照 ${postCnt} 条，视频号诊断 ${verifyCnt} 条，统计快照 ${statsCnt} 条）`;
    setLastImportBanner({
      label,
      summary: summaryText,
      promoterId: promoter?.id ? String(promoter.id) : "",
      counts: {
        accounts_imported: cnt,
        accounts_removed: imp.accounts_removed ?? 0,
        posts_imported: postCnt,
        verify_imported: verifyCnt,
        stats_imported: statsCnt,
      },
      warnings,
    });
    c.notify(summaryText);
    load();
  };

  useEffect(() => {
    if (!activateOpen || !activateJob?.job_id || activateJob.status !== "running") return;
    let cancelled = false;
    let timerId: number | undefined;

    const pollJob = async () => {
      try {
        const nextJob = await api<Row>(`/ops/promoter-accounts/activate-jobs/${activateJob.job_id}`);
        if (cancelled) return;
        setActivateJob(nextJob);
        if (nextJob.status === "completed") {
          applyCompletedActivateJob(nextJob);
          return;
        }
        if (nextJob.status === "failed") {
          setActivateError(nextJob.error || "渠道推广器激活与导入失败");
          load();
          return;
        }
      } catch (err: any) {
        if (cancelled) return;
        setActivateError(err?.message || "获取导入进度失败，请稍后重试");
        return;
      }
      if (!cancelled) {
        timerId = window.setTimeout(pollJob, 400);
      }
    };

    timerId = window.setTimeout(pollJob, 400);
    return () => {
      cancelled = true;
      if (timerId !== undefined) window.clearTimeout(timerId);
    };
  }, [activateOpen, activateJob?.job_id, activateJob?.status]);

  useEffect(() => {
    let pendingNode = "";
    try {
      pendingNode =
        sessionStorage.getItem("pending_import_node") ||
        sessionStorage.getItem("pending_activate_node") ||
        "";
      if (pendingNode) {
        sessionStorage.removeItem("pending_import_node");
        sessionStorage.removeItem("pending_activate_node");
      }
    } catch {
      // ignore storage errors
    }
    if (!pendingNode && typeof window !== "undefined") {
      const hash = window.location.hash || "";
      const idx = hash.indexOf("activate_node=");
      if (idx >= 0) {
        pendingNode = decodeURIComponent(hash.slice(idx + "activate_node=".length).split("&")[0] || "");
      }
    }
    if (pendingNode && nodesInfo) {
      openActivateModal(pendingNode);
    }
  }, [nodesInfo]);

  const ipName = (id: string) => c.ips.find((x) => x.id === id)?.name || "未绑定IP";
  const promoters: Row[] = promoterData?.items || [];
  const pendingActivations: Row[] = promoterData?.pending_activations || [];
  const canShareManage = c.me.role === "admin" || c.me.role === "leader";

  async function createIframeLogin(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    const plat = reloginAccount ? reloginAccount.platform_name : String(f.get("platform") || selectedPlatform);
    const subTypeVal = Number(f.get("sub_type") || channelsSubType || 1);
    const isChannels = reloginAccount ? reloginAccount.platform === "Channels" : plat === "视频号";
    setBusy(true);
    await c.run(async () => {
      const ch = reloginAccount
        ? await post(`/ops/accounts/${reloginAccount.id}/login-link`, isChannels ? { sub_type: subTypeVal } : {})
        : await post("/ops/login-links", {
            platform: plat,
            ...(f.get("node_id") ? { node_id: f.get("node_id") } : {}),
            ...(isChannels ? { sub_type: subTypeVal } : {}),
          });
      setChallenge(ch);
    }, "已获取登录助手链接，请扫码确认");
    setBusy(false);
  }

  async function bindIp(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!bindTarget) return;
    const f = new FormData(e.currentTarget);
    await c.run(async () => {
      await post(`/ops/accounts/${bindTarget.id}/bind`, { ip_id: f.get("ip_id") });
      setBindTarget(null);
      load();
    }, "平台账号归属已绑定");
  }

  async function submitRemoveAccount(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!removeTarget) return;
    const f = new FormData(e.currentTarget);
    await c.run(async () => {
      await post(`/ops/accounts/${removeTarget.id}/remove`, {
        confirm: true,
        confirm_nickname: String(f.get("confirm_nickname") || ""),
        cancel_pending: f.get("cancel_pending") === "on",
      });
      setRemoveTarget(null);
      load();
    }, "已从渠道推广器移除该账号托管（历史记录已保留）");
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

  async function submitActivate(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!activateNodeId || activateSubmitting) return;
    const f = new FormData(e.currentTarget);
    const selectedNode = (nodesInfo?.nodes || []).find((n: Row) => String(n.id) === String(activateNodeId));
    setActivateSubmitting(true);
    setActivateError("");
    try {
      const endpoint = selectedNode?.is_activated
        ? `/ops/nodes/${activateNodeId}/import-jobs`
        : "/ops/promoter-accounts/activate-jobs";
      const job = await post(endpoint, {
        node_id: activateNodeId,
        remark: String(f.get("remark") || "").trim(),
        masked_mobile: String(f.get("masked_mobile") || "").trim() || null,
        ...(canShareManage && f.get("owner_scope")
          ? { owner_scope: String(f.get("owner_scope")) }
          : {}),
        manual_name: String(f.get("manual_name") || "").trim(),
        import_posts: f.get("import_posts") === "on",
        import_verify: f.get("import_verify") === "on",
        import_stats: f.get("import_stats") === "on",
      });
      setActivateJob(job);
      if (job?.status === "completed") {
        applyCompletedActivateJob(job);
      } else if (job?.status === "failed") {
        setActivateError(job.error || "渠道推广器激活与导入失败");
        load();
      }
    } catch (err: any) {
      setActivateError(err?.message || "启动激活与导入失败，请稍后重试");
    } finally {
      setActivateSubmitting(false);
    }
  }

  async function submitEditPromoter(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!editPromoter) return;
    const f = new FormData(e.currentTarget);
    await c.run(async () => {
      await patch(`/ops/promoter-accounts/${editPromoter.id}`, {
        remark: String(f.get("remark") || "").trim(),
        masked_mobile: String(f.get("masked_mobile") || "").trim() || null,
        ...(canShareManage && f.get("owner_scope")
          ? { owner_scope: String(f.get("owner_scope")) }
          : {}),
      });
      setEditPromoter(null);
      load();
    }, "渠道推广器账号信息已更新");
  }

  const nonRevokedNodes: Row[] = (nodesInfo?.nodes || []).filter((n: Row) => n.status !== "revoked");
  const allowHardDelete =
    Boolean(promoterData?.allow_account_hard_delete || nodesInfo?.allow_account_hard_delete) &&
    c.me.role === "admin";
  const activePromoters = promoters.filter((pa: Row) => pa.status === "active");
  const activateInFlight = activateSubmitting || activateJob?.status === "running";
  const closeActivateModal = () => {
    if (activateInFlight) {
      setActivateError("正在激活渠道推广器并导入业务账号，请等待当前进度完成");
      return;
    }
    setActivateOpen(false);
  };

  const renderStepIcon = (status: string) => {
    if (status === "completed") return <CheckCircle2 size={16} color="#1c7c54" />;
    if (status === "failed") return <XCircle size={16} color="#b83232" />;
    if (status === "running") return <Loader2 size={16} color="#2e72f0" className="ops-spin" />;
    if (status === "skipped") return <MinusCircle size={16} color="#8c9ab0" />;
    return <Circle size={15} color="#a0aec0" />;
  };

  const pendingPage = usePagination(pendingActivations);
  const promoterPage = usePagination(promoters);
  const accountPage = usePagination(accounts, JSON.stringify([c.ip, includeRemoved, filterPromoterId, filterAvailability, unboundOnly]));
  return (
    <>
      <Notice>
        支持「服务器联通模式」与「Web前端+本机渠道推广器模式」统一账号管理；新增账号通过内嵌官方登录助手或渠道推广器一键激活导入完成，移除账号仅解除渠道推广器托管且保留历史作品与审计。
      </Notice>

      {lastImportBanner && (
        <div role="status" className="ops-feedback-banner success">
          <div className="ops-feedback-main">
            <CheckCircle2 size={18} color="#176643" style={{ flexShrink: 0, marginTop: 2 }} />
            <div>
              <strong>最近一次渠道推广器导入完成</strong>
              <p>{lastImportBanner.summary}</p>
              {(lastImportBanner.warnings || []).length > 0 && (
                <small className="muted">
                  含 {(lastImportBanner.warnings || []).length} 条非阻塞提示：
                  {(lastImportBanner.warnings || []).join("；")}
                </small>
              )}
            </div>
          </div>
          <div className="button-row">
            {lastImportBanner.promoterId && (
              <button
                type="button"
                className="text-button primary-text"
                onClick={() => setFilterPromoterId(String(lastImportBanner.promoterId))}
              >
                筛选旗下账号
              </button>
            )}
            <button
              type="button"
              className="text-button"
              onClick={() => setLastImportBanner(null)}
            >
              关闭
            </button>
          </div>
        </div>
      )}

      {pendingActivations.length > 0 && (
        <div className="ops-pending-banner" role="region" aria-label="待激活渠道推广器提示">
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <AlertTriangle size={16} color="#9a6108" />
            <strong>
              检测到 {pendingActivations.length} 个在线节点登录了尚未激活导入的渠道推广器账号
            </strong>
          </div>
          {pendingPage.items.map((item: Row) => (
            <div className="ops-pending-item" key={`${item.node_id}-${item.external_user_id}`}>
              <div>
                <strong>{item.display_label || `渠道推广器 #${item.external_user_id}`}</strong>
                <small className="muted" style={{ marginLeft: 8 }}>
                  节点：{item.node_name} · 外部账号 #{item.external_user_id}
                  {item.username ? ` · ${item.username}` : ""}
                  {item.masked_mobile ? ` · ${item.masked_mobile}` : ""}
                </small>
              </div>
              <div className="button-row">
                <button
                  type="button"
                  className="primary"
                  onClick={() =>
                    c.run(async () => {
                      await post(`/ops/nodes/${item.node_id}/activate`, {});
                      load();
                    }, `节点「${item.node_name}」已激活`)
                  }
                >
                  激活节点
                </button>
                <button
                  type="button"
                  onClick={() => openActivateModal(String(item.node_id))}
                >
                  导入账号
                </button>
              </div>
            </div>
          ))}
          <Pagination label="待激活渠道推广器" state={pendingPage} compact />
        </div>
      )}

      <Card
        title={`渠道推广器账号管理 · ${promoters.length}`}
        subtitle="记录各执行节点登录的渠道推广器身份与旗下平台账号映射，不保存任何登录密码或敏感凭据"
        action={
          <div className="button-row">
            <button
              type="button"
              className="primary"
              onClick={() => openActivateModal()}
              disabled={nonRevokedNodes.length === 0}
            >
              <Plus size={15} />
              从节点导入账号数据
            </button>
          </div>
        }
      >
        {promoters.length > 0 ? (
          <div className="ops-promoter-grid">
            {promoterPage.items.map((pa: Row) => {
              const cardCls =
                "ops-promoter-card" +
                (pa.runtime_status === "switched_away"
                  ? " switched"
                  : pa.runtime_status === "offline" ||
                      pa.runtime_status === "service_error" ||
                      pa.runtime_status === "disabled"
                    ? " offline"
                    : "");
              const filtered = filterPromoterId === pa.id;
              return (
                <div className={cardCls} key={pa.id}>
                  <div className="ops-promoter-card-head">
                    <div>
                      <strong>{pa.display_label}</strong>
                      <div className="ops-promoter-meta" style={{ marginTop: 3 }}>
                        {pa.external_user_id && <span>#{pa.external_user_id}</span>}
                        {pa.username && <span>@{pa.username}</span>}
                        {pa.masked_mobile && <span>{pa.masked_mobile}</span>}
                      </div>
                    </div>
                    <Badge value={pa.runtime_status || "offline"} />
                  </div>
                  <div className="ops-promoter-meta">
                    <span className="ops-chip">
                      {pa.owner_scope === "team_shared" ? "团队节点" : "个人节点"}
                    </span>
                    <span className="ops-chip">绑定节点：{pa.node_name || "未绑定"}</span>
                    <span className="ops-chip">平台账号 {pa.account_count ?? 0} 个</span>
                  </div>
                  <small className="muted">
                    {pa.runtime_reason || "状态正常"} · 最近同步：{formatTime(pa.last_synced_at)}
                  </small>
                  <div className="ops-promoter-actions">
                    {pa.status === "active" ? (
                      <button
                        type="button"
                        className="text-button"
                        disabled={busy || pa.runtime_status !== "online_active"}
                        title={
                          pa.runtime_status === "online_active"
                            ? "从当前在线客户端全量同步旗下平台账号"
                            : "仅在对应客户端在线且处于当前登录账号时可同步"
                        }
                        onClick={async () => {
                          setBusy(true);
                          await c.run(async () => {
                            await post(`/ops/promoter-accounts/${pa.id}/sync`, {});
                            load();
                          }, `已同步「${pa.display_label}」旗下业务账号`);
                          setBusy(false);
                        }}
                      >
                        <RefreshCw size={13} />
                        同步业务账号
                      </button>
                    ) : (
                      <button
                        type="button"
                        className="text-button primary-text"
                        onClick={() => openActivateModal(String(pa.node_id || ""))}
                      >
                        重新激活
                      </button>
                    )}
                    <button
                      type="button"
                      className="text-button"
                      onClick={() => setEditPromoter(pa)}
                    >
                      <Pencil size={13} />
                      编辑备注/信息
                    </button>
                    <button
                      type="button"
                      className={"text-button" + (filtered ? " primary-text" : "")}
                      onClick={() => setFilterPromoterId(filtered ? "" : String(pa.id))}
                    >
                      {filtered ? "取消筛选" : "筛选旗下账号"}
                    </button>
                    {pa.status === "active" && (
                      <button
                        type="button"
                        className="text-button"
                        onClick={() => setOfflinePromoterTarget(pa)}
                      >
                        下线失效
                      </button>
                    )}
                    <button
                      type="button"
                      className="text-button danger-text"
                      onClick={() => setDeletePromoterTarget(pa)}
                    >
                      <Trash2 size={13} />
                      物理删除
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        ) : (
          <Empty
            title="暂无已激活的渠道推广器账号"
            body="启动本机或服务器 Agent 后，可在下方执行节点列表先点击「激活」启用该节点，开启 MCP 后再点击「导入账号」同步旗下业务账号。"
          />
        )}
        <Pagination label="渠道推广器账号" state={promoterPage} />
      </Card>

      <Card
        title={`平台账号与授权 · ${accounts.length}`}
        subtitle={`当前执行器模式：${nodesInfo?.mode || "manual"} · 在线节点 ${(nodesInfo?.nodes || []).filter((n: Row) => n.status === "online").length} 个`}
        action={
          <div className="button-row">
            <label className="check-row">
              <input
                type="checkbox"
                checked={includeRemoved}
                onChange={(e) => setIncludeRemoved(e.target.checked)}
              />
              显示已移除历史账号
            </label>
            <button
              onClick={async () => {
                setBusy(true);
                await c.run(async () => {
                  const res = await post("/ops/accounts/sync", {});
                  setAccounts(res.accounts || []);
                  load();
                }, "已从执行节点同步账号列表");
                setBusy(false);
              }}
              disabled={busy}
            >
              <RefreshCw size={15} />
              同步节点账号
            </button>
            <button
              className="primary"
              onClick={() => {
                setChallenge(null);
                setReloginAccount(null);
                setSelectedPlatform("抖音");
                setChannelsSubType("1");
                setLoginModal(true);
              }}
            >
              <QrCode size={15} />
              Web 扫码新增账号
            </button>
            <button
              onClick={() =>
                c.run(async () => {
                  setPairResult(await post("/ops/nodes/pair-code", { node_scope: "client_local", label: `${c.me.name}的本机渠道推广器` }));
                }, "已生成本机渠道推广器配对命令")
              }
            >
              <Link2 size={15} />
              配对我的本机渠道推广器
            </button>
            {c.me.role === "admin" && (
              <button
                onClick={() =>
                  c.run(async () => {
                    setDupData(await api("/ops/accounts/duplicates"));
                  })
                }
              >
                账号查重
              </button>
            )}
          </div>
        }
      >
        <div className="ops-filter-bar">
          <select
            aria-label="按所属渠道推广器筛选"
            value={filterPromoterId}
            onChange={(e) => setFilterPromoterId(e.target.value)}
          >
            <option value="">全部渠道推广器</option>
            {promoters.map((pa: Row) => (
              <option key={pa.id} value={pa.id}>
                {pa.display_label} (#{pa.external_user_id})
              </option>
            ))}
          </select>
          <select
            aria-label="按综合可用态筛选"
            value={filterAvailability}
            onChange={(e) => setFilterAvailability(e.target.value)}
          >
            <option value="">全部综合可用态</option>
            <option value="ready">可执行 (ready)</option>
            <option value="disabled">已下线禁用 (disabled)</option>
            <option value="promoter_disabled">推广器已下线 (promoter_disabled)</option>
            <option value="platform_expired">登录失效 (platform_expired)</option>
            <option value="promoter_switched">宿主账号已切换 (promoter_switched)</option>
            <option value="node_offline">节点离线 (node_offline)</option>
            <option value="deleted">已逻辑删除 (deleted)</option>
            <option value="removed">已移除 (removed)</option>
          </select>
          <label className="check-row">
            <input
              type="checkbox"
              checked={unboundOnly}
              onChange={(e) => setUnboundOnly(e.target.checked)}
            />
            只看未绑定IP账号
          </label>
          {(filterPromoterId || filterAvailability || unboundOnly) && (
            <button
              type="button"
              className="text-button"
              onClick={() => {
                setFilterPromoterId("");
                setFilterAvailability("");
                setUnboundOnly(false);
              }}
            >
              重置筛选
            </button>
          )}
        </div>

        {pairResult && (
          <div className="schema-preview">
            <strong>在你的电脑运行以下命令接入「Web 前端 + 本机渠道推广器模式」（30分钟内有效）：</strong>
            <pre>{pairResult.command_hint}</pre>
          </div>
        )}

        {accounts.length ? (
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>账号昵称 / UID</th>
                  <th>平台</th>
                  <th>所属渠道推广器</th>
                  <th>接入来源</th>
                  <th>绑定IP</th>
                  <th>登录状态</th>
                  <th>综合可用态</th>
                  <th>诊断/验证</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {accountPage.items.map((a) => {
                  const avail = String(a.availability_status || "ready");
                  const isDimmed =
                    avail === "promoter_switched" ||
                    avail === "node_offline" ||
                    avail === "disabled" ||
                    avail === "promoter_disabled";
                  const liveDisabled = !["ready", "platform_expired"].includes(avail);
                  return (
                    <tr key={a.id} className={isDimmed ? "ops-row-dimmed" : undefined}>
                      <td>
                        <strong>{a.nickname}</strong>
                        <small style={{ display: "block" }}>{a.vendor_uid}</small>
                        {a.remark && <small className="muted">备注：{a.remark}</small>}
                      </td>
                      <td>{a.platform_name}</td>
                      <td>
                        <div>{a.promoter_account_label || "未关联推广器（可转移归属）"}</div>
                        {a.promoter_external_user_id && (
                          <small className="muted">#{a.promoter_external_user_id}</small>
                        )}
                      </td>
                      <td>
                        <Badge value={a.source || "promoter_import"} />
                      </td>
                      <td>{ipName(a.ip_id)}</td>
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
                        ) : (
                          <small className="muted">—</small>
                        )}
                      </td>
                      <td>
                        {a.active ? (
                          <div className="button-row">
                            <button className="text-button" onClick={() => setBindTarget(a)}>
                              绑定IP
                            </button>
                            {a.ip_id && (
                              <button
                                className="text-button"
                                onClick={() =>
                                  c.run(async () => {
                                    await post(`/ops/accounts/${a.id}/unbind`, {});
                                    load();
                                  }, "已解除账号 IP 绑定")
                                }
                              >
                                <Unlink size={14} />
                                解绑IP
                              </button>
                            )}
                            <button className="text-button" onClick={() => setRemarkTarget(a)}>
                              <MessageSquarePlus size={14} />
                              备注
                            </button>
                            {a.platform !== "GongZhongHao" && (
                              <button
                                className="text-button"
                                disabled={busy || liveDisabled}
                                title={liveDisabled ? a.availability_reason || "当前不可实时执行" : undefined}
                                onClick={async () => {
                                  setBusy(true);
                                  setReloginAccount(a);
                                  setSelectedPlatform(a.platform_name || "视频号");
                                  setChannelsSubType("1");
                                  setChallenge(null);
                                  await c.run(async () => {
                                    const ch = await post(
                                      `/ops/accounts/${a.id}/login-link`,
                                      a.platform === "Channels" ? { sub_type: 1 } : {},
                                    );
                                    setChallenge(ch);
                                    setLoginModal(true);
                                  }, "已生成登录链接，请扫码完成登录");
                                  setBusy(false);
                                }}
                              >
                                <QrCode size={14} />
                                {avail === "platform_expired" || isLoginExpired(a.login_status) ? "扫码重登" : "获取登录链接"}
                              </button>
                            )}
                            <button className="text-button" onClick={() => setTransferTarget(a)}>
                              转移推广器
                            </button>
                            {a.account_status === "disabled" ? (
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
                            )}
                            {a.platform === "Channels" && (
                              <>
                                <button
                                  className="text-button"
                                  disabled={liveDisabled}
                                  title={liveDisabled ? a.availability_reason || "当前不可实时执行" : undefined}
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
                                  title={
                                    liveDisabled
                                      ? a.availability_reason || "当前不可实时执行"
                                      : avail === "platform_expired" || isLoginExpired(a.login_status)
                                        ? "当前账号登录已失效，请先点击「扫码重登」获取登录二维码；扫脸验证仅用于已登录账号的发布核验"
                                        : "仅用于已登录视频号账号的发布扫脸核验"
                                  }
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
                            <button
                              className="text-button"
                              disabled={liveDisabled}
                              title={liveDisabled ? a.availability_reason || "当前不可从客户端移除" : undefined}
                              onClick={() => setRemoveTarget(a)}
                            >
                              <Trash2 size={14} />
                              移除账号
                            </button>
                            <button
                              className="text-button danger-text"
                              onClick={() => setSoftDeleteTarget(a)}
                            >
                              逻辑删除
                            </button>
                            {allowHardDelete && (
                              <button
                                className="text-button danger-text"
                                onClick={() => setHardDeleteTarget(a)}
                              >
                                物理删除(测试)
                              </button>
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
            body="请先激活渠道推广器、在系统设置配置渠道推广器连接或配对本机代理，然后点击「同步节点账号」或「Web 扫码新增账号」。"
          />
        )}
        <Pagination label="平台账号与授权" state={accountPage} />
      </Card>

      <ExecutorNodesPanel
        ctx={c}
        nodesInfo={nodesInfo}
        onChanged={setNodesInfo}
        onImportNode={(nodeId) => openActivateModal(nodeId)}
      />

      {activateOpen && (
        <Modal title="导入渠道推广器账号与业务数据" onClose={closeActivateModal}>
          {activateError && (
            <div role="alert" className="ops-modal-error">
              <XCircle size={16} style={{ flexShrink: 0, marginTop: 1 }} />
              <span>{activateError}</span>
            </div>
          )}

          {!activateJob ? (
            <form onSubmit={submitActivate}>
              <Field label="选择在线执行节点">
                <div className="deploy-url-row">
                  <select
                    name="node_id"
                    value={activateNodeId}
                    disabled={activateSubmitting}
                    onChange={(e) => {
                      const nextId = e.target.value;
                      setActivateNodeId(nextId);
                      setActivateError("");
                      void fetchPreview(nextId);
                    }}
                    required
                  >
                    <option value="">请选择节点</option>
                    {nonRevokedNodes.map((n: Row) => (
                      <option key={n.id} value={n.id}>
                        {n.name} ({n.status === "online" ? "在线" : n.status})
                        {n.active_promoter_label ? ` · ${n.active_promoter_label}` : ""}
                      </option>
                    ))}
                  </select>
                  <button
                    type="button"
                    onClick={() => fetchPreview(activateNodeId)}
                    disabled={previewLoading || activateSubmitting || !activateNodeId}
                  >
                    {previewLoading ? "读取中..." : "刷新探测"}
                  </button>
                </div>
              </Field>

              {previewError && <Notice>{previewError}</Notice>}

              {previewData && (
                <div className="schema-preview" style={{ marginBottom: 12 }}>
                  <div style={{ display: "grid", gap: 6 }}>
                    <div>
                      <strong>识别到渠道推广器账号：</strong>
                      {previewData.detected ? (
                        <>
                          <span>{previewData.display_label}</span>
                          {previewData.external_user_id && (
                            <small className="muted" style={{ marginLeft: 6 }}>
                              #{previewData.external_user_id}
                            </small>
                          )}
                          {previewData.already_activated && (
                            <span className="badge good" style={{ marginLeft: 8 }}>
                              已激活过（再次提交将全量增量同步）
                            </span>
                          )}
                        </>
                      ) : (
                        <span>未自动探测到外部账号 ID，可填写下方人工标识名继续导入</span>
                      )}
                    </div>
                    <div className="ops-promoter-meta">
                      <span className="ops-chip">可导入业务账号：{previewData.account_count ?? 0} 个</span>
                      {previewData.post_count !== null && previewData.post_count !== undefined && (
                        <span className="ops-chip">作品快照：{previewData.post_count} 条</span>
                      )}
                      {previewData.verify_count !== null && previewData.verify_count !== undefined && (
                        <span className="ops-chip">视频号诊断：{previewData.verify_count} 条</span>
                      )}
                      {Object.entries(previewData.platform_breakdown || {}).map(([pName, cnt]) => (
                        <span className="ops-chip" key={pName}>
                          {pName} × {String(cnt)}
                        </span>
                      ))}
                    </div>
                    {(previewData.sample_accounts || []).length > 0 && (
                      <small className="muted">
                        示例账号：
                        {(previewData.sample_accounts || [])
                          .slice(0, 6)
                          .map((sa: Row) => `${sa.nickname}(${sa.platform_name})`)
                          .join("、")}
                      </small>
                    )}
                  </div>
                </div>
              )}

              {previewData && !previewData.detected && (
                <Field label="手动标识名称（未自动探测到账号ID时必填）">
                  <input name="manual_name" placeholder="例如：运营公用主机渠道推广器" required />
                </Field>
              )}

              <Field label="渠道推广器备注名（可选，将作为主展示名称）">
                <input name="remark" maxLength={80} placeholder="例如：上海运营主号A" />
              </Field>
              <Field label="脱敏手机号（可选，仅保留前3后4位如 138****5678）">
                <input name="masked_mobile" maxLength={20} placeholder="例如：138****5678" />
              </Field>
              {canShareManage && (
                <Field label="归属范围">
                  <select
                    name="owner_scope"
                    defaultValue={
                      previewData?.node_scope === "client_local" ? "personal" : "team_shared"
                    }
                  >
                    <option value="team_shared">团队共享（团队长/管理员可认领分配）</option>
                    <option value="personal">个人专属</option>
                  </select>
                </Field>
              )}
              <div style={{ display: "grid", gap: 6, marginBottom: 14 }}>
                <label className="check-row">
                  <input type="checkbox" name="import_posts" defaultChecked />
                  同时导入作品快照（仅读渠道推广器本地缓存）
                </label>
                <label className="check-row">
                  <input type="checkbox" name="import_verify" defaultChecked />
                  同时导入视频号最近诊断摘要
                </label>
                <label className="check-row">
                  <input type="checkbox" name="import_stats" defaultChecked />
                  同时导入账号粉丝等统计快照
                </label>
              </div>
              {activateSubmitting && (
                <div className="ops-import-progress" style={{ marginBottom: 12 }}>
                  <div className="ops-import-progress-head">
                    <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                      <Loader2 size={15} className="ops-spin" />
                      正在提交并初始化导入任务...
                    </span>
                  </div>
                </div>
              )}
              <button
                className="primary"
                disabled={activateSubmitting || previewLoading || !activateNodeId}
              >
                {activateSubmitting ? "正在启动导入..." : "开始导入账号数据"}
              </button>
            </form>
          ) : (
            <div className="ops-import-result-wrap">
              {activateJob.status === "completed" && activateJob.result?.promoter_account && (
                <div className="ops-feedback-banner success" style={{ marginBottom: 12 }}>
                  <div className="ops-feedback-main">
                    <CheckCircle2 size={18} color="#176643" style={{ flexShrink: 0, marginTop: 2 }} />
                    <div>
                      <strong>
                        已成功激活渠道推广器「{activateJob.result.promoter_account.display_label}」
                      </strong>
                      <p>
                        节点：{activateJob.node_name || activateJob.result.promoter_account.node_name || "—"}
                        {activateJob.result.promoter_account.external_user_id
                          ? ` · 外部账号 #${activateJob.result.promoter_account.external_user_id}`
                          : ""}
                      </p>
                    </div>
                  </div>
                  <Badge value={activateJob.result.promoter_account.runtime_status || "online_active"} />
                </div>
              )}

              <div className="ops-import-progress">
                <div className="ops-import-progress-head">
                  <strong>
                    {activateJob.status === "running"
                      ? "正在执行激活与全量导入"
                      : activateJob.status === "completed"
                        ? "导入全部完成"
                        : "导入过程已中断"}
                  </strong>
                  <span>{activateJob.percent ?? 0}%</span>
                </div>
                <progress max={100} value={activateJob.percent ?? 0} aria-label="渠道推广器导入进度" />
                <small className="muted">{activateJob.message || "正在处理..."}</small>
              </div>

              <div className="ops-import-stats-grid">
                <div className="ops-import-stat-card">
                  <span>业务账号</span>
                  <strong>{activateJob.counts?.accounts_imported ?? 0}</strong>
                  {(activateJob.counts?.accounts_removed ?? 0) > 0 && (
                    <small className="muted">移除 {activateJob.counts.accounts_removed}</small>
                  )}
                </div>
                <div className="ops-import-stat-card">
                  <span>作品快照</span>
                  <strong>{activateJob.counts?.posts_imported ?? 0}</strong>
                </div>
                <div className="ops-import-stat-card">
                  <span>视频号诊断</span>
                  <strong>{activateJob.counts?.verify_imported ?? 0}</strong>
                </div>
                <div className="ops-import-stat-card">
                  <span>统计快照</span>
                  <strong>{activateJob.counts?.stats_imported ?? 0}</strong>
                </div>
              </div>

              <div className="ops-import-steps">
                {(activateJob.steps || []).map((step: Row) => (
                  <div key={step.key} className={`ops-import-step is-${step.status || "pending"}`}>
                    <div className="ops-import-step-icon">{renderStepIcon(String(step.status || "pending"))}</div>
                    <div className="ops-import-step-body">
                      <div className="ops-import-step-title">
                        <strong>{step.label}</strong>
                        <small className="muted">
                          {step.status === "completed"
                            ? "已完成"
                            : step.status === "running"
                              ? "进行中"
                              : step.status === "failed"
                                ? "失败"
                                : step.status === "skipped"
                                  ? "已跳过"
                                  : "待执行"}
                        </small>
                      </div>
                      {step.detail && <small className="muted">{step.detail}</small>}
                    </div>
                  </div>
                ))}
              </div>

              {(activateJob.warnings || []).length > 0 && (
                <div className="ops-import-warnings">
                  <strong>非阻塞提示（{(activateJob.warnings || []).length}）：</strong>
                  <ul>
                    {(activateJob.warnings || []).map((w: string, idx: number) => (
                      <li key={idx}>{w}</li>
                    ))}
                  </ul>
                </div>
              )}

              <div className="button-row" style={{ marginTop: 14, justifyContent: "flex-end" }}>
                {activateJob.status === "running" && (
                  <button type="button" className="primary" disabled>
                    正在激活并导入中，请稍候...
                  </button>
                )}
                {activateJob.status === "completed" && (
                  <>
                    {activateJob.result?.promoter_account?.id && (
                      <button
                        type="button"
                        className="primary"
                        onClick={() => {
                          setFilterPromoterId(String(activateJob.result.promoter_account.id));
                          setActivateOpen(false);
                        }}
                      >
                        查看该推广器旗下账号
                      </button>
                    )}
                    <button type="button" onClick={() => setActivateOpen(false)}>
                      完成并关闭
                    </button>
                  </>
                )}
                {activateJob.status === "failed" && (
                  <>
                    <button
                      type="button"
                      className="primary"
                      onClick={() => {
                        setActivateJob(null);
                        setActivateError("");
                      }}
                    >
                      返回修改重试
                    </button>
                    <button type="button" onClick={() => setActivateOpen(false)}>
                      关闭
                    </button>
                  </>
                )}
              </div>
            </div>
          )}
        </Modal>
      )}

      {editPromoter && (
        <Modal
          title={`编辑渠道推广器信息 · ${editPromoter.display_label}`}
          onClose={() => setEditPromoter(null)}
        >
          <form onSubmit={submitEditPromoter}>
            <Field label="备注名（优先展示，留空则自动使用昵称/账号名）">
              <input
                name="remark"
                defaultValue={editPromoter.remark || ""}
                maxLength={80}
                placeholder="例如：北京主控台"
              />
            </Field>
            <Field label="脱敏手机号（仅存脱敏后文本）">
              <input
                name="masked_mobile"
                defaultValue={editPromoter.masked_mobile || ""}
                maxLength={20}
                placeholder="138****5678"
              />
            </Field>
            {canShareManage && (
              <Field label="归属范围">
                <select name="owner_scope" defaultValue={editPromoter.owner_scope || "team_shared"}>
                  <option value="team_shared">团队节点</option>
                  <option value="personal">个人专属</option>
                </select>
              </Field>
            )}
            <button className="primary">保存更改</button>
          </form>
        </Modal>
      )}

      {loginModal && (
        <Modal
          title={
            reloginAccount
              ? `账号扫码重登 · ${reloginAccount.nickname}（${reloginAccount.platform_name}）`
              : "Web 无感上号（内嵌官方登录助手）"
          }
          onClose={() => {
            setLoginModal(false);
            setReloginAccount(null);
          }}
        >
          <form onSubmit={createIframeLogin} className="ops-inline-form">
            {!reloginAccount && (
              <Field label="选择平台">
                <select
                  name="platform"
                  value={selectedPlatform}
                  onChange={(e) => setSelectedPlatform(e.target.value)}
                >
                  {PLATFORMS.map(([cn]) => (
                    <option key={cn} value={cn}>
                      {cn}
                    </option>
                  ))}
                </select>
              </Field>
            )}
            {(reloginAccount?.platform === "Channels" || (!reloginAccount && selectedPlatform === "视频号")) && (
              <Field label="视频号登录方式">
                <select
                  name="sub_type"
                  value={channelsSubType}
                  onChange={(e) => setChannelsSubType(e.target.value)}
                >
                  <option value="1">视频号助手（默认）</option>
                  <option value="2">带货助手</option>
                </select>
              </Field>
            )}
            {!reloginAccount && nonRevokedNodes.length > 0 && (
              <Field label="执行节点（可选）">
                <select name="node_id" defaultValue="">
                  <option value="">自动按系统默认模式选择</option>
                  {nonRevokedNodes.map((n: Row) => (
                    <option key={n.id} value={n.id}>
                      {n.name} ({n.node_scope})
                    </option>
                  ))}
                </select>
              </Field>
            )}
            <button className="primary" disabled={busy}>
              生成并加载登录助手
            </button>
          </form>

          {challenge?.iframe_url && (
            <div className="ops-iframe-box">
              <Notice>
                {challenge.platform === "Channels"
                  ? "请使用「登录链接 / 登录助手」二维码完成视频号注册或过期重登（注意：账号行里的「扫脸验证」仅用于已登录账号的发布核验，登录失效时扫码会报错）。"
                  : "请扫码上方登录链接二维码，或在内嵌登录助手页面点击「获取登录二维码」并用对应平台手机 App 扫码确认；完成后点击下方「我已完成扫码 · 同步新账号」。"}
              </Notice>
              <div className="ops-login-qr-row">
                <img
                  src={`${challenge.qr_endpoint}?v=${challenge.id}`}
                  alt="登录链接二维码"
                  className="ops-qr-img"
                />
                <div className="ops-login-qr-meta">
                  <strong>登录链接二维码（登录助手）</strong>
                  <p className="muted">
                    可直接用手机扫码进入登录助手，也可在下方内嵌窗口点击「获取登录二维码」或在新窗口打开。
                  </p>
                  <a
                    className="button-link"
                    href={challenge.iframe_url}
                    target="_blank"
                    rel="noreferrer"
                  >
                    新窗口打开登录助手 ↗
                  </a>
                </div>
              </div>
              <iframe
                title="平台登录助手"
                src={challenge.iframe_url}
                referrerPolicy="no-referrer"
                className="ops-auth-iframe"
              />
              <div className="button-row">
                <button
                  className="primary"
                  onClick={() =>
                    c.run(async () => {
                      await post(`/ops/auth-challenges/${challenge.id}/complete`, {});
                      const res = await post("/ops/accounts/sync", {
                        node_id: challenge.node_id,
                        ...(reloginAccount ? {} : { source: "web_iframe" }),
                      });
                      setAccounts(res.accounts || []);
                      setReloginAccount(null);
                      setLoginModal(false);
                      load();
                    }, "已同步最新入库账号")
                  }
                >
                  我已完成扫码 · 同步新账号
                </button>
                <button
                  onClick={() =>
                    c.run(async () => {
                      await post(`/ops/auth-challenges/${challenge.id}/cancel`, {});
                      setChallenge(null);
                      setReloginAccount(null);
                      setLoginModal(false);
                    }, "已取消待办并回收上号链接")
                  }
                >
                  取消并回收链接
                </button>
              </div>
            </div>
          )}
        </Modal>
      )}

      {bindTarget && (
        <Modal title={`绑定归属IP · ${bindTarget.nickname}`} onClose={() => setBindTarget(null)}>
          <form onSubmit={bindIp}>
            <Field label="目标授权IP">
              <select name="ip_id" defaultValue={bindTarget.ip_id || ""} required>
                <option value="">请选择IP</option>
                {c.ips.map((ip) => (
                  <option key={ip.id} value={ip.id}>
                    {ip.name}
                  </option>
                ))}
              </select>
            </Field>
            <button className="primary">保存绑定</button>
          </form>
        </Modal>
      )}

      {removeTarget && (
        <Modal title={`从渠道推广器移除账号 · ${removeTarget.nickname}`} onClose={() => setRemoveTarget(null)}>
          <Notice>
            此操作仅从渠道推广器软件中移除对该账号的托管，不会注销抖音/小红书/视频号平台账号本身；但渠道推广器桌面端内该账号的统计与发布记录会被清除，获客空间历史作品与审计记录仍会保留。
          </Notice>
          <form onSubmit={submitRemoveAccount}>
            <Field label={`请输入账号昵称「${removeTarget.nickname}」以确认移除`}>
              <input name="confirm_nickname" required placeholder={removeTarget.nickname} />
            </Field>
            <label className="check-row">
              <input type="checkbox" name="cancel_pending" />
              若存在排队中的待发任务，同时取消后再移除
            </label>
            <button className="primary">确认从渠道推广器移除</button>
          </form>
        </Modal>
      )}

      {remarkTarget && (
        <Modal title={`设置账号备注 · ${remarkTarget.nickname}`} onClose={() => setRemarkTarget(null)}>
          <form onSubmit={submitRemark}>
            <Field label="备注内容（留空清除）">
              <input name="remark" maxLength={200} placeholder="例如：核心主号-华东区" />
            </Field>
            <button className="primary">保存备注</button>
          </form>
        </Modal>
      )}

      {dupData && (
        <Modal title="重复账号检查与去重" onClose={() => setDupData(null)}>
          <pre>{JSON.stringify(dupData, null, 2)}</pre>
          <div className="button-row">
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

      {offlinePromoterTarget && (
        <Modal
          title={`下线渠道推广器 · ${offlinePromoterTarget.display_label}`}
          onClose={() => setOfflinePromoterTarget(null)}
        >
          <Notice>
            此操作是「激活并导入」的逆向操作：会将该渠道推广器标记为已下线失效、暂停其待执行发布队列并使未完成验证二维码失效。旗下业务账号与历史数据完整保留，不会删除；后续可随时「重新激活」或将业务账号转移到其他渠道推广器。
          </Notice>
          <div className="button-row" style={{ justifyContent: "flex-end" }}>
            <button type="button" onClick={() => setOfflinePromoterTarget(null)}>
              取消
            </button>
            <button
              type="button"
              className="primary"
              onClick={() =>
                c.run(async () => {
                  await post(`/ops/promoter-accounts/${offlinePromoterTarget.id}/offline`, {});
                  setOfflinePromoterTarget(null);
                  load();
                }, `已下线渠道推广器「${offlinePromoterTarget.display_label}」`)
              }
            >
              确认下线失效
            </button>
          </div>
        </Modal>
      )}

      {deletePromoterTarget && (
        <Modal
          title={`物理删除渠道推广器 · ${deletePromoterTarget.display_label}`}
          onClose={() => setDeletePromoterTarget(null)}
        >
          <div className="ops-danger-box">
            <strong>物理清理确认：</strong>将从数据库永久删除该渠道推广器记录。
            <br />
            由于渠道推广器与业务账号为非强绑定关系，
            <strong>旗下已有业务账号不会被删除</strong>
            ，它们会解除推广器归属并
            <strong>自动标记为「已下线禁用」</strong>
            （暂停待发队列，但 IP 绑定、历史发布、作品快照与数据全部保留），后续可按需转移至其他渠道推广器并重新「上线启用」。
          </div>
          <div className="button-row" style={{ justifyContent: "flex-end" }}>
            <button type="button" onClick={() => setDeletePromoterTarget(null)}>
              取消
            </button>
            <button
              type="button"
              className="danger"
              onClick={() =>
                c.run(async () => {
                  const res = await api(
                    `/ops/promoter-accounts/${deletePromoterTarget.id}?confirm=true`,
                    { method: "DELETE" },
                  );
                  if (filterPromoterId === deletePromoterTarget.id) {
                    setFilterPromoterId("");
                  }
                  setDeletePromoterTarget(null);
                  load();
                  return res;
                }, `已物理删除渠道推广器「${deletePromoterTarget.display_label}」（旗下业务账号已解除归属并标记为下线禁用）`)
              }
            >
              确认物理删除
            </button>
          </div>
        </Modal>
      )}

      {transferTarget && (
        <Modal
          title={`转移业务账号归属 · ${transferTarget.nickname}`}
          onClose={() => setTransferTarget(null)}
        >
          <Notice>
            渠道推广器与业务账号并非强绑定。可将当前业务账号转移至其他已激活的渠道推广器（例如从 sonic 转移到张三），或先解除归属。
          </Notice>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              const f = new FormData(e.currentTarget);
              const nextPromoterId = String(f.get("promoter_account_id") || "").trim() || null;
              void c.run(async () => {
                await post(`/ops/accounts/${transferTarget.id}/transfer-promoter`, {
                  promoter_account_id: nextPromoterId,
                });
                setTransferTarget(null);
                load();
              }, nextPromoterId ? "已转移业务账号所属渠道推广器" : "已解除该业务账号的渠道推广器归属");
            }}
          >
            <Field label="目标渠道推广器">
              <select
                name="promoter_account_id"
                defaultValue={transferTarget.promoter_account_id || ""}
              >
                <option value="">解除推广器归属（暂不绑定任何渠道推广器）</option>
                {activePromoters.map((pa: Row) => (
                  <option key={pa.id} value={pa.id}>
                    {pa.display_label}
                    {pa.external_user_id ? ` (#${pa.external_user_id})` : ""}
                    {pa.node_name ? ` · ${pa.node_name}` : ""}
                  </option>
                ))}
              </select>
            </Field>
            <div className="button-row" style={{ justifyContent: "flex-end" }}>
              <button type="button" onClick={() => setTransferTarget(null)}>
                取消
              </button>
              <button className="primary">确认转移</button>
            </div>
          </form>
        </Modal>
      )}

      {offlineAccountTarget && (
        <Modal
          title={`下线禁用业务账号 · ${offlineAccountTarget.nickname}`}
          onClose={() => setOfflineAccountTarget(null)}
        >
          <Notice>
            仅在获客空间内下线禁用该业务账号：待执行队列任务将暂停、不可再派发新发布或执行实时诊断；不会影响桌面客户端托管状态，也不会删除历史发布记录，可随时点击「上线启用」恢复。
          </Notice>
          <div className="button-row" style={{ justifyContent: "flex-end" }}>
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
            逻辑删除会停用该业务账号并解除 IP 与渠道推广器归属，但完整保留所有历史发布任务、作品快照、指标与审计记录；后续常规同步不会静默恢复该账号。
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
            <div className="button-row" style={{ justifyContent: "flex-end" }}>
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
            物理删除仅用于测试期间清理测试数据，将永久删除该业务账号及其关联的发布任务、作品快照、统计指标与验证记录，且不可恢复！正式业务请使用「逻辑删除」。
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
            <div className="button-row" style={{ justifyContent: "flex-end" }}>
              <button type="button" onClick={() => setHardDeleteTarget(null)}>
                取消
              </button>
              <button className="danger">确认永久物理删除</button>
            </div>
          </form>
        </Modal>
      )}
    </>
  );
}
