import { useState, type ReactNode } from "react";
import { post, type Row } from "../api";
import FormatCategoryIcon from "../components/FormatCategoryIcon";
import { Modal, getError } from "../components/ui";
import type { Ctx } from "../context";
import PendingDraftReview from "./PendingDraftReview";
import { IllustratedBody } from "./ReviewImages";
import {
  FORMAT_NAMES,
  formatGenerateButtonLabel,
  formatName,
  type Format,
} from "./publishDraftLabel";

function draftCopy(draft: Row, body?: ReactNode) {
  return (
    <>
      {draft.cover && <p className="muted pending-cover">封面字 · {draft.cover}</p>}
      {body ?? <IllustratedBody draft={draft} />}
      {draft.publish_copy && (
        <div className="draft-output-details">
          <strong>简述</strong>
          <p>{draft.publish_copy}</p>
        </div>
      )}
    </>
  );
}

export default function PendingContentDialog({
  item,
  run,
  onClose,
  onGenerated,
  onUpload,
  onTeleprompter,
  canReview,
}: {
  item: Row;
  run: Ctx["run"];
  onClose: () => void;
  onGenerated: () => void;
  onUpload?: () => void;
  onTeleprompter?: () => void;
  canReview?: boolean;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const occupied = new Set(
    [
      ...(item.children || []).filter((child: Row) => child.parent_version === item.version),
      ...(item.jobs || []).filter((job: Row) => job.status === "queued" || job.status === "running"),
    ].map((entry: Row) => entry.skill),
  );
  const [skills, setSkills] = useState<Format[]>(() =>
    Array.from(
      new Set(
        (item.jobs || [])
          .filter((job: Row) => job.status === "failed" && job.skill in FORMAT_NAMES && !occupied.has(job.skill))
          .map((job: Row) => job.skill as Format),
      ),
    ),
  );
  const selected = skills.filter((skill) => !occupied.has(skill));
  const canGenerate = !item.publish_derivative && !item.read_only;

  async function generate() {
    if (busy || !selected.length || !canGenerate) return;
    setBusy(true);
    setError("");
    try {
      const result = await run(async () => {
        try {
          return await post(`/assets/pending-content/${item.id}/generate`, {
            version: item.version,
            skills: selected,
          });
        } catch (failure) {
          setError(getError(failure));
          throw failure;
        }
      }, "生成任务已提交，可在稿件下查看进度");
      if (result) onGenerated();
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal
      className="modal-wide pending-content-modal"
      title={item.title}
      onClose={() => {
        if (!busy) onClose();
      }}
    >
      {canGenerate && (
        <div className="pending-generation pending-generation-sticky" data-testid="pending-generation-top">
          <div className="pending-generation-top-bar">
            <fieldset className="field pending-formats" style={{ margin: 0, flex: 1 }}>
              <legend>选择继续生成的内容</legend>
              <div className="pending-format-options">
                {(Object.keys(FORMAT_NAMES) as Format[]).map((skill) => (
                  <label className="pending-format-option" key={skill}>
                    <input
                      type="checkbox"
                      checked={selected.includes(skill)}
                      disabled={busy || occupied.has(skill)}
                      aria-describedby={occupied.has(skill) ? `pending-format-${skill}` : undefined}
                      onChange={(event) =>
                        setSkills((previous) =>
                          event.target.checked
                            ? [...previous, skill]
                            : previous.filter((entry) => entry !== skill),
                        )
                      }
                    />
                    <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                      <FormatCategoryIcon skill={skill} size={12} />
                      {FORMAT_NAMES[skill]}
                    </span>
                    {occupied.has(skill) && (
                      <small id={`pending-format-${skill}`}>已提交或已生成</small>
                    )}
                  </label>
                ))}
              </div>
            </fieldset>
            <button
              type="button"
              className="primary pending-generate-top-btn"
              disabled={busy || !selected.length}
              onClick={generate}
            >
              {busy ? "正在提交…" : "继续生成"}
            </button>
          </div>
          {error && (
            <p role="alert" className="error-text" style={{ margin: "6px 0 0" }}>
              {error}
            </p>
          )}
        </div>
      )}

      <div className="pending-detail-meta">
        <div style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
          {item.publish_derivative && <FormatCategoryIcon skill={item.skill} />}
          <strong>{item.publish_derivative ? formatName(item.skill) : "已审批稿件"}</strong>
        </div>
        {item.publish_derivative && (onTeleprompter || onUpload) && (
          <div className="button-row">
            {onTeleprompter && (
              <button type="button" disabled={busy} onClick={onTeleprompter}>
                提词器
              </button>
            )}
            {onUpload && (
              <button type="button" className="primary" aria-haspopup="dialog" disabled={busy} onClick={onUpload}>
                {formatGenerateButtonLabel(item.skill)}
              </button>
            )}
          </div>
        )}
      </div>

      {canReview ? (
        <PendingDraftReview
          item={item}
          run={run}
          busy={busy}
          setBusy={setBusy}
          renderCopy={draftCopy}
          onApproved={onClose}
        />
      ) : (
        draftCopy(item)
      )}
    </Modal>
  );
}
