import { useEffect, useMemo, useState } from "react";
import {
  ArrowUpRight,
  CheckCheck,
  ChevronDown,
  ChevronUp,
  RefreshCw,
  Search,
  Sparkles,
  UserCheck,
} from "lucide-react";
import { api, post, type Row } from "../../api";
import { Pagination, usePagination } from "../../components/Pagination";
import CartoonLoading from "../../components/CartoonLoading";
import { Card, Empty, ROLE, fmt, getError } from "../../components/ui";
import type { Ctx } from "../../context";

type CorrectionChange = {
  field: string;
  before: string;
  after: string;
};

export default function OpsCorrections(
  c: Ctx & {
    initialCorrectionId?: string;
    onConsumeInitialCorrection?: () => void;
    onReadChange?: () => void;
  },
) {
  const [data, setData] = useState<Row | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [moduleFilter, setModuleFilter] = useState("");
  const [userFilter, setUserFilter] = useState("");
  const [unreadOnly, setUnreadOnly] = useState(false);
  const [q, setQ] = useState("");
  const [expandedIds, setExpandedIds] = useState<Record<string, boolean>>({});
  const [pulse, setPulse] = useState(0);

  useEffect(() => {
    let active = true;
    setLoading(true);
    const params = new URLSearchParams();
    if (moduleFilter) params.set("module", moduleFilter);
    if (userFilter) params.set("user_id", userFilter);
    if (unreadOnly) params.set("unread_only", "true");
    params.set("limit", "200");
    api<Row>(`/ops/customer-corrections?${params.toString()}`, { cache: "no-store" })
      .then((res) => {
        if (!active) return;
        setData(res);
      })
      .catch((err) => {
        if (active) c.notify(getError(err));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [c.version, pulse, moduleFilter, userFilter, unreadOnly]);

  const rawItems: Row[] = Array.isArray(data?.items) ? data.items : [];
  const filteredItems = useMemo(() => {
    const kw = q.trim().toLowerCase();
    if (!kw) return rawItems;
    return rawItems.filter((item) => {
      const hay = [
        item.user_name,
        item.username,
        item.team_name,
        item.module_label,
        item.skill_name,
        item.target_title,
        item.action_label,
        item.summary,
        ...(Array.isArray(item.changes)
          ? item.changes.map((ch: CorrectionChange) => `${ch.field} ${ch.before} ${ch.after}`)
          : []),
      ]
        .filter(Boolean)
        .join(" ")
        .toLowerCase();
      return hay.includes(kw);
    });
  }, [rawItems, q]);

  const pageState = usePagination(filteredItems, `${moduleFilter}:${userFilter}:${unreadOnly}:${q}`);

  useEffect(() => {
    const targetId = c.initialCorrectionId;
    if (!targetId || !rawItems.length) return;
    const idx = filteredItems.findIndex((it) => it.id === targetId);
    if (idx >= 0) {
      pageState.goTo(Math.floor(idx / pageState.pageSize) + 1);
      setExpandedIds((prev) => ({ ...prev, [targetId]: true }));
      const hit = filteredItems[idx];
      if (hit && !hit.read) {
        void markRead([targetId], true);
      }
      window.setTimeout(() => {
        document.querySelector(`[data-correction-id="${CSS.escape(targetId)}"]`)?.scrollIntoView({
          behavior: "smooth",
          block: "center",
        });
      }, 120);
      c.onConsumeInitialCorrection?.();
    }
  }, [c.initialCorrectionId, rawItems.length]);

  async function markRead(ids: string[], silent = false) {
    if (busy) return;
    setBusy(true);
    try {
      await post("/ops/customer-corrections/read", ids.length ? { ids } : { all: true });
      if (!silent) {
        c.notify(ids.length ? "已标记为已读" : "全部客户纠错记录已标为已读");
      }
      setPulse((n) => n + 1);
      c.onReadChange?.();
    } catch (err) {
      c.notify(getError(err));
    } finally {
      setBusy(false);
    }
  }

  const unreadCount = Number(data?.unread_count || 0);
  const allCount = Number(data?.all_count || 0);
  const modules: Row[] = Array.isArray(data?.modules) ? data.modules : [];
  const users: Row[] = Array.isArray(data?.users) ? data.users : [];
  const skills: Row[] = Array.isArray(data?.skills) ? data.skills : [];

  return (
    <div className="ops-corrections-page">
      <div className="ops-corrections-kpis">
        <div className="ops-corr-kpi">
          <span>累计客户纠错记录</span>
          <strong>{allCount}</strong>
          <small className="muted">自动采集文案与媒体默认 Skill 改造</small>
        </div>
        <div className={`ops-corr-kpi${unreadCount > 0 ? " is-alert" : ""}`}>
          <span>未读纠错提醒</span>
          <strong>{unreadCount}</strong>
          <small className="muted">与右上角管理员消息通知实时同步</small>
        </div>
        <div className="ops-corr-kpi">
          <span>涉及默认 Skill</span>
          <strong>{skills.length}</strong>
          <small className="muted">写手文案、短视频、排版与 AI 封面</small>
        </div>
        <div className="ops-corr-kpi">
          <span>参与改造客户数</span>
          <strong>{users.length}</strong>
          <small className="muted">用于反哺默认 Skill 迭代优化</small>
        </div>
      </div>

      <Card
        title={`客户纠错明细 · ${filteredItems.length}`}
        subtitle="自动记录客户基于当前默认 Skill 生成文案、改编、短视频、图文卡片、公众号排版及 AI 封面后进行的手动修改与参数改造"
        action={
          <div className="button-row">
            {unreadCount > 0 && (
              <button
                type="button"
                className="primary"
                disabled={busy}
                onClick={() => void markRead([])}
              >
                <CheckCheck size={15} />
                全部标为已读（{unreadCount}）
              </button>
            )}
            <button
              type="button"
              className="icon-button"
              aria-label="刷新客户纠错列表"
              disabled={loading}
              onClick={() => setPulse((n) => n + 1)}
            >
              <RefreshCw size={16} className={loading ? "spin" : undefined} />
            </button>
          </div>
        }
      >
        <div className="ops-corr-toolbar" data-no-draft-cache="true">
          <div className="tabs" role="tablist" aria-label="纠错阅读状态筛选">
            <button
              type="button"
              className={!unreadOnly ? "active" : ""}
              onClick={() => setUnreadOnly(false)}
            >
              全部 ({allCount})
            </button>
            <button
              type="button"
              className={unreadOnly ? "active" : ""}
              onClick={() => setUnreadOnly(true)}
            >
              未读 ({unreadCount})
            </button>
          </div>

          <div className="ops-corr-filters">
            <select
              aria-label="按模块筛选"
              value={moduleFilter}
              onChange={(e) => setModuleFilter(e.target.value)}
            >
              <option value="">全部模块</option>
              {modules.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.label}（{m.count}）
                </option>
              ))}
            </select>

            <select
              aria-label="按客户筛选"
              value={userFilter}
              onChange={(e) => setUserFilter(e.target.value)}
            >
              <option value="">全部客户</option>
              {users.map((u) => (
                <option key={u.id} value={u.id}>
                  {u.name}
                  {u.team_name ? ` · ${u.team_name}` : ""}
                </option>
              ))}
            </select>

            <div className="search-box">
              <Search size={15} />
              <input
                aria-label="搜索客户纠错记录"
                placeholder="搜客户、标题、Skill 或修改内容"
                value={q}
                onChange={(e) => setQ(e.target.value)}
              />
            </div>
          </div>
        </div>

        {loading && !data ? (
          <CartoonLoading text="正在加载客户纠错记录，请稍等…" />
        ) : filteredItems.length > 0 ? (
          <>
            <div className="ops-corr-list">
              {pageState.items.map((item) => {
                const changes: CorrectionChange[] = Array.isArray(item.changes) ? item.changes : [];
                const isOpen = Boolean(expandedIds[item.id]);
                const roleLabel = ROLE[item.user_role] || item.user_role || "成员";
                return (
                  <article
                    key={item.id}
                    data-correction-id={item.id}
                    className={`ops-corr-card${item.read ? " is-read" : " is-unread"}`}
                  >
                    <div className="ops-corr-card-head">
                      <div className="ops-corr-meta-left">
                        {!item.read && <span className="ops-corr-unread-dot" title="未读" />}
                        <span className="ops-corr-user-pill">
                          <UserCheck size={13} />
                          <strong>{item.user_name || item.username}</strong>
                          <small>
                            （{roleLabel}
                            {item.team_name ? ` · ${item.team_name}` : ""}）
                          </small>
                        </span>
                        <span className="badge good">{item.module_label || item.module}</span>
                        <span className="ops-corr-skill-pill">
                          <Sparkles size={12} />
                          {item.skill_name || "默认 Skill"}
                        </span>
                        <time className="muted" style={{ fontSize: 12 }}>
                          {fmt(item.updated_at || item.created_at)}
                        </time>
                      </div>

                      <div className="button-row">
                        {!item.read && (
                          <button
                            type="button"
                            className="text-button"
                            disabled={busy}
                            onClick={() => void markRead([item.id])}
                          >
                            标为已读
                          </button>
                        )}
                        {item.target_page && item.target_id && c.can(item.target_page) && (
                          <button
                            type="button"
                            className="text-button"
                            onClick={() => {
                              if (!item.read) void markRead([item.id], true);
                              c.go(item.target_page, item.target_id);
                            }}
                          >
                            查看对应稿件 <ArrowUpRight size={13} />
                          </button>
                        )}
                        {changes.length > 0 && (
                          <button
                            type="button"
                            className="text-button"
                            aria-expanded={isOpen}
                            onClick={() =>
                              setExpandedIds((prev) => ({ ...prev, [item.id]: !prev[item.id] }))
                            }
                          >
                            {isOpen ? (
                              <>
                                收起对照 <ChevronUp size={13} />
                              </>
                            ) : (
                              <>
                                展开修改前后对照（{changes.length}） <ChevronDown size={13} />
                              </>
                            )}
                          </button>
                        )}
                      </div>
                    </div>

                    <div className="ops-corr-card-body">
                      <div className="ops-corr-target-line">
                        <strong>《{item.target_title || "未命名内容"}》</strong>
                        <span className="ops-corr-action-tag">{item.action_label}</span>
                      </div>
                      <p className="ops-corr-summary">{item.summary}</p>
                    </div>

                    {isOpen && changes.length > 0 && (
                      <div className="ops-corr-diff-list">
                        {changes.map((ch, idx) => (
                          <div key={`${ch.field}-${idx}`} className="ops-corr-diff-item">
                            <div className="ops-corr-diff-field">{ch.field}</div>
                            <div className="ops-corr-diff-cols">
                              <div className="ops-corr-diff-box is-before">
                                <span>改造前（默认 Skill 输出）</span>
                                <pre>{ch.before || "（空）"}</pre>
                              </div>
                              <div className="ops-corr-diff-box is-after">
                                <span>改造后（客户修改内容）</span>
                                <pre>{ch.after || "（空）"}</pre>
                              </div>
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                  </article>
                );
              })}
            </div>
            <Pagination label="客户纠错记录" state={pageState} />
          </>
        ) : (
          <Empty
            title={allCount > 0 ? "当前筛选条件下暂无纠错记录" : "暂无客户纠错记录"}
            body="当客户对默认写手文案、短视频参数、排版卡片或 AI 封面生成结果进行手动修改或定制改造时，系统将自动在此记录并通过右上角消息通知提醒管理员。"
          />
        )}
      </Card>
    </div>
  );
}
