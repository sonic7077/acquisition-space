import { Pagination, usePagination } from "../../components/Pagination";
import { useEffect, useMemo, useState, type FormEvent } from "react";
import { RefreshCw, MessageSquare, ThumbsUp, Pin, Sparkles, Clock } from "lucide-react";
import { api, post, type Row } from "../../api";
import { Card, Empty, Field, Modal, Notice, getError } from "../../components/ui";
import CartoonLoading from "../../components/CartoonLoading";
import { type Ctx } from "../../context";

const PERIOD_OPTIONS: Array<{ value: string; label: string }> = [
  { value: "1", label: "今日" },
  { value: "7", label: "近 7 天" },
  { value: "30", label: "近 30 天" },
  { value: "90", label: "近 90 天" },
  { value: "0", label: "全部周期" },
];

const MSG_TYPE_LABEL: Record<string, string> = {
  image: "图片",
  note: "笔记",
  video: "视频",
  audio: "语音",
  card: "卡片",
  emoji: "表情",
};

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

export default function OpsInteractions(c: Ctx) {
  const [accounts, setAccounts] = useState<Row[]>([]),
    [selectedAcc, setSelectedAcc] = useState(""),
    [periodDays, setPeriodDays] = useState("30"),
    [commentStatus, setCommentStatus] = useState<"all" | "unreplied" | "replied">("all"),
    [unreadOnly, setUnreadOnly] = useState(false),
    [comments, setComments] = useState<Row[]>([]),
    [sessions, setSessions] = useState<Row[]>([]),
    [summary, setSummary] = useState<Row | null>(null),
    [fetchedAt, setFetchedAt] = useState(""),
    [allowWrite, setAllowWrite] = useState(false),
    [notice, setNotice] = useState(""),
    [loading, setLoading] = useState(false),
    [replyTarget, setReplyTarget] = useState<Row | null>(null),
    [replyDraft, setReplyDraft] = useState(""),
    [msgTarget, setMsgTarget] = useState<Row | null>(null),
    [messages, setMessages] = useState<Row[]>([]),
    [msgFetchedAt, setMsgFetchedAt] = useState(""),
    [msgLoading, setMsgLoading] = useState(false),
    [msgDraft, setMsgDraft] = useState("");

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

  const load = (accId = selectedAcc, days = periodDays) => {
    const params = new URLSearchParams();
    if (accId) params.set("account_id", accId);
    if (days && days !== "0") params.set("days", days);
    const qs = params.toString() ? `?${params.toString()}` : "";
    setLoading(true);
    setNotice("");
    const notices: string[] = [];
    let latestFetch = "";
    Promise.allSettled([
      api<Row>(`/ops/comments${qs}`).then((d) => {
        setComments(d.list || []);
        setAllowWrite(Boolean(d.allow_interaction_write));
        if (d.fetched_at) latestFetch = String(d.fetched_at);
        if (d.notice) notices.push(String(d.notice));
      }),
      api<Row>("/ops/comments/summary").then((d) => {
        setSummary(d);
        if (d.notice && !notices.includes(String(d.notice))) notices.push(String(d.notice));
      }),
      api<Row>(`/ops/messages/sessions${qs}`).then((d) => {
        setSessions(d.list || []);
        if (d.allow_interaction_write !== undefined) setAllowWrite(Boolean(d.allow_interaction_write));
        if (d.fetched_at) latestFetch = String(d.fetched_at);
        if (d.notice && !notices.includes(String(d.notice))) notices.push(String(d.notice));
      }),
    ])
      .then((results) => {
        for (const r of results) {
          if (r.status === "rejected") {
            const msg = getError(r.reason);
            if (msg && !notices.includes(msg)) notices.push(msg);
          }
        }
        if (latestFetch) setFetchedAt(latestFetch);
        if (notices.length) setNotice(notices[0]);
      })
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    loadAccounts();
  }, [c.version]);

  useEffect(() => {
    load(selectedAcc, periodDays);
  }, [c.version, selectedAcc, periodDays]);

  const commentCounts = useMemo(() => {
    let unreplied = 0;
    let replied = 0;
    for (const cm of comments) {
      if (cm.replied) replied += 1;
      else unreplied += 1;
    }
    return { total: comments.length, unreplied, replied };
  }, [comments]);

  const filteredComments = useMemo(() => {
    if (commentStatus === "unreplied") return comments.filter((cm) => !cm.replied);
    if (commentStatus === "replied") return comments.filter((cm) => Boolean(cm.replied));
    return comments;
  }, [comments, commentStatus]);

  const sessionCounts = useMemo(() => {
    let unreadSessions = 0;
    let unreadMessages = 0;
    for (const s of sessions) {
      const cnt = Number(s.unreadCount || 0);
      if (cnt > 0) {
        unreadSessions += 1;
        unreadMessages += cnt;
      }
    }
    return { total: sessions.length, unreadSessions, unreadMessages };
  }, [sessions]);

  const filteredSessions = useMemo(
    () => (unreadOnly ? sessions.filter((s) => Number(s.unreadCount || 0) > 0) : sessions),
    [sessions, unreadOnly],
  );

  async function openSessionModal(s: Row, opts?: { withAiDraft?: boolean }) {
    if (!s.account_id) return;
    setMsgTarget(s);
    setMsgDraft("");
    setMessages([]);
    setMsgLoading(true);
    try {
      const d = await api<Row>(
        `/ops/messages/sessions/${s.sessionId}/messages?account_id=${encodeURIComponent(s.account_id)}&refresh=true`,
      );
      setMessages(d.list || []);
      setMsgFetchedAt(String(d.fetched_at || ""));
      if (opts?.withAiDraft) {
        const res = await post("/ops/interactions/draft-reply", {
          account_id: s.account_id,
          session_id: String(s.sessionId),
        });
        setMsgDraft(String(res.draft || res.reply || res.content || ""));
        c.notify("已生成 AI 私信回复建议");
      }
    } catch (err) {
      setNotice(getError(err));
    } finally {
      setMsgLoading(false);
    }
  }

  async function refreshSessionMessages() {
    if (!msgTarget?.account_id) return;
    setMsgLoading(true);
    try {
      const d = await api<Row>(
        `/ops/messages/sessions/${msgTarget.sessionId}/messages?account_id=${encodeURIComponent(msgTarget.account_id)}&refresh=true`,
      );
      setMessages(d.list || []);
      setMsgFetchedAt(String(d.fetched_at || ""));
    } catch (err) {
      setNotice(getError(err));
    } finally {
      setMsgLoading(false);
    }
  }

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
      load(selectedAcc, periodDays);
    }, "已发送评论回复");
  }

  async function submitSessionMessage(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!msgTarget) return;
    await c.run(async () => {
      await post(`/ops/messages/sessions/${msgTarget.sessionId}/send`, {
        account_id: msgTarget.account_id,
        text: msgDraft,
      });
      setMsgDraft("");
      const d = await api<Row>(
        `/ops/messages/sessions/${msgTarget.sessionId}/messages?account_id=${encodeURIComponent(msgTarget.account_id)}&refresh=true`,
      );
      setMessages(d.list || []);
      setMsgFetchedAt(String(d.fetched_at || ""));
    }, "私信已发送");
  }

  const periodLabel = periodLabelOf(periodDays);
  const commentPage = usePagination(filteredComments, `${selectedAcc}:${periodDays}:${commentStatus}`);
  const sessionPage = usePagination(filteredSessions, `${selectedAcc}:${periodDays}:${unreadOnly ? "u" : "a"}`);
  const messagePage = usePagination(messages, msgTarget?.sessionId);

  const commentSubtitle = [
    `周期：${periodLabel}`,
    `当前周期 ${commentCounts.total} 条（待回复 ${commentCounts.unreplied} / 已回复 ${commentCounts.replied}）`,
    summary && summary.todayNew !== undefined ? `今日新增 ${summary.todayNew}` : "",
    fetchedAt ? `同步于 ${shortClock(fetchedAt)}` : "",
  ]
    .filter(Boolean)
    .join(" · ");

  const sessionSubtitle = [
    `周期：${periodLabel}`,
    sessionCounts.unreadMessages > 0
      ? `未读会话 ${sessionCounts.unreadSessions} 个（共 ${sessionCounts.unreadMessages} 条未读）`
      : "当前周期无未读私信",
    fetchedAt ? `同步于 ${shortClock(fetchedAt)}` : "",
  ]
    .filter(Boolean)
    .join(" · ");

  return (
    <>
      <Notice>
        {notice ||
          (allowWrite
            ? "当前已开启受控互动外发：回复评论、点赞、置顶与发送私信均须本人点击确认并记入审计日志。"
            : "当前处于只读模式（仅浏览评论、私信记录与生成 AI 建议草稿）；外发写入需管理员在「系统设置 → 发布执行器」开启。")}
      </Notice>

      <Card
        title={`评论聚合 · ${filteredComments.length}`}
        subtitle={commentSubtitle}
        action={
          <div className="button-row ops-interactions-controls">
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
            <button disabled={loading} onClick={() => { loadAccounts(); load(selectedAcc, periodDays); }}>
              <RefreshCw size={15} />
              {loading ? "拉取中…" : "刷新互动"}
            </button>
          </div>
        }
      >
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

        {loading && !comments.length ? (
          <CartoonLoading compact text="正在从本机执行端拉取评论与私信，请稍等…" />
        ) : filteredComments.length ? (
          <div className="table-scroll">
            <table className="ops-interactions-table">
              <thead>
                <tr>
                  <th>平台 / 账号</th>
                  <th>评论内容与来源作品</th>
                  <th>评论者</th>
                  <th>回复状态</th>
                  <th>时间</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {commentPage.items.map((cm, idx) => {
                  const typeTag = MSG_TYPE_LABEL[String(cm.messageType || "")];
                  return (
                    <tr key={cm.commentId || idx}>
                      <td>
                        <div className="ops-account-cell">
                          {cm.platform_name && (
                            <span className={`ops-plat-tag ${platformToneClass(cm.platform_name, cm.platform)}`}>
                              {cm.platform_name}
                            </span>
                          )}
                          <span className="ops-account-name">{cm.account_nickname || "—"}</span>
                        </div>
                      </td>
                      <td>
                        <div className="ops-content-cell">
                          <div className="ops-content-main">
                            {typeTag && <span className="ops-msg-type-tag">{typeTag}</span>}
                            <span>{cm.content || "—"}</span>
                          </div>
                          {cm.postTitle && <div className="ops-content-sub">作品：{cm.postTitle}</div>}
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
                          <button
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
                            className="text-button"
                            disabled={!allowWrite || !cm.account_id}
                            title={!allowWrite ? "只读模式下禁用外发，请先在系统设置启用" : undefined}
                            onClick={() => {
                              setReplyDraft("");
                              setReplyTarget(cm);
                            }}
                          >
                            回复
                          </button>
                          <button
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
                ? `当前筛选周期（${periodLabel}）暂无符合条件的评论记录，可切换获取周期查看更早记录。`
                : "当前授权账号暂无已同步的评论记录。"
            }
          />
        )}
        <Pagination label="运营评论" state={commentPage} />
      </Card>

      <Card
        title={`私信会话 · ${filteredSessions.length}`}
        subtitle={sessionSubtitle}
        action={
          <div className="ops-filter-tabs" role="tablist" aria-label="私信会话筛选">
            <button
              type="button"
              className={`ops-filter-pill ${!unreadOnly ? "active" : ""}`}
              onClick={() => setUnreadOnly(false)}
            >
              全部会话 <span>{sessionCounts.total}</span>
            </button>
            <button
              type="button"
              className={`ops-filter-pill ${unreadOnly ? "active" : ""}`}
              onClick={() => setUnreadOnly(true)}
            >
              仅看未读 <span>{sessionCounts.unreadSessions}</span>
            </button>
          </div>
        }
      >
        {loading && !sessions.length ? (
          <CartoonLoading compact text="正在拉取私信会话列表，请稍等…" />
        ) : filteredSessions.length ? (
          <div className="table-scroll">
            <table className="ops-interactions-table">
              <thead>
                <tr>
                  <th>平台 / 账号</th>
                  <th>对方昵称</th>
                  <th>最新消息</th>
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
                          <span className="ops-account-name">{s.account_nickname || "—"}</span>
                        </div>
                      </td>
                      <td>
                        <span className="ops-peer-name">{s.peerNickname || s.nickname || "—"}</span>
                      </td>
                      <td>
                        <div className="ops-content-main">
                          {typeTag && <span className="ops-msg-type-tag">{typeTag}</span>}
                          <span>{s.lastMessage || "—"}</span>
                        </div>
                      </td>
                      <td>
                        {unread > 0 ? (
                          <span className="ops-unread-badge">{unread}</span>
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
                          <button
                            className="text-button"
                            disabled={!s.account_id}
                            onClick={() => openSessionModal(s, { withAiDraft: true })}
                          >
                            <Sparkles size={14} />
                            AI 草稿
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
                  ? `当前筛选周期（${periodLabel}）暂无私信会话，可切换获取周期查看更早对话。`
                  : "当前授权账号暂无私信会话记录。"
            }
          />
        )}
        <Pagination label="私信会话" state={sessionPage} />
      </Card>

      {replyTarget && (
        <Modal title="回复评论" onClose={() => setReplyTarget(null)}>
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

      {msgTarget && (
        <Modal
          title={`私信对话 · ${msgTarget.peerNickname || msgTarget.nickname || "对方"}`}
          onClose={() => setMsgTarget(null)}
        >
          <div className="dm-thread-toolbar">
            <div className="ops-account-cell">
              {msgTarget.platform_name && (
                <span className={`ops-plat-tag ${platformToneClass(msgTarget.platform_name, msgTarget.platform)}`}>
                  {msgTarget.platform_name}
                </span>
              )}
              <span className="ops-account-name">{msgTarget.account_nickname || "当前账号"}</span>
              <span className="muted">· 共 {messages.length} 条消息</span>
              {msgFetchedAt && (
                <span className="muted dm-sync-clock">
                  <Clock size={12} /> {shortClock(msgFetchedAt)}
                </span>
              )}
            </div>
            <button type="button" className="text-button" disabled={msgLoading} onClick={refreshSessionMessages}>
              <RefreshCw size={14} />
              {msgLoading ? "刷新中…" : "刷新对话"}
            </button>
          </div>
          <div className="dm-thread">
            {msgLoading && !messages.length ? (
              <CartoonLoading compact text="正在加载私信对话记录…" />
            ) : messages.length ? (
              messagePage.items.map((m, idx) => {
                const isSelf = Boolean(m.isSelf || m.direction === "out");
                const typeTag = MSG_TYPE_LABEL[String(m.messageType || "")];
                return (
                  <div
                    key={m.id || messagePage.offset + idx}
                    className={`dm-msg ${isSelf ? "is-self" : "is-peer"}`}
                  >
                    <div className="dm-msg-meta">
                      <strong>{m.senderName || (isSelf ? "我" : "对方")}</strong>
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
          <form onSubmit={submitSessionMessage}>
            <Field label="发送私信回复">
              <textarea
                rows={3}
                required
                value={msgDraft}
                onChange={(e) => setMsgDraft(e.target.value)}
                placeholder="输入私信内容"
              />
            </Field>
            <div className="modal-actions">
              <button
                type="button"
                onClick={() =>
                  c.run(async () => {
                    const res = await post("/ops/interactions/draft-reply", {
                      account_id: msgTarget.account_id,
                      session_id: String(msgTarget.sessionId),
                    });
                    setMsgDraft(String(res.draft || res.reply || res.content || ""));
                  }, "已生成 AI 私信回复建议")
                }
              >
                <Sparkles size={14} />
                生成 AI 建议
              </button>
              <button className="primary" disabled={!allowWrite}>
                {allowWrite ? "确认发送私信" : "只读模式下禁止发送"}
              </button>
            </div>
          </form>
        </Modal>
      )}
    </>
  );
}
