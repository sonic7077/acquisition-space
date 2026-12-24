import { Pagination, usePagination, PaginatedList } from "../components/Pagination";
import DeleteRecordButton from "../components/DeleteRecordButton";
import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { Search, Plus, Sparkles, ArrowDownToLine, Trash2, ArrowUpRight, FileText } from "lucide-react";
import { api, post, patch, type Row } from "../api";
import { Badge, Empty, Card, Modal, Field, Notice, fmt, getError } from "../components/ui";
import CartoonLoading from "../components/CartoonLoading";
import { type Ctx, useRows, useRowsState, verifiedKnowledge } from "../context";
import RewriteDialog from "./RewriteDialog";
import { LiveReviewChecks, ReviewChecks, type CleanedFields, type ReviewCheck } from "./ReviewChecks";
import RuleWarningConfirmModal, { collectDraftRuleWarnings, type UnifiedWarningItem } from "../components/RuleWarningConfirmModal";
import { materialJumpTarget, sourcePlatform } from "./materialHelpers";

const PUBLISH_COPY_LIMIT = 500;

export default function Drafts(c: Ctx & { initialDraftId?: string }) {
  const { rows, loading: draftsLoading } = useRowsState("/drafts?view=summary", c.version),
    skills = useRows("/skills", c.version),
    [selected, setSelected] = useState(c.initialDraftId || ""),
    [q, setQ] = useState(""),
    [edit, setEdit] = useState<Row | null>(null),
    [saving, setSaving] = useState(false),
    [saveError, setSaveError] = useState(""),
    [approving, setApproving] = useState(false),
    [approveWarnings, setApproveWarnings] = useState<UnifiedWarningItem[] | null>(null),
    [rewrite, setRewrite] = useState<Row | null>(null),
    [detailDraft, setDetailDraft] = useState<Row | null>(null),
    [detailLoading, setDetailLoading] = useState(false),
    detailCacheRef = useRef<Map<string, Row>>(new Map()),
    knowledge = useRows(c.can("knowledge") && Boolean(edit) ? "/knowledge" : "", c.version);

  const sensitiveRefreshTriggered = useRef(false);
  useEffect(() => {
    if (rows.length === 0 || sensitiveRefreshTriggered.current) return;
    sensitiveRefreshTriggered.current = true;
    void post("/drafts/sensitive-words/refresh?force=false&background=true", {}).catch(() => {});
  }, [rows.length]);
  useEffect(() => {
    if (c.initialDraftId) setSelected(c.initialDraftId);
  }, [c.initialDraftId]);
  const filteredDrafts = rows.filter(draft => draft.title?.includes(q));
  const draftPage = usePagination(filteredDrafts, q);
  const deepLink = useRef<string | undefined>(undefined);
  useEffect(() => {
    const id = c.initialDraftId;
    const index = filteredDrafts.findIndex(draft => draft.id === id);
    if (id && deepLink.current !== id && index >= 0) {
      deepLink.current = id;
      draftPage.goTo(Math.floor(index / draftPage.pageSize) + 1);
    }
  }, [c.initialDraftId, filteredDrafts, draftPage]);
  const selectedSummary = rows.find((d) => d.id === selected) || rows[0];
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
  const isAnalysisOnly = (current?.checks as ReviewCheck[] | undefined)?.some(check => check.id === "analysis" && !check.passed);
  const skillName = skills.find(skill => skill.id === current?.skill)?.name;
  const editBaseline = useRef<Row | null>(null);
  const availableKnowledge = verifiedKnowledge(knowledge);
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
        if (ok.final_draft_loop?.distill_ready) {
          c.notify(
            `当前风格「${ok.final_draft_loop.style_key}」未蒸馏定稿已满 ${ok.final_draft_loop.undistilled_count} 篇，可前往「规则管理 → 文风进化中心」一键蒸馏个人偏好`,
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

  function hasSource(draft: Row, id: string) {
    return draft.source_ids?.includes(id) || draft.sources?.some((source: Row) => source.id === id);
  }

  async function save(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (saving || publishCopyTooLong) return;
    const form = new FormData(e.currentTarget);
    const sourceIds = form.getAll("source_ids");
    form.delete("source_ids");
    const fields = Object.fromEntries(form);
    const baseline = editBaseline.current;
    const sourcesChanged = !baseline || availableKnowledge.some((k) =>
      Boolean(hasSource(baseline, k.id)) !== sourceIds.includes(k.id),
    );
    if (baseline) {
      if (fields.reference === (baseline.reference ?? "")) delete fields.reference;
      if (fields.publish_copy === (baseline.publish_copy ?? "")) delete fields.publish_copy;
    }
    const data = {
      ...fields,
      ...(sourcesChanged ? { source_ids: sourceIds } : {}),
    };
    setSaving(true);
    setSaveError("");
    try {
      await c.run(async () => {
        try {
          const draft = edit?.id
            ? await patch("/drafts/" + edit.id, { ...data, version: edit.version })
            : await post("/drafts", data);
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
  return (
    <>
      <div className="section-actions">
        <Notice>
          所有批准都绑定当前版本。修改后自动撤销旧批准，并重新检查关联排期。
        </Notice>
        <button
          className="primary"
          onClick={() => openEditor(null)}
        >
          <Plus size={16} />
          导入 / 新建稿件
        </button>
      </div>
      {draftsLoading && !rows.length ? (
        <Card>
          <CartoonLoading text="正在加载稿件列表，请稍等…" />
        </Card>
      ) : (
      <div className="review-layout">
        <Card title={`稿件 · ${rows.length}`} className="draft-list">
          <div className="search-box">
            <Search size={15} />
            <input
              placeholder="搜索标题"
              value={q}
              onChange={(e) => setQ(e.target.value)}
            />
          </div>
          {draftPage.items.map((d) => (
              <button
                className={
                  "draft-item " + (current?.id === d.id ? "selected" : "")
                }
                key={d.id}
                onClick={() => setSelected(d.id)}
              >
                <strong>{d.title || "未命名稿件"}</strong>
                <small>
                  {fmt(d.updated_at || d.created_at)}
                </small>
                <Badge value={d.status} />
              </button>
            ))}
          <Pagination label="稿件" state={draftPage} />
          {!rows.length && (
            <Empty title="还没有稿件" body="新建稿件，或从选题库调用写手生成待审稿。" />
          )}
        </Card>
        <Card>
          {current ? (
            <>
              <div className="draft-heading">
                <div>
                  <h2>{current.title}</h2>
                  <p>
                    {current.is_generic_draft && "通用改编稿 · "}正文{current.body?.length || 0}字
                    {skillName && <> · <strong className="draft-skill">写手类型：{skillName}</strong></>}
                  </p>
                </div>
                <div className="button-row">
                  {!current.read_only && c.me.role !== "member" && (
                    <>
                      <DeleteRecordButton key={current.id} run={c.run} url={`/drafts/${current.id}`} label="稿件" name={current.title}
                        onDeleted={() => setSelected("")} />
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
                      onClick={() => c.go(originMaterialInfo.targetPage, originMaterialInfo.id)}
                    >
                      {originMaterialInfo.platform && originMaterialInfo.platform !== "其他" && (
                        <span className="badge">{originMaterialInfo.platform}</span>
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
                        <span className="badge">{originMaterialInfo.platform}</span>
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
                  {!current.read_only && <button className="text-button" type="button" onClick={() => openEditor(current)}>编辑文案</button>}
                  <button className="text-button" type="button" onClick={() => setRewrite(current)}>适配改写</button>
                </div>
              </div>
              {current.writer_snapshot && (
                <Notice>
                  写手：{current.writer_snapshot.name}
                  {current.owner_manual_integrated?.title ? ` · 已集成《${current.owner_manual_integrated.title}》` : ""}
                  {current.skill !== "viral-rewrite-writer" && current.word_limit ? ` · 正文上限${current.word_limit}字` : ""}
                  {current.writing_strategy?.koubo?.name
                    ? ` · 口播规范：${current.writing_strategy.koubo.name}${current.writing_strategy.koubo.ai_matched ? " · 大模型智能分流" : ""}`
                    : ""}
                  {current.writing_strategy?.style_pack?.primary_style
                    ? ` · 风格规范（writing-agent-pro）：${current.writing_strategy.style_pack.primary_style}${current.writing_strategy.style_pack.secondary_style ? ` + ${current.writing_strategy.style_pack.secondary_style}` : ""}${current.writing_strategy.style_pack.auto_matched ? (current.writing_strategy.style_pack.ai_matched ? " · 大模型智能匹配" : " · 智能匹配") : ""}`
                    : ""}
                  {current.parent_draft_id ? " · 由原稿生成" : ""}
                </Notice>
              )}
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
                  <summary>{demand.source_kind === 'leads' ? '来源线索' : `关联需求：${demand.title}`} · 提交时快照</summary>
                  {demand.evidence_restricted ? <p className="muted">来源评论当前无访问权限。</p> : (
                    <>
                      {demand.source_kind !== 'leads' && (
                        <>
                          <p>有效需求 {demand.count ?? '手工登记'} · 对应资料 {demand.doc_name || '未指定'} · 产品 {demand.product || '未指定'}</p>
                          {demand.body && <p>{demand.body}</p>}
                        </>
                      )}
                      <PaginatedList<Row> items={demand.quotes ?? []} label="需求原话" resetKey={current.id} compact>
                        {quotes => quotes.map(quote => (
                        <blockquote key={quote.id}>
                          <p>{quote.body}</p>
                          <small>{quote.content_type} · {quote.intent} · {quote.work_title || '来源作品未记录'}</small>
                        </blockquote>
                      ))}
                      </PaginatedList>
                    </>
                  )}
                </details>
              )}
              {current.knowledge_snapshot&&<details className="draft-output-details"><summary>本次知识与规则快照 · {current.knowledge_snapshot.count} 条有效知识</summary><p>实际引用 {current.sources?.length||0} 条</p>{current.sources?.map((s:Row)=><p key={s.id}>{s.title}</p>)}{current.writer_snapshot?.rules?.map((r:Row)=><p key={r.id}>{r.title}：{r.after}</p>)}</details>}
              {current.knowledge_change_reason && <Notice>{current.knowledge_change_reason}</Notice>}
              {current.source_evidence_restricted&&<Notice>部分来源素材或评论当前无访问权限，原始证据快照已隐藏。</Notice>}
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
              {current.writer_snapshot&&<details className="draft-output-details"><summary>标签、评论洞察与事实核查</summary><p>标签：{current.tags?.join(" / ")||"未提供"}</p><h4>评论洞察</h4><p>{current.comment_insights||"无"}</p><h4>事实核查（仍需人工核实）</h4><p>{current.fact_check||"未提供，需人工核实"}</p>{current.extras&&<p>{current.extras}</p>}<details><summary>本次写手SKILL快照</summary><pre className="writer-history">{current.writer_snapshot.skill_text || "写手来源未共享"}</pre></details></details>}
              {current.return_reason && (
                <p className="error-text">退回原因：{current.return_reason}</p>
              )}
              <ReviewChecks
                checks={current.checks}
                deliveryPack={current.delivery_pack}
                onCleanFormat={!current.read_only ? fields => openEditor(current, fields) : undefined}
                draftData={!current.read_only ? {
                  draft_id: current.id,
                  version: current.version,
                  skill: current.skill || "original-video-writer",
                  title: current.title ?? "",
                  body: current.body ?? "",
                  reference: current.reference_restricted ? undefined : current.reference,
                  cover: current.cover ?? "",
                  publish_copy: current.publish_copy ?? "",
                } : undefined}
                onApplyAiSuggestion={!current.read_only ? fields => {
                  openEditor(current, fields);
                  c.notify("已将 AI 修改建议填入编辑区，请核对后点击「保存新版本」");
                } : undefined}
              />
              <div className="draft-history">
                <h3>历史版本 · {current.history?.length || 0}</h3>
                <PaginatedList<Row> items={current.history ?? []} label="稿件历史版本" resetKey={current.id} compact>
                  {history => history.map(h => (
                  <details key={h.version}>
                    <summary>
                      第 {h.version} 版 · {h.title}
                    </summary>
                    <p>{h.body}</p>
                    {h.publish_copy && <p>简述：{h.publish_copy}</p>}
                  </details>
                ))}
                </PaginatedList>
              </div>
            </>
          ) : selectedSummary && detailLoading ? (
            <CartoonLoading compact text="正在读取稿件详情与合规体检…" />
          ) : (
            <Empty
              title="选择一条稿件开始审核"
              body="正文、事实、来源重合度与批准集中处理。"
            />
          )}
        </Card>
      </div>
      )}
      {edit && (
        <Modal
          title={edit.id ? "编辑稿件" : "新建稿件"}
          onClose={() => { if (!saving) setEdit(null); }}
        >
          <form onSubmit={save}>
            <div className="form-grid">
              <Field label="文体">
                <select
                  name="skill"
                  aria-label="文体"
                  value={edit.skill || "original-video-writer"}
                  onChange={e=>setEdit({...edit,skill:e.target.value})}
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
              <input name="title" required maxLength={2000} value={edit.title ?? ""}
                onChange={event => setEdit({ ...edit, title: event.target.value })} />
            </Field>
            <Field label="封面字">
              <input name="cover" value={edit.cover ?? ""} onChange={event => setEdit({ ...edit, cover: event.target.value })} />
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
                onChange={event => setEdit({ ...edit, body: event.target.value })}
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
                onChange={event => setEdit({ ...edit, publish_copy: event.target.value })}
              />
            </Field>
            <p id="publish-copy-length" className={publishCopyTooLong ? "error-text" : "muted"}>
              视频发布说明 · {publishCopyLength}/{PUBLISH_COPY_LIMIT} 字
            </p>
            {!edit.reference_restricted && <Field label="原始口播文案（对标逐字稿）">
              <textarea
                name="reference"
                aria-label="对标逐字稿"
                rows={4}
                maxLength={20000}
                placeholder="选填：用户自行安排；如需做对标重合度参考可填写原作品逐字稿"
                value={edit.reference ?? ""}
                onChange={event => setEdit({ ...edit, reference: event.target.value })}
              />
              {Boolean(String(edit.reference ?? "").trim().length >= 8) && (
                <div className="button-row" style={{ marginTop: 6 }}>
                  <button
                    type="button"
                    onClick={() =>
                      void c.run(async () => {
                        const res = await post("/transcripts/proofread", {
                          text: String(edit.reference ?? ""),
                          title: String(edit.title ?? ""),
                        });
                        if (res?.text) {
                          setEdit((prev) => (prev ? { ...prev, reference: String(res.text) } : prev));
                        }
                        return res;
                      }, "已完成原始口播逐字稿 AI 错别字校验")
                    }
                  >
                    AI 校验纠错
                  </button>
                </div>
              )}
            </Field>}
            <fieldset className="field">
              <legend>引用的共享知识（用于变更追踪）</legend>
              {availableKnowledge
                .map((k) => (
                  <label className="check-row" key={k.id}>
                    <input
                      type="checkbox"
                      name="source_ids"
                      value={k.id}
                      defaultChecked={hasSource(edit, k.id)}
                    />
                    {k.title}
                  </label>
                ))}
              <span className="muted">
                模型稿自动保留来源。人工稿请明确登记引用，便于资料变更时复核。
              </span>
            </fieldset>
            <LiveReviewChecks
              onCleanFormat={fields => setEdit(cleanedDraft(edit, fields))}
              onApplyAiSuggestion={fields => {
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
            }} />
            {saveError && <p className="error-text" role="alert">保存失败：{saveError}</p>}
            <div className="modal-actions">
              <button className="primary" disabled={saving || publishCopyTooLong}>{saving ? "正在保存…" : "保存新版本"}</button>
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
      {rewrite&&<RewriteDialog c={c} draft={rewrite} onClose={()=>setRewrite(null)} onCandidate={id=>{setSelected(id);setRewrite(null)}}/>}
    </>
  );
}
