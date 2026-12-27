import { Pagination, usePagination, PaginatedList } from "../components/Pagination";
import DeleteRecordButton from "../components/DeleteRecordButton";
import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { Search, Plus, Sparkles, ArrowDownToLine, Trash2, ArrowUpRight, FileText, Eye } from "lucide-react";
import { api, post, patch, type Row } from "../api";
import { Badge, Empty, Card, Modal, Field, Notice, fmt, getError } from "../components/ui";
import CartoonLoading from "../components/CartoonLoading";
import FormatCategoryIcon from "../components/FormatCategoryIcon";
import { type Ctx, useRows, useRowsState } from "../context";
import RewriteDialog from "./RewriteDialog";
import { LiveReviewChecks, ReviewChecks, type CleanedFields, type ReviewCheck } from "./ReviewChecks";
import RuleWarningConfirmModal, { collectDraftRuleWarnings, type UnifiedWarningItem } from "../components/RuleWarningConfirmModal";
import { materialJumpTarget, platformBadgeClass, sourcePlatform } from "./materialHelpers";

const PUBLISH_COPY_LIMIT = 500;

function draftSkillToneClass(skill?: string): string {
  const s = String(skill || "").toLowerCase();
  if (s === "viral-rewrite-writer") return "is-viral-video";
  if (s === "original-video-writer") return "is-original-video";
  if (s === "gzh-writer") return "is-wechat";
  if (s === "tietu-writer") return "is-tietu";
  if (s === "moments-writer") return "is-moments";
  return "is-default";
}

export default function Drafts(c: Ctx & { initialDraftId?: string }) {
  const { rows, loading: draftsLoading } = useRowsState("/drafts?view=summary", c.version),
    skills = useRows("/skills", c.version),
    [selected, setSelected] = useState(c.initialDraftId || ""),
    [q, setQ] = useState(""),
    [statusFilter, setStatusFilter] = useState<string>("all"),
    [edit, setEdit] = useState<Row | null>(null),
    [saving, setSaving] = useState(false),
    [saveError, setSaveError] = useState(""),
    [approving, setApproving] = useState(false),
    [approveWarnings, setApproveWarnings] = useState<UnifiedWarningItem[] | null>(null),
    [rewrite, setRewrite] = useState<Row | null>(null),
    [detailDraft, setDetailDraft] = useState<Row | null>(null),
    [detailLoading, setDetailLoading] = useState(false),
    detailCacheRef = useRef<Map<string, Row>>(new Map());

  const sensitiveRefreshTriggered = useRef(false);
  useEffect(() => {
    if (rows.length === 0 || sensitiveRefreshTriggered.current) return;
    sensitiveRefreshTriggered.current = true;
    void post("/drafts/sensitive-words/refresh?force=false&background=true", {}).catch(() => {});
  }, [rows.length]);

  useEffect(() => {
    if (c.initialDraftId) setSelected(c.initialDraftId);
  }, [c.initialDraftId]);

  const filteredDrafts = useMemo(() => {
    const kw = q.trim().toLowerCase();
    return rows.filter((draft) => {
      if (statusFilter !== "all" && draft.status !== statusFilter) return false;
      if (!kw) return true;
      const sName = skills.find((s) => s.id === draft.skill)?.name || "";
      return (
        String(draft.title || "").toLowerCase().includes(kw) ||
        String(draft.cover || "").toLowerCase().includes(kw) ||
        sName.toLowerCase().includes(kw)
      );
    });
  }, [rows, q, statusFilter, skills]);

  const draftPage = usePagination(filteredDrafts, `${q}:${statusFilter}`);
  const deepLink = useRef<string | undefined>(undefined);
  useEffect(() => {
    const id = c.initialDraftId;
    const index = filteredDrafts.findIndex((draft) => draft.id === id);
    if (id && deepLink.current !== id && index >= 0) {
      deepLink.current = id;
      draftPage.goTo(Math.floor(index / draftPage.pageSize) + 1);
    }
  }, [c.initialDraftId, filteredDrafts, draftPage]);

  // Only open the detail modal when `selected` explicitly points to an existing draft ID
  const selectedSummary = selected ? rows.find((d) => d.id === selected) || null : null;

  useEffect(() => {
    if (!selectedSummary?.id) {
      setDetailDraft(null);
      setDetailLoading(false);
      return;
    }
    if (!selectedSummary._summary_only) {
      setDetailDraft(selectedSummary);
      setDetailLoading(false);
      return;
    }
    const cacheKey = `${selectedSummary.id}:${selectedSummary.version ?? 1}:${c.version}`;
    const cached = detailCacheRef.current.get(cacheKey);
    if (cached) {
      setDetailDraft(cached);
      setDetailLoading(false);
      return;
    }
    let active = true;
    const controller = new AbortController();
    setDetailLoading(true);
    api<Row>(`/drafts/${encodeURIComponent(selectedSummary.id)}`, { signal: controller.signal, retries: 1 })
      .then((full) => {
        if (!active) return;
        detailCacheRef.current.set(cacheKey, full);
        setDetailDraft(full);
        setDetailLoading(false);
      })
      .catch((err) => {
        if (!active || (err instanceof DOMException && err.name === "AbortError")) return;
        setDetailLoading(false);
        c.notify(getError(err));
      });
    return () => {
      active = false;
      controller.abort();
    };
  }, [selectedSummary?.id, selectedSummary?.version, c.version]);

  const current =
    detailDraft && detailDraft.id === selectedSummary?.id
      ? detailDraft
      : selectedSummary && !selectedSummary._summary_only
        ? selectedSummary
        : null;

  const originMaterialInfo = useMemo(() => {
    if (!current) return null;
    const serverOrigin = current.origin_material as Row | null | undefined;
    if (serverOrigin && (serverOrigin.title || serverOrigin.id)) {
      const exists = Boolean(serverOrigin.exists && serverOrigin.id);
      const target = materialJumpTarget(serverOrigin, true);
      return {
        id: String(serverOrigin.id || ""),
        title: String(serverOrigin.title || "原始素材"),
        platform: sourcePlatform(serverOrigin),
        author: String(serverOrigin.author || ""),
        canJump: exists && c.can("materials"),
        targetPage: target.page,
        targetLabel: target.sectionLabel,
      };
    }
    return null;
  }, [current, c]);

  const demand = current?.demand_snapshot;
  const demandHighlights: string[] = Array.isArray(current?.demand_highlights) ? current.demand_highlights : [];
  const isAnalysisOnly = (current?.checks as ReviewCheck[] | undefined)?.some((check) => check.id === "analysis" && !check.passed);
  const skillName = skills.find((skill) => skill.id === current?.skill)?.name;
  const editBaseline = useRef<Row | null>(null);
  const publishCopyLength = Array.from(edit?.publish_copy ?? "").length;
  const publishCopyTooLong = publishCopyLength > PUBLISH_COPY_LIMIT;
  const [hlBusy, setHlBusy] = useState(false);

  function splitHighlightTag(item: string): { tag: string; text: string } {
    const m = /^【([^】]{1,12})】\s*(.*)$/.exec(item.trim());
    if (m) return { tag: m[1], text: m[2] || item };
    return { tag: "需求要点", text: item };
  }

  async function updateHighlights(draft: Row, nextList: string[], msg: string) {
    if (hlBusy || draft.read_only) return;
    setHlBusy(true);
    try {
      await c.run(
        () => patch("/drafts/" + draft.id, { version: draft.version, demand_highlights: nextList }),
        msg,
      );
    } finally {
      setHlBusy(false);
    }
  }

  function insertHighlightsIntoEditor(draft: Row, items: string[]) {
    if (!items.length) return;
    const addition = items.map((s) => s.replace(/^【[^】]+】\s*/, "")).join("\n");
    const nextBody = [String(draft.body || "").trim(), addition].filter(Boolean).join("\n\n");
    openEditor(draft, { body: nextBody });
    c.notify("已将所选需求挖掘要点带入正文编辑区，可直接修改、删减后点击「保存新版本」");
  }

  function cleanedDraft(draft: Row, fields: CleanedFields) {
    return { ...draft, ...fields };
  }

  function openEditor(draft: Row | null, clean?: CleanedFields) {
    editBaseline.current = draft;
    setSaveError("");
    setEdit(draft && clean ? cleanedDraft(draft, clean) : draft || {});
  }

  async function submitApprove(draft: Row, confirmWarnings: boolean) {
    if (approving) return;
    setApproving(true);
    try {
      const ok = await c.run(
        () =>
          post(`/drafts/${draft.id}/approve`, {
            version: draft.version,
            ...(confirmWarnings ? { confirm_warnings: true } : {}),
          }),
        confirmWarnings
          ? "已确认提示并批准通过，请到「待发布任务」中进行下一步操作"
          : "当前版本已批准，请到「待发布任务」中进行下一步操作",
      );
      if (ok) {
        setApproveWarnings(null);
        setSelected("");
        if (ok.final_draft_loop?.distill_ready) {
          c.notify(
            `当前风格「${ok.final_draft_loop.style_key}」未蒸馏定稿已满 ${ok.final_draft_loop.undistilled_count} 篇，可前往「规则管理 → 写手进化中心」一键蒸馏个人偏好`,
          );
        }
        try {
          window.sessionStorage.setItem(
            "approved_draft_redirect_notice",
            JSON.stringify({
              draftId: draft.id,
              title: draft.title || "已批准稿件",
              at: Date.now(),
            }),
          );
        } catch {
          // ignore storage errors
        }
        if (c.can("assets")) {
          c.go("assets");
        }
      }
    } finally {
      setApproving(false);
    }
  }

  function handleApproveClick(draft: Row) {
    const extra: UnifiedWarningItem[] = [];
    if (draft.knowledge_change_reason) {
      extra.push({
        id: "knowledge_changed",
        title: "引用知识库资料已变更",
        detail: String(draft.knowledge_change_reason),
        level: "required",
      });
    }
    const warnings = collectDraftRuleWarnings(draft.checks as ReviewCheck[] | undefined, extra);
    if (warnings.length > 0) {
      setApproveWarnings(warnings);
      return;
    }
    void submitApprove(draft, false);
  }

  async function save(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (saving || publishCopyTooLong) return;
    const form = new FormData(e.currentTarget);
    const fields = Object.fromEntries(form);
    const baseline = editBaseline.current;
    if (baseline) {
      if (fields.reference === (baseline.reference ?? "")) delete fields.reference;
      if (fields.publish_copy === (baseline.publish_copy ?? "")) delete fields.publish_copy;
    }
    setSaving(true);
    setSaveError("");
    try {
      await c.run(async () => {
        try {
          const draft = edit?.id
            ? await patch("/drafts/" + edit.id, { ...fields, version: edit.version })
            : await post("/drafts", fields);
          detailCacheRef.current.clear();
          setSelected(draft.id);
          setEdit(null);
        } catch (error) {
          setSaveError(getError(error));
          throw error;
        }
      }, "稿件已保存，需审核当前版本");
    } finally {
      setSaving(false);
    }
  }

  const pendingCount = rows.filter((d) => d.status === "pending").length;
  const approvedCount = rows.filter((d) => d.status === "approved").length;

  return (
    <>
      <div className="section-actions">
        <Notice>
          所有批准都绑定当前版本。点击下方列表中的任意稿件即可弹出完整审核详情页；修改后自动撤销旧批准。
        </Notice>
        <button className="primary" onClick={() => openEditor(null)}>
          <Plus size={16} />
          导入 / 新建稿件
        </button>
      </div>

      {draftsLoading && !rows.length ? (
        <Card>
          <CartoonLoading text="正在加载稿件列表，请稍等…" />
        </Card>
      ) : (
        <Card
          title={`审稿列表 · ${filteredDrafts.length}${filteredDrafts.length !== rows.length ? ` / 共 ${rows.length}` : ""}`}
          subtitle="点击任意稿件即可弹出审核详情（正文审阅、规则体检、编辑文案、适配改写与批准通过）"
        >
          <div className="drafts-full-toolbar">
            <div className="tabs" role="tablist" aria-label="稿件状态筛选">
              {[
                ["all", `全部 (${rows.length})`],
                ["pending", `待审核 (${pendingCount})`],
                ["approved", `已批准 (${approvedCount})`],
              ].map(([key, label]) => (
                <button
                  key={key}
                  type="button"
                  role="tab"
                  aria-selected={statusFilter === key}
                  className={statusFilter === key ? "active" : ""}
                  onClick={() => setStatusFilter(key)}
                >
                  {label}
                </button>
              ))}
            </div>
            <div className="search-box" style={{ minWidth: 240 }}>
              <Search size={15} />
              <input
                aria-label="搜索稿件标题"
                placeholder="搜索稿件标题、封面字或文体"
                value={q}
                onChange={(e) => setQ(e.target.value)}
              />
            </div>
          </div>

          {filteredDrafts.length > 0 ? (
            <>
              <div className="table-scroll">
                <table className="drafts-full-table">
                  <thead>
                    <tr>
                      <th>稿件标题</th>
                      <th>写手文体</th>
                      <th>来源素材</th>
                      <th>状态</th>
                      <th>更新时间</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {draftPage.items.map((d) => {
                      const dSkillName =
                        skills.find((s) => s.id === d.skill)?.name ||
                        (d.is_generic_draft ? "通用母稿" : "未指定");
                      const origMat = d.origin_material as Row | undefined;
                      const origPlat = origMat ? sourcePlatform(origMat) : "";
                      const wordCount = d.body_length ?? d.body?.length;
                      return (
                        <tr
                          key={d.id}
                          className={`draft-table-row${selected === d.id ? " is-selected" : ""}`}
                          onClick={() => setSelected(d.id)}
                        >
                          <td>
                            <button
                              type="button"
                              className="draft-row-title-btn"
                              onClick={(e) => {
                                e.stopPropagation();
                                setSelected(d.id);
                              }}
                            >
                              <FormatCategoryIcon skill={d.skill} />
                              <span className="draft-row-title-text">{d.title || "未命名稿件"}</span>
                            </button>
                            <div className="draft-row-sub">
                              {d.is_generic_draft && <span className="badge">通用母稿</span>}
                              {wordCount != null && <small className="muted">正文 {wordCount} 字</small>}
                              {d.cover && <small className="muted">· 封面字：{d.cover}</small>}
                            </div>
                          </td>
                          <td>
                            <span className={`draft-skill-tag ${draftSkillToneClass(d.skill)}`}>{dSkillName}</span>
                          </td>
                          <td onClick={(e) => {
                            if (origMat?.exists && origMat?.id && c.can("materials")) {
                              e.stopPropagation();
                              const t = materialJumpTarget(origMat, true);
                              c.go(t.page, String(origMat.id));
                            }
                          }}>
                            {origMat?.title ? (
                              <div
                                className={`draft-origin-cell${origMat.exists && origMat.id && c.can("materials") ? " is-clickable" : ""}`}
                                title={origMat.exists && origMat.id && c.can("materials") ? `${origMat.title}（点击跳转查看原素材）` : origMat.title}
                              >
                                {origPlat && origPlat !== "其他" && (
                                  <span className={platformBadgeClass(origPlat)}>{origPlat}</span>
                                )}
                                <span className="draft-origin-cell-title">
                                  {origMat.title}
                                </span>
                              </div>
                            ) : (
                              <small className="muted">人工新建 / 无对标素材</small>
                            )}
                          </td>
                          <td>
                            <Badge value={d.status} />
                          </td>
                          <td>
                            <small className="muted">{fmt(d.updated_at || d.created_at)}</small>
                          </td>
                          <td onClick={(e) => e.stopPropagation()}>
                            <div className="button-row">
                              <button
                                type="button"
                                className="text-button"
                                onClick={() => setSelected(d.id)}
                              >
                                <Eye size={13} />
                                查看审核
                              </button>
                              {!d.read_only && (
                                <button
                                  type="button"
                                  className="text-button"
                                  onClick={() => setRewrite(d)}
                                >
                                  适配改写
                                </button>
                              )}
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
              <Pagination label="稿件" state={draftPage} />
            </>
          ) : (
            <Empty
              title={rows.length ? "当前筛选条件下没有匹配的稿件" : "还没有稿件"}
              body={rows.length ? "尝试清空搜索词或切换状态筛选。" : "新建稿件，或从选题库调用写手生成待审稿。"}
            />
          )}
        </Card>
      )}

      {selectedSummary && (
        <Modal
          className="modal-wide draft-review-modal"
          title={current?.title || selectedSummary.title || "审稿详情"}
          onClose={() => {
            if (!approving) setSelected("");
          }}
        >
          {current ? (
            <>
              <div className="draft-heading">
                <div>
                  <p style={{ margin: 0 }}>
                    {current.is_generic_draft && "通用改编稿 · "}正文{current.body?.length || 0}字
                    {skillName && (
                      <>
                        {" "}
                        · <strong className="draft-skill">写手类型：{skillName}</strong>
                      </>
                    )}
                  </p>
                </div>
                <div className="button-row">
                  {!current.read_only && c.me.role !== "member" && (
                    <>
                      <DeleteRecordButton
                        key={current.id}
                        run={c.run}
                        url={`/drafts/${current.id}`}
                        label="稿件"
                        name={current.title}
                        onDeleted={() => setSelected("")}
                      />
                      <button
                        className="primary"
                        disabled={approving || isAnalysisOnly}
                        onClick={() => handleApproveClick(current)}
                      >
                        {approving ? "处理中…" : "批准通过"}
                      </button>
                    </>
                  )}
                </div>
              </div>
              {originMaterialInfo && (
                <div className="draft-origin-material" data-testid="draft-origin-material">
                  <span className="draft-origin-label">
                    <FileText size={13} />
                    原始素材：
                  </span>
                  {originMaterialInfo.canJump ? (
                    <button
                      type="button"
                      className="draft-origin-link"
                      title={`${originMaterialInfo.title}（点击跳转至「${originMaterialInfo.targetLabel}」对应位置）`}
                      onClick={() => {
                        setSelected("");
                        c.go(originMaterialInfo.targetPage, originMaterialInfo.id);
                      }}
                    >
                      {originMaterialInfo.platform && originMaterialInfo.platform !== "其他" && (
                        <span className={platformBadgeClass(originMaterialInfo.platform)}>
                          {originMaterialInfo.platform}
                        </span>
                      )}
                      <span className="draft-origin-title">{originMaterialInfo.title}</span>
                      <span className="draft-origin-jump">
                        定位原素材（{originMaterialInfo.targetLabel}）
                        <ArrowUpRight size={13} />
                      </span>
                    </button>
                  ) : (
                    <span className="draft-origin-static" title={originMaterialInfo.title}>
                      {originMaterialInfo.platform && originMaterialInfo.platform !== "其他" && (
                        <span className={platformBadgeClass(originMaterialInfo.platform)}>
                          {originMaterialInfo.platform}
                        </span>
                      )}
                      <span className="draft-origin-title">{originMaterialInfo.title}</span>
                      <small className="muted draft-origin-note">（原素材已移除或暂无访问权限）</small>
                    </span>
                  )}
                </div>
              )}
              <div className="draft-meta">
                <Badge value={current.status} />
                <span>封面字：{current.cover || "未设置"}</span>
                {current.read_only && <span className="badge">共享 · 只读</span>}
                <div className="draft-meta-actions">
                  {!current.read_only && (
                    <button className="text-button" type="button" onClick={() => openEditor(current)}>
                      编辑文案
                    </button>
                  )}
                  <button className="text-button" type="button" onClick={() => setRewrite(current)}>
                    适配改写
                  </button>
                </div>
              </div>
              {demandHighlights.length > 0 && (
                <section
                  data-testid="demand-highlights-card"
                  aria-label="客户需求挖掘要点高亮"
                  style={{
                    margin: "12px 0",
                    padding: "14px 16px",
                    borderRadius: 12,
                    border: "1.5px solid #f59e0b",
                    background: "linear-gradient(135deg, #fffbeb 0%, #fef3c7 100%)",
                    display: "grid",
                    gap: 10,
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                      <strong style={{ display: "inline-flex", alignItems: "center", gap: 6, color: "#92400e", fontSize: 14 }}>
                        <Sparkles size={15} />
                        客户需求挖掘要点（高亮参考 · 共 {demandHighlights.length} 条）
                      </strong>
                      <span
                        style={{
                          fontSize: 11,
                          padding: "2px 8px",
                          borderRadius: 999,
                          background: "#fef08a",
                          color: "#854d0e",
                          fontWeight: 600,
                        }}
                      >
                        由客户需求挖掘写手提炼 · 可自由删减或改造
                      </span>
                    </div>
                    {!current.read_only && (
                      <div className="button-row">
                        <button
                          type="button"
                          className="text-button"
                          disabled={hlBusy}
                          onClick={() => insertHighlightsIntoEditor(current, demandHighlights)}
                        >
                          <ArrowDownToLine size={13} />
                          全部插入正文编辑
                        </button>
                        <button
                          type="button"
                          className="text-button"
                          disabled={hlBusy}
                          onClick={() => void updateHighlights(current, [], "已清空本次需求挖掘高亮要点")}
                        >
                          <Trash2 size={13} />
                          全部移除
                        </button>
                      </div>
                    )}
                  </div>
                  <div style={{ display: "grid", gap: 8 }}>
                    {demandHighlights.map((hl, idx) => {
                      const parsed = splitHighlightTag(hl);
                      return (
                        <div
                          key={`${idx}-${hl.slice(0, 16)}`}
                          style={{
                            display: "flex",
                            alignItems: "flex-start",
                            justifyContent: "space-between",
                            gap: 10,
                            padding: "8px 10px",
                            borderRadius: 8,
                            background: "rgba(255, 255, 255, 0.85)",
                            border: "1px solid #fde68a",
                          }}
                        >
                          <div style={{ display: "flex", alignItems: "baseline", gap: 8, flex: 1, fontSize: 13, lineHeight: 1.55, color: "#451a03" }}>
                            <span
                              style={{
                                flexShrink: 0,
                                fontSize: 11,
                                fontWeight: 700,
                                padding: "1px 7px",
                                borderRadius: 6,
                                background: "#f59e0b",
                                color: "#fff",
                              }}
                            >
                              {parsed.tag}
                            </span>
                            <span>{parsed.text}</span>
                          </div>
                          {!current.read_only && (
                            <div style={{ display: "inline-flex", gap: 4, flexShrink: 0 }}>
                              <button
                                type="button"
                                className="text-button"
                                disabled={hlBusy}
                                title="带入编辑框正文以便改写或融合"
                                onClick={() => insertHighlightsIntoEditor(current, [hl])}
                              >
                                插入正文
                              </button>
                              <button
                                type="button"
                                className="text-button"
                                disabled={hlBusy}
                                title="不需要此条要点，直接删去"
                                onClick={() =>
                                  void updateHighlights(
                                    current,
                                    demandHighlights.filter((_, i) => i !== idx),
                                    "已删除该条需求要点",
                                  )
                                }
                              >
                                删去
                              </button>
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>
                </section>
              )}
              {demand && (
                <details className="draft-output-details">
                  <summary>{demand.source_kind === "leads" ? "来源线索" : `关联需求：${demand.title}`} · 提交时快照</summary>
                  {demand.evidence_restricted ? (
                    <p className="muted">来源评论当前无访问权限。</p>
                  ) : (
                    <>
                      {demand.source_kind !== "leads" && (
                        <>
                          <p>
                            有效需求 {demand.count ?? "手工登记"} · 对应资料 {demand.doc_name || "未指定"} · 产品{" "}
                            {demand.product || "未指定"}
                          </p>
                          {demand.body && <p>{demand.body}</p>}
                        </>
                      )}
                      <PaginatedList<Row> items={demand.quotes ?? []} label="需求原话" resetKey={current.id} compact>
                        {(quotes) =>
                          quotes.map((quote) => (
                            <blockquote key={quote.id}>
                              <p>{quote.body}</p>
                              <small>
                                {quote.content_type} · {quote.intent} · {quote.work_title || "来源作品未记录"}
                              </small>
                            </blockquote>
                          ))
                        }
                      </PaginatedList>
                    </>
                  )}
                </details>
              )}
              {current.knowledge_change_reason && <Notice>{current.knowledge_change_reason}</Notice>}
              {current.source_evidence_restricted && <Notice>部分来源素材或评论当前无访问权限，原始证据快照已隐藏。</Notice>}
              <article className="script-body">
                {current.body || "稿件尚无正文，请编辑或在写手管理中生成内容。"}
              </article>
              <section className="draft-output-details" aria-labelledby="publish-copy-heading">
                <h3 id="publish-copy-heading">简述</h3>
                <p>{current.publish_copy?.trim() || "未填写视频发布说明。"}</p>
              </section>
              {!current.reference_restricted && Boolean(current.reference?.trim()) && (
                <details className="draft-output-details">
                  <summary>原始口播文案（对标逐字稿）</summary>
                  <p style={{ whiteSpace: "pre-wrap" }}>{current.reference}</p>
                </details>
              )}
              {current.return_reason && <p className="error-text">退回原因：{current.return_reason}</p>}
              <ReviewChecks
                checks={current.checks}
                deliveryPack={current.delivery_pack}
                onCleanFormat={!current.read_only ? (fields) => openEditor(current, fields) : undefined}
                draftData={
                  !current.read_only
                    ? {
                        draft_id: current.id,
                        version: current.version,
                        skill: current.skill || "original-video-writer",
                        title: current.title ?? "",
                        body: current.body ?? "",
                        reference: current.reference_restricted ? undefined : current.reference,
                        cover: current.cover ?? "",
                        publish_copy: current.publish_copy ?? "",
                      }
                    : undefined
                }
                onApplyAiSuggestion={
                  !current.read_only
                    ? (fields) => {
                        openEditor(current, fields);
                        c.notify("已将 AI 修改建议填入编辑区，请核对后点击「保存新版本」");
                      }
                    : undefined
                }
              />
              <div className="draft-history">
                <h3>历史版本 · {current.history?.length || 0}</h3>
                <PaginatedList<Row> items={current.history ?? []} label="稿件历史版本" resetKey={current.id} compact>
                  {(history) =>
                    history.map((h) => (
                      <details key={h.version}>
                        <summary>
                          第 {h.version} 版 · {h.title}
                        </summary>
                        <p>{h.body}</p>
                        {h.publish_copy && <p>简述：{h.publish_copy}</p>}
                      </details>
                    ))
                  }
                </PaginatedList>
              </div>
            </>
          ) : detailLoading ? (
            <CartoonLoading compact text="正在读取稿件详情与合规体检…" />
          ) : null}
        </Modal>
      )}

      {edit && (
        <Modal
          title={edit.id ? "编辑稿件" : "新建稿件"}
          onClose={() => {
            if (!saving) setEdit(null);
          }}
        >
          <form onSubmit={save}>
            <div className="form-grid">
              <Field label="文体">
                <select
                  name="skill"
                  aria-label="文体"
                  value={edit.skill || "original-video-writer"}
                  onChange={(e) => setEdit({ ...edit, skill: e.target.value })}
                >
                  {skills.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.name}
                    </option>
                  ))}
                </select>
              </Field>
            </div>
            <Field label="标题">
              <input
                name="title"
                required
                maxLength={2000}
                value={edit.title ?? ""}
                onChange={(event) => setEdit({ ...edit, title: event.target.value })}
              />
            </Field>
            <Field label="封面字">
              <input
                name="cover"
                value={edit.cover ?? ""}
                onChange={(event) => setEdit({ ...edit, cover: event.target.value })}
              />
            </Field>
            {Array.isArray(edit.demand_highlights) && edit.demand_highlights.length > 0 && (
              <div
                style={{
                  margin: "8px 0 12px",
                  padding: "10px 12px",
                  borderRadius: 10,
                  border: "1px solid #f59e0b",
                  background: "#fffbeb",
                  display: "grid",
                  gap: 6,
                  fontSize: 12,
                }}
              >
                <strong style={{ color: "#92400e" }}>✨ 需求挖掘高亮要点（点击可一键追加到正文进行改写）</strong>
                {(edit.demand_highlights as string[]).map((hl, idx) => (
                  <div key={idx} style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                    <span style={{ color: "#451a03", flex: 1 }}>{hl}</span>
                    <button
                      type="button"
                      className="text-button"
                      onClick={() => {
                        const clean = hl.replace(/^【[^】]+】\s*/, "");
                        setEdit({
                          ...edit,
                          body: [String(edit.body || "").trim(), clean].filter(Boolean).join("\n\n"),
                        });
                      }}
                    >
                      追加到正文
                    </button>
                  </div>
                ))}
              </div>
            )}
            <Field label="正文">
              <textarea
                name="body"
                aria-label="正文"
                rows={10}
                required
                maxLength={20000}
                value={edit.body ?? ""}
                onChange={(event) => setEdit({ ...edit, body: event.target.value })}
              />
            </Field>
            <Field label="简述">
              <textarea
                name="publish_copy"
                aria-label="简述"
                aria-describedby="publish-copy-length"
                aria-invalid={publishCopyTooLong}
                rows={3}
                placeholder="概括稿件重点，可在末尾添加 #话题"
                value={edit.publish_copy ?? ""}
                onChange={(event) => setEdit({ ...edit, publish_copy: event.target.value })}
              />
            </Field>
            <p id="publish-copy-length" className={publishCopyTooLong ? "error-text" : "muted"}>
              视频发布说明 · {publishCopyLength}/{PUBLISH_COPY_LIMIT} 字
            </p>
            {!edit.reference_restricted && (
              <Field label="原始口播文案（对标逐字稿）">
                <textarea
                  name="reference"
                  aria-label="对标逐字稿"
                  rows={4}
                  maxLength={20000}
                  placeholder="选填：用户自行安排；如需做对标重合度参考可填写原作品逐字稿"
                  value={edit.reference ?? ""}
                  onChange={(event) => setEdit({ ...edit, reference: event.target.value })}
                />
              </Field>
            )}
            <LiveReviewChecks
              onCleanFormat={(fields) => setEdit(cleanedDraft(edit, fields))}
              onApplyAiSuggestion={(fields) => {
                setEdit(cleanedDraft(edit, fields));
                c.notify("已将 AI 修改建议应用到当前稿件，核对后请点击「保存新版本」");
              }}
              data={{
                draft_id: edit.id,
                version: edit.version,
                skill: edit.skill || "original-video-writer",
                title: edit.title ?? "",
                body: edit.body ?? "",
                reference: edit.reference_restricted ? undefined : edit.reference,
                cover: edit.cover ?? "",
                publish_copy: edit.publish_copy ?? "",
              }}
            />
            {saveError && <p className="error-text" role="alert">保存失败：{saveError}</p>}
            <div className="modal-actions">
              <button className="primary" disabled={saving || publishCopyTooLong}>
                {saving ? "正在保存…" : "保存新版本"}
              </button>
            </div>
          </form>
        </Modal>
      )}

      {approveWarnings && current && (
        <RuleWarningConfirmModal
          warnings={approveWarnings}
          busy={approving}
          onEdit={() => {
            setApproveWarnings(null);
            openEditor(current);
          }}
          onConfirm={() => void submitApprove(current, true)}
          onClose={() => setApproveWarnings(null)}
        />
      )}

      {rewrite && (
        <RewriteDialog
          c={c}
          draft={rewrite}
          onClose={() => setRewrite(null)}
          onCandidate={(id) => {
            setSelected(id);
            setRewrite(null);
          }}
        />
      )}
    </>
  );
}
