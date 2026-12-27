import { Pagination, usePagination } from "../../components/Pagination";
import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { RefreshCw, MessageSquare, Sparkles, Clock, Radio, ExternalLink, History, CheckCheck, Loader2, FileText } from "lucide-react";
import { api, post, type Row } from "../../api";
import { Card, Empty, Field, Modal, Notice, getError, safeHttpUrl } from "../../components/ui";
import CartoonLoading from "../../components/CartoonLoading";
import AccountNameWithLogin from "../../components/AccountNameWithLogin";
import { type Ctx } from "../../context";

const PERIOD_OPTIONS: Array<{ value: string; label: string }> = [
  { value: "1", label: "今日" },
  { value: "7", label: "近 7 天" },
  { value: "30", label: "近 30 天" },
  { value: "90", label: "近 90 天" },
  { value: "0", label: "全部周期" },
];

const HEARTBEAT_OPTIONS: Array<{ value: string; label: string }> = [
  { value: "30", label: "私信心跳：每 30 秒" },
  { value: "60", label: "私信心跳：每 60 秒" },
  { value: "0", label: "私信心跳：关闭" },
];

const COMMENT_HEARTBEAT_OPTIONS: Array<{ value: string; label: string }> = [
  { value: "300", label: "评论心跳：每 5 分钟" },
  { value: "600", label: "评论心跳：每 10 分钟" },
  { value: "0", label: "评论心跳：关闭" },
];

const RECENT_DAYS_OPTIONS = [7, 30, 90] as const;
const RECENT_LIMIT_OPTIONS = [5, 10, 50, 100] as const;
const RECENT_SCOPE_OPTIONS: Array<{ value: "both" | "comments" | "messages"; label: string }> = [
  { value: "both", label: "评论和私信" },
  { value: "comments", label: "仅评论" },
  { value: "messages", label: "仅私信" },
];

const HEARTBEAT_STORAGE_KEY = "acq_ops_dm_heartbeat_sec";
const COMMENT_HEARTBEAT_STORAGE_KEY = "acq_ops_comment_heartbeat_sec";

const POST_MATCH_SOURCE_LABEL: Record<string, string> = {
  direct: "原帖直连",
  comment: "关联同用户评论",
  message: "来自私信提及",
  session: "来自会话记录",
  inferred: "按分享卡片/对话匹配",
};

const MSG_TYPE_LABEL: Record<string, string> = {
  image: "图片",
  note: "笔记",
  video: "视频",
  audio: "语音",
  card: "卡片",
  emoji: "表情",
  system: "系统",
};

function buildSessionMessagesUrl(target: Row, refresh: boolean): string {
  const params = new URLSearchParams();
  params.set("account_id", String(target.account_id || ""));
  params.set("refresh", refresh ? "true" : "false");
  const peerUid = String(target.peerUid || target.toUserId || target.peer_uid || "").trim();
  const peerNick = String(target.peerNickname || target.nickname || "").trim();
  if (peerUid) params.set("peer_uid", peerUid);
  if (peerNick) params.set("peer_nickname", peerNick);
  return `/ops/messages/sessions/${encodeURIComponent(String(target.sessionId || ""))}/messages?${params.toString()}`;
}

function loadInitialHeartbeat(): string {
  try {
    const saved = localStorage.getItem(HEARTBEAT_STORAGE_KEY);
    if (saved === "0" || saved === "30" || saved === "60") return saved;
  } catch {
    // ignore storage restriction
  }
  return "30";
}

function loadInitialCommentHeartbeat(): string {
  try {
    const saved = localStorage.getItem(COMMENT_HEARTBEAT_STORAGE_KEY);
    if (saved === "0" || saved === "300" || saved === "600") return saved;
  } catch {
    // ignore storage restriction
  }
  return "300";
}

function renderOriginalPostCell(row: Row, { showMatchHint = false }: { showMatchHint?: boolean } = {}) {
  const postUrl = safeHttpUrl(row.postUrl);
  const postTitle = String(row.postTitle || "").trim();
  const postExcerpt = String(row.postExcerpt || "").trim();
  const postType = String(row.postType || "").trim();
  const postId = String(row.postId || "").trim();
  const label = postTitle || postExcerpt || (postId ? `原帖 ${postId.slice(0, 10)}` : "");
  const matchHint = showMatchHint ? POST_MATCH_SOURCE_LABEL[String(row.postMatchSource || "")] || "" : "";

  if (!postUrl && !label) {
    return <span className="muted">—</span>;
  }

  return (
    <div className="ops-post-cell">
      {postUrl ? (
        <a
          href={postUrl}
          target="_blank"
          rel="noopener noreferrer"
          className="ops-post-link"
          title={`在浏览器中打开原帖：${label || postUrl}`}
        >
          {postType && <span className="ops-post-type-tag">{postType}</span>}
          <span className="ops-post-title">{label || "打开原始帖子"}</span>
          <ExternalLink size={12} className="ops-post-ext-icon" />
        </a>
      ) : (
        <span className="ops-post-plain" title={label}>
          {postType && <span className="ops-post-type-tag">{postType}</span>}
          <span className="ops-post-title">{label}</span>
        </span>
      )}
      {postExcerpt && postExcerpt !== postTitle && (
        <div className="ops-post-excerpt" title={postExcerpt}>
          {postExcerpt}
        </div>
      )}
      {matchHint && <div className="ops-post-source-hint">{matchHint}</div>}
    </div>
  );
}

function periodLabelOf(days: string): string {
  return PERIOD_OPTIONS.find((opt) => opt.value === days)?.label || "全部周期";
}

function platformToneClass(platformName?: string, platformCode?: string): string {
  const key = `${platformCode || ""} ${platformName || ""}`.toLowerCase();
  if (key.includes("xiaohongshu") || key.includes("小红书")) return "ops-plat-xhs";
  if (key.includes("douyin") || key.includes("抖音")) return "ops-plat-dy";
  if (key.includes("channels") || key.includes("视频号")) return "ops-plat-ch";
  if (key.includes("gongzhonghao") || key.includes("公众号")) return "ops-plat-wx";
  return "ops-plat-default";
}

function shortClock(fetchedAt?: string): string {
  if (!fetchedAt) return "";
  const parts = fetchedAt.trim().split(/\s+/);
  return parts.length > 1 ? parts[1] : fetchedAt;
}

function isCommentUnread(cm: Row): boolean {
  if (cm.replied) return false;
  if (cm.isUnread !== undefined) return Boolean(cm.isUnread);
  if (cm.isRead !== undefined) return !cm.isRead;
  return true;
}

type OpsInteractionsProps = Ctx & {
  initialAccountId?: string;
  onUnreadChange?: (counts?: { dm?: number; comments?: number }) => void;
};

export default function OpsInteractions({
  initialAccountId,
  onUnreadChange,
  ...c
}: OpsInteractionsProps) {
  const [accounts, setAccounts] = useState<Row[]>([]),
    [selectedAcc, setSelectedAcc] = useState(initialAccountId || ""),
    [periodDays, setPeriodDays] = useState("30"),
    [heartbeatSec, setHeartbeatSec] = useState<string>(loadInitialHeartbeat),
    [hbState, setHbState] = useState<"active" | "paused" | "backoff">(() =>
      loadInitialHeartbeat() === "0" ? "paused" : "active",
    ),
    [commentHeartbeatSec, setCommentHeartbeatSec] = useState<string>(loadInitialCommentHeartbeat),
    [commentHbState, setCommentHbState] = useState<"active" | "paused" | "backoff">(() =>
      loadInitialCommentHeartbeat() === "0" ? "paused" : "active",
    ),
    [commentStatus, setCommentStatus] = useState<"all" | "unread" | "unreplied" | "replied">("all"),
    [markingReadKind, setMarkingReadKind] = useState<"comment" | "dm" | null>(null),
    [unreadOnly, setUnreadOnly] = useState(false),
    [comments, setComments] = useState<Row[]>([]),
    [sessions, setSessions] = useState<Row[]>([]),
    [summary, setSummary] = useState<Row | null>(null),
    [commentFetchedAt, setCommentFetchedAt] = useState(""),
    [sessionFetchedAt, setSessionFetchedAt] = useState(""),
    [commentFromCache, setCommentFromCache] = useState(false),
    [sessionFromCache, setSessionFromCache] = useState(false),
    [allowWrite, setAllowWrite] = useState(false),
    [notice, setNotice] = useState(""),
    [loading, setLoading] = useState(false),
    [replyTarget, setReplyTarget] = useState<Row | null>(null),
    [replyDraft, setReplyDraft] = useState(""),
    [msgTarget, setMsgTarget] = useState<Row | null>(null),
    [msgRelatedPost, setMsgRelatedPost] = useState<Row | null>(null),
    [messages, setMessages] = useState<Row[]>([]),
    [msgFetchedAt, setMsgFetchedAt] = useState(""),
    [msgLoading, setMsgLoading] = useState(false),
    [msgRefreshingLive, setMsgRefreshingLive] = useState(false),
    [msgDraft, setMsgDraft] = useState(""),
    [recentOpen, setRecentOpen] = useState(false),
    [recentAcc, setRecentAcc] = useState(""),
    [recentScope, setRecentScope] = useState<"both" | "comments" | "messages">("both"),
    [recentDays, setRecentDays] = useState<7 | 30 | 90>(90),
    [recentLimit, setRecentLimit] = useState<5 | 10 | 50 | 100>(50),
    [recentIncludeAuthor, setRecentIncludeAuthor] = useState(false),
    [recentLoading, setRecentLoading] = useState(false),
    [sendingReply, setSendingReply] = useState(false),
    [replyActionError, setReplyActionError] = useState(""),
    [sendingMsg, setSendingMsg] = useState(false),
    [aiSuggestingMsg, setAiSuggestingMsg] = useState(false),
    [msgActionError, setMsgActionError] = useState(""),
    [resolvingPostKey, setResolvingPostKey] = useState(""),
    [expandedPostCopy, setExpandedPostCopy] = useState(false);

  const dmThreadRef = useRef<HTMLDivElement | null>(null);
  const pendingScrollToBottomRef = useRef(false);
  const skipNextAutoLoadRef = useRef(false);
  const activeSessionSeqRef = useRef(0);
  const swrRunSeqRef = useRef(0);
  const autoResolvedPostsRef = useRef<Set<string>>(new Set());

  const dmHbInFlightRef = useRef(false);
  const commentHbInFlightRef = useRef(false);
  const msgHbInFlightRef = useRef(false);
  const failStreakRef = useRef(0);
  const commentFailStreakRef = useRef(0);
  const prevUnreadMapRef = useRef<Map<string, { unread: number; lastTime: string }>>(new Map());
  const seededUnreadRef = useRef(false);
  const prevCommentIdsRef = useRef<Set<string>>(new Set());
  const seededCommentsRef = useRef(false);
  const onUnreadChangeRef = useRef(onUnreadChange);
  onUnreadChangeRef.current = onUnreadChange;

  useEffect(() => {
    if (initialAccountId) setSelectedAcc(initialAccountId);
  }, [initialAccountId]);

  const updateHeartbeatSec = (val: string) => {
    setHeartbeatSec(val);
    failStreakRef.current = 0;
    setHbState(val === "0" ? "paused" : "active");
    try {
      localStorage.setItem(HEARTBEAT_STORAGE_KEY, val);
    } catch {
      // ignore storage restriction
    }
  };

  const updateCommentHeartbeatSec = (val: string) => {
    setCommentHeartbeatSec(val);
    commentFailStreakRef.current = 0;
    setCommentHbState(val === "0" ? "paused" : "active");
    try {
      localStorage.setItem(COMMENT_HEARTBEAT_STORAGE_KEY, val);
    } catch {
      // ignore storage restriction
    }
  };

  const syncCommentTracking = (rows: Row[], { notifyNew }: { notifyNew: boolean }) => {
    const nextIds = new Set<string>();
    const newlyArrived: Row[] = [];
    for (const cm of rows) {
      const k = `${cm.account_id || ""}:${cm.commentId || ""}`;
      if (!cm.commentId) continue;
      nextIds.add(k);
      if (notifyNew && seededCommentsRef.current && !cm.replied && !prevCommentIdsRef.current.has(k)) {
        newlyArrived.push(cm);
      }
    }
    prevCommentIdsRef.current = nextIds;
    seededCommentsRef.current = true;
    if (newlyArrived.length > 0) {
      const first = newlyArrived[0];
      const peer = first.nickname || first.userName || "用户";
      c.notify(
        newlyArrived.length === 1
          ? `收到来自「${peer}」的新评论`
          : `收到 ${newlyArrived.length} 条新待回复评论（含「${peer}」）`,
      );
    }
  };

  const mergeSessionRelatedPost = (target: Row, relatedPost?: Row | null) => {
    if (!relatedPost || (!relatedPost.postTitle && !relatedPost.postUrl && !relatedPost.postExcerpt)) return;
    setMsgRelatedPost((prev) => ({
      ...(prev || {}),
      postId: String(relatedPost.postId || prev?.postId || ""),
      postTitle: String(relatedPost.postTitle || prev?.postTitle || ""),
      postExcerpt:
        String(relatedPost.postExcerpt || "").length >= String(prev?.postExcerpt || "").length
          ? String(relatedPost.postExcerpt || "")
          : String(prev?.postExcerpt || ""),
      postUrl: String(relatedPost.postUrl || prev?.postUrl || ""),
      postType: String(relatedPost.postType || prev?.postType || ""),
      postMatchSource: String(relatedPost.postMatchSource || prev?.postMatchSource || "session"),
    }));
    setSessions((prev) =>
      prev.map((item) => {
        if (item.sessionId !== target.sessionId || item.account_id !== target.account_id) return item;
        const nextTitle = String(item.postTitle || relatedPost.postTitle || "");
        const nextExcerpt =
          String(relatedPost.postExcerpt || "").length > String(item.postExcerpt || "").length
            ? String(relatedPost.postExcerpt || "")
            : String(item.postExcerpt || "");
        const nextUrl = String(item.postUrl || relatedPost.postUrl || "");
        if (
          nextTitle === String(item.postTitle || "") &&
          nextExcerpt === String(item.postExcerpt || "") &&
          nextUrl === String(item.postUrl || "")
        ) {
          return item;
        }
        return {
          ...item,
          postId: item.postId || relatedPost.postId || "",
          postTitle: nextTitle,
          postExcerpt: nextExcerpt,
          postUrl: nextUrl,
          postType: item.postType || relatedPost.postType || "",
          postMatchSource: item.postMatchSource || relatedPost.postMatchSource || "session",
        };
      }),
    );
  };

  const applyResolvedPostToLists = (
    postInfo: Row,
    ctx?: { accountId?: string; commentId?: string; sessionId?: string },
  ) => {
    const pid = String(postInfo.postId || "").trim();
    const purl = String(postInfo.postUrl || "").trim();
    const ptitle = String(postInfo.postTitle || "").trim();
    const pexcerpt = String(postInfo.postExcerpt || "").trim();
    const ptype = String(postInfo.postType || "").trim();
    if (!ptitle && !pexcerpt) return;
    const matchesRow = (r: Row) =>
      (pid && String(r.postId || "").trim() === pid) ||
      (purl && String(r.postUrl || "").trim() === purl) ||
      (ctx?.commentId && String(r.commentId || "") === ctx.commentId) ||
      (ctx?.sessionId && String(r.sessionId || "") === ctx.sessionId && (!ctx.accountId || String(r.account_id || "") === ctx.accountId));

    const patchRow = (r: Row): Row => {
      if (!matchesRow(r)) return r;
      return {
        ...r,
        postId: pid || r.postId || "",
        postTitle: ptitle || r.postTitle || "",
        postExcerpt: pexcerpt.length >= String(r.postExcerpt || "").length ? pexcerpt : r.postExcerpt || "",
        postUrl: purl || r.postUrl || "",
        postType: ptype || r.postType || "",
      };
    };

    setComments((prev) => prev.map(patchRow));
    setSessions((prev) => prev.map(patchRow));
    setReplyTarget((prev) => (prev ? patchRow(prev) : prev));
    setMsgRelatedPost((prev) => (prev ? patchRow(prev) : prev));
  };

  async function resolvePostCopy(
    target: Row,
    opts: { accountId?: string; commentId?: string; sessionId?: string; forceRefresh?: boolean; silent?: boolean } = {},
  ) {
    const postId = String(target.postId || "").trim();
    const postUrl = safeHttpUrl(target.postUrl) || "";
    if (!postId && !postUrl) return;
    const key = postId || postUrl;
    if (resolvingPostKey === key) return;
    setResolvingPostKey(key);
    try {
      const res = (await post("/ops/interactions/resolve-post", {
        account_id: opts.accountId || target.account_id || undefined,
        post_id: postId,
        post_url: postUrl,
        platform: String(target.platform || ""),
        session_id: opts.sessionId || "",
        comment_id: opts.commentId || "",
        force_refresh: Boolean(opts.forceRefresh),
      })) as Row;
      if (res?.post) {
        applyResolvedPostToLists(res.post, {
          accountId: opts.accountId || String(target.account_id || ""),
          commentId: opts.commentId,
          sessionId: opts.sessionId,
        });
        if (!opts.silent) {
          if (res.post.postExcerpt) {
            c.notify("已解析并补全原始帖子标题与文案");
          } else {
            c.notify("该平台原帖暂不支持自动提取正文，已保留原帖链接供点击查看");
          }
        }
      }
    } catch (err) {
      if (!opts.silent) {
        c.notify(`解析原帖文案失败：${getError(err)}`);
      }
    } finally {
      setResolvingPostKey((cur) => (cur === key ? "" : cur));
    }
  }

  const mergeSessionDirection = (target: Row, payload?: Row | null) => {
    if (!payload) return;
    const hasDir = payload.lastDirectionVerified === true;
    const isSelf = Boolean(payload.lastSelfSend === true || payload.lastDirection === "out");
    const listArr = Array.isArray(payload.list) ? (payload.list as Row[]) : [];
    const tail = listArr.length ? listArr[listArr.length - 1] : null;
    const latestMsg = String(payload.latestMessage || tail?.text || tail?.content || "").trim();
    const latestType = String(payload.latestMessageType || tail?.messageType || "");
    const latestTime = String(payload.latestTime || tail?.createTime || "").trim();
    const latestTs =
      typeof payload.latestTimeTs === "number"
        ? payload.latestTimeTs
        : typeof tail?.timeTs === "number"
          ? tail.timeTs
          : undefined;
    if (!hasDir && !latestMsg) return;
    setSessions((prev) => {
      let changed = false;
      const next = prev.map((item) => {
        if (item.sessionId !== target.sessionId || item.account_id !== target.account_id) return item;
        changed = true;
        const patchObj: Row = { ...item };
        if (hasDir) {
          patchObj.lastSelfSend = isSelf;
          patchObj.lastDirection = isSelf ? "out" : "in";
          patchObj.lastDirectionVerified = true;
          patchObj.directionSource = "verified_thread";
        }
        if (latestMsg) {
          patchObj.lastMessage = latestMsg;
          patchObj.messageType = latestType;
        }
        if (latestTime) patchObj.lastTime = latestTime;
        if (latestTs !== undefined) patchObj.timeTs = latestTs;
        return patchObj;
      });
      if (!changed) return prev;
      return [...next].sort((a, b) => {
        const ua = Number(a.unreadCount || 0) > 0 ? 0 : 1;
        const ub = Number(b.unreadCount || 0) > 0 ? 0 : 1;
        if (ua !== ub) return ua - ub;
        return Number(b.timeTs || 0) - Number(a.timeTs || 0);
      });
    });
  };

  const syncUnreadTracking = (rows: Row[], { notifyNew }: { notifyNew: boolean }) => {
    const nextMap = new Map<string, { unread: number; lastTime: string }>();
    const newlyArrived: Row[] = [];
    for (const s of rows) {
      const k = `${s.account_id || ""}:${s.sessionId || ""}`;
      const unread = Number(s.unreadCount || 0);
      const lastTime = String(s.lastTime || "");
      nextMap.set(k, { unread, lastTime });
      if (notifyNew && seededUnreadRef.current && unread > 0) {
        const prev = prevUnreadMapRef.current.get(k);
        if (!prev || unread > prev.unread || (lastTime && lastTime !== prev.lastTime)) {
          newlyArrived.push(s);
        }
      }
    }
    prevUnreadMapRef.current = nextMap;
    seededUnreadRef.current = true;
    if (newlyArrived.length > 0) {
      const first = newlyArrived[0];
      const peer = first.peerNickname || first.nickname || "新联系人";
      c.notify(
        newlyArrived.length === 1
          ? `收到来自「${peer}」的新私信`
          : `收到 ${newlyArrived.length} 个会话的新私信（含「${peer}」）`,
      );
      onUnreadChangeRef.current?.();
    }
  };

  const loadAccounts = () => {
    api<Row[]>("/ops/accounts")
      .then((rows) => {
        const operable = (rows || []).filter(
          (a) => a.can_operate_node !== false && (a.account_status || "active") !== "disabled",
        );
        const sorted = [...operable].sort((a, b) => {
          const ar = a.availability_status === "ready" ? 0 : 1;
          const br = b.availability_status === "ready" ? 0 : 1;
          if (ar !== br) return ar - br;
          return String(a.nickname || "").localeCompare(String(b.nickname || ""));
        });
        const seen = new Set<string>();
        const dedup: Row[] = [];
        for (const a of sorted) {
          const key = `${a.platform || ""}:${a.vendor_uid || a.id}`;
          if (seen.has(key)) continue;
          seen.add(key);
          dedup.push(a);
        }
        setAccounts(dedup);
      })
      .catch(() => {});
  };

  const load = (accId = selectedAcc, days = periodDays, mode: "cache_first" | "live" = "cache_first") => {
    const reqSeq = ++swrRunSeqRef.current;
    const params = new URLSearchParams();
    if (accId) params.set("account_id", accId);
    if (days && days !== "0") params.set("days", days);
    params.set("mode", mode);
    const qs = `?${params.toString()}`;
    const liveParams = new URLSearchParams();
    if (accId) liveParams.set("account_id", accId);
    if (days && days !== "0") liveParams.set("days", days);
    liveParams.set("mode", "live");
    const liveQs = `?${liveParams.toString()}`;
    setLoading(true);
    setNotice("");
    const notices: string[] = [];
    let needLiveComments = false;
    let needLiveSessions = false;
    Promise.allSettled([
      api<Row>(`/ops/comments${qs}`, { cache: "no-store" }).then((d) => {
        if (reqSeq !== swrRunSeqRef.current) return;
        const rows = d.list || [];
        setComments(rows);
        syncCommentTracking(rows, { notifyNew: false });
        setSummary(d.summary_counts || null);
        setAllowWrite(Boolean(d.allow_interaction_write));
        setCommentFromCache(Boolean(d.from_cache));
        if (d.fetched_at) setCommentFetchedAt(String(d.fetched_at));
        if (d.notice) notices.push(String(d.notice));
        onUnreadChangeRef.current?.();
        if (mode === "cache_first" && d.from_cache && (Number(d.cache_age_sec || 0) > 25 || rows.length === 0)) {
          needLiveComments = true;
        }
      }),
      api<Row>(`/ops/messages/sessions${qs}`, { cache: "no-store" }).then((d) => {
        if (reqSeq !== swrRunSeqRef.current) return;
        const rows = d.list || [];
        setSessions(rows);
        syncUnreadTracking(rows, { notifyNew: false });
        setSessionFromCache(Boolean(d.from_cache));
        if (d.allow_interaction_write !== undefined) setAllowWrite(Boolean(d.allow_interaction_write));
        if (d.fetched_at) setSessionFetchedAt(String(d.fetched_at));
        if (d.notice && !notices.includes(String(d.notice))) notices.push(String(d.notice));
        onUnreadChangeRef.current?.();
        if (mode === "cache_first" && d.from_cache && (Number(d.cache_age_sec || 0) > 15 || rows.length === 0)) {
          needLiveSessions = true;
        }
      }),
    ])
      .then((results) => {
        if (reqSeq !== swrRunSeqRef.current) return;
        for (const r of results) {
          if (r.status === "rejected") {
            const msg = getError(r.reason);
            if (msg && !notices.includes(msg)) notices.push(msg);
          }
        }
        if (notices.length) setNotice(notices[0]);
        // Stale-while-revalidate: UI already rendered cached rows instantly; silently fetch fresh live data in background.
        if (needLiveSessions) {
          void api<Row>(`/ops/messages/sessions${liveQs}`, { cache: "no-store" })
            .then((d) => {
              if (reqSeq !== swrRunSeqRef.current) return;
              const rows = d.list || [];
              setSessions(rows);
              syncUnreadTracking(rows, { notifyNew: false });
              setSessionFromCache(Boolean(d.from_cache));
              if (d.fetched_at) setSessionFetchedAt(String(d.fetched_at));
              if (d.allow_interaction_write !== undefined) setAllowWrite(Boolean(d.allow_interaction_write));
              if (d.notice && !rows.length) setNotice(String(d.notice));
              onUnreadChangeRef.current?.();
            })
            .catch(() => {});
        }
        if (needLiveComments) {
          void api<Row>(`/ops/comments${liveQs}`, { cache: "no-store" })
            .then((d) => {
              if (reqSeq !== swrRunSeqRef.current) return;
              const rows = d.list || [];
              setComments(rows);
              syncCommentTracking(rows, { notifyNew: false });
              if (d.summary_counts) setSummary(d.summary_counts);
              setCommentFromCache(Boolean(d.from_cache));
              if (d.fetched_at) setCommentFetchedAt(String(d.fetched_at));
              if (d.notice && !rows.length) setNotice(String(d.notice));
              onUnreadChangeRef.current?.();
            })
            .catch(() => {});
        }
      })
      .finally(() => {
        if (reqSeq === swrRunSeqRef.current) setLoading(false);
      });
  };

  useEffect(() => {
    loadAccounts();
  }, [c.version]);

  useEffect(() => {
    if (skipNextAutoLoadRef.current) {
      skipNextAutoLoadRef.current = false;
      return;
    }
    load(selectedAcc, periodDays, "cache_first");
  }, [c.version, selectedAcc, periodDays]);

  const openRecentModal = (scope: "both" | "comments" | "messages" = "both") => {
    setRecentScope(scope);
    const defaultAcc =
      selectedAcc ||
      String((accounts.find((a) => a.availability_status === "ready") || accounts[0] || {}).id || "");
    setRecentAcc(defaultAcc);
    if (periodDays === "7" || periodDays === "30" || periodDays === "90") {
      setRecentDays(Number(periodDays) as 7 | 30 | 90);
    } else {
      setRecentDays(90);
    }
    setRecentOpen(true);
  };

  async function submitFetchRecent(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!recentAcc) {
      setNotice("请先选择要拉取的账号");
      return;
    }
    setRecentLoading(true);
    setNotice("");
    try {
      const res = (await post("/ops/interactions/fetch-recent", {
        account_id: recentAcc,
        scope: recentScope,
        days: recentDays,
        limit: recentLimit,
        include_author: recentIncludeAuthor,
      })) as Row;
      const nextPeriod = String(recentDays);
      if (selectedAcc !== recentAcc || periodDays !== nextPeriod) {
        skipNextAutoLoadRef.current = true;
        setSelectedAcc(recentAcc);
        setPeriodDays(nextPeriod);
      }
      let commentTotal = 0;
      let sessionTotal = 0;
      if (res.comments) {
        const cRows = res.comments.list || [];
        commentTotal = cRows.length;
        setComments(cRows);
        syncCommentTracking(cRows, { notifyNew: false });
        setSummary(res.comments.summary_counts || null);
        setAllowWrite(Boolean(res.comments.allow_interaction_write));
        setCommentFromCache(false);
        if (res.comments.fetched_at) setCommentFetchedAt(String(res.comments.fetched_at));
        onUnreadChangeRef.current?.();
      }
      if (res.sessions) {
        const sRows = res.sessions.list || [];
        sessionTotal = sRows.length;
        setSessions(sRows);
        syncUnreadTracking(sRows, { notifyNew: false });
        setSessionFromCache(false);
        if (res.sessions.allow_interaction_write !== undefined) {
          setAllowWrite(Boolean(res.sessions.allow_interaction_write));
        }
        if (res.sessions.fetched_at) setSessionFetchedAt(String(res.sessions.fetched_at));
        onUnreadChangeRef.current?.();
      }
      const diagNotice =
        String(res.diagnostic_notice || "") ||
        String(res.comments?.notice || "") ||
        String(res.sessions?.notice || "");
      if (diagNotice) {
        setNotice(diagNotice);
      }
      const accTitle = `${res.account?.platform_name || ""} · ${res.account?.nickname || "所选账号"}`.replace(/^ · /, "");
      const summaryParts: string[] = [];
      if (recentScope !== "messages") summaryParts.push(`评论 ${commentTotal} 条`);
      if (recentScope !== "comments") summaryParts.push(`私信 ${sessionTotal} 条`);
      c.notify(`已拉取「${accTitle}」近 ${recentDays} 天（最多 ${recentLimit} 条）：${summaryParts.join("，")}`);
      setRecentOpen(false);
    } catch (err) {
      setNotice(getError(err));
    } finally {
      setRecentLoading(false);
    }
  }

  // Scheme A: Page-level adaptive DM sessions heartbeat (local cache only, visibility-aware, single-flight, exponential backoff)
  useEffect(() => {
    const baseSec = Number(heartbeatSec);
    if (!baseSec || baseSec <= 0) {
      setHbState("paused");
      return;
    }
    let cancelled = false;
    let timer: number | null = null;

    const scheduleNext = (delaySec: number) => {
      if (cancelled) return;
      if (timer) window.clearTimeout(timer);
      timer = window.setTimeout(() => {
        void runTick();
      }, delaySec * 1000);
    };

    const runTick = async () => {
      if (cancelled) return;
      if (document.visibilityState === "hidden") {
        setHbState("paused");
        return;
      }
      if (dmHbInFlightRef.current) {
        scheduleNext(baseSec);
        return;
      }
      dmHbInFlightRef.current = true;
      try {
        const params = new URLSearchParams();
        if (selectedAcc) params.set("account_id", selectedAcc);
        if (periodDays && periodDays !== "0") params.set("days", periodDays);
        params.set("mode", "incremental");
        const qs = `?${params.toString()}`;
        const d = await api<Row>(`/ops/messages/sessions${qs}`, { cache: "no-store" });
        if (cancelled) return;
        const rows = d.list || [];
        setSessions(rows);
        setSessionFromCache(Boolean(d.from_cache));
        if (d.fetched_at) setSessionFetchedAt(String(d.fetched_at));
        if (d.allow_interaction_write !== undefined) setAllowWrite(Boolean(d.allow_interaction_write));
        syncUnreadTracking(rows, { notifyNew: true });
        onUnreadChangeRef.current?.();
        failStreakRef.current = 0;
        setHbState("active");
        scheduleNext(baseSec);
      } catch {
        if (cancelled) return;
        failStreakRef.current += 1;
        setHbState("backoff");
        const nextDelay = Math.min(180, baseSec * Math.pow(2, Math.min(failStreakRef.current, 3)));
        scheduleNext(nextDelay);
      } finally {
        dmHbInFlightRef.current = false;
      }
    };

    const onVisibility = () => {
      if (document.visibilityState === "visible") {
        setHbState(failStreakRef.current > 0 ? "backoff" : "active");
        void runTick();
      } else {
        if (timer) window.clearTimeout(timer);
        setHbState("paused");
      }
    };

    setHbState(document.visibilityState === "hidden" ? "paused" : "active");
    scheduleNext(baseSec);
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      cancelled = true;
      if (timer) window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [heartbeatSec, selectedAcc, periodDays]);

  // Independent comments heartbeat (default 5 minutes = 300s, toggleable off, visibility-aware, single-flight, exponential backoff)
  useEffect(() => {
    const baseSec = Number(commentHeartbeatSec);
    if (!baseSec || baseSec <= 0) {
      setCommentHbState("paused");
      return;
    }
    let cancelled = false;
    let timer: number | null = null;

    const scheduleNext = (delaySec: number) => {
      if (cancelled) return;
      if (timer) window.clearTimeout(timer);
      timer = window.setTimeout(() => {
        void runTick();
      }, delaySec * 1000);
    };

    const runTick = async () => {
      if (cancelled) return;
      if (document.visibilityState === "hidden") {
        setCommentHbState("paused");
        return;
      }
      if (commentHbInFlightRef.current) {
        scheduleNext(baseSec);
        return;
      }
      commentHbInFlightRef.current = true;
      try {
        const params = new URLSearchParams();
        if (selectedAcc) params.set("account_id", selectedAcc);
        if (periodDays && periodDays !== "0") params.set("days", periodDays);
        params.set("mode", "incremental");
        const qs = `?${params.toString()}`;
        const d = await api<Row>(`/ops/comments${qs}`, { cache: "no-store" });
        if (cancelled) return;
        const rows = d.list || [];
        setComments(rows);
        syncCommentTracking(rows, { notifyNew: true });
        if (d.summary_counts) setSummary(d.summary_counts);
        setCommentFromCache(Boolean(d.from_cache));
        if (d.fetched_at) setCommentFetchedAt(String(d.fetched_at));
        if (d.allow_interaction_write !== undefined) setAllowWrite(Boolean(d.allow_interaction_write));
        onUnreadChangeRef.current?.();
        commentFailStreakRef.current = 0;
        setCommentHbState("active");
        scheduleNext(baseSec);
      } catch {
        if (cancelled) return;
        commentFailStreakRef.current += 1;
        setCommentHbState("backoff");
        const nextDelay = Math.min(600, baseSec * Math.pow(2, Math.min(commentFailStreakRef.current, 2)));
        scheduleNext(nextDelay);
      } finally {
        commentHbInFlightRef.current = false;
      }
    };

    const onVisibility = () => {
      if (document.visibilityState === "visible") {
        setCommentHbState(commentFailStreakRef.current > 0 ? "backoff" : "active");
        void runTick();
      } else {
        if (timer) window.clearTimeout(timer);
        setCommentHbState("paused");
      }
    };

    setCommentHbState(document.visibilityState === "hidden" ? "paused" : "active");
    scheduleNext(baseSec);
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      cancelled = true;
      if (timer) window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [commentHeartbeatSec, selectedAcc, periodDays]);

  // Scheme A: Open DM conversation modal heartbeat (15s cache-first, throttled live refresh every 3rd beat)
  useEffect(() => {
    const baseSec = Number(heartbeatSec);
    if (!msgTarget?.account_id || !baseSec || baseSec <= 0) return;
    let cancelled = false;
    let beatCount = 0;
    const pollModal = async () => {
      if (cancelled || document.visibilityState === "hidden" || msgHbInFlightRef.current) return;
      msgHbInFlightRef.current = true;
      beatCount += 1;
      const shouldRefreshLive = beatCount % 3 === 0;
      try {
        const d = await api<Row>(buildSessionMessagesUrl(msgTarget, shouldRefreshLive), { cache: "no-store" });
        if (!cancelled) {
          const nextList = d.list || [];
          const el = dmThreadRef.current;
          const nearBottom = !el || el.scrollHeight - el.scrollTop - el.clientHeight <= 80;
          setMessages((prev) => {
            if (nearBottom && nextList.length > prev.length) {
              pendingScrollToBottomRef.current = true;
            }
            return nextList;
          });
          if (d.fetched_at) setMsgFetchedAt(String(d.fetched_at));
          if (d.relatedPost) mergeSessionRelatedPost(msgTarget, d.relatedPost);
          mergeSessionDirection(msgTarget, d);
        }
      } catch {
        // silent failure during modal heartbeat
      } finally {
        msgHbInFlightRef.current = false;
      }
    };
    const timer = window.setInterval(() => {
      void pollModal();
    }, 15_000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [msgTarget?.sessionId, msgTarget?.account_id, heartbeatSec]);

  const commentCounts = useMemo(() => {
    let unread = 0;
    let unreplied = 0;
    let replied = 0;
    for (const cm of comments) {
      if (cm.replied) replied += 1;
      else unreplied += 1;
      if (isCommentUnread(cm)) unread += 1;
    }
    return { total: comments.length, unread, unreplied, replied };
  }, [comments]);

  const filteredComments = useMemo(() => {
    if (commentStatus === "unread") return comments.filter((cm) => isCommentUnread(cm));
    if (commentStatus === "unreplied") return comments.filter((cm) => !cm.replied);
    if (commentStatus === "replied") return comments.filter((cm) => Boolean(cm.replied));
    return comments;
  }, [comments, commentStatus]);

  const commentPostByPeer = useMemo(() => {
    const map = new Map<string, Row>();
    for (const cm of comments) {
      if (!cm.postTitle && !cm.postUrl) continue;
      const nick = String(cm.nickname || cm.userName || "").trim().toLowerCase();
      const uid = String(cm.userId || cm.commenterUid || cm.fromUserId || "").trim().toLowerCase();
      if (!nick && !uid) continue;
      const info: Row = {
        postId: cm.postId || "",
        postTitle: cm.postTitle || "",
        postExcerpt: cm.postExcerpt || "",
        postUrl: cm.postUrl || "",
        postType: cm.postType || "",
        postMatchSource: "comment",
      };
      for (const peerKey of [uid, nick]) {
        if (!peerKey) continue;
        const k1 = `${cm.account_id || ""}:${peerKey}`;
        if (!map.has(k1)) map.set(k1, info);
        const k2 = `${cm.platform || ""}:${cm.account_nickname || ""}:${peerKey}`;
        if (!map.has(k2)) map.set(k2, info);
      }
    }
    return map;
  }, [comments]);

  const enrichedSessions = useMemo(
    () =>
      sessions.map((s) => {
        const nick = String(s.peerNickname || s.nickname || "").trim().toLowerCase();
        const uid = String(s.peerUid || s.toUserId || "").trim().toLowerCase();
        const matched =
          (uid &&
            (commentPostByPeer.get(`${s.account_id || ""}:${uid}`) ||
              commentPostByPeer.get(`${s.platform || ""}:${s.account_nickname || ""}:${uid}`))) ||
          (nick &&
            (commentPostByPeer.get(`${s.account_id || ""}:${nick}`) ||
              commentPostByPeer.get(`${s.platform || ""}:${s.account_nickname || ""}:${nick}`))) ||
          null;
        if (s.postTitle || s.postUrl) {
          if (
            matched &&
            !s.postExcerpt &&
            matched.postExcerpt &&
            ((s.postId && matched.postId === s.postId) || (s.postTitle && matched.postTitle === s.postTitle))
          ) {
            return { ...s, postExcerpt: matched.postExcerpt };
          }
          return s;
        }
        return matched ? { ...s, ...matched } : s;
      }),
    [sessions, commentPostByPeer],
  );

  const sessionCounts = useMemo(() => {
    let unreadSessions = 0;
    let unreadMessages = 0;
    let unverifiedDirection = 0;
    for (const s of enrichedSessions) {
      const cnt = Number(s.unreadCount || 0);
      if (cnt > 0) {
        unreadSessions += 1;
        unreadMessages += cnt;
      }
      if (s.lastDirectionVerified === false) {
        unverifiedDirection += 1;
      }
    }
    return { total: enrichedSessions.length, unreadSessions, unreadMessages, unverifiedDirection };
  }, [enrichedSessions]);

  // While unread DM direction calibration is running in background, refresh view cache (0 MCP calls!) up to 3 ticks
  useEffect(() => {
    if (sessionCounts.unreadSessions <= 0 || sessionCounts.unverifiedDirection <= 0) return;
    let cancelled = false;
    let attempts = 0;
    const tick = async () => {
      if (cancelled || document.visibilityState === "hidden" || dmHbInFlightRef.current) return;
      attempts += 1;
      dmHbInFlightRef.current = true;
      try {
        const params = new URLSearchParams();
        if (selectedAcc) params.set("account_id", selectedAcc);
        if (periodDays && periodDays !== "0") params.set("days", periodDays);
        params.set("mode", "cache_first");
        const qs = `?${params.toString()}`;
        const d = await api<Row>(`/ops/messages/sessions${qs}`, { cache: "no-store" });
        if (!cancelled) {
          setSessions(d.list || []);
          if (d.fetched_at) setSessionFetchedAt(String(d.fetched_at));
        }
      } catch {
        // silent background calibration refresh
      } finally {
        dmHbInFlightRef.current = false;
      }
    };
    const timer = window.setInterval(() => {
      if (attempts >= 3) {
        window.clearInterval(timer);
        return;
      }
      void tick();
    }, 10_000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [sessionCounts.unreadSessions > 0 && sessionCounts.unverifiedDirection > 0, selectedAcc, periodDays]);

  // Auto-resolve original post copy once when opening a comment/DM reply box that has a post URL but empty excerpt
  useEffect(() => {
    if (!replyTarget) return;
    const pUrl = safeHttpUrl(replyTarget.postUrl);
    const pKey = String(replyTarget.postId || pUrl || "").trim();
    if (!pUrl || !pKey || String(replyTarget.postExcerpt || "").trim()) return;
    if (autoResolvedPostsRef.current.has(pKey)) return;
    autoResolvedPostsRef.current.add(pKey);
    void resolvePostCopy(replyTarget, {
      accountId: String(replyTarget.account_id || ""),
      commentId: String(replyTarget.commentId || ""),
      silent: true,
    });
  }, [replyTarget?.commentId, replyTarget?.postId, replyTarget?.postUrl]);

  useEffect(() => {
    if (!msgTarget) return;
    const rp = msgRelatedPost || (msgTarget.postTitle || msgTarget.postUrl ? msgTarget : null);
    if (!rp) return;
    const pUrl = safeHttpUrl(rp.postUrl);
    const pKey = String(rp.postId || pUrl || "").trim();
    if (!pUrl || !pKey || String(rp.postExcerpt || "").trim()) return;
    if (autoResolvedPostsRef.current.has(pKey)) return;
    autoResolvedPostsRef.current.add(pKey);
    void resolvePostCopy(rp, {
      accountId: String(msgTarget.account_id || ""),
      sessionId: String(msgTarget.sessionId || ""),
      silent: true,
    });
  }, [msgTarget?.sessionId, msgRelatedPost?.postId, msgRelatedPost?.postUrl]);

  // One-shot gentle cache-first refresh after live load so background DM thread post backfill & URL copy conversion surface automatically (0 MCP calls)
  useEffect(() => {
    const missingCount = enrichedSessions.filter((s) => !s.postTitle && !s.postUrl).length;
    const missingCopyCount =
      enrichedSessions.filter((s) => s.postUrl && !s.postExcerpt).length +
      comments.filter((cm) => cm.postUrl && !cm.postExcerpt).length;
    if ((missingCount === 0 && missingCopyCount === 0) || loading) return;
    let cancelled = false;
    const timer = window.setTimeout(async () => {
      if (cancelled || document.visibilityState === "hidden") return;
      const params = new URLSearchParams();
      if (selectedAcc) params.set("account_id", selectedAcc);
      if (periodDays && periodDays !== "0") params.set("days", periodDays);
      params.set("mode", "cache_first");
      const qs = `?${params.toString()}`;
      try {
        const [sRes, cRes] = await Promise.allSettled([
          api<Row>(`/ops/messages/sessions${qs}`, { cache: "no-store" }),
          missingCopyCount > 0 ? api<Row>(`/ops/comments${qs}`, { cache: "no-store" }) : Promise.resolve(null),
        ]);
        if (cancelled) return;
        if (sRes.status === "fulfilled" && Array.isArray(sRes.value?.list) && sRes.value.list.length) {
          setSessions(sRes.value.list);
        }
        if (cRes.status === "fulfilled" && cRes.value && Array.isArray(cRes.value.list) && cRes.value.list.length) {
          setComments(cRes.value.list);
        }
      } catch {
        // silent cache hydration poll
      }
    }, 5_500);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [sessionFetchedAt, commentFetchedAt, selectedAcc, periodDays]);

  const filteredSessions = useMemo(
    () => (unreadOnly ? enrichedSessions.filter((s) => Number(s.unreadCount || 0) > 0) : enrichedSessions),
    [enrichedSessions, unreadOnly],
  );

  async function markCommentRead(cm: Row) {
    if (!cm.commentId || !isCommentUnread(cm)) return;
    const accId = String(cm.account_id || "");
    const cid = String(cm.commentId);
    const optimisticUnread = Math.max(0, commentCounts.unread - 1);
    setComments((prev) =>
      prev.map((item) =>
        String(item.commentId || "") === cid && (!accId || String(item.account_id || "") === accId)
          ? { ...item, isRead: true, isUnread: false }
          : item,
      ),
    );
    onUnreadChangeRef.current?.({ comments: optimisticUnread });
    try {
      const res = await post("/ops/interactions/mark-read", {
        kind: "comment",
        items: [{ account_id: accId, comment_id: cid }],
      });
      onUnreadChangeRef.current?.({
        dm: typeof res?.unread_dm === "number" ? res.unread_dm : undefined,
        comments: typeof res?.unread_comments === "number" ? res.unread_comments : optimisticUnread,
      });
    } catch {
      // ignore transient error; next poll reconciles
    }
  }

  async function markAllInteractionsRead(kind: "comment" | "dm") {
    if (markingReadKind) return;
    setMarkingReadKind(kind);
    try {
      const res = await post("/ops/interactions/mark-read", { kind, mark_all: true });
      if (kind === "comment") {
        setComments((prev) => prev.map((item) => ({ ...item, isRead: true, isUnread: false })));
      } else {
        setSessions((prev) => prev.map((item) => ({ ...item, unreadCount: 0, isUnread: false, isRead: true })));
      }
      onUnreadChangeRef.current?.({
        dm: typeof res?.unread_dm === "number" ? res.unread_dm : (kind === "dm" ? 0 : undefined),
        comments: typeof res?.unread_comments === "number" ? res.unread_comments : (kind === "comment" ? 0 : undefined),
      });
      c.notify(kind === "comment" ? "已将全部未读评论标为已读" : "已将全部未读私信标为已读");
    } catch (err) {
      setNotice(getError(err));
    } finally {
      setMarkingReadKind(null);
    }
  }

  async function openSessionModal(s: Row) {
    if (!s.account_id) return;
    const seq = ++activeSessionSeqRef.current;
    const sessionUnread = Number(s.unreadCount || 0);
    if (sessionUnread > 0) {
      const nextDmUnread = Math.max(0, sessionCounts.unreadMessages - sessionUnread);
      setSessions((prev) =>
        prev.map((item) =>
          item.sessionId === s.sessionId && item.account_id === s.account_id
            ? { ...item, unreadCount: 0, isUnread: false, isRead: true }
            : item,
        ),
      );
      onUnreadChangeRef.current?.({ dm: nextDmUnread });
    }
    pendingScrollToBottomRef.current = true;
    setExpandedPostCopy(false);
    setMsgTarget(s);
    setMsgRelatedPost(s.postTitle || s.postUrl ? s : null);
    setMsgDraft("");
    setMessages([]);
    setMsgLoading(true);
    setMsgRefreshingLive(false);
    let fastLoaded = false;
    try {
      // Stage 1: Instant local cache open (~100-300ms) so users read the conversation immediately
      const fast = await api<Row>(buildSessionMessagesUrl(s, false), { cache: "no-store" });
      if (seq !== activeSessionSeqRef.current) return;
      const fastList = fast.list || [];
      if (fastList.length > 0) {
        fastLoaded = true;
        pendingScrollToBottomRef.current = true;
        setMessages(fastList);
        setMsgFetchedAt(String(fast.fetched_at || ""));
        if (fast.relatedPost) mergeSessionRelatedPost(s, fast.relatedPost);
        mergeSessionDirection(s, fast);
        onUnreadChangeRef.current?.();
        setMsgLoading(false);
      }
    } catch {
      // Proceed to live fetch below
    }
    if (seq !== activeSessionSeqRef.current) return;
    // Stage 2: Background live sync to pull any brand-new platform messages & update session latest preview
    if (fastLoaded) {
      setMsgRefreshingLive(true);
    }
    try {
      const live = await api<Row>(buildSessionMessagesUrl(s, true), { cache: "no-store" });
      if (seq !== activeSessionSeqRef.current) return;
      const liveList = live.list || [];
      const el = dmThreadRef.current;
      const nearBottom = !el || el.scrollHeight - el.scrollTop - el.clientHeight <= 100;
      if (!fastLoaded || nearBottom) {
        pendingScrollToBottomRef.current = true;
      }
      setMessages(liveList);
      setMsgFetchedAt(String(live.fetched_at || ""));
      if (live.relatedPost) mergeSessionRelatedPost(s, live.relatedPost);
      mergeSessionDirection(s, live);
      onUnreadChangeRef.current?.();
    } catch (err) {
      if (seq === activeSessionSeqRef.current && !fastLoaded) {
        setNotice(getError(err));
      }
    } finally {
      if (seq === activeSessionSeqRef.current) {
        setMsgLoading(false);
        setMsgRefreshingLive(false);
      }
    }
  }

  async function refreshSessionMessages() {
    if (!msgTarget?.account_id) return;
    setMsgLoading(true);
    try {
      const d = await api<Row>(buildSessionMessagesUrl(msgTarget, true));
      pendingScrollToBottomRef.current = true;
      setMessages(d.list || []);
      setMsgFetchedAt(String(d.fetched_at || ""));
      if (d.relatedPost) mergeSessionRelatedPost(msgTarget, d.relatedPost);
      mergeSessionDirection(msgTarget, d);
    } catch (err) {
      setNotice(getError(err));
    } finally {
      setMsgLoading(false);
    }
  }

  async function submitCommentReply(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!replyTarget || sendingReply) return;
    setSendingReply(true);
    setReplyActionError("");
    try {
      await c.run(async () => {
        try {
          await post(`/ops/comments/${replyTarget.commentId}/reply`, {
            account_id: replyTarget.account_id,
            content: replyDraft,
          });
          setReplyTarget(null);
          setReplyDraft("");
          load(selectedAcc, periodDays, "cache_first");
        } catch (err) {
          setReplyActionError(getError(err));
          throw err;
        }
      }, "已发送评论回复");
    } finally {
      setSendingReply(false);
    }
  }

  async function submitSessionMessage(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!msgTarget || sendingMsg) return;
    setSendingMsg(true);
    setMsgActionError("");
    try {
      await c.run(async () => {
        try {
          await post(`/ops/messages/sessions/${msgTarget.sessionId}/send`, {
            account_id: msgTarget.account_id,
            text: msgDraft,
          });
          setMsgDraft("");
          const d = await api<Row>(buildSessionMessagesUrl(msgTarget, true));
          pendingScrollToBottomRef.current = true;
          setMessages(d.list || []);
          setMsgFetchedAt(String(d.fetched_at || ""));
          mergeSessionDirection(msgTarget, d);
          onUnreadChangeRef.current?.();
        } catch (err) {
          setMsgActionError(getError(err));
          throw err;
        }
      }, "私信已发送");
    } finally {
      setSendingMsg(false);
    }
  }

  async function handleGenerateAiMessageSuggestion() {
    if (!msgTarget || aiSuggestingMsg) return;
    setAiSuggestingMsg(true);
    setMsgActionError("");
    try {
      await c.run(async () => {
        try {
          const res = await post("/ops/interactions/draft-reply", {
            account_id: msgTarget.account_id,
            session_id: String(msgTarget.sessionId),
          });
          setMsgDraft(String(res.draft || res.reply || res.content || ""));
        } catch (err) {
          setMsgActionError(getError(err));
          throw err;
        }
      }, "已生成 AI 私信回复建议");
    } finally {
      setAiSuggestingMsg(false);
    }
  }

  const periodLabel = periodLabelOf(periodDays);
  const commentPage = usePagination(filteredComments, `${selectedAcc}:${periodDays}:${commentStatus}`);
  const sessionPage = usePagination(filteredSessions, `${selectedAcc}:${periodDays}:${unreadOnly ? "u" : "a"}`);
  const messagePage = usePagination(messages, msgTarget?.sessionId);

  useEffect(() => {
    if (!msgTarget || !messages.length || !pendingScrollToBottomRef.current) return;
    if (messagePage.page < messagePage.pageCount) {
      messagePage.goTo(messagePage.pageCount);
      return;
    }
    pendingScrollToBottomRef.current = false;
    const scrollToEnd = () => {
      const el = dmThreadRef.current;
      if (el) el.scrollTop = el.scrollHeight;
    };
    scrollToEnd();
    const raf = window.requestAnimationFrame(scrollToEnd);
    return () => window.cancelAnimationFrame(raf);
  }, [msgTarget?.sessionId, messages, messagePage.page, messagePage.pageCount]);

  const commentSubtitle = [
    `周期：${periodLabel}`,
    `当前周期 ${commentCounts.total} 条（待回复 ${commentCounts.unreplied} / 已回复 ${commentCounts.replied}）`,
    summary && summary.todayNew !== undefined ? `今日新增 ${summary.todayNew}` : "",
    commentFetchedAt ? `同步于 ${shortClock(commentFetchedAt)}${commentFromCache ? "（视图缓存）" : ""}` : "",
  ]
    .filter(Boolean)
    .join(" · ");

  const sessionSubtitle = [
    `周期：${periodLabel}`,
    sessionCounts.unreadMessages > 0
      ? `未读会话 ${sessionCounts.unreadSessions} 个（共 ${sessionCounts.unreadMessages} 条未读）`
      : "当前周期无未读私信",
    sessionFetchedAt ? `同步于 ${shortClock(sessionFetchedAt)}${sessionFromCache ? "（视图缓存）" : ""}` : "",
  ]
    .filter(Boolean)
    .join(" · ");

  const hbStatusText =
    heartbeatSec === "0"
      ? "心跳已关闭"
      : hbState === "backoff"
        ? "退避重试中"
        : hbState === "paused"
          ? "后台暂停"
          : `心跳中 · ${heartbeatSec}s`;

  const commentHbMinutes = Math.max(1, Math.round(Number(commentHeartbeatSec || 0) / 60));
  const commentHbStatusText =
    commentHeartbeatSec === "0"
      ? "评论心跳已关闭"
      : commentHbState === "backoff"
        ? "评论退避重试中"
        : commentHbState === "paused"
          ? "评论后台暂停"
          : `评论心跳 · ${commentHbMinutes}分钟`;

  const renderReplyPostContextCard = (
    postObj: Row | null,
    opts: { accountId?: string; commentId?: string; sessionId?: string; showMatchHint?: boolean },
  ) => {
    if (!postObj) return null;
    const postUrl = safeHttpUrl(postObj.postUrl);
    const postTitle = String(postObj.postTitle || "").trim();
    const postExcerpt = String(postObj.postExcerpt || "").trim();
    const postType = String(postObj.postType || "").trim();
    const postId = String(postObj.postId || "").trim();
    if (!postTitle && !postExcerpt && !postUrl) return null;
    const matchHint = opts.showMatchHint
      ? POST_MATCH_SOURCE_LABEL[String(postObj.postMatchSource || "")] || ""
      : "";
    const key = postId || postUrl;
    const isResolving = Boolean(key && resolvingPostKey === key);
    const isLongCopy = postExcerpt.length > 120 || postExcerpt.split("\n").length > 3;

    return (
      <div className="ops-reply-post-card" data-testid="reply-post-context">
        <div className="ops-reply-post-head">
          <div className="ops-reply-post-title-row">
            <FileText size={14} className="ops-reply-post-icon" />
            <span className="ops-reply-post-label">关联原帖</span>
            {postType && <span className="ops-post-type-tag">{postType}</span>}
            {postUrl ? (
              <a
                href={postUrl}
                target="_blank"
                rel="noopener noreferrer"
                className="ops-post-link inline"
                title={`在浏览器中打开原帖：${postTitle || postUrl}`}
              >
                <span>{postTitle || "打开原始帖子"}</span>
                <ExternalLink size={12} className="ops-post-ext-icon" />
              </a>
            ) : (
              <span className="ops-reply-post-title-text">{postTitle}</span>
            )}
            {matchHint && <span className="ops-reply-post-source-badge">{matchHint}</span>}
          </div>
          {postUrl && (
            <button
              type="button"
              className="text-button ops-reply-post-resolve-btn"
              disabled={isResolving}
              onClick={() =>
                void resolvePostCopy(postObj, {
                  accountId: opts.accountId,
                  commentId: opts.commentId,
                  sessionId: opts.sessionId,
                  forceRefresh: Boolean(postExcerpt),
                })
              }
              title="从原帖链接转换获取原始标题与正文文案"
            >
              {isResolving ? <Loader2 size={12} className="spin" /> : <RefreshCw size={12} />}
              {isResolving ? "解析文案中…" : postExcerpt ? "刷新文案" : "解析原帖文案"}
            </button>
          )}
        </div>
        {postExcerpt ? (
          <div className={`ops-reply-post-body${!expandedPostCopy && isLongCopy ? " is-clamped" : ""}`}>
            {postExcerpt}
          </div>
        ) : (
          <div className="ops-reply-post-empty">
            {isResolving
              ? "正在转换提取原始帖子文案，请稍候…"
              : postUrl
                ? "暂未拉取到原帖正文文案，可点击右侧「解析原帖文案」尝试转换提取。"
                : "暂无原帖正文文案（平台仅返回标题）。"}
          </div>
        )}
        {postExcerpt && isLongCopy && (
          <button
            type="button"
            className="text-button ops-reply-post-toggle"
            onClick={() => setExpandedPostCopy((v) => !v)}
          >
            {expandedPostCopy ? "收起原帖文案" : "展开原帖全文"}
          </button>
        )}
      </div>
    );
  };

  return (
    <>
      <Notice>
        {notice ||
          (allowWrite
            ? "当前已开启受控互动外发：回复评论与发送私信均须本人点击确认并记入审计日志；评论聚合默认每 5 分钟心跳同步、私信会话默认每 30 秒心跳同步（均可随时关闭）。"
            : "当前处于只读模式（仅浏览评论与私信记录）；评论聚合默认每 5 分钟心跳同步、私信会话默认每 30 秒心跳同步（均可随时关闭）。")}
      </Notice>

      <Card
        title={
          <span className="ops-card-title-with-alert">
            <span>评论聚合 · {filteredComments.length}</span>
            {commentCounts.unread > 0 && (
              <span
                className="ops-unread-alert-pill"
                data-testid="comment-unread-alert-pill"
                title={`当前有 ${commentCounts.unread} 条未读评论，阅读或回复后自动减少`}
              >
                <span className="ops-unread-pulse" aria-hidden="true" />
                未读 {commentCounts.unread > 99 ? "99+" : commentCounts.unread}
              </span>
            )}
          </span>
        }
        subtitle={commentSubtitle}
        action={
          <div className="button-row">
            <button
              type="button"
              className="primary"
              disabled={loading || recentLoading}
              onClick={() => openRecentModal("both")}
              title="指定单个账号，拉取近 7/30/90 天内最多 5/10/50/100 条最近评论或私信"
            >
              <History size={15} />
              获取最近互动
            </button>
            <button disabled={loading} onClick={() => { loadAccounts(); load(selectedAcc, periodDays, "live"); }}>
              <RefreshCw size={15} />
              {loading ? "拉取中…" : "刷新互动"}
            </button>
          </div>
        }
      >
        <div className="ops-filter-bar ops-interactions-controls">
          <span
            className={`dm-hb-status is-${commentHeartbeatSec === "0" ? "paused" : commentHbState}`}
            title="评论聚合默认每 5 分钟自动静默同步，切走标签页自动暂停，可随时关闭"
          >
            <span className="dm-hb-dot" />
            {commentHbStatusText}
          </span>
          <select
            aria-label="评论心跳频率"
            value={commentHeartbeatSec}
            onChange={(e) => updateCommentHeartbeatSec(e.target.value)}
          >
            {COMMENT_HEARTBEAT_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
          <select
            aria-label="获取周期"
            value={periodDays}
            disabled={loading}
            onChange={(e) => setPeriodDays(e.target.value)}
          >
            {PERIOD_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                获取周期：{opt.label}
              </option>
            ))}
          </select>
          <select
            aria-label="选择互动账号"
            value={selectedAcc}
            disabled={loading}
            onChange={(e) => setSelectedAcc(e.target.value)}
          >
            <option value="">
              {accounts.length ? `全部可同步账号（${accounts.length}）` : "暂无可同步账号"}
            </option>
            {accounts.map((a) => {
              const isWxApi =
                a.platform === "GongZhongHao" &&
                (a.source === "user_wechat_settings" ||
                  a.source === "wechat_api" ||
                  String(a.vendor_uid || "").startsWith("wx"));
              const tag = isWxApi
                ? " · 官方API"
                : a.availability_status && a.availability_status !== "ready"
                  ? " · 离线/待登录"
                  : "";
              return (
                <option key={a.id} value={a.id}>
                  {a.platform_name || a.platform} · {a.nickname || "未命名账号"}
                  {tag}
                </option>
              );
            })}
          </select>
          {selectedAcc && (() => {
            const sel = accounts.find((a) => a.id === selectedAcc);
            if (!sel) return null;
            return (
              <AccountNameWithLogin
                accountId={sel.id}
                nickname={sel.nickname}
                platform={sel.platform}
                platformName={sel.platform_name}
                loginStatus={sel.login_status}
                availabilityStatus={sel.availability_status}
                canOperateNode={sel.can_operate_node}
                variant="pill"
                onReloginSuccess={() => {
                  loadAccounts();
                  load(selectedAcc, periodDays, "live");
                }}
              />
            );
          })()}
        </div>
        <div className="ops-filter-bar-row">
          <div className="ops-filter-tabs" role="tablist" aria-label="评论状态筛选">
            <button
              type="button"
              className={`ops-filter-pill ${commentStatus === "all" ? "active" : ""}`}
              onClick={() => setCommentStatus("all")}
            >
              全部 <span>{commentCounts.total}</span>
            </button>
            <button
              type="button"
              className={`ops-filter-pill ${commentStatus === "unread" ? "active" : ""} ${commentCounts.unread > 0 ? "has-unread-alert" : ""}`}
              onClick={() => setCommentStatus("unread")}
            >
              仅看未读{" "}
              <span
                className={commentCounts.unread > 0 ? "ops-unread-pill-count" : undefined}
                data-testid="comment-unread-tab-count"
              >
                {commentCounts.unread > 99 ? "99+" : commentCounts.unread}
              </span>
            </button>
            <button
              type="button"
              className={`ops-filter-pill ${commentStatus === "unreplied" ? "active" : ""}`}
              onClick={() => setCommentStatus("unreplied")}
            >
              待回复 <span>{commentCounts.unreplied}</span>
            </button>
            <button
              type="button"
              className={`ops-filter-pill ${commentStatus === "replied" ? "active" : ""}`}
              onClick={() => setCommentStatus("replied")}
            >
              已回复 <span>{commentCounts.replied}</span>
            </button>
          </div>
          {commentCounts.unread > 0 && (
            <button
              type="button"
              className="text-button"
              disabled={markingReadKind !== null}
              onClick={() => void markAllInteractionsRead("comment")}
            >
              <CheckCheck size={14} />
              {markingReadKind === "comment" ? "标记中…" : "评论全部已读"}
            </button>
          )}
        </div>

        {loading && !comments.length ? (
          <CartoonLoading compact text="正在从本机执行端拉取评论与私信，请稍等…" />
        ) : filteredComments.length ? (
          <div className="table-scroll">
            <table className="ops-interactions-table">
              <thead>
                <tr>
                  <th>平台 / 账号</th>
                  <th className="ops-col-left">原始帖子内容</th>
                  <th className="ops-col-left">评论内容</th>
                  <th>评论者</th>
                  <th>回复状态</th>
                  <th>时间</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {commentPage.items.map((cm, idx) => {
                  const typeTag = MSG_TYPE_LABEL[String(cm.messageType || "")];
                  const unread = isCommentUnread(cm);
                  return (
                    <tr key={cm.commentId || idx} className={unread ? "ops-row-unread" : undefined}>
                      <td>
                        <div className="ops-account-cell">
                          {cm.platform_name && (
                            <span className={`ops-plat-tag ${platformToneClass(cm.platform_name, cm.platform)}`}>
                              {cm.platform_name}
                            </span>
                          )}
                          <AccountNameWithLogin
                            accountId={cm.account_id}
                            nickname={cm.account_nickname}
                            platform={cm.platform}
                            platformName={cm.platform_name}
                            variant="table"
                            emptyText="—"
                            className="ops-account-name"
                            onReloginSuccess={() => {
                              loadAccounts();
                              load(selectedAcc, periodDays, "live");
                            }}
                          />
                        </div>
                      </td>
                      <td className="ops-col-left">{renderOriginalPostCell(cm)}</td>
                      <td className="ops-col-left">
                        <div
                          className={`ops-content-cell${unread ? " is-unread" : ""}`}
                          title={unread ? "点击标为已读" : undefined}
                          onClick={unread ? () => void markCommentRead(cm) : undefined}
                        >
                          <div className="ops-content-main">
                            {unread && (
                              <span className="ops-comment-unread-badge" data-testid="comment-row-unread-badge">
                                <span className="ops-unread-dot" aria-hidden="true" />
                                未读
                              </span>
                            )}
                            {typeTag && <span className="ops-msg-type-tag">{typeTag}</span>}
                            <span>{cm.content || "—"}</span>
                          </div>
                        </div>
                      </td>
                      <td>
                        <div className="ops-peer-cell">
                          <span>{cm.nickname || cm.userName || "—"}</span>
                          {Number(cm.likeCount || 0) > 0 && (
                            <span className="ops-like-chip">赞 {cm.likeCount}</span>
                          )}
                        </div>
                      </td>
                      <td>
                        <span className={`badge ${cm.replied ? "good" : "warn"}`}>
                          {cm.replied ? "已回复" : "待回复"}
                        </span>
                      </td>
                      <td className="ops-time-cell">{cm.createTime || "—"}</td>
                      <td>
                        <div className="button-row">
                          {unread && (
                            <button
                              type="button"
                              className="text-button"
                              onClick={() => void markCommentRead(cm)}
                            >
                              标为已读
                            </button>
                          )}
                          <button
                            className="text-button"
                            disabled={!allowWrite || !cm.account_id}
                            title={!allowWrite ? "只读模式下禁用外发，请先在系统设置启用" : undefined}
                            onClick={() => {
                              if (unread) void markCommentRead(cm);
                              setExpandedPostCopy(false);
                              setReplyDraft("");
                              setReplyTarget(cm);
                            }}
                          >
                            回复
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty
            title="暂无作品评论"
            body={
              periodDays !== "0"
                ? `当前筛选周期（${periodLabel}）暂无符合条件的评论记录，可切换获取周期或按指定账号拉取最近历史评论。`
                : "当前授权账号暂无已同步的评论记录。"
            }
          >
            {accounts.length > 0 && (
              <button type="button" className="primary" onClick={() => openRecentModal("comments")}>
                <History size={15} />
                获取指定账号最近评论
              </button>
            )}
          </Empty>
        )}
        <Pagination label="运营评论" state={commentPage} />
      </Card>

      <Card
        title={
          <span className="ops-card-title-with-alert">
            <span>私信会话 · {filteredSessions.length}</span>
            {sessionCounts.unreadMessages > 0 && (
              <span
                className="ops-unread-alert-pill"
                data-testid="dm-unread-alert-pill"
                title={`当前有 ${sessionCounts.unreadSessions} 个会话共 ${sessionCounts.unreadMessages} 条未读私信`}
              >
                <span className="ops-unread-pulse" aria-hidden="true" />
                未读预警 {sessionCounts.unreadMessages > 99 ? "99+" : sessionCounts.unreadMessages}
              </span>
            )}
          </span>
        }
        subtitle={sessionSubtitle}
        action={
          sessionCounts.unreadMessages > 0 ? (
            <button
              type="button"
              className="text-button"
              disabled={markingReadKind !== null}
              onClick={() => void markAllInteractionsRead("dm")}
            >
              <CheckCheck size={14} />
              {markingReadKind === "dm" ? "标记中…" : "私信全部已读"}
            </button>
          ) : undefined
        }
      >
        <div className="ops-filter-bar ops-interactions-controls">
          <span
            className={`dm-hb-status is-${heartbeatSec === "0" ? "paused" : hbState}`}
            title="私信会话默认每 30 秒静默同步本地缓存，切走标签页自动暂停，异常自动退避，可随时关闭"
          >
            <span className="dm-hb-dot" />
            {hbStatusText}
          </span>
          <select
            aria-label="私信心跳频率"
            value={heartbeatSec}
            onChange={(e) => updateHeartbeatSec(e.target.value)}
          >
            {HEARTBEAT_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
          <div className="ops-filter-tabs" role="tablist" aria-label="私信会话筛选" style={{ marginBottom: 0 }}>
            <button
              type="button"
              className={`ops-filter-pill ${!unreadOnly ? "active" : ""}`}
              onClick={() => setUnreadOnly(false)}
            >
              全部会话 <span>{sessionCounts.total}</span>
            </button>
            <button
              type="button"
              className={`ops-filter-pill ${unreadOnly ? "active" : ""} ${sessionCounts.unreadSessions > 0 ? "has-unread-alert" : ""}`}
              onClick={() => setUnreadOnly(true)}
            >
              仅看未读{" "}
              <span
                className={sessionCounts.unreadSessions > 0 ? "ops-unread-pill-count" : undefined}
                data-testid="dm-unread-tab-count"
              >
                {sessionCounts.unreadSessions > 99 ? "99+" : sessionCounts.unreadSessions}
              </span>
            </button>
          </div>
        </div>
        {loading && !sessions.length ? (
          <CartoonLoading compact text="正在拉取私信会话列表，请稍等…" />
        ) : filteredSessions.length ? (
          <div className="table-scroll">
            <table className="ops-interactions-table">
              <thead>
                <tr>
                  <th>平台 / 账号</th>
                  <th className="ops-col-left">原始帖子内容</th>
                  <th>对方昵称</th>
                  <th className="ops-col-left">最新消息</th>
                  <th>未读</th>
                  <th>最近互动时间</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {sessionPage.items.map((s, idx) => {
                  const unread = Number(s.unreadCount || 0);
                  const typeTag = MSG_TYPE_LABEL[String(s.messageType || "")];
                  return (
                    <tr key={s.sessionId || idx} className={unread > 0 ? "ops-row-unread" : undefined}>
                      <td>
                        <div className="ops-account-cell">
                          {s.platform_name && (
                            <span className={`ops-plat-tag ${platformToneClass(s.platform_name, s.platform)}`}>
                              {s.platform_name}
                            </span>
                          )}
                          <AccountNameWithLogin
                            accountId={s.account_id}
                            nickname={s.account_nickname}
                            platform={s.platform}
                            platformName={s.platform_name}
                            variant="table"
                            emptyText="—"
                            className="ops-account-name"
                            onReloginSuccess={() => {
                              loadAccounts();
                              load(selectedAcc, periodDays, "live");
                            }}
                          />
                        </div>
                      </td>
                      <td className="ops-col-left">{renderOriginalPostCell(s, { showMatchHint: true })}</td>
                      <td>
                        <span className="ops-peer-name">{s.peerNickname || s.nickname || "—"}</span>
                      </td>
                      <td className="ops-col-left">
                        <div className="ops-content-cell">
                          <div className="ops-content-main">
                            {s.lastDirectionVerified === false ? (
                              <span
                                className="ops-dir-tag is-pending"
                                title="正在从对话记录自动校准是我方还是对方发言，稍候自动更新"
                              >
                                待校准
                              </span>
                            ) : s.lastSelfSend === true || s.lastDirection === "out" ? (
                              <span className="ops-dir-tag is-self">我方</span>
                            ) : s.lastSelfSend === false || s.lastDirection === "in" ? (
                              <span className="ops-dir-tag is-peer">对方</span>
                            ) : null}
                            {typeTag && <span className="ops-msg-type-tag">{typeTag}</span>}
                            <span>{s.lastMessage || "—"}</span>
                          </div>
                        </div>
                      </td>
                      <td>
                        {unread > 0 ? (
                          <span
                            className="ops-unread-badge is-alert"
                            data-testid="dm-row-unread-badge"
                            title={`${unread} 条未读私信待处理`}
                          >
                            <span className="ops-unread-dot" aria-hidden="true" />
                            {unread > 99 ? "99+" : unread}
                          </span>
                        ) : (
                          <span className="muted">0</span>
                        )}
                      </td>
                      <td className="ops-time-cell">{s.lastTime || "—"}</td>
                      <td>
                        <div className="button-row">
                          <button
                            className="text-button"
                            disabled={!s.account_id}
                            onClick={() => openSessionModal(s)}
                          >
                            <MessageSquare size={14} />
                            查看消息
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty
            title="暂无私信会话"
            body={
              unreadOnly
                ? `当前周期（${periodLabel}）内没有未读私信会话。`
                : periodDays !== "0"
                  ? `当前筛选周期（${periodLabel}）暂无私信会话，可切换获取周期或按指定账号拉取最近历史私信。`
                  : "当前授权账号暂无私信会话记录。"
            }
          >
            {accounts.length > 0 && (
              <button type="button" className="primary" onClick={() => openRecentModal("messages")}>
                <History size={15} />
                获取指定账号最近私信
              </button>
            )}
          </Empty>
        )}
        <Pagination label="私信会话" state={sessionPage} />
      </Card>

      {recentOpen && (
        <Modal
          title="获取指定账号最近互动"
          onClose={() => {
            if (!recentLoading) setRecentOpen(false);
          }}
        >
          <Notice>
            针对指定账号按需拉取近 7 / 30 / 90 天内最近 5 / 10 / 50 / 100 条评论或私信（来自本机发布端已同步记录，拉取结果将自动回填至当前页面并写入缓存）。
          </Notice>
          <form onSubmit={submitFetchRecent} className="ops-recent-fetch-form">
            <Field label="选择账号">
              <select
                aria-label="最近互动目标账号"
                required
                value={recentAcc}
                disabled={recentLoading}
                onChange={(e) => setRecentAcc(e.target.value)}
              >
                <option value="">请选择一个业务账号</option>
                {accounts.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.platform_name || a.platform} · {a.nickname || "未命名账号"}
                    {a.availability_status && a.availability_status !== "ready" ? " · 离线/待登录" : ""}
                  </option>
                ))}
              </select>
            </Field>

            <Field label="获取内容">
              <div className="ops-filter-tabs" role="radiogroup" aria-label="获取内容类型">
                {RECENT_SCOPE_OPTIONS.map((opt) => (
                  <button
                    key={opt.value}
                    type="button"
                    disabled={recentLoading}
                    className={`ops-filter-pill ${recentScope === opt.value ? "active" : ""}`}
                    onClick={() => setRecentScope(opt.value)}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>
            </Field>

            <Field label="时间范围（天）">
              <div className="ops-filter-tabs" role="radiogroup" aria-label="拉取天数范围">
                {RECENT_DAYS_OPTIONS.map((d) => (
                  <button
                    key={d}
                    type="button"
                    disabled={recentLoading}
                    className={`ops-filter-pill ${recentDays === d ? "active" : ""}`}
                    onClick={() => setRecentDays(d)}
                  >
                    近 {d} 天
                  </button>
                ))}
              </div>
            </Field>

            <Field label="拉取条数上限">
              <div className="ops-filter-tabs" role="radiogroup" aria-label="拉取条数上限">
                {RECENT_LIMIT_OPTIONS.map((n) => (
                  <button
                    key={n}
                    type="button"
                    disabled={recentLoading}
                    className={`ops-filter-pill ${recentLimit === n ? "active" : ""}`}
                    onClick={() => setRecentLimit(n)}
                  >
                    最近 {n} 条
                  </button>
                ))}
              </div>
            </Field>

            {recentScope !== "messages" && (
              <label className="ops-checkbox-inline">
                <input
                  type="checkbox"
                  checked={recentIncludeAuthor}
                  disabled={recentLoading}
                  onChange={(e) => setRecentIncludeAuthor(e.target.checked)}
                />
                <span>包含作者本人发出的评论</span>
              </label>
            )}

            <div className="modal-actions">
              <button type="button" disabled={recentLoading} onClick={() => setRecentOpen(false)}>
                取消
              </button>
              <button type="submit" className="primary" disabled={recentLoading || !recentAcc}>
                {recentLoading ? <Loader2 size={15} className="spin" /> : <History size={15} />}
                {recentLoading ? "拉取中…" : "立即获取"}
              </button>
            </div>
          </form>
        </Modal>
      )}

      {replyTarget && (
        <Modal title="回复评论" onClose={() => { setReplyTarget(null); setReplyActionError(""); setExpandedPostCopy(false); }}>
          {renderReplyPostContextCard(replyTarget, {
            accountId: String(replyTarget.account_id || ""),
            commentId: String(replyTarget.commentId || ""),
            showMatchHint: false,
          })}
          <Notice>
            原评论（{replyTarget.nickname || "用户"} · {replyTarget.createTime || "未知时间"}）：{replyTarget.content}
          </Notice>
          <form onSubmit={submitCommentReply}>
            <Field label="回复正文">
              <textarea
                rows={4}
                required
                value={replyDraft}
                onChange={(e) => setReplyDraft(e.target.value)}
                placeholder="输入回复正文"
              />
            </Field>
            {replyActionError && <p className="error-text" role="alert">{replyActionError}</p>}
            <div className="modal-actions">
              <button className="primary" disabled={!allowWrite || sendingReply}>
                {sendingReply && <Loader2 size={14} className="spin" />}
                {!allowWrite ? "只读模式下禁止发送" : sendingReply ? "发送中…" : "确认发送到平台"}
              </button>
            </div>
          </form>
        </Modal>
      )}

      {msgTarget && (
        <Modal
          title={`私信对话 · ${msgTarget.peerNickname || msgTarget.nickname || "对方"}`}
          onClose={() => {
            activeSessionSeqRef.current += 1;
            setMsgTarget(null);
            setMsgRelatedPost(null);
            setExpandedPostCopy(false);
            setMsgRefreshingLive(false);
            setMsgActionError("");
          }}
        >
          <div className="dm-thread-toolbar">
            <div className="ops-account-cell">
              {msgTarget.platform_name && (
                <span className={`ops-plat-tag ${platformToneClass(msgTarget.platform_name, msgTarget.platform)}`}>
                  {msgTarget.platform_name}
                </span>
              )}
              <AccountNameWithLogin
                accountId={msgTarget.account_id}
                nickname={msgTarget.account_nickname}
                platform={msgTarget.platform}
                platformName={msgTarget.platform_name}
                variant="inline"
                emptyText="当前账号"
                className="ops-account-name"
                onReloginSuccess={() => {
                  loadAccounts();
                  load(selectedAcc, periodDays, "live");
                }}
              />
              <span className="muted">· 共 {messages.length} 条消息</span>
              {msgRefreshingLive && (
                <span className="muted dm-sync-clock" style={{ color: "#2563eb" }}>
                  <Loader2 size={12} className="spin" /> 同步最新消息…
                </span>
              )}
              {heartbeatSec !== "0" && !msgRefreshingLive && (
                <span className="muted dm-sync-clock" title="窗口开启时每 15 秒静默同步">
                  <Radio size={12} /> 自动同步
                </span>
              )}
              {msgFetchedAt && (
                <span className="muted dm-sync-clock">
                  <Clock size={12} /> {shortClock(msgFetchedAt)}
                </span>
              )}
            </div>
            <button type="button" className="text-button" disabled={msgLoading} onClick={refreshSessionMessages}>
              <RefreshCw size={14} className={msgLoading ? "spin" : undefined} />
              {msgLoading ? "刷新中…" : "刷新对话"}
            </button>
          </div>
          <div className="dm-thread" ref={dmThreadRef}>
            {msgLoading && !messages.length ? (
              <CartoonLoading compact text="正在加载私信对话记录…" />
            ) : messages.length ? (
              messagePage.items.map((m, idx) => {
                const isSelf = Boolean(m.isSelf || m.fromSelf || m.direction === "out");
                const typeTag = MSG_TYPE_LABEL[String(m.messageType || "")];
                const defaultName = isSelf
                  ? String(msgTarget.account_nickname || "我")
                  : String(msgTarget.peerNickname || msgTarget.nickname || "对方");
                const rawName = String(m.senderName || "").trim();
                const displayName =
                  rawName && rawName !== "对方" && rawName !== "我" ? rawName : defaultName;
                const showNameText = displayName && displayName !== (isSelf ? "我" : "对方");
                return (
                  <div
                    key={m.id || messagePage.offset + idx}
                    className={`dm-msg ${isSelf ? "is-self" : "is-peer"}`}
                  >
                    <div className="dm-msg-meta">
                      <span className={`dm-dir-badge ${isSelf ? "is-self" : "is-peer"}`}>
                        {isSelf ? "我方" : "对方"}
                      </span>
                      {showNameText && <strong>{displayName}</strong>}
                      {m.createTime && <span>{m.createTime}</span>}
                    </div>
                    <div className="dm-msg-bubble">
                      {typeTag && <span className="ops-msg-type-tag">{typeTag}</span>}
                      <span>{m.text || m.content || "—"}</span>
                    </div>
                  </div>
                );
              })
            ) : (
              <p className="muted dm-empty">暂无消息记录</p>
            )}
          </div>
          <Pagination label="会话消息" state={messagePage} compact />
          {renderReplyPostContextCard(
            msgRelatedPost || (msgTarget.postTitle || msgTarget.postUrl || msgTarget.postExcerpt ? msgTarget : null),
            {
              accountId: String(msgTarget.account_id || ""),
              sessionId: String(msgTarget.sessionId || ""),
              showMatchHint: true,
            },
          )}
          <form onSubmit={submitSessionMessage}>
            <Field label="发送私信回复">
              <textarea
                rows={3}
                required
                disabled={sendingMsg}
                value={msgDraft}
                onChange={(e) => setMsgDraft(e.target.value)}
                placeholder={aiSuggestingMsg ? "AI 正在结合对话上下文生成回复建议，请稍候…" : "输入私信内容"}
              />
            </Field>
            {msgActionError && <p className="error-text" role="alert">{msgActionError}</p>}
            <div className="modal-actions">
              <button
                type="button"
                disabled={aiSuggestingMsg || sendingMsg}
                onClick={() => void handleGenerateAiMessageSuggestion()}
              >
                {aiSuggestingMsg ? <Loader2 size={14} className="spin" /> : <Sparkles size={14} />}
                {aiSuggestingMsg ? "AI 生成中…" : "生成 AI 建议"}
              </button>
              <button className="primary" disabled={!allowWrite || sendingMsg || aiSuggestingMsg}>
                {sendingMsg && <Loader2 size={14} className="spin" />}
                {!allowWrite ? "只读模式下禁止发送" : sendingMsg ? "发送中…" : "确认发送私信"}
              </button>
            </div>
          </form>
        </Modal>
      )}
    </>
  );
}
