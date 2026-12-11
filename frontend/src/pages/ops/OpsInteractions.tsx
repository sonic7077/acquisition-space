import { Pagination, usePagination } from "../../components/Pagination";
import { useEffect, useState, type FormEvent } from "react";
import { RefreshCw, MessageSquare, ThumbsUp, Pin, Sparkles } from "lucide-react";
import { api, post, type Row } from "../../api";
import { Card, Empty, Field, Modal, Notice, getError } from "../../components/ui";
import CartoonLoading from "../../components/CartoonLoading";
import { type Ctx } from "../../context";

export default function OpsInteractions(c: Ctx) {
  const [accounts, setAccounts] = useState<Row[]>([]),
    [selectedAcc, setSelectedAcc] = useState(""),
    [comments, setComments] = useState<Row[]>([]),
    [sessions, setSessions] = useState<Row[]>([]),
    [summary, setSummary] = useState<Row | null>(null),
    [allowWrite, setAllowWrite] = useState(false),
    [notice, setNotice] = useState(""),
    [loading, setLoading] = useState(false),
    [replyTarget, setReplyTarget] = useState<Row | null>(null),
    [replyDraft, setReplyDraft] = useState(""),
    [msgTarget, setMsgTarget] = useState<Row | null>(null),
    [messages, setMessages] = useState<Row[]>([]),
    [msgDraft, setMsgDraft] = useState("");

  const loadAccounts = () => {
    api<Row[]>("/ops/accounts")
      .then((rows) => {
        const operable = (rows || []).filter((a) => a.can_operate_node !== false && (a.account_status || "active") !== "disabled");
        // Deduplicate identical (platform, vendor_uid) copies while preferring ready accounts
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

  const load = (accId = selectedAcc) => {
    const qs = accId ? `?account_id=${encodeURIComponent(accId)}` : "";
    setLoading(true);
    setNotice("");
    const notices: string[] = [];
    Promise.allSettled([
      api<Row>(`/ops/comments${qs}`).then((d) => {
        setComments(d.list || []);
        setAllowWrite(Boolean(d.allow_interaction_write));
        if (d.notice) notices.push(String(d.notice));
      }),
      api<Row>("/ops/comments/summary").then((d) => {
        setSummary(d);
        if (d.notice && !notices.includes(String(d.notice))) notices.push(String(d.notice));
      }),
      api<Row>(`/ops/messages/sessions${qs}`).then((d) => {
        setSessions(d.list || []);
        if (d.allow_interaction_write !== undefined) setAllowWrite(Boolean(d.allow_interaction_write));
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
        if (notices.length) setNotice(notices[0]);
      })
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    loadAccounts();
  }, [c.version]);

  useEffect(() => {
    load(selectedAcc);
  }, [c.version, selectedAcc]);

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
      load();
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
      const d = await api<Row>(`/ops/messages/sessions/${msgTarget.sessionId}/messages?account_id=${encodeURIComponent(msgTarget.account_id)}&refresh=true`);
      setMessages(d.list || []);
    }, "私信已发送");
  }

  const commentPage = usePagination(comments);
  const sessionPage = usePagination(sessions);
  const messagePage = usePagination(messages, msgTarget?.sessionId);
  return (
    <>
      <Notice>
        {notice ||
          (allowWrite
            ? "当前已开启受控互动外发：回复评论、点赞、置顶与发送私信均须本人点击确认并记入审计日志。"
            : "当前处于只读模式（仅浏览评论、私信记录与生成 AI 建议草稿）；外发写入需管理员在「系统设置 → 发布执行器」开启。")}
      </Notice>

      <Card
        title={`评论聚合 · ${comments.length}`}
        subtitle={
          summary && (summary.todayNew !== undefined || summary.unreplied !== undefined || summary.total !== undefined)
            ? [
                summary.todayNew !== undefined ? `今日新增评论 ${summary.todayNew}` : "",
                summary.unreplied !== undefined ? `待回复 ${summary.unreplied}` : "",
                summary.total !== undefined ? `累计 ${summary.total}` : "",
              ]
                .filter(Boolean)
                .join(" · ")
            : undefined
        }
        action={
          <div className="button-row">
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
            <button disabled={loading} onClick={() => { loadAccounts(); load(selectedAcc); }}>
              <RefreshCw size={15} />
              {loading ? "拉取中…" : "刷新互动"}
            </button>
          </div>
        }
      >
        {loading && !comments.length ? (
          <CartoonLoading compact text="正在从本机执行端拉取评论与私信，请稍等…" />
        ) : comments.length ? (
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>所属账号</th>
                  <th>评论内容</th>
                  <th>评论者</th>
                  <th>回复状态</th>
                  <th>时间</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {commentPage.items.map((cm, idx) => (
                  <tr key={cm.commentId || idx}>
                    <td>
                      {cm.platform_name || cm.account_nickname
                        ? `${cm.platform_name || ""}${cm.platform_name && cm.account_nickname ? " · " : ""}${cm.account_nickname || ""}`
                        : "—"}
                    </td>
                    <td>{cm.content || "—"}</td>
                    <td>{cm.nickname || cm.userName || "—"}</td>
                    <td>{cm.replied ? "已回复" : "待处理"}</td>
                    <td>{cm.createTime || "—"}</td>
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
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty title="暂无作品评论" body="当前授权账号在最近周期内暂无已同步的评论记录。" />
        )}
        <Pagination label="运营评论" state={commentPage} />
      </Card>

      <Card title={`私信会话 · ${sessions.length}`}>
        {loading && !sessions.length ? (
          <CartoonLoading compact text="正在拉取私信会话列表，请稍等…" />
        ) : sessions.length ? (
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>所属账号</th>
                  <th>对方昵称</th>
                  <th>最新消息</th>
                  <th>未读数</th>
                  <th>时间</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {sessionPage.items.map((s, idx) => (
                  <tr key={s.sessionId || idx}>
                    <td>
                      {s.platform_name || s.account_nickname
                        ? `${s.platform_name || ""}${s.platform_name && s.account_nickname ? " · " : ""}${s.account_nickname || ""}`
                        : "—"}
                    </td>
                    <td>{s.peerNickname || s.nickname || "—"}</td>
                    <td>{s.lastMessage || "—"}</td>
                    <td>{s.unreadCount ?? 0}</td>
                    <td>{s.lastTime || "—"}</td>
                    <td>
                      <button
                        className="text-button"
                        disabled={!s.account_id}
                        onClick={() =>
                          c.run(async () => {
                            const d = await api<Row>(
                              `/ops/messages/sessions/${s.sessionId}/messages?account_id=${encodeURIComponent(s.account_id)}&refresh=true`,
                            );
                            setMessages(d.list || []);
                            setMsgDraft("");
                            setMsgTarget(s);
                          })
                        }
                      >
                        <MessageSquare size={14} />
                        查看消息
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty title="暂无私信会话" body="当前授权账号暂无私信会话记录。" />
        )}
        <Pagination label="私信会话" state={sessionPage} />
      </Card>

      {replyTarget && (
        <Modal title="回复评论" onClose={() => setReplyTarget(null)}>
          <Notice>原评论：{replyTarget.content}</Notice>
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
        <Modal title={`私信对话 · ${msgTarget.peerNickname || msgTarget.nickname}`} onClose={() => setMsgTarget(null)}>
          <div className="schema-preview">
            {messages.length ? (
              messagePage.items.map((m, idx) => (
                <p key={m.id || messagePage.offset + idx}>
                  <strong>{m.senderName || m.direction || "消息"}：</strong>
                  {m.text || m.content || "—"}
                </p>
              ))
            ) : (
              <p className="muted">暂无消息记录</p>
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