import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import {
  ArrowLeft,
  BarChart2,
  CalendarClock,
  ExternalLink,
  EyeOff,
  MessageSquare,
  Pin,
  RefreshCw,
  Send,
  Sparkles,
  ThumbsUp,
} from "lucide-react";
import { api, post, type Row } from "../../api";
import { Pagination, usePagination } from "../../components/Pagination";
import CartoonLoading from "../../components/CartoonLoading";
import AccountNameWithLogin from "../../components/AccountNameWithLogin";
import { Card, Empty, Field, Modal, Notice, getError, safeHttpUrl } from "../../components/ui";
import { type Ctx } from "../../context";

const DAILY_PERIOD_OPTIONS: Array<{ value: number; label: string }> = [
  { value: 7, label: "近 7 天" },
  { value: 30, label: "近 30 天" },
  { value: 0, label: "发布以来（最多 90 天）" },
];

const COMMENT_DAYS_OPTIONS: Array<{ value: number; label: string }> = [
  { value: 7, label: "近 7 天" },
  { value: 30, label: "近 30 天" },
  { value: 90, label: "近 90 天" },
  { value: 0, label: "发布以来" },
];

const COMMENT_LIMIT_OPTIONS = [10, 50, 100] as const;

const EVENT_TYPE_LABEL: Record<string, string> = {
  CREATED: "创建发布排期",
  RESCHEDULED: "调整发布时间",
  DRAFT_DISPATCHED: "下发草稿推送",
  DRAFT_SUCCEEDED: "草稿已推至执行端",
  DRAFT_FAILED: "推草稿失败",
  PUBLISH_DISPATCHED: "下发正式发布",
  PUBLISH_SUCCEEDED: "平台发布成功",
  PUBLISH_FAILED: "发布失败",
  CANCELLED: "任务已取消",
  IMPORTED_POST_PUBLISHED: "平台作品发布",
  IMPORTED_POST_SYNCED: "同步导入本系统",
};

const STATE_LABEL: Record<string, string> = {
  QUEUED: "排队中",
  SUBMITTING: "提交中",
  PENDING_VERIFY: "待平台核验",
  PUBLISHED: "已发布",
  DRAFT_READY: "草稿就绪",
  RETRYABLE_FAILED: "可重试失败",
  REJECTED: "已拒绝/失败",
  MISSED: "已错过窗口",
  CANCELLED: "已取消",
  UNKNOWN: "状态未知",
};

const MODE_LABEL: Record<string, string> = {
  publish: "直接发布",
  draft: "推送草稿箱",
  manual: "人工确认",
  auto_publish: "定时自动发布",
  scheduled_draft: "定时推草稿",
  immediate_draft: "立即推草稿",
};

const cell = (v: any) => (v === null || v === undefined || v === "" ? "—" : String(v));

function platformToneClass(platformName?: string, platformCode?: string): string {
  const key = `${platformCode || ""} ${platformName || ""}`.toLowerCase();
  if (key.includes("xiaohongshu") || key.includes("小红书")) return "ops-plat-xhs";
  if (key.includes("douyin") || key.includes("抖音")) return "ops-plat-dy";
  if (key.includes("channels") || key.includes("视频号")) return "ops-plat-ch";
  if (key.includes("gongzhonghao") || key.includes("公众号")) return "ops-plat-wx";
  return "ops-plat-default";
}

function stateBadgeTone(state?: string): string {
  const s = String(state || "").toUpperCase();
  if (s === "PUBLISHED" || s === "DRAFT_READY" || s === "SUCCEEDED" || s === "VERIFIED") return "good";
  if (s.includes("FAIL") || s === "REJECTED" || s === "MISSED") return "bad";
  return "warn";
}

type OpsPostDetailProps = Ctx & {
  postId: string;
  initialPost?: Row | null;
  initialSection?: "daily" | "comments" | null;
  onBack: () => void;
  onChanged?: () => void;
};

export default function OpsPostDetail({
  postId,
  initialPost,
  initialSection,
  onBack,
  onChanged,
  ...c
}: OpsPostDetailProps) {
  const [detail, setDetail] = useState<Row | null>(null);
  const [detailLoading, setDetailLoading] = useState(true);
  const [detailNotice, setDetailNotice] = useState("");

  const [dailyDays, setDailyDays] = useState<number>(0);
  const [dailyRows, setDailyRows] = useState<Row[]>([]);
  const [dailyTotals, setDailyTotals] = useState<Row | null>(null);
  const [dailyRange, setDailyRange] = useState<string[] | null>(null);
  const [dailyLoading, setDailyLoading] = useState(false);
  const [dailyNotice, setDailyNotice] = useState("");

  const [commentDays, setCommentDays] = useState<number>(90);
  const [commentLimit, setCommentLimit] = useState<number>(50);
  const [includeAuthor, setIncludeAuthor] = useState<boolean>(true);
  const [comments, setComments] = useState<Row[]>([]);
  const [commentMeta, setCommentMeta] = useState<Row | null>(null);
  const [commentLoading, setCommentLoading] = useState(false);
  const [commentNotice, setCommentNotice] = useState("");

  const [visibleOpen, setVisibleOpen] = useState(false);
  const [replyTarget, setReplyTarget] = useState<Row | null>(null);
  const [replyDraft, setReplyDraft] = useState("");

  const dailySectionRef = useRef<HTMLDivElement | null>(null);
  const commentsSectionRef = useRef<HTMLDivElement | null>(null);

  const loadDetail = async (refresh = true) => {
    setDetailLoading(true);
    setDetailNotice("");
    try {
      const res = await api<Row>(`/ops/posts/${encodeURIComponent(postId)}/detail?refresh=${refresh ? "true" : "false"}`, {
        cache: "no-store",
      });
      setDetail(res);
      if (res.notice) setDetailNotice(String(res.notice));
    } catch (err) {
      setDetailNotice(getError(err));
    } finally {
      setDetailLoading(false);
    }
  };

  const loadDaily = async (daysVal = dailyDays) => {
    setDailyLoading(true);
    setDailyNotice("");
    try {
      const res = await api<Row>(`/ops/posts/${encodeURIComponent(postId)}/daily?days=${daysVal}`, {
        cache: "no-store",
      });
      setDailyRows(res.list || []);
      setDailyTotals(res.totals || null);
      setDailyRange(Array.isArray(res.dateRange) ? res.dateRange : null);
    } catch (err) {
      setDailyRows([]);
      setDailyTotals(null);
      setDailyNotice(getError(err));
    } finally {
      setDailyLoading(false);
    }
  };

  const loadComments = async (
    daysVal = commentDays,
    limitVal = commentLimit,
    incAuthor = includeAuthor,
  ) => {
    setCommentLoading(true);
    setCommentNotice("");
    try {
      const qs = new URLSearchParams({
        days: String(daysVal),
        limit: String(limitVal),
        include_author: incAuthor ? "true" : "false",
      });
      const res = await api<Row>(`/ops/posts/${encodeURIComponent(postId)}/comments?${qs.toString()}`, {
        cache: "no-store",
      });
      setComments(res.list || []);
      setCommentMeta(res);
      const msg = String(res.notice || res.diagnostic_notice || "");
      if (msg) setCommentNotice(msg);
    } catch (err) {
      setComments([]);
      setCommentNotice(getError(err));
    } finally {
      setCommentLoading(false);
    }
  };

  useEffect(() => {
    void loadDetail(true);
    void loadDaily(dailyDays);
    void loadComments(commentDays, commentLimit, includeAuthor);
  }, [postId]);

  useEffect(() => {
    if (initialSection === "daily" && dailySectionRef.current) {
      dailySectionRef.current.scrollIntoView({ behavior: "smooth", block: "start" });
    } else if (initialSection === "comments" && commentsSectionRef.current) {
      commentsSectionRef.current.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }, [initialSection, detailLoading]);

  const postInfo: Row = detail?.post || initialPost || {};
  const publishTask: Row = detail?.publish_task || {};
  const allowWrite = Boolean(detail?.allow_interaction_write || commentMeta?.allow_interaction_write);
  const originalUrl = safeHttpUrl(postInfo.url);
  const coverUrl = safeHttpUrl(postInfo.cover_url);
  const attempts: Row[] = Array.isArray(publishTask.attempts) ? publishTask.attempts : [];
  const events: Row[] = Array.isArray(publishTask.events) ? publishTask.events : [];

  const dailyPage = usePagination(dailyRows, `${postId}:${dailyDays}`);
  const commentPage = usePagination(comments, `${postId}:${commentDays}:${commentLimit}:${includeAuthor}`);

  const maxDailyView = useMemo(() => {
    let maxVal = 1;
    for (const d of dailyRows) {
      const v = Number(d.view ?? d.views ?? 0);
      if (v > maxVal) maxVal = v;
    }
    return maxVal;
  }, [dailyRows]);

  const kpiItems = [
    { label: "曝光", value: cell(postInfo.show) },
    { label: "播放 / 阅读", value: cell(postInfo.views) },
    { label: "点赞", value: cell(postInfo.likes) },
    { label: "评论数", value: cell(postInfo.comments) },
    { label: "收藏", value: cell(postInfo.favorites) },
    { label: "转发 / 分享", value: cell(postInfo.forwards) },
    { label: "涨粉", value: cell(postInfo.fans_add) },
    {
      label: "完播率",
      value: postInfo.full_view_rate != null ? `${Number(postInfo.full_view_rate).toFixed(1)}%` : "—",
    },
    {
      label: "平均观看时长",
      value: postInfo.avg_view_sec != null ? `${Number(postInfo.avg_view_sec).toFixed(1)}s` : "—",
    },
  ];

  async function submitCommentReply(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!replyTarget) return;
    await c.run(async () => {
      await post(`/ops/comments/${replyTarget.commentId}/reply`, {
        account_id: replyTarget.account_id,
        content: replyDraft,
      });
      setReplyTarget(null);
      setReplyDraft("");
      await loadComments(commentDays, commentLimit, includeAuthor);
    }, "已发送评论回复");
  }

  return (
    <div className="ops-post-detail-page">
      <div className="ops-post-detail-topbar">
        <button type="button" onClick={onBack}>
          <ArrowLeft size={15} />
          返回已同步作品
        </button>
        <div className="button-row">
          {originalUrl ? (
            <a
              href={originalUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="button-link"
              title={`在新标签页打开平台原地址：${originalUrl}`}
            >
              <ExternalLink size={15} />
              查看原地址
            </a>
          ) : (
            <button type="button" disabled title="当前作品暂无平台原地址">
              <ExternalLink size={15} />
              查看原地址
            </button>
          )}
          <button
            type="button"
            disabled={detailLoading || dailyLoading || commentLoading}
            onClick={() => {
              void loadDetail(true);
              void loadDaily(dailyDays);
              void loadComments(commentDays, commentLimit, includeAuthor);
            }}
          >
            <RefreshCw size={15} />
            刷新全部数据
          </button>
          {postInfo.can_operate_node !== false && (
            <button type="button" onClick={() => setVisibleOpen(true)}>
              <EyeOff size={15} />
              改仅自己可见
            </button>
          )}
        </div>
      </div>

      {detailNotice && <Notice>{detailNotice}</Notice>}

      <Card
        title={postInfo.title || "未命名作品"}
        subtitle={`平台作品 ID：${postInfo.vendor_post_id || "—"} · 发布时间：${postInfo.post_time || "—"} · 最近同步：${postInfo.last_synced_at || "—"}`}
      >
        {detailLoading && !detail ? (
          <CartoonLoading compact text="正在加载作品详情与发布情况…" />
        ) : (
          <>
            <div className="ops-post-hero">
              {coverUrl && (
                <div className="ops-post-cover">
                  <img src={coverUrl} alt={postInfo.title || "作品封面"} loading="lazy" />
                </div>
              )}
              <div className="ops-post-hero-meta">
                <div className="ops-post-badges">
                  {postInfo.platform_name && (
                    <span className={`ops-plat-tag ${platformToneClass(postInfo.platform_name, postInfo.platform)}`}>
                      {postInfo.platform_name}
                    </span>
                  )}
                  <AccountNameWithLogin
                    accountId={postInfo.account_id}
                    nickname={postInfo.account_nickname}
                    platform={postInfo.platform}
                    platformName={postInfo.platform_name}
                    variant="pill"
                    emptyText="账号未命名"
                  />
                  {postInfo.post_type && <span className="badge">{postInfo.post_type}</span>}
                  <span className={`badge ${stateBadgeTone(postInfo.publish_status)}`}>
                    {postInfo.status_text || postInfo.publish_status || "已发布"}
                  </span>
                  <span className="badge">
                    {publishTask.source === "managed_task" ? "系统排期发布" : "平台同步导入"}
                  </span>
                </div>
                {postInfo.desc ? (
                  <p className="ops-post-desc">{postInfo.desc}</p>
                ) : (
                  <p className="muted ops-post-desc">暂无作品正文描述</p>
                )}
                {postInfo.punish_reason && (
                  <Notice>违规/限流提示：{postInfo.punish_reason}</Notice>
                )}
              </div>
            </div>

            <div className="ops-post-kpi-grid" aria-label="作品核心指标">
              {kpiItems.map((item) => (
                <div key={item.label} className="ops-post-kpi-card">
                  <span className="ops-post-kpi-label">{item.label}</span>
                  <strong className="ops-post-kpi-value">{item.value}</strong>
                </div>
              ))}
            </div>
          </>
        )}
      </Card>

      <Card
        title="发布任务与执行情况"
        subtitle={
          publishTask.source === "managed_task"
            ? `关联发布任务 · 目标 ID：${publishTask.target_id || "—"} · 当前状态：${STATE_LABEL[String(publishTask.status || "")] || publishTask.status || "—"}`
            : "该作品来自平台同步导入（非本系统排期发起），以下展示同步记录与平台发布信息"
        }
        action={
          <button type="button" className="text-button" onClick={() => c.go("ops-tasks")}>
            <CalendarClock size={14} />
            前往发布任务页
          </button>
        }
      >
        <div className="ops-task-summary-grid">
          <div className="ops-task-kv">
            <span>发布来源</span>
            <strong>{publishTask.source === "managed_task" ? "系统发布任务" : "平台直接发布 / 同步导入"}</strong>
          </div>
          <div className="ops-task-kv">
            <span>发布方式</span>
            <strong>
              {MODE_LABEL[String(publishTask.schedule_mode || publishTask.execution_mode || "")] ||
                publishTask.execution_mode ||
                (publishTask.source === "managed_task" ? "标准发布" : "平台同步")}
            </strong>
          </div>
          <div className="ops-task-kv">
            <span>计划发布时间</span>
            <strong>{publishTask.item?.planned_at_bj || publishTask.planned_at_utc || "—"}</strong>
          </div>
          <div className="ops-task-kv">
            <span>实际发布时间</span>
            <strong>{postInfo.post_time || publishTask.published_at_utc || "—"}</strong>
          </div>
          <div className="ops-task-kv">
            <span>草稿 / 排期 ID</span>
            <strong>
              {publishTask.draft_id || publishTask.schedule_id
                ? `${publishTask.draft_id || "—"} / ${publishTask.schedule_id || "—"}`
                : "—"}
            </strong>
          </div>
          <div className="ops-task-kv">
            <span>发布状态</span>
            <strong>
              {STATE_LABEL[String(publishTask.status || "")] ||
                postInfo.status_text ||
                publishTask.status ||
                "—"}
            </strong>
          </div>
        </div>

        {attempts.length > 0 && (
          <div className="ops-post-subblock">
            <h4>发布执行尝试记录（{attempts.length}）</h4>
            <div className="table-scroll">
              <table>
                <thead>
                  <tr>
                    <th>次数</th>
                    <th>执行状态</th>
                    <th>执行节点</th>
                    <th>发布端任务 / 草稿 ID</th>
                    <th>核验结果</th>
                    <th>更新时间</th>
                  </tr>
                </thead>
                <tbody>
                  {attempts.map((a) => (
                    <tr key={a.id}>
                      <td>#{a.attempt_no}</td>
                      <td>
                        <span className={`badge ${stateBadgeTone(a.state)}`}>
                          {STATE_LABEL[String(a.state || "")] || a.state || "—"}
                        </span>
                      </td>
                      <td>{a.node_name || a.node_id || "—"}</td>
                      <td>{a.vendor_local_id || a.vendor_draft_id || "—"}</td>
                      <td>
                        {a.error_message ? (
                          <span className="ops-text-danger">{a.error_message}</span>
                        ) : (
                          a.verification_detail || a.verification_status || "—"
                        )}
                      </td>
                      <td>{a.last_verified_at || a.updated_at || a.created_at || "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}

        {events.length > 0 && (
          <div className="ops-post-subblock">
            <h4>发布状态流转时间线</h4>
            <ol className="ops-post-timeline">
              {events.map((ev) => (
                <li key={ev.id} className="ops-post-timeline-item">
                  <span className="ops-timeline-dot" aria-hidden="true" />
                  <div className="ops-timeline-body">
                    <div className="ops-timeline-head">
                      <strong>{EVENT_TYPE_LABEL[String(ev.event_type || "")] || ev.event_type || "状态事件"}</strong>
                      <span className="muted">{ev.created_at_bj || ev.created_at || "—"}</span>
                    </div>
                    <div className="muted ops-timeline-meta">
                      操作方：{ev.actor || "system"}
                      {ev.status_after ? ` · 状态：${ev.status_after}` : ""}
                      {ev.detail?.error_message ? ` · 原因：${ev.detail.error_message}` : ""}
                    </div>
                  </div>
                </li>
              ))}
            </ol>
          </div>
        )}
      </Card>

      <div ref={dailySectionRef}>
        <Card
          title={`分日数据明细 · ${dailyRows.length} 天`}
          subtitle={
            dailyRange?.length === 2
              ? `统计区间：${dailyRange[0]} ~ ${dailyRange[1]}（展示每日新增播放、点赞、评论、收藏、转发与涨粉）`
              : "展示作品每日新增指标变化"
          }
          action={
            <div className="button-row ops-interactions-controls">
              <div className="ops-filter-tabs" role="radiogroup" aria-label="分日数据周期">
                {DAILY_PERIOD_OPTIONS.map((opt) => (
                  <button
                    key={opt.value}
                    type="button"
                    disabled={dailyLoading}
                    className={`ops-filter-pill ${dailyDays === opt.value ? "active" : ""}`}
                    onClick={() => {
                      setDailyDays(opt.value);
                      void loadDaily(opt.value);
                    }}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>
              <button type="button" disabled={dailyLoading} onClick={() => void loadDaily(dailyDays)}>
                <BarChart2 size={14} />
                {dailyLoading ? "拉取中…" : "刷新分日"}
              </button>
            </div>
          }
        >
          {dailyNotice && <Notice>{dailyNotice}</Notice>}
          {dailyLoading && !dailyRows.length ? (
            <CartoonLoading compact text="正在加载作品分日明细…" />
          ) : dailyRows.length ? (
            <>
              <div className="ops-daily-chart" aria-label="分日播放趋势">
                {dailyRows.slice(-14).map((d, idx) => {
                  const views = Number(d.view ?? d.views ?? 0);
                  const cmts = Number(d.comment ?? d.comments ?? 0);
                  const pct = Math.max(6, Math.round((views / maxDailyView) * 100));
                  const label = String(d.date || d.observedDate || "").slice(5) || `#${idx + 1}`;
                  return (
                    <div
                      key={d.date || idx}
                      className="ops-daily-bar-col"
                      title={`${d.date || ""}：新增播放 ${views}，新增评论 ${cmts}，新增点赞 ${Number(d.like ?? d.likes ?? 0)}`}
                    >
                      <span className="ops-daily-bar-val">{views}</span>
                      <div className="ops-daily-bar-track">
                        <div className="ops-daily-bar-fill" style={{ height: `${pct}%` }} />
                      </div>
                      <span className="ops-daily-bar-date">{label}</span>
                    </div>
                  );
                })}
              </div>
              <div className="table-scroll">
                <table>
                  <thead>
                    <tr>
                      <th>日期</th>
                      <th>新增播放</th>
                      <th>新增点赞</th>
                      <th>新增评论</th>
                      <th>新增收藏</th>
                      <th>新增转发</th>
                      <th>新增涨粉</th>
                    </tr>
                  </thead>
                  <tbody>
                    {dailyPage.items.map((d, i) => (
                      <tr key={d.date || dailyPage.offset + i}>
                        <td>{d.date || d.observedDate || "—"}</td>
                        <td>{cell(d.view ?? d.views)}</td>
                        <td>{cell(d.like ?? d.likes)}</td>
                        <td>{cell(d.comment ?? d.comments)}</td>
                        <td>{cell(d.favorite ?? d.favorites)}</td>
                        <td>{cell(d.forward ?? d.forwards)}</td>
                        <td>{cell(d.fansAdd)}</td>
                      </tr>
                    ))}
                    {dailyTotals && (
                      <tr className="ops-totals-row">
                        <td>
                          <strong>区间合计</strong>
                        </td>
                        <td>
                          <strong>{cell(dailyTotals.view)}</strong>
                        </td>
                        <td>
                          <strong>{cell(dailyTotals.like)}</strong>
                        </td>
                        <td>
                          <strong>{cell(dailyTotals.comment)}</strong>
                        </td>
                        <td>
                          <strong>{cell(dailyTotals.favorite)}</strong>
                        </td>
                        <td>
                          <strong>{cell(dailyTotals.forward)}</strong>
                        </td>
                        <td>
                          <strong>{cell(dailyTotals.fansAdd)}</strong>
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
              <Pagination label="作品分日明细" state={dailyPage} compact />
            </>
          ) : (
            <Empty title="暂无分日数据" body="所选周期内渠道推广器尚未返回该作品的分日增量明细，可尝试切换为「发布以来」。" />
          )}
        </Card>
      </div>

      <div ref={commentsSectionRef}>
        <Card
          title={`作品评论明细 · ${comments.length} 条`}
          subtitle={[
            `平台累计评论：${cell(commentMeta?.post_comment_count ?? postInfo.comments)} 条`,
            commentMeta?.date_range?.length === 2
              ? `查询区间：${commentMeta.date_range[0]} ~ ${commentMeta.date_range[1]}`
              : "",
            commentMeta?.fetched_at ? `拉取于 ${commentMeta.fetched_at}` : "",
          ]
            .filter(Boolean)
            .join(" · ")}
          action={
            <div className="button-row ops-interactions-controls">
              <select
                aria-label="作品评论查询周期"
                value={String(commentDays)}
                disabled={commentLoading}
                onChange={(e) => {
                  const next = Number(e.target.value);
                  setCommentDays(next);
                  void loadComments(next, commentLimit, includeAuthor);
                }}
              >
                {COMMENT_DAYS_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    范围：{opt.label}
                  </option>
                ))}
              </select>
              <select
                aria-label="作品评论条数上限"
                value={String(commentLimit)}
                disabled={commentLoading}
                onChange={(e) => {
                  const next = Number(e.target.value);
                  setCommentLimit(next);
                  void loadComments(commentDays, next, includeAuthor);
                }}
              >
                {COMMENT_LIMIT_OPTIONS.map((n) => (
                  <option key={n} value={n}>
                    最多 {n} 条
                  </option>
                ))}
              </select>
              <label className="ops-checkbox-inline">
                <input
                  type="checkbox"
                  checked={includeAuthor}
                  disabled={commentLoading}
                  onChange={(e) => {
                    const next = e.target.checked;
                    setIncludeAuthor(next);
                    void loadComments(commentDays, commentLimit, next);
                  }}
                />
                <span>含作者评论</span>
              </label>
              <button
                type="button"
                className="primary"
                disabled={commentLoading}
                onClick={() => void loadComments(commentDays, commentLimit, includeAuthor)}
              >
                <MessageSquare size={14} />
                {commentLoading ? "拉取中…" : "重新拉取评论"}
              </button>
            </div>
          }
        >
          {commentNotice && <Notice>{commentNotice}</Notice>}
          {commentLoading && !comments.length ? (
            <CartoonLoading compact text="正在从本机执行端拉取该作品的具体评论内容…" />
          ) : comments.length ? (
            <>
              <div className="table-scroll">
                <table className="ops-interactions-table">
                  <thead>
                    <tr>
                      <th>评论者</th>
                      <th>具体评论内容</th>
                      <th>点赞</th>
                      <th>回复状态</th>
                      <th>评论时间</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {commentPage.items.map((cm, idx) => (
                      <tr key={cm.commentId || commentPage.offset + idx}>
                        <td>
                          <div className="ops-peer-cell">
                            <span>{cm.nickname || cm.userName || "匿名用户"}</span>
                            {cm.isAuthor && <span className="badge">作者</span>}
                          </div>
                        </td>
                        <td>
                          <div className="ops-content-cell">
                            <div className="ops-content-main">{cm.content || "—"}</div>
                          </div>
                        </td>
                        <td>{Number(cm.likeCount || 0)}</td>
                        <td>
                          <span className={`badge ${cm.replied ? "good" : "warn"}`}>
                            {cm.replied ? "已回复" : "待回复"}
                          </span>
                        </td>
                        <td className="ops-time-cell">{cm.createTime || "—"}</td>
                        <td>
                          <div className="button-row">
                            <button
                              type="button"
                              className="text-button"
                              disabled={!cm.account_id}
                              onClick={() =>
                                c.run(async () => {
                                  const res = await post("/ops/interactions/draft-reply", {
                                    account_id: cm.account_id,
                                    comment_id: String(cm.commentId),
                                  });
                                  setReplyDraft(String(res.draft || res.reply || res.content || ""));
                                  setReplyTarget(cm);
                                }, "已生成 AI 回复建议草稿")
                              }
                            >
                              <Sparkles size={14} />
                              AI 草稿
                            </button>
                            <button
                              type="button"
                              className="text-button"
                              disabled={!allowWrite || !cm.account_id}
                              title={!allowWrite ? "只读模式下禁用外发，请先在系统设置启用" : undefined}
                              onClick={() => {
                                setReplyDraft("");
                                setReplyTarget(cm);
                              }}
                            >
                              <Send size={14} />
                              回复
                            </button>
                            <button
                              type="button"
                              className="text-button"
                              disabled={!allowWrite || !cm.account_id}
                              onClick={() =>
                                c.run(async () => {
                                  await post(`/ops/comments/${cm.commentId}/like`, { account_id: cm.account_id });
                                }, "已点赞评论")
                              }
                            >
                              <ThumbsUp size={14} />
                              点赞
                            </button>
                            <button
                              type="button"
                              className="text-button"
                              disabled={!allowWrite || !cm.account_id}
                              onClick={() =>
                                c.run(async () => {
                                  await post(`/ops/comments/${cm.commentId}/top`, { account_id: cm.account_id });
                                }, "已置顶评论")
                              }
                            >
                              <Pin size={14} />
                              置顶
                            </button>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <Pagination label="作品具体评论" state={commentPage} compact />
            </>
          ) : (
            <Empty
              title="暂未拉取到具体评论内容"
              body={
                commentNotice ||
                "所选周期内本机发布端暂无该作品的评论明细，可切换为「发布以来」或先在本机发布端同步评论后点击重新拉取。"
              }
            >
              <button
                type="button"
                className="primary"
                disabled={commentLoading}
                onClick={() => {
                  setCommentDays(0);
                  void loadComments(0, commentLimit, includeAuthor);
                }}
              >
                <RefreshCw size={14} />
                按「发布以来」重新拉取评论
              </button>
            </Empty>
          )}
        </Card>
      </div>

      {visibleOpen && (
        <Modal
          title={`修改作品可见性 · ${postInfo.title || "未命名作品"}`}
          onClose={() => setVisibleOpen(false)}
        >
          <Notice>将向渠道推广器下发单条可见性调整任务，把该作品设为「仅自己可见」。</Notice>
          <div className="modal-actions">
            <button
              type="button"
              className="primary"
              onClick={() =>
                c.run(async () => {
                  await post(`/ops/posts/${postId}/visibility`, { visible: 1, confirm: true });
                  setVisibleOpen(false);
                  onChanged?.();
                  await loadDetail(true);
                }, "已提交修改作品可见性任务")
              }
            >
              确认设为仅自己可见
            </button>
          </div>
        </Modal>
      )}

      {replyTarget && (
        <Modal title="回复评论" onClose={() => setReplyTarget(null)}>
          <Notice>
            原评论（{replyTarget.nickname || "用户"} · {replyTarget.createTime || "未知时间"}）：
            {replyTarget.content}
          </Notice>
          <form onSubmit={submitCommentReply}>
            <Field label="回复正文">
              <textarea
                rows={4}
                required
                value={replyDraft}
                onChange={(e) => setReplyDraft(e.target.value)}
                placeholder="输入回复正文，或先点击 AI 草稿生成建议"
              />
            </Field>
            <div className="modal-actions">
              <button className="primary" disabled={!allowWrite}>
                {allowWrite ? "确认发送到平台" : "只读模式下禁止发送"}
              </button>
            </div>
          </form>
        </Modal>
      )}
    </div>
  );
}
