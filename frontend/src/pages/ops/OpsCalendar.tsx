import { useEffect, useMemo, useState, type DragEvent, type FormEvent } from "react";
import {
  CalendarDays,
  ChevronLeft,
  ChevronRight,
  Clock,
  ExternalLink,
  FileText,
  GripVertical,
  Plus,
  RotateCw,
  Send,
  Video,
} from "lucide-react";
import { api, patch, post, type Row } from "../../api";
import { Card, Empty, Field, Modal, Notice, getError, safeHttpUrl } from "../../components/ui";
import CartoonLoading from "../../components/CartoonLoading";
import LocalNodeDeployBanner from "../../components/LocalNodeDeployBanner";
import AccountNameWithLogin from "../../components/AccountNameWithLogin";
import { type Ctx } from "../../context";
import PublishTaskForm from "./PublishTaskForm";

type CalendarView = "month" | "week";
type StatusKey = "" | "pending" | "draft_ready" | "published" | "failed";


const STATUS_META: Record<Exclude<StatusKey, "">, { label: string; tone: string }> = {
  pending: { label: "待发布", tone: "pending" },
  draft_ready: { label: "已发布至草稿箱", tone: "draft" },
  published: { label: "已发布", tone: "published" },
  failed: { label: "发布失败", tone: "failed" },
};

const WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"];

const EVENT_LABELS: Record<string, string> = {
  CREATED: "创建发布任务",
  RESCHEDULED: "修改发布时间",
  DRAFT_STARTED: "开始推送至草稿箱",
  DRAFT_SUCCEEDED: "已发布至草稿箱",
  DRAFT_RETRY_SCHEDULED: "推草稿失败 · 预约自动重试",
  DRAFT_FAILED: "推草稿失败",
  RETRY_TRIGGERED: "人工触发重试推草稿",
  PUBLISH_STARTED: "发起正式发布",
  PUBLISH_SUCCEEDED: "正式发布完成",
  PUBLISH_FAILED: "正式发布失败",
  EXPIRED: "超过追发窗口已过期",
  IMPORTED_POST_PUBLISHED: "平台实际发布",
  IMPORTED_POST_SYNCED: "同步导入系统",
};

function todayBjDateStr(): string {
  return new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Shanghai" });
}

function parseDate(dateStr: string): Date {
  const [y, m, d] = dateStr.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d));
}

function formatDate(d: Date): string {
  const y = d.getUTCFullYear();
  const m = String(d.getUTCMonth() + 1).padStart(2, "0");
  const day = String(d.getUTCDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

function addDays(dateStr: string, delta: number): string {
  const d = parseDate(dateStr);
  d.setUTCDate(d.getUTCDate() + delta);
  return formatDate(d);
}

function addMonths(dateStr: string, delta: number): string {
  const d = parseDate(dateStr);
  d.setUTCDate(1);
  d.setUTCMonth(d.getUTCMonth() + delta);
  return formatDate(d);
}

function mondayOfWeek(dateStr: string): string {
  const d = parseDate(dateStr);
  const dow = (d.getUTCDay() + 6) % 7; // Mon=0..Sun=6
  d.setUTCDate(d.getUTCDate() - dow);
  return formatDate(d);
}

function buildRange(anchorDate: string, view: CalendarView): { start: string; end: string; days: string[] } {
  if (view === "week") {
    const start = mondayOfWeek(anchorDate);
    const days = Array.from({ length: 7 }, (_, i) => addDays(start, i));
    return { start, end: days[days.length - 1], days };
  }
  const d = parseDate(anchorDate);
  const firstOfMonth = formatDate(new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), 1)));
  const lastOfMonth = formatDate(new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + 1, 0)));
  const start = mondayOfWeek(firstOfMonth);
  const endMon = mondayOfWeek(lastOfMonth);
  const end = addDays(endMon, 6);
  const days: string[] = [];
  let cur = start;
  while (cur <= end) {
    days.push(cur);
    cur = addDays(cur, 1);
  }
  return { start, end, days };
}

function formatRangeHeading(anchorDate: string, view: CalendarView, start: string, end: string): string {
  if (view === "week") {
    return `${start.replace(/-/g, "/")} - ${end.replace(/-/g, "/")}`;
  }
  const d = parseDate(anchorDate);
  return `${d.getUTCFullYear()}年${d.getUTCMonth() + 1}月`;
}

function defaultPlannedInputForDate(dateStr: string): string {
  const today = todayBjDateStr();
  if (dateStr === today) {
    const target = new Date(Date.now() + 3 * 3600 * 1000);
    const bjStr = target.toLocaleString("sv-SE", { timeZone: "Asia/Shanghai" }).slice(0, 16);
    return bjStr.replace(" ", "T");
  }
  return `${dateStr}T10:00`;
}

function shiftDateTimeInput(inputVal: string, { addHours = 0, addDaysCount = 0 }): string {
  const normalized = (inputVal || "").trim();
  const base = normalized ? new Date(`${normalized}+08:00`) : new Date(Date.now() + 3600 * 1000);
  if (Number.isNaN(base.getTime())) return normalized;
  const shifted = new Date(base.getTime() + (addHours * 3600 + addDaysCount * 86400) * 1000);
  return shifted.toLocaleString("sv-SE", { timeZone: "Asia/Shanghai" }).slice(0, 16).replace(" ", "T");
}

export default function OpsCalendar(c: Ctx) {
  const [view, setView] = useState<CalendarView>("month");
  const [anchorDate, setAnchorDate] = useState<string>(todayBjDateStr);
  const [accountFilter, setAccountFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState<StatusKey>("");
  const [filters, setFilters] = useState<{ accounts: Row[] }>({
    accounts: [],
  });
  const [calendarData, setCalendarData] = useState<{ summary: Row; items: Row[] }>({
    summary: { pending: 0, draft_ready: 0, published: 0, failed: 0, total: 0 },
    items: [],
  });
  const [loading, setLoading] = useState(false);
  const [createDate, setCreateDate] = useState<string | null>(null);
  const [detailData, setDetailData] = useState<Row | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [rescheduleInput, setRescheduleInput] = useState("");
  const [rescheduleError, setRescheduleError] = useState("");
  const [draggingId, setDraggingId] = useState<string | null>(null);
  const [dragOverDate, setDragOverDate] = useState<string | null>(null);

  const canWrite = c.can("ops-calendar") || c.can("ops-tasks");
  const range = useMemo(() => buildRange(anchorDate, view), [anchorDate, view]);

  const loadFilters = () => {

    api<{ accounts: Row[] }>(`/ops/calendar/filters`)
      .then((res) => setFilters({ accounts: res?.accounts || [] }))
      .catch(() => {});
  };

  const loadCalendar = () => {
    setLoading(true);
    const params = new URLSearchParams({
      start_date: range.start,
      end_date: range.end,
    });
    if (accountFilter) params.set("account_id", accountFilter);
    if (statusFilter) params.set("status", statusFilter);
    api<{ summary: Row; items: Row[] }>(`/ops/calendar?${params.toString()}`)
      .then((res) => setCalendarData(res))
      .catch(() => {})
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    loadFilters();
  }, [c.version]);

  useEffect(() => {
    loadCalendar();
  }, [c.version, range.start, range.end, accountFilter, statusFilter]);

  const accountOptions = filters.accounts;

  useEffect(() => {
    if (accountFilter && !accountOptions.some((a) => a.id === accountFilter)) {
      setAccountFilter("");
    }
  }, [accountFilter, accountOptions]);

  const itemsByDay = useMemo(() => {
    const map: Record<string, Row[]> = {};
    for (const item of calendarData.items || []) {
      const day = item.planned_date_bj;
      if (!day) continue;
      (map[day] ||= []).push(item);
    }
    return map;
  }, [calendarData.items]);

  const openTimeline = async (item: Row) => {
    setDetailLoading(true);
    setRescheduleError("");
    try {
      const path =
        item.item_kind === "imported_post" && item.post_id
          ? `/ops/calendar/posts/${encodeURIComponent(item.post_id)}/timeline`
          : `/ops/calendar/targets/${encodeURIComponent(item.target_id)}/timeline`;
      const res = await api<Row>(path);
      setDetailData(res);
      setRescheduleInput((res?.item?.planned_at_bj || "").replace(" ", "T"));
    } catch (err) {
      c.notify(getError(err));
    } finally {
      setDetailLoading(false);
    }
  };

  const handleDropOnDay = async (e: DragEvent<HTMLDivElement>, targetDate: string) => {
    e.preventDefault();
    setDragOverDate(null);
    const draggedItemId = draggingId || e.dataTransfer.getData("text/plain");
    setDraggingId(null);
    if (!draggedItemId) return;
    const item = (calendarData.items || []).find((x) => x.id === draggedItemId);
    if (!item || !item.can_reschedule || !item.target_id) return;
    if (item.planned_date_bj === targetDate) return;
    const timePart = item.planned_time_bj || "10:00";
    const newBj = `${targetDate} ${timePart}`;
    const candidateMs = new Date(`${targetDate}T${timePart}+08:00`).getTime();
    if (!Number.isNaN(candidateMs) && candidateMs <= Date.now() + 30000) {
      c.notify("目标日期与原时段已过去，请点击任务使用时间输入框调整到未来时刻");
      return;
    }
    await c.run(async () => {
      await patch(`/ops/calendar/targets/${encodeURIComponent(item.target_id)}/reschedule`, {
        planned_at_bj: newBj,
        source: "drag_drop",
      });
      loadCalendar();
    }, `已将「${item.title}」调整至 ${newBj}`);
  };

  const handleManualReschedule = async (e: FormEvent) => {
    e.preventDefault();
    const item = detailData?.item;
    if (!item?.target_id || !rescheduleInput) return;
    const plannedAtBj = rescheduleInput.replace("T", " ");
    if (new Date(`${rescheduleInput}+08:00`).getTime() <= Date.now() + 30000) {
      setRescheduleError("新的发布时间必须晚于当前时间");
      return;
    }
    setRescheduleError("");
    await c.run(async () => {
      try {
        await patch(`/ops/calendar/targets/${encodeURIComponent(item.target_id)}/reschedule`, {
          planned_at_bj: plannedAtBj,
          source: "manual_input",
        });
        loadCalendar();
        await openTimeline(item);
      } catch (err) {
        setRescheduleError(getError(err));
        throw err;
      }
    }, "发布时间已更新");
  };

  const handleRetryDraft = async (item: Row) => {
    if (!item?.target_id) return;
    await c.run(async () => {
      await post(`/ops/calendar/targets/${encodeURIComponent(item.target_id)}/retry-draft`, {});
      loadCalendar();
      await openTimeline(item);
    }, "已触发重试推送草稿箱");
  };

  const todayStr = todayBjDateStr();
  const anchorMonthPrefix = anchorDate.slice(0, 7);
  const summary = calendarData.summary || { pending: 0, draft_ready: 0, published: 0, failed: 0, total: 0 };

  return (
    <>
      <LocalNodeDeployBanner ctx={c} scene="定时发布与推送草稿箱" />
      <Notice>
        排期任务将在计划发布前 <strong>2 小时</strong> 自动推送至草稿箱，到点由独立发布服务完成正式发布；距离不足 2 小时的排期将立即推草稿。直接从本机发布端同步导入的作品也会呈现在对应日期格中。
      </Notice>

      <Card
        title={`发布日历 · ${formatRangeHeading(anchorDate, view, range.start, range.end)}`}
        subtitle="支持按业务账号与状态过滤、跨天拖拽改期、精确时间调整与全链路时间轴追踪"
        action={
          <div className="button-row">
            <button
              type="button"
              onClick={() => setAnchorDate(view === "week" ? addDays(anchorDate, -7) : addMonths(anchorDate, -1))}
              aria-label="上一周期"
            >
              <ChevronLeft size={16} />
            </button>
            <button type="button" onClick={() => setAnchorDate(todayStr)}>
              今天
            </button>
            <button
              type="button"
              onClick={() => setAnchorDate(view === "week" ? addDays(anchorDate, 7) : addMonths(anchorDate, 1))}
              aria-label="下一周期"
            >
              <ChevronRight size={16} />
            </button>
            <div className="ops-calendar-view-switch" role="group" aria-label="日历视图切换">
              <button
                type="button"
                className={view === "month" ? "primary" : ""}
                onClick={() => setView("month")}
              >
                月视图
              </button>
              <button
                type="button"
                className={view === "week" ? "primary" : ""}
                onClick={() => setView("week")}
              >
                周视图
              </button>
            </div>
            <button
              type="button"
              className="primary"
              disabled={!canWrite}
              title={!canWrite ? "需要发布日历或发布任务权限" : undefined}
              onClick={() => setCreateDate(todayStr)}
            >
              <Plus size={16} />
              新建发布任务
            </button>
          </div>
        }
      >
        <div className="ops-filter-bar ops-calendar-toolbar">
          <label className="ops-calendar-select-wrap">
            <span>业务账号</span>
            <select
              aria-label="按业务账号筛选"
              value={accountFilter}
              onChange={(e) => setAccountFilter(e.target.value)}
            >
              <option value="">全部业务账号</option>
              {accountOptions.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.platform_name} · {a.nickname}
                </option>
              ))}
            </select>
          </label>
          {accountFilter && (() => {
            const chosen = accountOptions.find((a) => a.id === accountFilter);
            if (!chosen) return null;
            return (
              <AccountNameWithLogin
                accountId={chosen.id}
                nickname={chosen.nickname}
                platform={chosen.platform}
                platformName={chosen.platform_name}
                variant="pill"
                onReloginSuccess={() => loadCalendar()}
              />
            );
          })()}
          <div className="ops-calendar-status-pills" role="group" aria-label="按发布任务状态筛选">
            <button
              type="button"
              className={`ops-calendar-pill ${statusFilter === "" ? "is-active" : ""}`}
              onClick={() => setStatusFilter("")}
            >
              全部 <span>{summary.total || 0}</span>
            </button>
            {(Object.keys(STATUS_META) as Exclude<StatusKey, "">[]).map((key) => (
              <button
                key={key}
                type="button"
                className={`ops-calendar-pill tone-${STATUS_META[key].tone} ${statusFilter === key ? "is-active" : ""}`}
                onClick={() => setStatusFilter(statusFilter === key ? "" : key)}
              >
                <i className="ops-calendar-dot" />
                {STATUS_META[key].label} <span>{summary[key] || 0}</span>
              </button>
            ))}
          </div>
        </div>

        <div className="ops-calendar-weekdays">
          {WEEKDAYS.map((wd) => (
            <div key={wd} className="ops-calendar-weekday">{wd}</div>
          ))}
        </div>

        {loading && <CartoonLoading compact text="正在加载发布日历，请稍等…" />}
        <div className={`ops-calendar-grid ${view === "week" ? "is-week" : ""}`}>
          {range.days.map((dayStr) => {
            const list = itemsByDay[dayStr] || [];
            const isToday = dayStr === todayStr;
            const isOutsideMonth = view === "month" && dayStr.slice(0, 7) !== anchorMonthPrefix;
            const isDropTarget = dragOverDate === dayStr;
            return (
              <div
                key={dayStr}
                className={[
                  "ops-calendar-cell",
                  isToday ? "is-today" : "",
                  isOutsideMonth ? "is-outside" : "",
                  isDropTarget ? "is-drop-target" : "",
                ].filter(Boolean).join(" ")}
                onDragOver={(e) => {
                  if (!draggingId) return;
                  e.preventDefault();
                  if (dragOverDate !== dayStr) setDragOverDate(dayStr);
                }}
                onDragLeave={() => {
                  if (dragOverDate === dayStr) setDragOverDate(null);
                }}
                onDrop={(e) => handleDropOnDay(e, dayStr)}
              >
                <div className="ops-calendar-cell-head">
                  <span className="ops-calendar-day-num">
                    {dayStr.endsWith("-01") ? `${Number(dayStr.slice(5, 7))}/1` : Number(dayStr.slice(8, 10))}
                    {isToday && <em>今天</em>}
                  </span>
                  {canWrite && (
                    <button
                      type="button"
                      className="ops-calendar-add-day"
                      title={`在 ${dayStr} 新建发布任务`}
                      aria-label={`在 ${dayStr} 新建发布任务`}
                      onClick={() => setCreateDate(dayStr)}
                    >
                      <Plus size={13} />
                    </button>
                  )}
                </div>
                <div className="ops-calendar-cell-items">
                  {list.map((item) => {
                    const meta = STATUS_META[item.calendar_status as Exclude<StatusKey, "">] || STATUS_META.pending;
                    return (
                      <div
                        key={item.id}
                        draggable={Boolean(item.can_reschedule)}
                        onDragStart={(e) => {
                          if (!item.can_reschedule) return;
                          setDraggingId(item.id);
                          e.dataTransfer.setData("text/plain", item.id);
                          e.dataTransfer.effectAllowed = "move";
                        }}
                        onDragEnd={() => {
                          setDraggingId(null);
                          setDragOverDate(null);
                        }}
                        className={`ops-calendar-item tone-${meta.tone} ${draggingId === item.id ? "is-dragging" : ""}`}
                      >
                        <div className="ops-calendar-item-top">
                          <span className="ops-calendar-item-time">
                            {item.can_reschedule && <GripVertical size={11} className="ops-calendar-grip" />}
                            {item.planned_time_bj || "00:00"}
                          </span>
                          <span className="ops-calendar-item-badges">
                            {item.item_kind === "imported_post" && (
                              <span className="ops-calendar-tag-import">渠道导入</span>
                            )}
                            <span className={`ops-calendar-tag tone-${meta.tone}`}>{meta.label}</span>
                          </span>
                        </div>
                        <button
                          type="button"
                          className="ops-calendar-item-title"
                          title={`查看「${item.title}」内容详情与发布时间流程`}
                          onClick={() => openTimeline(item)}
                        >
                          {item.title}
                        </button>
                        <div className="ops-calendar-item-sub">
                          <AccountNameWithLogin
                            accountId={item.account_id}
                            nickname={item.account_nickname}
                            platform={item.platform}
                            platformName={item.platform_name}
                            showPlatform
                            variant="compact"
                            onReloginSuccess={() => loadCalendar()}
                          />
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            );
          })}
        </div>

        {!loading && !(calendarData.items || []).length && (
          <div className="ops-calendar-empty">
            <Empty
              title="当前筛选范围内暂无发布记录"
              body="可以切换月份、调整账号组/业务账号筛选，或直接点击「新建发布任务」创建排期。"
            />
          </div>
        )}
      </Card>

      {createDate && (
        <PublishTaskForm
          c={c}
          calendar
          initialTime={defaultPlannedInputForDate(createDate)}
          defaultAccountId={accountFilter}
          close={() => setCreateDate(null)}
          onCreated={loadCalendar}
        />
      )}

      {(detailLoading || detailData) && (
        <Modal
          title={detailData?.item?.title ? `发布任务详情 · ${detailData.item.title}` : "正在加载任务详情…"}
          onClose={() => {
            setDetailData(null);
            setRescheduleError("");
          }}
        >
          {detailLoading && !detailData ? (
            <CartoonLoading compact text="正在加载内容与发布时间流程，请稍等…" />
          ) : detailData?.item && (
            <div className="ops-calendar-detail">
              <div className="ops-calendar-detail-meta">
                <div>
                  <span className="muted">当前状态</span>
                  <p>
                    <span className={`ops-calendar-tag tone-${STATUS_META[detailData.item.calendar_status as Exclude<StatusKey, "">]?.tone || "pending"}`}>
                      {STATUS_META[detailData.item.calendar_status as Exclude<StatusKey, "">]?.label || detailData.item.raw_state}
                    </span>
                    {detailData.item.item_kind === "imported_post" && (
                      <span className="ops-calendar-tag-import" style={{ marginLeft: 6 }}>渠道推广器导入作品</span>
                    )}
                  </p>
                </div>
                <div>
                  <span className="muted">平台 / 账号组 / 账号</span>
                  <p style={{ display: "flex", alignItems: "center", flexWrap: "wrap", gap: 6 }}>
                    <span>{detailData.item.platform_name} · {detailData.item.promoter_label} ·</span>
                    <AccountNameWithLogin
                      accountId={detailData.item.account_id}
                      nickname={detailData.item.account_nickname}
                      platform={detailData.item.platform}
                      platformName={detailData.item.platform_name}
                      variant="inline"
                      onReloginSuccess={() => loadCalendar()}
                    />
                  </p>
                </div>
                <div>
                  <span className="muted">计划 / 发布时间（北京）</span>
                  <p>{detailData.item.planned_at_bj || "—"}</p>
                </div>
                {detailData.item.vcat_draft_id && (
                  <div>
                    <span className="muted">草稿箱</span>
                    <p>已推送</p>
                  </div>
                )}
              </div>

              <div className="ops-calendar-detail-content">
                <h4>关联内容信息</h4>
                {detailData.content?.desc && (
                  <p className="ops-calendar-copy-preview">{detailData.content.desc}</p>
                )}
                {(detailData.content?.video_filename || detailData.content?.cover_filename) && (
                  <p className="muted ops-calendar-media-line">
                    视频：{detailData.content.video_filename || "无"} · 封面：{detailData.content.cover_filename || "无"}
                  </p>
                )}
                {detailData.item.metrics && (
                  <p className="ops-calendar-metrics-line">
                    播放 {detailData.item.metrics.views ?? "—"} · 点赞 {detailData.item.metrics.likes ?? "—"} · 评论 {detailData.item.metrics.comments ?? "—"} · 收藏 {detailData.item.metrics.favorites ?? "—"}
                  </p>
                )}
                {detailData.item.error_message && (
                  <div className="ops-modal-error" role="alert">
                    <span>{detailData.item.error_message}</span>
                  </div>
                )}
                <div className="button-row">
                  {detailData.content?.draft_id && (
                    <>
                      <button
                        type="button"
                        onClick={() => {
                          const did = detailData.content.draft_id;
                          setDetailData(null);
                          c.go("drafts", did);
                        }}
                      >
                        <FileText size={14} />
                        查看文案 / 稿件
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          const did = detailData.content.draft_id;
                          setDetailData(null);
                          c.go("assets", did);
                        }}
                      >
                        <Video size={14} />
                        查看视频 / 封面
                      </button>
                    </>
                  )}
                  {detailData.item.schedule_id && c.can("ops-tasks") && (
                    <button
                      type="button"
                      onClick={() => {
                        const sid = detailData.item.schedule_id;
                        setDetailData(null);
                        c.go("ops-tasks", sid);
                      }}
                    >
                      <Send size={14} />
                      打开发布任务
                    </button>
                  )}
                  {detailData.item.item_kind === "imported_post" && (
                    <button
                      type="button"
                      onClick={() => {
                        setDetailData(null);
                        c.go("ops-posts");
                      }}
                    >
                      <CalendarDays size={14} />
                      前往作品与数据
                    </button>
                  )}
                  {safeHttpUrl(detailData.item.published_post_url) && (
                    <a
                      className="button-link"
                      href={safeHttpUrl(detailData.item.published_post_url)}
                      target="_blank"
                      rel="noreferrer"
                    >
                      <ExternalLink size={14} />
                      查看线上作品
                    </a>
                  )}
                  {detailData.item.can_retry_draft && (
                    <button
                      type="button"
                      className="primary"
                      onClick={() => handleRetryDraft(detailData.item)}
                    >
                      <RotateCw size={14} />
                      重试推草稿
                    </button>
                  )}
                </div>
              </div>

              {detailData.item.can_reschedule && (
                <form className="ops-calendar-reschedule-box" onSubmit={handleManualReschedule}>
                  <h4>调整发布时间（支持直接输入或在日历中跨天拖拽）</h4>
                  <div className="button-row" style={{ alignItems: "center" }}>
                    <input
                      type="datetime-local"
                      aria-label="修改计划发布时间"
                      required
                      value={rescheduleInput}
                      onChange={(e) => {
                        setRescheduleInput(e.target.value);
                        setRescheduleError("");
                      }}
                    />
                    <button
                      type="button"
                      onClick={() => setRescheduleInput(shiftDateTimeInput(rescheduleInput, { addHours: 1 }))}
                    >
                      +1小时
                    </button>
                    <button
                      type="button"
                      onClick={() => setRescheduleInput(shiftDateTimeInput(rescheduleInput, { addDaysCount: 1 }))}
                    >
                      明日同时段
                    </button>
                    <button type="submit" className="primary">保存新时间</button>
                  </div>
                  {detailData.item.calendar_status === "draft_ready" && (
                    <small className="muted">
                      该任务已完成草稿箱推送，修改发布时间将保留已有草稿，无需重新上传视频。
                    </small>
                  )}
                  {rescheduleError && <p className="error-text" role="alert">{rescheduleError}</p>}
                </form>
              )}

              <div className="ops-calendar-timeline">
                <h4>发布时间流程</h4>
                {detailData.item.prepublish_at_bj && detailData.item.calendar_status === "pending" && (
                  <p className="muted" style={{ marginBottom: 8 }}>
                    <Clock size={13} style={{ verticalAlign: "middle", marginRight: 4 }} />
                    预计提前推草稿时间：{detailData.item.prepublish_at_bj}（北京时间）
                  </p>
                )}
                {(detailData.events || []).length ? (
                  <ul className="ops-timeline-list">
                    {(detailData.events || []).map((ev: Row) => (
                      <li key={ev.id} className="ops-timeline-node">
                        <span className="ops-timeline-dot" />
                        <div className="ops-timeline-body">
                          <div className="ops-timeline-head">
                            <strong>{EVENT_LABELS[ev.event_type] || ev.event_type}</strong>
                            <small className="muted">{ev.created_at_bj || ev.created_at}</small>
                          </div>
                          <div className="ops-timeline-meta">
                            <span>操作方：{ev.actor || "system"}</span>
                            {ev.from_planned_at_bj && ev.to_planned_at_bj && (
                              <span>时间变更：{ev.from_planned_at_bj} → {ev.to_planned_at_bj}</span>
                            )}
                            {ev.detail?.error_message && <span className="error-text">原因：{ev.detail.error_message}</span>}
                            {safeHttpUrl(ev.detail?.evidence_url) && (
                              <a href={safeHttpUrl(ev.detail.evidence_url)} target="_blank" rel="noreferrer">
                                作品链接 <ExternalLink size={11} />
                              </a>
                            )}
                          </div>
                        </div>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="muted">暂无时间轴记录</p>
                )}
              </div>
            </div>
          )}
        </Modal>
      )}
    </>
  );
}
