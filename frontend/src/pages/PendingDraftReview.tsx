import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { api, patch, post, type Row } from "../api";
import { Badge, Field, getError } from "../components/ui";
import type { Ctx } from "../context";
import { IllustratedBody } from "./ReviewImages";
import { LiveReviewChecks, ReviewChecks, type ReviewCheck } from "./ReviewChecks";
import RuleWarningConfirmModal, { collectDraftRuleWarnings, type UnifiedWarningItem } from "../components/RuleWarningConfirmModal";

const textFields = [
  ["title", "标题封面", 1],
  ["body", "正文", 8],
  ["publish_copy", "简述", 3],
] as const;

export default function PendingDraftReview({ item, run, busy, setBusy, renderCopy, onApproved, headerActionsTarget }: {
  item: Row;
  run: Ctx["run"];
  busy: boolean;
  setBusy: (busy: boolean) => void;
  renderCopy: (draft: Row, body?: ReactNode) => ReactNode;
  onApproved?: () => void;
  headerActionsTarget?: HTMLDivElement | null;
}) {
  const path = `/drafts/${item.id}`;
  const editFormId = useId();
  const sectionRef = useRef<HTMLElement>(null);
  const [draft, setDraft] = useState<Row>();
  const [edit, setEdit] = useState<Row>();
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [reload, setReload] = useState(0);
  const [approveWarnings, setApproveWarnings] = useState<UnifiedWarningItem[] | null>(null);

  function startEdit(nextDraft: Row) {
    setEdit(nextDraft);
    const scrollHost = sectionRef.current?.closest(".pending-compare-body, .modal-body");
    if (scrollHost) scrollHost.scrollTo({ top: 0, behavior: "smooth" });
  }

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    api<Row>(path, { signal: controller.signal }).then(result => {
      if (!controller.signal.aborted) setDraft(result);
    }).catch(failure => {
      if (!controller.signal.aborted) setError(getError(failure));
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [path, item.version, reload]);

  async function reviewAction(action: () => Promise<Row>, success?: string) {
    setError("");
    setBusy(true);
    try {
      const result = await run(async () => {
        try {
          return await action();
        } catch (failure) {
          setError(getError(failure));
          throw failure;
        }
      }, success);
      if (result) setDraft(result);
      return result;
    } finally {
      setBusy(false);
    }
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!edit || busy || copyTooLong) return;
    const { version, title, body, publish_copy = "" } = edit;
    const nextCover = String(title ?? "").trim();
    const saved = await reviewAction(
      () => patch(path, { version, title, cover: nextCover, body, publish_copy: publish_copy ?? "" }),
      "文案已保存，请审核当前内容",
    );
    if (saved) setEdit(undefined);
  }

  const approved = !!draft && draft.approved_version === draft.version;
  const isAnalysisOnly = !!draft?.checks?.some((check: ReviewCheck) => check.id === "analysis" && !check.passed);
  const copyTooLong = Array.from(edit?.publish_copy ?? "").length > 500;

  function handleApproveClick() {
    if (!draft) return;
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
    void reviewAction(() => post(`${path}/approve`, { version: draft.version }), "子稿已批准")
      .then(res => { if (res) onApproved?.(); });
  }
  const canPlaceImages = !!draft && draft.skill === "tietu-writer" &&
    !draft.read_only && !approved && !edit;
  const removeImage = canPlaceImages ? (image: { id: string }) => reviewAction(
    () => api<Row>(`${path}/images/${image.id}?version=${draft.version}`, { method: "DELETE" }),
    "已从稿件移除配图",
  ) : undefined;
  const reviewActions = draft ? (
    edit ? (
      <>
        <button type="button" disabled={busy} onClick={() => setEdit(undefined)}>取消编辑</button>
        <button type="submit" form={editFormId} className="primary" disabled={busy || copyTooLong}>保存新版本</button>
      </>
    ) : !approved && !draft.read_only ? (
      <>
        <button type="button" disabled={busy || loading} onClick={() => startEdit(draft)}>编辑文案</button>
        <button type="button" className="primary" disabled={busy || loading || isAnalysisOnly}
          onClick={handleApproveClick}>批准通过</button>
      </>
    ) : null
  ) : null;
  const fallbackInlineActions = headerActionsTarget === undefined;
  return <>
    {reviewActions && headerActionsTarget ? createPortal(reviewActions, headerActionsTarget) : null}
    {draft && draft.title !== item.title && !edit && <h3>{draft.title}</h3>}
    {!edit && renderCopy(draft || item, <IllustratedBody draft={draft || item} busy={busy || loading} onRemove={removeImage} />)}
    <section ref={sectionRef} className="pending-review" aria-label="子稿审核">
    <div className="pending-review-heading"><h3>子稿审核</h3><Badge value={draft?.status || item.status} /></div>
    {loading && <p className="muted" role="status">正在读取规则体检…</p>}
    {draft?.return_reason && draft.status === "returned" && <p className="error-text">退回原因：{draft.return_reason}</p>}
    {error && <div className="button-row">
      <p className="error-text" role="alert">{error}</p>
      <button type="button" disabled={busy || loading} onClick={() => {
        setError("");
        setEdit(undefined);
        setReload(attempt => attempt + 1);
      }}>重新读取稿件</button>
    </div>}
    {draft && (edit ? <form id={editFormId} onSubmit={save}>
      {textFields.map(([key, label, rows]) => <Field key={key} label={label}>
        {rows === 1 ? <input required={key === "title"} maxLength={2000} value={edit[key] ?? ""}
          onChange={event => setEdit({ ...edit, [key]: event.target.value })} /> :
          <textarea aria-label={label} rows={rows} required={key === "body"} maxLength={key === "body" ? 20000 : undefined}
            value={edit[key] ?? ""} onChange={event => setEdit({ ...edit, [key]: event.target.value })} />}
      </Field>)}
      {copyTooLong && <p className="error-text">简述最多 500 字。</p>}
      <LiveReviewChecks
        onCleanFormat={busy ? undefined : fields => setEdit({ ...edit, ...fields })}
        onApplyAiSuggestion={busy ? undefined : fields => setEdit({ ...edit, ...fields })}
        data={{
        draft_id: draft.id, version: edit.version, skill: draft.skill,
        title: edit.title, body: edit.body, cover: edit.title ?? "",
        publish_copy: edit.publish_copy ?? "",
      }} />
      {fallbackInlineActions && reviewActions && <div className="modal-actions">{reviewActions}</div>}
    </form> : <>
      {!!draft.sources?.length && <p className="muted">引用资料：{draft.sources.map((source: Row) => source.title).join("、")}</p>}
      <ReviewChecks
        checks={draft.checks}
        onCleanFormat={!draft.read_only && !busy && !loading ? fields => startEdit({ ...draft, ...fields }) : undefined}
        draftData={!draft.read_only && !busy && !loading ? {
          draft_id: draft.id,
          version: draft.version,
          skill: draft.skill,
          title: draft.title ?? "",
          body: draft.body ?? "",
          cover: draft.title ?? "",
          publish_copy: draft.publish_copy ?? "",
        } : undefined}
        onApplyAiSuggestion={!draft.read_only && !busy && !loading ? fields => startEdit({ ...draft, ...fields }) : undefined}
      />
      {fallbackInlineActions && reviewActions && <div className="modal-actions">{reviewActions}</div>}
      {approveWarnings && (
        <RuleWarningConfirmModal
          warnings={approveWarnings}
          busy={busy}
          onEdit={() => {
            setApproveWarnings(null);
            startEdit(draft);
          }}
          onConfirm={async () => {
            const res = await reviewAction(
              () => post(`${path}/approve`, { version: draft.version, confirm_warnings: true }),
              "已确认提示并批准子稿，进入下一流程",
            );
            if (res) {
              setApproveWarnings(null);
              onApproved?.();
            }
          }}
          onClose={() => setApproveWarnings(null)}
        />
      )}
    </>)}
    </section>
  </>;
}
