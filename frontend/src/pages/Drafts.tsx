import { Pagination, usePagination, PaginatedList } from "../components/Pagination";
import DeleteRecordButton from "../components/DeleteRecordButton";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { Search, Plus } from "lucide-react";
import { post, patch, type Row } from "../api";
import { Badge, Empty, Card, Modal, Field, Notice, fmt, getError } from "../components/ui";
import { type Ctx, useRows, filterIp, IpSelect, verifiedKnowledge } from "../context";
import Teleprompter from "./Teleprompter";
import RewriteDialog from "./RewriteDialog";
import { LiveReviewChecks, ReviewChecks, type CleanedFields, type ReviewCheck } from "./ReviewChecks";

const PUBLISH_COPY_LIMIT = 500;

export default function Drafts(c: Ctx & { initialDraftId?: string }) {
  const rows = filterIp(useRows("/drafts", c.version), c.ip),
    skills = useRows("/skills", c.version),
    knowledge = useRows(c.can("knowledge") ? "/knowledge" : "", c.version),
    [selected, setSelected] = useState(c.initialDraftId || ""),
    [q, setQ] = useState(""),
    [edit, setEdit] = useState<Row | null>(null),
    [saving, setSaving] = useState(false),
    [saveError, setSaveError] = useState(""),
    [focusFacts, setFocusFacts] = useState(false),
    [target, setTarget] = useState(c.ip),
    [tele, setTele] = useState(false),
    [rewrite, setRewrite] = useState<Row | null>(null);
  const [wordSync, setWordSync] = useState("");
  const [syncingWords, setSyncingWords] = useState(false);
  const run = useRef(c.run);
  run.current = c.run;

  async function refreshWords(force = false) {
    setSyncingWords(true);
    try {
      const result = await run.current(() => post("/drafts/sensitive-words/refresh?force=" + force, {}));
      if (result?.status === "synced") setWordSync(`飞书词表已读取，共 ${result.count} 个词。`);
      else if (result?.status === "disabled") setWordSync(force ? "请管理员在系统设置中启用飞书。" : "");
      else if (result?.status === "stale") setWordSync("飞书词表更新失败，正在使用上次成功读取的词表。");
      else setWordSync("飞书词表暂未读取成功，请核对授权后重试。");
    } finally {
      setSyncingWords(false);
    }
  }

  useEffect(() => { void refreshWords(); }, []);
  useEffect(() => {
    if (c.initialDraftId) setSelected(c.initialDraftId);
  }, [c.initialDraftId]);
  const filteredDrafts = rows.filter(draft => draft.title?.includes(q));
  const draftPage = usePagination(filteredDrafts, JSON.stringify([c.ip, q]));
  const deepLink = useRef<string | undefined>(undefined);
  useEffect(() => {
    const id = c.initialDraftId;
    const index = filteredDrafts.findIndex(draft => draft.id === id);
    if (id && deepLink.current !== id && index >= 0) {
      deepLink.current = id;
      draftPage.goTo(Math.floor(index / draftPage.pageSize) + 1);
    }
  }, [c.initialDraftId, filteredDrafts, draftPage]);
  const current = rows.find((d) => d.id === selected) || rows[0];
  const demand = current?.demand_snapshot;
  const blocked = (current?.checks as ReviewCheck[] | undefined)?.some(check => !check.passed && check.blocking);
  const skillName = skills.find(skill => skill.id === current?.skill)?.name;
  const editBaseline = useRef<Row | null>(null);
  const canVerifyFacts = c.me.role !== "member";
  const availableKnowledge = verifiedKnowledge(knowledge);
  const publishCopyLength = Array.from(edit?.publish_copy ?? "").length;
  const publishCopyTooLong = publishCopyLength > PUBLISH_COPY_LIMIT;

  function cleanedDraft(draft: Row, fields: CleanedFields) {
    return { ...draft, ...fields,
      fact_status: !canVerifyFacts && draft.fact_status === "verified" &&
        (fields.body != null || fields.title != null || fields.publish_copy != null) ? "pending" : draft.fact_status };
  }

  function openEditor(draft: Row | null, focusFactStatus = false, clean?: CleanedFields) {
    editBaseline.current = draft;
    setSaveError("");
    setTarget(draft ? draft.ip_id ?? "" : c.ip);
    setFocusFacts(focusFactStatus);
    setEdit(draft && clean ? cleanedDraft(draft, clean) : draft || {});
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
      const factsChanged = sourcesChanged || fields.title !== baseline.title || fields.body !== baseline.body
        || fields.publish_copy !== (baseline.publish_copy ?? "");
      if (!factsChanged && edit?.fact_status === baseline.fact_status) delete fields.fact_status;
      if (fields.reference === (baseline.reference ?? "")) delete fields.reference;
      if (fields.publish_copy === (baseline.publish_copy ?? "")) delete fields.publish_copy;
    }
    const data = {
      ...fields,
      ...(sourcesChanged ? { source_ids: sourceIds } : {}),
      ...(baseline && !baseline.ip_id && target ? { ip_id: target } : {}),
    };
    setSaving(true);
    setSaveError("");
    try {
      await c.run(async () => {
        try {
          const draft = edit?.id
            ? await patch("/drafts/" + edit.id, { ...data, version: edit.version })
            : await post("/drafts", { ...data, ip_id: target });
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
                    {current.is_generic_draft ? "通用改编稿" : current.ip_id ? c.ips.find((i) => i.id === current.ip_id)?.name || "已归属IP" : "未归属IP"} · 正文{current.body?.length || 0}字
                    {skillName && <> · <strong className="draft-skill">写手类型：{skillName}</strong></>}
                  </p>
                </div>
                <div className="button-row">
                  <button onClick={() => setTele(true)}>提词器</button>
                  {!current.read_only && c.me.role !== "member" && (
                    <>
                      <button
                        className="primary"
                        disabled={blocked}
                        onClick={() =>
                          c.run(
                            () =>
                              post(`/drafts/${current.id}/approve`, {
                                version: current.version,
                              }),
                            "当前版本已批准",
                          )
                        }
                      >
                        批准通过
                      </button>
                      <DeleteRecordButton key={current.id} run={c.run} url={`/drafts/${current.id}`} label="稿件" name={current.title}
                        onDeleted={() => setSelected("")} />
                    </>
                  )}
                </div>
              </div>
              <div className="draft-meta">
                <Badge value={current.status} />
                <span>封面字：{current.cover || "未设置"}</span>
                {current.read_only && <span className="badge">共享 · 只读</span>}
                <button className="text-button" type="button" onClick={() => setRewrite(current)}>适配改写</button>
                {!current.is_generic_draft && <span>
                  事实：
                  {current.fact_status === "none"
                    ? "无具体事实声明"
                    : current.fact_status === "verified"
                      ? "已核实"
                      : "待核实"}
                </span>}
              </div>
              {current.writer_snapshot&&<Notice>写手：{current.writer_snapshot.name}{current.skill === "viral-rewrite-writer" ? " · 正文较原稿增减 10%–20%" : current.word_limit ? ` · 正文上限${current.word_limit}字` : ""}{current.parent_draft_id?" · 由原稿生成":""}</Notice>}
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
              {current.knowledge_change_reason && current.fact_status === "pending" && <Notice>{current.knowledge_change_reason}</Notice>}
              {current.source_evidence_restricted&&<Notice>部分来源素材或评论当前无访问权限，原始证据快照已隐藏。</Notice>}
              <article className="script-body">
                {current.body || "稿件尚无正文，请编辑或使用IP与写手生成内容。"}
              </article>
              <section className="draft-output-details" aria-labelledby="publish-copy-heading">
                <h3 id="publish-copy-heading">简述</h3>
                <p>{current.publish_copy?.trim() || "未填写视频发布说明。"}</p>
              </section>
              {current.writer_snapshot&&<details className="draft-output-details"><summary>标签、评论洞察与事实核查</summary><p>标签：{current.tags?.join(" / ")||"未提供"}</p><h4>评论洞察</h4><p>{current.comment_insights||"无"}</p><h4>事实核查（仍需人工核实）</h4><p>{current.fact_check||"未提供，需人工核实"}</p>{current.extras&&<p>{current.extras}</p>}<details><summary>本次写手SKILL快照</summary><pre className="writer-history">{current.writer_snapshot.skill_text || "写手来源未共享"}</pre></details></details>}
              {current.return_reason && (
                <p className="error-text">退回原因：{current.return_reason}</p>
              )}
              <ReviewChecks checks={current.checks} onReviewFacts={canVerifyFacts && !current.read_only ? () => openEditor(current, true) : undefined}
                onCleanFormat={!current.read_only ? fields => openEditor(current, false, fields) : undefined}
                wordSync={wordSync} syncingWords={syncingWords} onRefreshWords={() => void refreshWords(true)} />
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
          ) : (
            <Empty
              title="选择一条稿件开始审核"
              body="正文、事实、来源重合度与批准集中处理。"
            />
          )}
        </Card>
      </div>
      {edit && (
        <Modal
          title={edit.id ? "编辑稿件" : "新建稿件"}
          onClose={() => { if (!saving) setEdit(null); }}
        >
          <form onSubmit={save}>
            <div className="form-grid">
              {edit.id ? (
                <Field label={edit.ip_id ? "归属IP" : "归属IP（可选）"}>
                  <select aria-label="归属IP" value={target} onChange={(e) => setTarget(e.target.value)} disabled={!!edit.ip_id}>
                    <option value="">未归属IP</option>
                    {c.ips.map(ip => <option key={ip.id} value={ip.id}>{ip.name}</option>)}
                  </select>
                </Field>
              ) : (
                <Field label="目标IP"><IpSelect ips={c.ips} value={target} onChange={setTarget} /></Field>
              )}
              <Field label="文体">
                <select
                  name="skill"
                  aria-label="文体"
                  value={edit.skill || "original-video-writer"}
                  onChange={e=>setEdit({...edit,skill:e.target.value})}
                  disabled={!!edit.id}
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
                onChange={event => setEdit({ ...edit, title: event.target.value, fact_status: "pending" })} />
            </Field>
            <Field label="封面字">
              <input name="cover" value={edit.cover ?? ""} onChange={event => setEdit({ ...edit, cover: event.target.value })} />
            </Field>
            <Field label="正文">
              <textarea
                name="body"
                aria-label="正文"
                rows={10}
                required
                maxLength={20000}
                value={edit.body ?? ""}
                onChange={event => setEdit({ ...edit, body: event.target.value, fact_status: "pending" })}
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
                onChange={event => setEdit({ ...edit, publish_copy: event.target.value, fact_status: "pending" })}
              />
            </Field>
            <p id="publish-copy-length" className={publishCopyTooLong ? "error-text" : "muted"}>
              视频发布说明 · {publishCopyLength}/{PUBLISH_COPY_LIMIT} 字
            </p>
            {!edit.reference_restricted && <Field label="对标逐字稿（复刻必填）">
              <textarea
                name="reference"
                aria-label="对标逐字稿（复刻必填）"
                rows={4}
                maxLength={20000}
                value={edit.reference ?? ""}
                onChange={event => setEdit({ ...edit, reference: event.target.value })}
              />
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
                    onChange={() => setEdit({ ...edit, fact_status: "pending" })}
                    />
                    {k.title}
                  </label>
                ))}
              <span className="muted">
                模型稿自动保留来源。人工稿请明确登记引用，便于资料变更时复核。
              </span>
            </fieldset>
            {!edit.is_generic_draft && <><Field label="事实核验状态">
              <select
                name="fact_status"
                autoFocus={focusFacts}
                aria-describedby="draft-fact-guidance"
                value={edit.fact_status || "pending"}
                onChange={event => setEdit({ ...edit, fact_status: event.target.value })}
              >
                <option value="pending">包含待核实的具体事实</option>
                <option value="none">人工确认无具体事实声明</option>
                {(canVerifyFacts || edit.fact_status === "verified") && (
                  <option value="verified" disabled={!canVerifyFacts}>已核实具体事实（审核人确认）</option>
                )}
              </select>
            </Field>
            <p className="muted" id="draft-fact-guidance">
              {canVerifyFacts
                ? "对照有效资料核实稿件中的产品责任、数字和承诺，再选择相应状态。保存新版本后，返回审稿点击「批准通过」。"
                : "新增或改动具体事实后，请由团队长或管理员核验并批准。"}
            </p></>}
            <LiveReviewChecks onCleanFormat={fields => setEdit(cleanedDraft(edit, fields))} data={{
              draft_id: edit.id,
              version: edit.version,
              ip_id: target || undefined,
              skill: edit.skill || "original-video-writer",
              title: edit.title ?? "",
              body: edit.body ?? "",
              reference: edit.reference_restricted ? undefined : edit.reference,
              cover: edit.cover ?? "",
              publish_copy: edit.publish_copy ?? "",
              fact_status: edit.fact_status || "pending",
            }} />
            {saveError && <p className="error-text" role="alert">保存失败：{saveError}</p>}
            <button className="primary" disabled={saving || publishCopyTooLong}>{saving ? "正在保存…" : "保存新版本"}</button>
          </form>
        </Modal>
      )}
      {rewrite&&<RewriteDialog c={c} draft={rewrite} onClose={()=>setRewrite(null)} onCandidate={id=>{setSelected(id);setRewrite(null)}}/>}
      {tele && current && (
        <Teleprompter key={current.id} draft={current} onClose={() => setTele(false)}
          run={current.read_only ? undefined : c.run}
          onOpenSettings={draft => { setTele(false); openEditor(draft); }} />
      )}
    </>
  );
}
