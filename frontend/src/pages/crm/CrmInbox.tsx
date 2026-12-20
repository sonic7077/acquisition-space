import { useEffect, useState } from "react";
import { CheckCircle2, XCircle, BookOpen, Sparkles, CheckCheck, ChevronDown, ChevronUp } from "lucide-react";
import { api, post, type Row } from "../../api";
import { Badge, Card, Empty, Notice, fmt, getError } from "../../components/ui";
import CartoonLoading from "../../components/CartoonLoading";
import type { Ctx } from "../../context";

const SOURCES = ["抖音", "小红书", "视频号", "公众号", "转介绍", "缘故", "老客复购", "微信私域", "其他"];
const LEVELS = ["A-高意向", "B-持续跟进", "C-潜在培育", "D-已成交老客", "E-暂缓"];

export default function CrmInbox(c: Ctx) {
  const [statusFilter, setStatusFilter] = useState("pending");
  const [items, setItems] = useState<Row[]>([]);
  const [loading, setLoading] = useState(true);
  const [edits, setEdits] = useState<Record<string, Row>>({});
  const [expandedIds, setExpandedIds] = useState<Record<string, boolean>>({});
  const [busyId, setBusyId] = useState<string>("");

  function load() {
    setLoading(true);
    api<Row[]>(`/crm/review-queue?status=${encodeURIComponent(statusFilter)}`)
      .then((list) => setItems(Array.isArray(list) ? list : []))
      .catch((e) => c.notify(getError(e)))
      .finally(() => setLoading(false));
  }

  useEffect(() => {
    load();
  }, [statusFilter, c.version]);

  function draftOf(item: Row) {
    return (
      edits[item.id] || {
        ai_summary: item.ai_summary || "",
        source: item.source_guess || "微信私域",
        follow_level: item.suggested_follow_level || "B-持续跟进",
        next_follow_up_at: item.suggested_next_follow_up || "",
        customer_needs: item.customer_needs || "",
        health_mentions: item.health_mentions || "",
      }
    );
  }

  function updateDraft(id: string, item: Row, patchObj: Row) {
    setEdits((prev) => ({ ...prev, [id]: { ...draftOf(item), ...patchObj } }));
  }

  async function approveOne(item: Row) {
    setBusyId(item.id);
    try {
      const payload = draftOf(item);
      await c.run(() => post(`/crm/review-queue/${encodeURIComponent(item.id)}/approve`, payload), `已采纳「${item.wechat_name}」并同步更新客户档案与知识库`);
      load();
    } finally {
      setBusyId("");
    }
  }

  async function rejectOne(item: Row) {
    setBusyId(item.id);
    try {
      await c.run(() => post(`/crm/review-queue/${encodeURIComponent(item.id)}/reject`, {}), `已忽略「${item.wechat_name}」此条归纳`);
      load();
    } finally {
      setBusyId("");
    }
  }

  async function batchApproveAll() {
    const pendingIds = items.filter((i) => i.status === "pending").map((i) => i.id);
    if (!pendingIds.length) return;
    setBusyId("batch");
    try {
      const res = await c.run(
        () => post("/crm/review-queue/batch-approve", { ids: pendingIds }),
        `已批量采纳 ${pendingIds.length} 条 AI 沟通归纳并更新客户档案`,
      );
      if (res) load();
    } finally {
      setBusyId("");
    }
  }

  return (
    <>
      <Card
        title="AI 微信沟通检阅审批队列"
        subtitle="WorkBuddy / 微信聊天记录自动完成「筛选 → 归档 7-客户档案 → AI 归纳」，顾问只需检阅审批即可更新 CRM"
        action={
          <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
            {[
              ["pending", "待检阅"],
              ["approved", "已采纳"],
              ["rejected", "已忽略"],
              ["all", "全部"],
            ].map(([val, label]) => (
              <button
                key={val}
                className={statusFilter === val ? "primary" : ""}
                onClick={() => setStatusFilter(val)}
              >
                {label}
              </button>
            ))}
            {statusFilter === "pending" && items.length > 0 && (
              <button onClick={() => void batchApproveAll()} disabled={busyId === "batch"}>
                <CheckCheck size={14} /> 全部一键采纳（{items.length}）
              </button>
            )}
          </div>
        }
      >
        <Notice>
          每条微信聊天在进入检阅队列前，均已按微信名称自动归档至共享知识库 <strong>7-客户档案 / &lt;微信名称&gt;</strong>；
          点击「采纳并更新客户档案」后，将自动创建或关联 CRM 客户、写入跟进记录并将知识库归纳文档标记为「已核验」。
        </Notice>

        {loading ? (
          <CartoonLoading compact text="正在加载 AI 检阅队列…" />
        ) : !items.length ? (
          <Empty
            title={statusFilter === "pending" ? "当前没有待检阅的微信 AI 归纳" : "该分类下暂无记录"}
            body="前往「微信与 WorkBuddy 同步」同步本地聊天记录后，业务相关会话的 AI 归纳会自动出现在这里。"
          />
        ) : (
          <div className="crm-review-list">
            {items.map((item) => {
              const d = draftOf(item);
              const expanded = Boolean(expandedIds[item.id]);
              const isPending = item.status === "pending";
              return (
                <div className="crm-review-card" key={item.id}>
                  <div className="crm-review-head">
                    <div>
                      <div className="crm-row-title">
                        <strong style={{ fontSize: 15 }}>{item.wechat_name}</strong>
                        {item.wechat_remark && <span className="crm-chip neutral">备注：{item.wechat_remark}</span>}
                        <span className="crm-chip teal">
                          <Sparkles size={11} /> {item.ai_mode === "llm" ? "大模型归纳" : "规则引擎归纳"}
                        </span>
                        <Badge value={item.status === "pending" ? "待检阅" : item.status === "approved" ? "已采纳" : "已忽略"} />
                      </div>
                      <p className="crm-row-sub">
                        时间范围：{item.chat_date_range}（{item.message_count} 条消息） · 知识库目录：
                        <code>{item.kb_category_path}</code> · 筛选理由：{item.relevance_reason || "业务相关"} · 同步于{" "}
                        {fmt(item.created_at)}
                      </p>
                    </div>
                    <div style={{ display: "flex", gap: 8 }}>
                      {item.kb_category_id && c.can("knowledge") && (
                        <button onClick={() => c.go("knowledge", item.kb_category_id)}>
                          <BookOpen size={14} /> 看知识库目录
                        </button>
                      )}
                      {item.matched_customer_id && c.can("crm-customers") && (
                        <button onClick={() => c.go("crm-customers", item.matched_customer_id)}>
                          查看客户档案
                        </button>
                      )}
                    </div>
                  </div>

                  {isPending ? (
                    <div className="crm-review-form">
                      <div className="crm-form-row-3">
                        <label className="crm-inline-field">
                          <span>客户来源</span>
                          <select
                            value={d.source}
                            onChange={(e) => updateDraft(item.id, item, { source: e.target.value })}
                          >
                            {SOURCES.map((s) => (
                              <option key={s} value={s}>
                                {s}
                              </option>
                            ))}
                          </select>
                        </label>
                        <label className="crm-inline-field">
                          <span>建议跟进等级</span>
                          <select
                            value={d.follow_level}
                            onChange={(e) => updateDraft(item.id, item, { follow_level: e.target.value })}
                          >
                            {LEVELS.map((l) => (
                              <option key={l} value={l}>
                                {l}
                              </option>
                            ))}
                          </select>
                        </label>
                        <label className="crm-inline-field">
                          <span>下次跟进日期</span>
                          <input
                            type="date"
                            value={d.next_follow_up_at}
                            onChange={(e) => updateDraft(item.id, item, { next_follow_up_at: e.target.value })}
                          />
                        </label>
                      </div>
                      <label className="crm-inline-field">
                        <span>结论性跟进摘要（将写入客户跟进时间轴）</span>
                        <textarea
                          rows={2}
                          value={d.ai_summary}
                          onChange={(e) => updateDraft(item.id, item, { ai_summary: e.target.value })}
                        />
                      </label>
                      <div className="crm-form-row-2">
                        <label className="crm-inline-field">
                          <span>核心需求与预算</span>
                          <input
                            value={d.customer_needs}
                            onChange={(e) => updateDraft(item.id, item, { customer_needs: e.target.value })}
                          />
                        </label>
                        <label className="crm-inline-field">
                          <span>体况 / 健康告知线索</span>
                          <input
                            value={d.health_mentions}
                            onChange={(e) => updateDraft(item.id, item, { health_mentions: e.target.value })}
                            placeholder="如：甲状腺结节3级、高血压"
                          />
                        </label>
                      </div>
                    </div>
                  ) : (
                    <div className="crm-review-readonly">
                      <p>
                        <strong>跟进摘要：</strong>
                        {item.ai_summary}
                      </p>
                      {item.customer_needs && (
                        <p>
                          <strong>需求要点：</strong>
                          {item.customer_needs}
                        </p>
                      )}
                      {item.health_mentions && (
                        <p>
                          <strong>体况线索：</strong>
                          <span className="crm-chip warn">{item.health_mentions}</span>
                        </p>
                      )}
                    </div>
                  )}

                  <div className="crm-review-foot">
                    <button
                      className="text-button"
                      onClick={() => setExpandedIds((p) => ({ ...p, [item.id]: !expanded }))}
                    >
                      {expanded ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
                      {expanded ? "收起微信聊天原文节选" : "查看微信聊天原文节选"}
                    </button>
                    {isPending && (
                      <div style={{ display: "flex", gap: 8 }}>
                        <button onClick={() => void rejectOne(item)} disabled={busyId === item.id}>
                          <XCircle size={14} /> 忽略
                        </button>
                        <button
                          className="primary"
                          onClick={() => void approveOne(item)}
                          disabled={busyId === item.id}
                        >
                          <CheckCircle2 size={14} /> 采纳并更新客户档案
                        </button>
                      </div>
                    )}
                  </div>

                  {expanded && <pre className="crm-code-pre">{item.raw_excerpt || "（无原文节选）"}</pre>}
                </div>
              );
            })}
          </div>
        )}
      </Card>
    </>
  );
}
