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
import { Card, Empty, Field, Modal, Notice, getError } from "../../components/ui";
import { type Ctx, filterIp, useRows } from "../../context";

type CalendarView = "month" | "week";
type StatusKey = "" | "pending" | "draft_ready" | "published" | "failed";

type ScheduleAccount = { id: string; nickname: string; vendor_uid: string; node_name: string };
type ScheduleContent = { title: string; publish_copy: string; video: string | null; cover: string | null };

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

function CalendarCreateModal({
  c,
  initialDate,
  defaultAccountId,
  onClose,
  onCreated,
}: {
  c: Ctx;
  initialDate?: string;
  defaultAccountId?: string;
  onClose: () => void;
  onCreated: () => void;
}) {
  const drafts = filterIp(useRows(c.can("drafts") ? "/drafts" : "/drafts/options", c.version), c.ip).filter(
    (d) => d.approved_version === d.version && !d.read_only,
  );
  const [draftId, setDraftId] = useState("");
  const [platform, setPlatform] = useState("抖音");
  const [accountId, setAccountId] = useState("");
  const [plannedInput, setPlannedInput] = useState(() =>
    defaultPlannedInputForDate(initialDate || todayBjDateStr()),
  );
  const [platformOptionsText, setPlatformOptionsText] = useState("");
  const [contentResult, setContentResult] = useState<{ draftId: string; content?: ScheduleContent; error?: string } | null>(null);
  const [accountResult, setAccountResult] = useState<{ query: string; accounts: ScheduleAccount[]; error?: string } | null>(null);
  const [saveError, setSaveError] = useState("");
  const [saving, setSaving] = useState(false);

  const ipId = drafts.find((d) => d.id === draftId)?.ip_id;
  const query = ipId ? new URLSearchParams({ ip_id: ipId, platform }).toString() : "";
  const result = query && accountResult?.query === query ? accountResult : null;
  const accounts = result?.accounts ?? [];
  const content = contentResult?.draftId === draftId ? contentResult : null;
  const wechat = platform === "公众号";
  const canCreate =
    !saving &&
    Boolean(plannedInput) &&
    accounts.some((a) => a.id === accountId) &&
    Boolean(content?.content && (wechat || content.content.video));

  useEffect(() => {
    if (!draftId) return;
    const controller = new AbortController();
    api<ScheduleContent>(`/schedules/content-options?draft_id=${encodeURIComponent(draftId)}`, { signal: controller.signal })
      .then((value) => {
        if (!controller.signal.aborted) setContentResult({ draftId, content: value });
      })
      .catch((error) => {
        if (!controller.signal.aborted) setContentResult({ draftId, error: getError(error) });
      });
    return () => controller.abort();
  }, [draftId]);

  useEffect(() => {
    if (!query) return;
    const controller = new AbortController();
    api<ScheduleAccount[]>(`/ops/schedule-accounts?${query}`, { signal: controller.signal })
      .then((available) => {
        if (!controller.signal.aborted) {
          setAccountResult({ query, accounts: available });
          if (defaultAccountId && available.some((a) => a.id === defaultAccountId)) {
            setAccountId(defaultAccountId);
          }
        }
      })
      .catch((error) => {
        if (!controller.signal.aborted) setAccountResult({ query, accounts: [], error: getError(error) });
      });
    return () => controller.abort();
  }, [query, defaultAccountId]);

  const timingHint = useMemo(() => {
    if (wechat) return "公众号将推送至公众号草稿箱，由运营人工在微信公众平台群发后回填链接。";
    if (!plannedInput) return "";
    const targetMs = new Date(`${plannedInput}+08:00`).getTime();
    if (Number.isNaN(targetMs)) return "";
    const diffMin = (targetMs - Date.now()) / 60000;
    if (diffMin <= 0) return "计划时间必须晚于当前时间。";
    if (diffMin <= 120) {
      return "距离排期不足 2 小时，提交后将立即推送至草稿箱，到达计划时间后由独立发布服务完成正式发布。";
    }
    const prepublishDate = new Date(targetMs - 120 * 60000)
      .toLocaleString("sv-SE", { timeZone: "Asia/Shanghai" })
      .slice(0, 16);
    return `将在计划时间前 2 小时（${prepublishDate} 北京时间）自动推送至草稿箱，到点正式发布。`;
  }, [plannedInput, wechat]);

  async function handleSubmit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!canCreate) return;
    const plannedAt = `${plannedInput}+08:00`;
    if (!wechat && new Date(plannedAt).getTime() <= Date.now()) {
      setSaveError("正式发布的计划时间需晚于当前时间");
      return;
    }
    let options: Record<string, any> = {};
    const raw = platformOptionsText.trim();
    if (raw) {
      try {
        const parsed = JSON.parse(raw);
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error();
        options = parsed;
      } catch {
        setSaveError("平台扩展参数须为 JSON 对象");
        return;
      }
    }
    setSaving(true);
    setSaveError("");
    try {
      await c.run(async () => {
        try {
          const created = await post("/schedules", {
            draft_id: draftId,
            platform,
            account_id: accountId,
            planned_at: plannedAt,
            mode: wechat ? "draft" : "publish",
            schedule_mode: wechat ? "immediate_draft" : "auto_publish",
            schedule_owner: "server",
            platform_options: options,
          });
          onCreated();
          onClose();
          return created;
        } catch (err) {
          setSaveError(getError(err));
          throw err;
        }
      }, "已新建发布任务并加入自动发布队列");
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal title="新建发布任务" onClose={onClose}>
      <form onSubmit={handleSubmit}>
        <Field label="当前批准稿件">
          <select
            required
            value={draftId}
            disabled={saving}
            onChange={(e) => {
              if (drafts.find((d) => d.id === e.target.value)?.ip_id !== ipId) setAccountResult(null);
              setContentResult(null);
              setDraftId(e.target.value);
              setAccountId("");
              setSaveError("");
            }}
          >
            <option value="">请选择稿件</option>
            {drafts.map((d) => (
              <option key={d.id} value={d.id}>
                {d.title} / v{d.version}
              </option>
            ))}
          </select>
        </Field>
        <Field label="发布平台">
          <select
            value={platform}
            disabled={saving}
            onChange={(e) => {
              setAccountResult(null);
              setPlatform(e.target.value);
              setAccountId("");
              setSaveError("");
            }}
          >
            {["抖音", "视频号", "小红书", "哔哩哔哩", "公众号"].map((p) => (
              <option key={p}>{p}</option>
            ))}
          </select>
        </Field>
        <Field label="明确发布账号">
          <select
            required
            value={accountId}
            disabled={saving || !accounts.length}
            onChange={(e) => {
              setAccountId(e.target.value);
              setSaveError("");
            }}
          >
            <option value="">
              {!query ? "请先选择稿件" : !result ? "正在加载渠道推广器账号…" : "请选择渠道推广器账号"}
            </option>
            {accounts.map((a) => (
              <option key={a.id} value={a.id}>
                {a.nickname} · {a.vendor_uid} · {a.node_name}
              </option>
            ))}
          </select>
        </Field>
        {result?.error && <p className="error-text" role="alert">{result.error}</p>}
        {result && !result.error && !accounts.length && (
          <Notice>没有可用的{platform}账号。请在「运营 → 账号与授权」检查是否已授权并同步账号。</Notice>
        )}
        {content?.error && <p className="error-text" role="alert">{content.error}</p>}
        {content?.content && (
          <>
            <Field label="发布标题"><input value={content.content.title} readOnly /></Field>
            {!wechat && (
              <>
                <Field label="发布简述">
                  <textarea value={content.content.publish_copy} readOnly rows={2} placeholder="未填写发布简述" />
                </Field>
                <p className="ops-calendar-media-line">
                  视频：{content.content.video || "缺少当前批准版本的视频"} · 封面：{content.content.cover || "未上传"}
                </p>
              </>
            )}
          </>
        )}
        <Field label="计划发布时间（北京时间）">
          <input
            type="datetime-local"
            required
            value={plannedInput}
            disabled={saving}
            onChange={(e) => {
              setPlannedInput(e.target.value);
              setSaveError("");
            }}
          />
        </Field>
        {!wechat && (
          <details>
            <summary>平台扩展参数（可选）</summary>
            <Field label="平台扩展参数（JSON）">
              <textarea
                rows={3}
                maxLength={8000}
                disabled={saving}
                value={platformOptionsText}
                onChange={(e) => setPlatformOptionsText(e.target.value)}
                placeholder="{}"
              />
            </Field>
          </details>
        )}
        {timingHint && <Notice>{timingHint}</Notice>}
        {saveError && <p className="error-text" role="alert">{saveError}</p>}
        <div className="button-row">
          <button type="submit" className="primary" disabled={!canCreate}>
            {saving ? "创建中…" : "确认排期并加入自动发布"}
          </button>
          <button type="button" onClick={onClose}>取消</button>
        </div>
      </form>
    </Modal>
  );
}

export default function OpsCalendar(c: Ctx) {
  const [view, setView] = useState<CalendarView>("month");
  const [anchorDate, setAnchorDate] = useState<string>(todayBjDateStr);
  const [promoterFilter, setPromoterFilter] = useState("");
  const [accountFilter, setAccountFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState<StatusKey>("");
  const [filters, setFilters] = useState<{ promoter_accounts: Row[]; accounts: Row[] }>({
    promoter_accounts: [],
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
    const q = c.ip ? `?ip_id=${encodeURIComponent(c.ip)}` : "";
    api<{ promoter_accounts: Row[]; accounts: Row[] }>(`/ops/calendar/filters${q}`)
      .then((res) => setFilters(res))
      .catch(() => {});
  };

  const loadCalendar = () => {
    setLoading(true);
    const params = new URLSearchParams({
      start_date: range.start,
      end_date: range.end,
    });
    if (c.ip) params.set("ip_id", c.ip);
    if (promoterFilter) params.set("promoter_account_id", promoterFilter);
    if (accountFilter) params.set("account_id", accountFilter);
    if (statusFilter) params.set("status", statusFilter);
    api<{ summary: Row; items: Row[] }>(`/ops/calendar?${params.toString()}`)
      .then((res) => setCalendarData(res))
      .catch(() => {})
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    loadFilters();
  }, [c.version, c.ip]);

  useEffect(() => {
    loadCalendar();
  }, [c.version, c.ip, range.start, range.end, promoterFilter, accountFilter, statusFilter]);

  const accountOptions = useMemo(() => {
    if (!promoterFilter) return filters.accounts;
    return filters.accounts.filter((a) => a.promoter_account_id === promoterFilter);
  }, [filters.accounts, promoterFilter]);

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
      <Notice>
        排期任务将在计划发布前 <strong>2 小时</strong> 自动推送至草稿箱完成媒体传输与落盘，到点由独立发布服务完成正式发布；距离不足 2 小时的排期将立即推草稿。直接从渠道推广器同步导入的作品也会同步呈现在对应日期格中。
      </Notice>

      <Card
        title={`发布日历 · ${formatRangeHeading(anchorDate, view, range.start, range.end)}`}
        subtitle="支持账号组与业务账号过滤、跨天拖拽改期、精确时间调整与全链路时间轴追踪"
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
            <span>账号组</span>
            <select
              aria-label="按账号组筛选"
              value={promoterFilter}
              onChange={(e) => setPromoterFilter(e.target.value)}
            >
              <option value="">全部账号组</option>
              {filters.promoter_accounts.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.label}（{p.account_count || 0}）
                </option>
              ))}
            </select>
          </label>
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
                          <span>{item.platform_name} · {item.account_nickname}</span>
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
        <CalendarCreateModal
          c={c}
          initialDate={createDate}
          defaultAccountId={accountFilter}
          onClose={() => setCreateDate(null)}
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
            <p className="muted">正在加载内容与发布时间流程…</p>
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
                  <p>{detailData.item.platform_name} · {detailData.item.promoter_label} · {detailData.item.account_nickname}</p>
                </div>
                <div>
                  <span className="muted">计划 / 发布时间（北京）</span>
                  <p>{detailData.item.planned_at_bj || "—"}</p>
                </div>
                {detailData.item.vcat_draft_id && (
                  <div>
                    <span className="muted">草稿箱 ID</span>
                    <p>#{detailData.item.vcat_draft_id}</p>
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
                  {detailData.item.schedule_id && (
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
                  {detailData.item.published_post_url && (
                    <a
                      className="button-link"
                      href={detailData.item.published_post_url}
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
                      该任务已完成草稿箱推送，修改发布时间将保留已有草稿 #{detailData.item.vcat_draft_id}，无需重新上传视频。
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
                            {ev.detail?.vcat_draft_id && <span>草稿 ID：#{ev.detail.vcat_draft_id}</span>}
                            {ev.detail?.error_message && <span className="error-text">原因：{ev.detail.error_message}</span>}
                            {ev.detail?.evidence_url && (
                              <a href={ev.detail.evidence_url} target="_blank" rel="noreferrer">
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
