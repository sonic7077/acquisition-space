import { Pagination, usePagination } from "../../components/Pagination";
import { useEffect, useRef, useState, type FormEvent } from "react";
import {
  Send,
  RefreshCw,
  Rocket,
  FileEdit,
  Video,
  RotateCw,
  AlertCircle,
  CheckCircle2,
  Clock,
} from "lucide-react";
import { api, patch, post, type Row } from "../../api";
import DeleteRecordButton from "../../components/DeleteRecordButton";
import LocalNodeDeployBanner from "../../components/LocalNodeDeployBanner";
import AccountNameWithLogin from "../../components/AccountNameWithLogin";
import { useAccountHealth } from "../../components/AccountHealthContext";
import { Badge, Card, Empty, Field, Modal, Notice, STATE, fmt, getError, safeHttpUrl } from "../../components/ui";
import { type Ctx, useRows } from "../../context";
import PublishTaskForm from "./PublishTaskForm";
import PublishOptionsFields, {
  beijingDateTimeAfter,
  buildMergedPlatformOptions,
  parseTagsInput,
  sanitizeChannelsShortTitle,
  validateChannelsShortTitle,
} from "../../components/PublishOptionsFields";

const PLATFORM_CODES: Record<string, string> = {
  抖音: "Douyin",
  小红书: "XiaoHongShu",
  视频号: "Channels",
  哔哩哔哩: "Bili",
  B站: "Bili",
  公众号: "GongZhongHao",
};

const PLATFORM_LABELS: Record<string, string> = {
  Douyin: "抖音",
  XiaoHongShu: "小红书",
  Channels: "视频号",
  Bili: "哔哩哔哩",
  GongZhongHao: "公众号",
};

const FAILED_STATES = ["REJECTED", "RETRYABLE_FAILED", "MISSED"];
const VERIFYING_STATES = ["SUBMITTING", "ACCEPTED", "PUBLISHING", "REVIEWING", "UNKNOWN"];

function publishMode(task: Row) {
  if (task.schedule_mode === "scheduled_draft") return "定时推送草稿箱";
  if (task.execution_mode === "draft") return "推送草稿箱";
  return task.schedule_owner === "platform" ? "平台定时发布" : "服务器定时发布";
}

function PublishMaterials({ row }: { row: Row }) {
  return <>
    {(row.video_filename || row.cover_filename) &&
      <p>视频 {row.video_filename || "无"} · 封面 {row.cover_filename || "未上传"}</p>}
    {row.images?.length > 0 && <p>配图 {row.images.join("、")}</p>}
    {typeof (row.body ?? row.publish_copy) === "string" && <Field label={row.body == null ? "发布简述" : "发布正文"}>
      <textarea value={row.body ?? row.publish_copy} readOnly rows={3} />
    </Field>}
  </>;
}

function formatElapsed(sec?: number | null): string {
  if (sec === null || sec === undefined || sec < 0) return "";
  if (sec < 60) return `${sec}秒`;
  const mins = Math.floor(sec / 60);
  const rem = sec % 60;
  return rem ? `${mins}分${rem}秒` : `${mins}分钟`;
}

function isVerifying(t: Row) {
  return (
    VERIFYING_STATES.includes(t.state) ||
    (t.verification_status === "verifying" && t.platform !== "GongZhongHao")
  );
}

type FeedbackState = {
  kind: "success" | "error" | "info";
  title: string;
  message: string;
  task?: Row;
} | null;

export default function OpsTasks(c: Ctx & { initialDraftId?: string; initialScheduleId?: string }) {
  const schedules = useRows("/schedules/options?unlinked_only=true", c.version),
    [tasks, setTasks] = useState<Row[]>([]),
    [accounts, setAccounts] = useState<Row[]>([]),
    [createDraftId, setCreateDraftId] = useState<string | null>(c.initialDraftId || null),
    [dispatchModal, setDispatchModal] = useState(false),
    [selectedScheduleId, setSelectedScheduleId] = useState(""),
    [legacyDetail, setLegacyDetail] = useState<Row | null>(null),
    [detailKey, setDetailKey] = useState(c.initialScheduleId || ""),
    [promoteTarget, setPromoteTarget] = useState<Row | null>(null),
    [promoteError, setPromoteError] = useState(""),
    [wechatModal, setWechatModal] = useState<Row | null>(null),
    [editRepublishTarget, setEditRepublishTarget] = useState<Row | null>(null),
    [editTitle, setEditTitle] = useState(""),
    [editCopy, setEditCopy] = useState(""),
    [editTagsText, setEditTagsText] = useState(""),
    [editCommentText, setEditCommentText] = useState(""),
    [editStructuredOptions, setEditStructuredOptions] = useState<Record<string, any>>({}),
    [editPlannedTime, setEditPlannedTime] = useState(""),
    [editSaving, setEditSaving] = useState(false),
    [editError, setEditError] = useState(""),
    [feedback, setFeedback] = useState<FeedbackState>(null),
    [reconciling, setReconciling] = useState(false);

  const prevStatesRef = useRef<Record<string, string>>({});
  const reconcilingRef = useRef(false);
  const { openRelogin } = useAccountHealth();

  const reportAttemptResult = (res: Row | null) => {
    if (!res) return;
    if (res.state === "PUBLISHED") {
      setFeedback({
        kind: "success",
        title: "发布已确认成功",
        message: res.evidence_url
          ? "已向平台查询确认发布成功，发表链接已回填。"
          : "已向平台查询确认发布成功。",
        task: res,
      });
      c.notify("已查询确认：发布成功");
    } else if (FAILED_STATES.includes(res.state)) {
      setFeedback({
        kind: "error",
        title: "发布失败",
        message:
          res.error_message ||
          res.verification_detail ||
          "平台拒绝发布，请修改文字或视频后再次发布。",
        task: res,
      });
    } else if (res.state === "DRAFT_PUSHED") {
      const confirmed = res.verification_status === "confirmed_success";
      setFeedback({
        kind: confirmed ? "success" : "info",
        title: confirmed ? "草稿箱推送已确认成功" : "已推送到草稿箱（待回读确认）",
        message: res.verification_detail || "草稿已推送，可查看任务状态。",
        task: res,
      });
      if (confirmed) c.notify("已回读确认草稿箱保存成功");
    } else if (res.state === "PLATFORM_SCHEDULED" && res.verification_status === "confirmed_success") {
      setFeedback({
        kind: "success",
        title: "定时发布任务已确认创建",
        message: res.verification_detail || "已进入平台定时队列，等待到点发布。",
        task: res,
      });
      c.notify("已确认平台定时任务创建成功");
    } else {
      setFeedback({
        kind: "info",
        title: "已提交，正在查询确认平台结果",
        message:
          res.verification_detail ||
          "正在上传视频并等待平台答复，页面将每 3 秒自动更新状态…",
        task: res,
      });
    }
  };

  const syncPrevStates = (rows: Row[]) => {
    const next: Record<string, string> = {};
    for (const r of rows) next[r.id] = r.state;
    prevStatesRef.current = next;
  };

  const load = () => {

    api<Row[]>(`/ops/publish-tasks`)
      .then((rows) => {
        syncPrevStates(rows);
        setTasks(rows);
      })
      .catch(() => {});
    api<Row[]>(`/ops/${c.can("ops-accounts") ? "accounts" : "publish-account-options"}`)
      .then(setAccounts)
      .catch(() => {});
  };

  useEffect(() => {
    load();
  }, [c.version]);

  const verifyingTasks = tasks.filter(isVerifying);
  const verifyingCount = verifyingTasks.length;
  const hasQueuedTasks = tasks.some(t => t.state === "QUEUED");

  const reconcileActive = async (manual = false) => {
    if (reconcilingRef.current) return;
    reconcilingRef.current = true;
    if (manual) setReconciling(true);
    try {

      const data = (await post(
        `/ops/publish-tasks/reconcile-active`,
        {},
      )) as { reconciled: number; items: Row[] };
      const items = data.items || [];
      for (const item of items) {
        const prev = prevStatesRef.current[item.id];
        if (prev && prev !== item.state) {
          if (item.state === "PUBLISHED" || FAILED_STATES.includes(item.state)) {
            reportAttemptResult(item);
          }
        }
      }
      syncPrevStates(items);
      setTasks(items);
    } catch {
      // Ignore transient poll errors; manual button or next poll will retry
    } finally {
      reconcilingRef.current = false;
      if (manual) setReconciling(false);
    }
  };

  const pollTasksReadOnly = async () => {
    if (reconcilingRef.current) return;
    try {

      const items = await api<Row[]>(`/ops/publish-tasks`);
      for (const item of items) {
        const prev = prevStatesRef.current[item.id];
        if (prev && prev !== item.state) {
          if (item.state === "PUBLISHED" || FAILED_STATES.includes(item.state)) {
            reportAttemptResult(item);
          }
        }
      }
      syncPrevStates(items);
      setTasks(items);
    } catch {
      // Ignore transient poll errors; next tick will refresh
    }
  };

  useEffect(() => {
    if (verifyingCount === 0 && !hasQueuedTasks) return;
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") {
        void pollTasksReadOnly();
      }
    }, 5000);
    return () => window.clearInterval(timer);
  }, [verifyingCount, hasQueuedTasks]);

  async function dispatch(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    const scheduleId = String(f.get("schedule_id") || "");
    await c.run(async () => {
      const res = await post(`/ops/schedules/${scheduleId}/dispatch`, {
        account_id: selectedSchedule?.account_id || f.get("account_id"),
        mode: f.get("mode"),
        schedule_owner: "server",
      });
      setDispatchModal(false);
      reportAttemptResult(res);
      load();
      return res;
    });
  }

  async function promoteDraft(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!promoteTarget) return;
    setPromoteError("");
    await c.run(async () => {
      let res: Row;
      try {
        res = await post(`/ops/publish-tasks/${promoteTarget.id}/publish-draft`, {
          confirm: true,
          schedule_owner: "server",
        });
      } catch (error) {
        setPromoteError(getError(error));
        throw error;
      }
      setPromoteTarget(null);
      reportAttemptResult(res);
      load();
      return res;
    });
  }

  function openEditRepublish(t: Row) {
    const platCode = String(t.platform || "");
    const rawOpts: Record<string, any> = { ...(t.platform_options || {}) };
    if (platCode === "Channels" && !String(rawOpts.CAT_shortTitle || "").trim()) {
      const autoCleaned = sanitizeChannelsShortTitle(String(t.title || ""));
      rawOpts.CAT_shortTitle = autoCleaned || String(t.title || "").slice(0, 16);
    }
    setEditRepublishTarget(t);
    setEditTitle(String(t.title || ""));
    setEditCopy(String(t.publish_copy || ""));
    setEditTagsText(Array.isArray(t.tags) ? t.tags.join(" ") : "");
    setEditCommentText(String(t.comment || ""));
    setEditStructuredOptions(rawOpts);
    setEditPlannedTime(beijingDateTimeAfter(1));
    setEditError("");
  }

  async function submitEditRepublish(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!editRepublishTarget || editSaving) return;
    const platCode = String(editRepublishTarget.platform || "");
    if (platCode === "Channels") {
      const stErr = validateChannelsShortTitle(String(editStructuredOptions.CAT_shortTitle || ""));
      if (stErr) {
        setEditError(`视频号短标题格式有误：${stErr}`);
        return;
      }
    }
    const mergedOpts = buildMergedPlatformOptions(editStructuredOptions, "");
    if (!mergedOpts.ok) {
      setEditError(mergedOpts.error);
      return;
    }
    const tags = parseTagsInput(editTagsText);
    const plannedAt = editPlannedTime ? `${editPlannedTime}+08:00` : undefined;
    setEditSaving(true);
    setEditError("");
    try {
      await c.run(async () => {
        try {
          const res = await post(`/ops/publish-tasks/${editRepublishTarget.id}/republish`, {
            schedule_owner: "server",
            title: editTitle.trim() || undefined,
            ...(platCode !== "GongZhongHao" ? { publish_copy: editCopy.trim() } : {}),
            tags,
            comment: editCommentText.trim(),
            platform_options: mergedOpts.value,
            ...(plannedAt ? { planned_at: plannedAt } : {}),
          });
          setEditRepublishTarget(null);
          reportAttemptResult(res);
          load();
          return res;
        } catch (error) {
          setEditError(getError(error));
          throw error;
        }
      }, "已更新发布参数并提交再次发布");
    } finally {
      setEditSaving(false);
    }
  }

  async function republish(t: Row) {
    const errText = `${t.error_message || ""} ${t.verification_detail || ""}`;
    if (String(t.platform || "") === "Channels") {
      const curShort = String(t.platform_options?.CAT_shortTitle || "");
      const stErr = validateChannelsShortTitle(curShort || String(t.title || ""));
      if (stErr || errText.includes("短标题")) {
        openEditRepublish(t);
        setEditError(`请先修正视频号短标题后再重发：${stErr || errText.trim()}`);
        return;
      }
    }
    await c.run(async () => {
      const res = await post(`/ops/publish-tasks/${t.id}/republish`, { schedule_owner: "server" });
      reportAttemptResult(res);
      load();
      return res;
    });
  }

  async function confirmWechat(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!wechatModal) return;
    const f = new FormData(e.currentTarget);
    await c.run(async () => {
      await post(`/ops/publish-tasks/${wechatModal.id}/confirm-published`, {
        evidence_url: f.get("evidence_url"),
      });
      setWechatModal(null);
      load();
    }, "已核验并登记公众号公开发表链接");
  }

  const taskPage = usePagination(tasks);
  const legacyPage = usePagination(schedules);
  const detail = tasks.find(task => task.id === detailKey || task.schedule_id === detailKey);
  const readySchedules = schedules.filter((s) => !s.read_only && s.execution_mode !== "manual" &&
    !["cancelled", "needs_review", "unknown", "published"].includes(s.status));
  const selectedSchedule = readySchedules.find((s) => s.id === selectedScheduleId);
  const platformAccounts = selectedSchedule && !selectedSchedule.account_id ? accounts.filter(
    (a) => a.platform === PLATFORM_CODES[selectedSchedule.platform] &&
      !["disabled", "promoter_disabled", "deleted", "removed"].includes(String(a.availability_status || "")),
  ) : [];

  return (
    <>
      <LocalNodeDeployBanner ctx={c} scene="立即发布、定时发布与草稿箱推送" />
      <Notice>
        统一发布任务中心：抖音/小红书/视频号/B站走渠道推广器 MCP。提交发布或推草稿箱后，系统会自动向平台查询确认真实结果并反馈失败原因；发布失败可直接修改文字/视频并再次发布。结果未知（UNKNOWN）禁止直接重试，须先核对状态。
      </Notice>

      {feedback && (
        <div role="status" className={`ops-feedback-banner ${feedback.kind}`}>
          <div className="ops-feedback-main">
            {feedback.kind === "success" ? (
              <CheckCircle2 size={18} />
            ) : feedback.kind === "error" ? (
              <AlertCircle size={18} />
            ) : (
              <Clock size={18} />
            )}
            <div>
              <strong>{feedback.title}</strong>
              <p>{feedback.message}</p>
            </div>
          </div>
          <div className="button-row">
            {feedback.kind === "error" && feedback.task && (
              <>
                <button
                  type="button"
                  className="text-button"
                  onClick={() => openEditRepublish(feedback.task!)}
                >
                  <FileEdit size={14} />
                  修改发布内容
                </button>
                <button
                  type="button"
                  className="text-button"
                  onClick={() => c.go("assets", feedback.task!.draft_id)}
                >
                  <Video size={14} />
                  修改视频
                </button>
                <button
                  type="button"
                  className="primary"
                  onClick={() => republish(feedback.task!)}
                >
                  <RotateCw size={14} />
                  再次发布
                </button>
              </>
            )}
            <button type="button" className="text-button" onClick={() => setFeedback(null)}>
              关闭
            </button>
          </div>
        </div>
      )}

      <Card
        title={`发布任务与草稿记录 · ${tasks.length}`}
        action={
          <div className="button-row">
            <button onClick={load}>
              <RefreshCw size={15} />
              刷新
            </button>
            <button className="primary" onClick={() => setCreateDraftId("")}>
              <Send size={15} />
              新建发布任务
            </button>
          </div>
        }
      >
        {verifyingCount > 0 && (
          <div className="ops-live-verify-bar">
            <span>
              后台独立发布服务正在持续核对 {verifyingCount} 条任务（页面每 5 秒只读同步状态）
            </span>
            <button
              type="button"
              className="text-button"
              disabled={reconciling}
              onClick={() => reconcileActive(true)}
            >
              {reconciling ? "核对中…" : "立即全部核对"}
            </button>
          </div>
        )}
        {tasks.length ? (
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>内容 / 排期</th>
                  <th>平台 / 账号</th>
                  <th>模式 / 计划时间</th>
                  <th>执行状态</th>
                  <th>凭证 / 说明</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {taskPage.items.map((t) => {
                  const isFailed = FAILED_STATES.includes(t.state);
                  const verifying = isVerifying(t);
                  return (
                    <tr key={t.id}>
                      <td>
                        <strong>{t.title || "未命名稿件"}</strong>
                        <small>
                          第 {t.attempt_no} 次执行
                          {t.content_type === "pics"
                            ? ` · 图文(${t.image_count || 0}张)`
                            : t.content_type === "wechat_draft"
                              ? (t.execution_mode === "publish" ? " · 公众号正式发表" : " · 公众号草稿")
                              : " · 视频"}
                          {t.video_storage_mode === "local_path" ? " · 本机路径" : ""}
                        </small>
                      </td>
                      <td>
                        <AccountNameWithLogin
                          accountId={t.account_id}
                          nickname={t.account_nickname}
                          platform={t.platform}
                          showPlatform
                          variant="table"
                          emptyText="账号未记录"
                          onReloginSuccess={() => load()}
                        />
                      </td>
                      <td className="ops-time-cell">
                        <div>{publishMode(t)}</div>
                        <small>{fmt(t.planned_at_utc)}</small>
                      </td>
                      <td>
                        <div className="exec-status-cell">
                          <Badge value={t.state} />
                          {t.state === "QUEUED" ? (
                            <small className="muted">{t.execution_mode === "publish" && t.schedule_owner === "server" ? "等待计划时间" : "等待后台派发"}</small>
                          ) : verifying ? (
                            <small className="ops-verify-tag verifying">
                              {t.state === "SUBMITTING" ? "准备/提交中" : "上传/确认中"}
                              {t.elapsed_sec ? ` · 已持续 ${formatElapsed(t.elapsed_sec)}` : "…"}
                            </small>
                          ) : t.verification_status === "confirmed_success" ? (
                            <small className="ops-verify-tag ok">
                              已查询确认{t.last_verified_at ? ` · ${fmt(t.last_verified_at)}` : ""}
                            </small>
                          ) : t.verification_status === "confirmed_failed" ? (
                            <small className="ops-verify-tag fail">
                              平台确认失败{t.last_verified_at ? ` · ${fmt(t.last_verified_at)}` : ""}
                            </small>
                          ) : t.verification_status === "unverified" ? (
                            <small className="ops-verify-tag">待核对确认</small>
                          ) : null}
                        </div>
                      </td>
                      <td>
                        {isFailed ? (
                          <div>
                            <div className="ops-task-error">
                              {t.error_message || t.verification_detail || "发布失败"}
                            </div>
                            {t.error_class === "ACCOUNT_LOGIN_EXPIRED" && t.account_id && t.can_operate_node !== false && (
                              <button
                                type="button"
                                className="acc-login-badge"
                                style={{ marginTop: 4 }}
                                onClick={() =>
                                  openRelogin(String(t.account_id), {
                                    onSuccess: () => {
                                      load();
                                      c.notify("账号已重新登录，现在可以点击「重试」续发该任务");
                                    },
                                  })
                                }
                              >
                                立即扫码重登
                              </button>
                            )}
                          </div>
                        ) : safeHttpUrl(t.evidence_url) ? (
                          <div>
                            <a href={safeHttpUrl(t.evidence_url)} target="_blank" rel="noreferrer">
                              查看发表链接
                            </a>
                            {t.verification_detail && (
                              <small className="muted" style={{ display: "block" }}>
                                {t.verification_detail}
                              </small>
                            )}
                          </div>
                        ) : t.state === "PUBLISHED" ? (
                          <div>
                            <small>
                              已查询确认发布成功
                            </small>
                            {t.verification_detail && (
                              <small className="muted" style={{ display: "block" }}>
                                {t.verification_detail}
                              </small>
                            )}
                          </div>
                        ) : t.vendor_draft_id ? (
                          <div>
                            <small>已提交到草稿箱</small>
                            {t.verification_detail && (
                              <small className="muted" style={{ display: "block" }}>
                                {t.verification_detail}
                              </small>
                            )}
                          </div>
                        ) : (
                          <small className="muted">
                            {t.verification_detail || t.error_message || "—"}
                          </small>
                        )}
                      </td>
                      <td>
                        {t.removal_reason && <small className="muted">{t.removal_reason}</small>}
                        <div className="button-row">
                          <button className="text-button" onClick={() => setDetailKey(t.id)}>详情</button>
                        {!(t.removal_reason || t.read_only) && <>
                          {t.can_operate_node !== false && t.state === "DRAFT_PUSHED" && t.platform !== "GongZhongHao" && t.vendor_draft_id && (
                            <button className="text-button" onClick={() => { setPromoteError(""); setPromoteTarget(t); }}>
                              <Rocket size={14} />
                              一键转正式发布
                            </button>
                          )}
                          {t.can_operate_node !== false && t.state === "DRAFT_PUSHED" && t.platform === "GongZhongHao" && (!t.vendor_draft_id || String(t.vendor_draft_id).startsWith("manual-")) && (
                            <button
                              className="text-button primary-text"
                              onClick={() => republish(t)}
                            >
                              <RotateCw size={14} />
                              重新推草稿箱
                            </button>
                          )}
                          {t.can_operate_node !== false && t.state === "DRAFT_PUSHED" && t.platform === "GongZhongHao" && t.wechat_certified && t.vendor_draft_id && !String(t.vendor_draft_id).startsWith("manual-") && (
                            <button
                              className="text-button primary-text"
                              onClick={() =>
                                c.run(async () => {
                                  const res = await post(`/ops/publish-tasks/${t.id}/publish-draft`, { confirm: true });
                                  reportAttemptResult(res);
                                  load();
                                  return res;
                                }, "已提交微信官方正式发表（freepublish）")
                              }
                            >
                              <Rocket size={14} />
                              一键转正式发表
                            </button>
                          )}
                          {isFailed && (
                            <>
                              <button
                                className="text-button"
                                onClick={() => openEditRepublish(t)}
                              >
                                <FileEdit size={14} />
                                修改发布内容
                              </button>
                              <button
                                className="text-button"
                                onClick={() => c.go("assets", t.draft_id)}
                              >
                                <Video size={14} />
                                修改视频
                              </button>
                              {t.can_operate_node !== false && (
                                <button
                                  className="text-button primary-text"
                                  onClick={() => republish(t)}
                                >
                                  <RotateCw size={14} />
                                  再次发布
                                </button>
                              )}
                            </>
                          )}
                          {t.can_operate_node !== false && ["WAITING_CLIENT_ONLINE", "WAITING_MEDIA_SOURCE_ONLINE"].includes(t.state) && (
                            <button
                              className="text-button"
                              onClick={() =>
                                c.run(async () => {
                                  const res = await post(`/ops/publish-tasks/${t.id}/retry`, {});
                                  reportAttemptResult(res);
                                  load();
                                  return res;
                                })
                              }
                            >
                              安全重试
                            </button>
                          )}
                          {t.can_operate_node !== false &&
                            ["ACCEPTED", "PUBLISHING", "REVIEWING", "PLATFORM_SCHEDULED", "UNKNOWN", "DRAFT_PUSHED"].includes(t.state) &&
                            t.platform !== "GongZhongHao" && (
                              <>
                                <button
                                  className="text-button"
                                  onClick={() =>
                                    c.run(async () => {
                                      const res = await post(`/ops/publish-tasks/${t.id}/reconcile`, {});
                                      reportAttemptResult(res);
                                      load();
                                      return res;
                                    })
                                  }
                                >
                                  核对状态
                                </button>
                                {t.state !== "DRAFT_PUSHED" && (
                                  <button
                                    className="text-button"
                                    onClick={() =>
                                      c.run(async () => {
                                        const res = await post(`/ops/publish-tasks/${t.id}/reconcile?deep=true`, {});
                                        reportAttemptResult(res);
                                        load();
                                        return res;
                                      })
                                    }
                                  >
                                    深度核对
                                  </button>
                                )}
                              </>
                            )}
                          {t.can_operate_node !== false &&
                            t.platform === "GongZhongHao" &&
                            ["PUBLISHING", "ACCEPTED", "REVIEWING", "UNKNOWN"].includes(t.state) &&
                            t.platform_post_id && (
                              <button
                                className="text-button"
                                onClick={() =>
                                  c.run(async () => {
                                    const res = await post(`/ops/publish-tasks/${t.id}/reconcile`, {});
                                    reportAttemptResult(res);
                                    load();
                                    return res;
                                  })
                                }
                              >
                                核对发表状态
                              </button>
                            )}
                          {t.state === "DRAFT_PUSHED" && t.platform === "GongZhongHao" && (
                            <button className="text-button" onClick={() => setWechatModal(t)}>
                              确认群发链接
                            </button>
                          )}
                          {!["PUBLISHED", "CANCELLED"].includes(t.state) &&
                            (t.can_operate_node !== false ||
                              ["QUEUED", "WAITING_CLIENT_ONLINE", "RETRYABLE_FAILED", "REJECTED", "MISSED", "DRAFT_PUSHED"].includes(t.state)) && (
                            <button
                              className="text-button"
                              onClick={() =>
                                c.run(async () => {
                                  await post(`/ops/publish-tasks/${t.id}/cancel`, {});
                                  load();
                                }, "任务已取消")
                              }
                            >
                              取消
                            </button>
                          )}
                          {t.can_operate_node === false && <small className="muted">队员本机执行</small>}
                        </>}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty title="暂无发布任务" body="新建发布任务，或从「待发布任务」发送已准备好的稿件。" />
        )}
        <Pagination label="发布任务" state={taskPage} />
      </Card>

      {schedules.length > 0 && <Card title={`人工发布与历史排期 · ${schedules.length}`}>
        <div className="table-scroll"><table>
          <thead><tr><th>内容</th><th>平台 / 账号</th><th>计划时间</th><th>状态</th><th>操作</th></tr></thead>
          <tbody>{legacyPage.items.map(row => <tr key={row.id}>
            <td>{row.title}{row.execution_mode === "manual" && <small>人工发布</small>}</td>
            <td>{row.platform} · {row.account}</td><td>{fmt(row.planned_at)}</td>
            <td><Badge value={row.status} /></td>
            <td><div className="button-row">
              <button className="text-button" onClick={() => setLegacyDetail(row)}>详情</button>
              {readySchedules.some(item => item.id === row.id) && <button className="text-button" onClick={() => {
                setSelectedScheduleId(row.id);
                setDispatchModal(true);
              }}>派发</button>}
              {!row.read_only && c.me.role !== "member" && <DeleteRecordButton run={c.run}
                url={`/schedules/${row.id}`} label={row.execution_mode === "manual" ? "发布任务" : "历史排期"} name={row.title} textButton />}
            </div></td>
          </tr>)}</tbody>
        </table></div>
        <Pagination label="人工发布与历史排期" state={legacyPage} />
      </Card>}

      {createDraftId !== null && <PublishTaskForm c={c} initialDraftId={createDraftId}
        close={() => setCreateDraftId(null)} onCreated={load} />}

      {detail && <Modal title={`发布任务详情 · ${detail.title || "未命名稿件"}`} onClose={() => setDetailKey("")}>
        <p style={{ display: "flex", alignItems: "center", flexWrap: "wrap", gap: 6 }}>
          <AccountNameWithLogin
            accountId={detail.account_id}
            nickname={detail.account_nickname}
            platform={detail.platform}
            platformName={detail.platform === "GongZhongHao" ? "公众号" : detail.platform}
            showPlatform
            variant="inline"
            onReloginSuccess={() => load()}
          />
          <span>· {publishMode(detail)}</span>
        </p>
        <Badge value={detail.state} />
        <p>计划时间 {fmt(detail.planned_at_utc)}</p>
        {detail.prepublish_at_utc && <p>计划推送草稿 {fmt(detail.prepublish_at_utc)}</p>}
        {detail.published_at_utc && <p>实际发布时间 {fmt(detail.published_at_utc)}</p>}
        <PublishMaterials row={detail} />
        {detail.evidence_url && <p>{detail.evidence_url}</p>}
        {detail.error_message && <p className="error-text">{detail.error_message}</p>}
        <div className="modal-actions">
          {c.me.role !== "member" && !detail.read_only && !detail.removal_reason && detail.schedule_id &&
            <DeleteRecordButton run={c.run} url={`/schedules/${detail.schedule_id}`} label="排期"
              name={detail.title} onDeleted={() => { setDetailKey(""); load(); }} />}
          {c.can("ops-calendar") && <button className="primary" onClick={() => c.go("ops-calendar")}>查看发布日历</button>}
        </div>
      </Modal>}

      {legacyDetail && <Modal title={`${legacyDetail.execution_mode === "manual" ? "人工发布" : "历史排期"} · ${legacyDetail.title}`} onClose={() => setLegacyDetail(null)}>
        <p>{legacyDetail.platform} · {legacyDetail.account} · {fmt(legacyDetail.planned_at)}</p>
        <Badge value={legacyDetail.status} />
        <PublishMaterials row={legacyDetail.snapshot || {}} />
        {legacyDetail.published_at && <p>实际发布时间 {fmt(legacyDetail.published_at)}</p>}
        <form onSubmit={event => {
          event.preventDefault();
          const data = Object.fromEntries(new FormData(event.currentTarget));
          void c.run(async () => {
            const updated = await patch(`/schedules/${legacyDetail.id}`, data);
            setLegacyDetail(updated);
          }, "发布状态已记录");
        }}>
          <Field label="实际执行状态"><select name="status" defaultValue={legacyDetail.status} disabled={legacyDetail.read_only}>
            {["planned", "staged", "published", "unknown", "cancelled"].map(status =>
              <option key={status} value={status}>{STATE[status]}</option>)}
          </select></Field>
          <Field label="发表链接或人工核验凭证"><input name="evidence"
            defaultValue={legacyDetail.evidence || ""} readOnly={legacyDetail.read_only} /></Field>
          {(!legacyDetail.read_only || (legacyDetail.draft_id && c.can("assets"))) && <div className="modal-actions">
            {legacyDetail.draft_id && c.can("assets") &&
              <button type="button" onClick={() => c.go("assets", legacyDetail.draft_id)}>打开关联媒体</button>}
            {!legacyDetail.read_only && <button className="primary">保存执行结果</button>}
          </div>}
        </form>
      </Modal>}

      {dispatchModal && (
        <Modal title="派发排期到执行节点" onClose={() => setDispatchModal(false)}>
          <form onSubmit={dispatch}>
            <Field label="选择已有排期">
              <select
                name="schedule_id"
                value={selectedScheduleId}
                onChange={(e) => setSelectedScheduleId(e.target.value)}
                required
              >
                <option value="">请选择排期</option>
                {readySchedules.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.title} · {s.platform} · {fmt(s.planned_at)}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="目标平台账号">
              {selectedSchedule?.account_id ? (
                <div style={{ display: "flex", alignItems: "center", gap: 8, padding: "6px 0" }}>
                  <AccountNameWithLogin
                    accountId={selectedSchedule.account_id}
                    nickname={selectedSchedule.account}
                    platformName={selectedSchedule.platform}
                    variant="inline"
                    onReloginSuccess={() => load()}
                  />
                </div>
              ) : (
                <>
                  <select key={selectedScheduleId} name="account_id" required disabled={!platformAccounts.length}>
                    <option value="">{selectedSchedule && !platformAccounts.length
                      ? `暂无可用的${selectedSchedule.platform}账号`
                      : "请选择平台账号"}</option>
                    {platformAccounts.map((a) => (
                      <option key={a.id} value={a.id}>
                        {a.availability_status === "platform_expired" ? "⚠ " : ""}{a.platform_name} · {a.nickname} ({a.login_status})
                      </option>
                    ))}
                  </select>
                  {platformAccounts.some((a) => a.availability_status === "platform_expired") && (
                    <div className="acc-select-relogin-strip">
                      <span>存在未登录账号：</span>
                      {platformAccounts
                        .filter((a) => a.availability_status === "platform_expired")
                        .map((a) => (
                          <AccountNameWithLogin
                            key={a.id}
                            accountId={a.id}
                            nickname={a.nickname}
                            platform={a.platform}
                            platformName={a.platform_name}
                            loginStatus={a.login_status}
                            availabilityStatus={a.availability_status}
                            canOperateNode={a.can_operate_node}
                            variant="pill"
                            onReloginSuccess={() => load()}
                          />
                        ))}
                    </div>
                  )}
                </>
              )}
            </Field>
            {selectedSchedule?.platform !== "公众号" && typeof selectedSchedule?.snapshot?.publish_copy === "string" && (
              <Field label="发布简述">
                <textarea aria-label="发布简述" readOnly rows={3} value={selectedSchedule.snapshot.publish_copy} placeholder="未填写视频发布说明" />
              </Field>
            )}
            <Field label="执行动作">
              <select name="mode" defaultValue="draft">
                <option value="draft">仅推送到草稿箱（安全联调/预审推荐）</option>
                <option value="publish">正式创建发布任务</option>
              </select>
            </Field>
            <Notice>系统会自动校验稿件批准状态、视频 SHA-256 哈希与每账号每日最多 3 条上限；默认由服务器到点触发并自动核对平台结果。</Notice>
            <div className="modal-actions">
              <button className="primary" disabled={!selectedSchedule?.account_id && !platformAccounts.length}>提交执行</button>
            </div>
          </form>
        </Modal>
      )}

      {promoteTarget && (
        <Modal title={`草稿转正式发布 · ${promoteTarget.title || "未命名稿件"}`} onClose={() => setPromoteTarget(null)}>
          <Notice>
            将调用渠道推广器把该草稿转为正式发布任务（账号：
            <AccountNameWithLogin
              accountId={promoteTarget.account_id}
              nickname={promoteTarget.account_nickname}
              platform={promoteTarget.platform}
              variant="inline"
              onReloginSuccess={() => load()}
            />
            ）。提交后会自动查询确认平台结果。
          </Notice>
          <form onSubmit={promoteDraft}>
            {promoteError && <p className="error-text" role="alert">{promoteError}</p>}
            <div className="modal-actions">
              <button className="primary">确认转正式发布</button>
            </div>
          </form>
        </Modal>
      )}

      {editRepublishTarget && (
        <Modal
          title={`修改发布内容并再次发布 · ${PLATFORM_LABELS[editRepublishTarget.platform] || editRepublishTarget.platform}`}
          onClose={() => { if (!editSaving) setEditRepublishTarget(null); }}
        >
          {(editRepublishTarget.error_message || editRepublishTarget.verification_detail) && (
            <div
              role="alert"
              style={{
                marginBottom: 12,
                padding: "10px 12px",
                borderRadius: 8,
                border: "1px solid #fecaca",
                background: "#fef2f2",
                color: "#991b1b",
                fontSize: 13,
              }}
            >
              <strong>上次失败原因：</strong>
              {editRepublishTarget.error_message || editRepublishTarget.verification_detail}
            </div>
          )}
          <form onSubmit={submitEditRepublish} aria-busy={editSaving}>
            <Field label="发布标题">
              <input
                value={editTitle}
                maxLength={120}
                disabled={editSaving}
                onChange={(e) => { setEditTitle(e.target.value); setEditError(""); }}
              />
            </Field>
            {editRepublishTarget.platform !== "GongZhongHao" && (
              <Field label="发布简述">
                <textarea
                  value={editCopy}
                  rows={3}
                  maxLength={1000}
                  disabled={editSaving}
                  onChange={(e) => { setEditCopy(e.target.value); setEditError(""); }}
                />
              </Field>
            )}
            <PublishOptionsFields
              platform={PLATFORM_LABELS[editRepublishTarget.platform] || editRepublishTarget.platform}
              contentType={(editRepublishTarget.content_type || "video") as "video" | "pics" | "wechat_draft"}
              onContentTypeChange={() => {}}
              tagsText={editTagsText}
              onTagsTextChange={setEditTagsText}
              commentText={editCommentText}
              onCommentTextChange={setEditCommentText}
              structuredOptions={editStructuredOptions}
              onStructuredOptionsChange={(next) => { setEditStructuredOptions(next); setEditError(""); }}
              disabled={editSaving}
              hideContentType
              autoApplyDefaults={false}
              autoFocusShortTitle={
                editRepublishTarget.platform === "Channels" &&
                `${editRepublishTarget.error_message || ""} ${editRepublishTarget.verification_detail || ""}`.includes("短标题")
              }
              fallbackTitle={editTitle}
            />
            <Field label="计划时间（北京时间）">
              <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
                <input
                  type="datetime-local"
                  value={editPlannedTime}
                  disabled={editSaving}
                  style={{ flex: 1 }}
                  onChange={(e) => { setEditPlannedTime(e.target.value); setEditError(""); }}
                />
                <button
                  type="button"
                  disabled={editSaving}
                  style={{ whiteSpace: "nowrap" }}
                  onClick={() => setEditPlannedTime(beijingDateTimeAfter(1))}
                >
                  1分钟后
                </button>
              </div>
            </Field>
            {editError && <p className="error-text" role="alert">{editError}</p>}
            <div className="modal-actions" style={{ justifyContent: "space-between" }}>
              <button
                type="button"
                className="text-button"
                disabled={editSaving}
                onClick={() => {
                  const did = editRepublishTarget.draft_id;
                  setEditRepublishTarget(null);
                  c.go("assets", did);
                }}
              >
                去待发布任务改素材 ↗
              </button>
              <button className="primary" disabled={editSaving}>
                {editSaving ? "提交中…" : "保存并再次发布"}
              </button>
            </div>
          </form>
        </Modal>
      )}

      {wechatModal && (
        <Modal title="登记公众号群发公开链接" onClose={() => setWechatModal(null)}>
          <form onSubmit={confirmWechat}>
            <Field label="公众号文章公开 URL">
              <input name="evidence_url" type="url" required placeholder="https://mp.weixin.qq.com/s/..." />
            </Field>
            <div className="modal-actions">
              <button className="primary">确认已公开发表</button>
            </div>
          </form>
        </Modal>
      )}
    </>
  );
}
