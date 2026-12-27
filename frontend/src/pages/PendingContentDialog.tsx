import { useMemo, useState, type ReactNode } from "react";
import { ArrowUpRight, Columns2, FileText } from "lucide-react";
import { post, type Row } from "../api";
import FormatCategoryIcon from "../components/FormatCategoryIcon";
import { Modal, getError } from "../components/ui";
import type { Ctx } from "../context";
import { materialJumpTarget, platformBadgeClass, sourcePlatform } from "./materialHelpers";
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
  canMaterials = false,
  onJumpToMaterial,
  onClose,
  onGenerated,
  onUpload,
  onTeleprompter,
  canReview,
}: {
  item: Row;
  run: Ctx["run"];
  canMaterials?: boolean;
  onJumpToMaterial?: (page: string, materialId: string) => void;
  onClose: () => void;
  onGenerated: () => void;
  onUpload?: () => void;
  onTeleprompter?: () => void;
  canReview?: boolean;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const referenceText = String(item.reference || "").trim();
  const hasReference = Boolean(referenceText);
  const [showCompare, setShowCompare] = useState(() => !item.publish_derivative && hasReference);
  const draftCharCount = String(item.body || "").trim().length;
  const referenceCharCount = referenceText.length;
  const compareActive = showCompare && hasReference;
  const originMaterialInfo = useMemo(() => {
    const serverOrigin = item.origin_material as Row | null | undefined;
    if (!serverOrigin || (!serverOrigin.title && !serverOrigin.id)) return null;
    const exists = Boolean(serverOrigin.exists && serverOrigin.id);
    const target = materialJumpTarget(serverOrigin, true);
    return {
      id: String(serverOrigin.id || ""),
      title: String(serverOrigin.title || "原始素材"),
      platform: sourcePlatform(serverOrigin),
      canJump: exists && canMaterials && Boolean(onJumpToMaterial),
      targetPage: target.page,
      targetLabel: target.sectionLabel,
    };
  }, [item.origin_material, canMaterials, onJumpToMaterial]);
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
      className={`modal-wide pending-content-modal${compareActive ? " is-comparing" : ""}`}
      title={item.title}
      onClose={() => {
        if (!busy) onClose();
      }}
    >
      {canGenerate && (
        <div className="pending-generation pending-generation-sticky" data-testid="pending-generation-top">
          <div className="pending-generation-head">选择继续生成的内容</div>
          <div className="pending-generation-top-bar">
            <div className="pending-format-options" role="group" aria-label="选择继续生成的内容">
              {(Object.keys(FORMAT_NAMES) as Format[]).map((skill) => (
                <label className="pending-format-option" key={skill}>
                  <span className="pending-format-option-main">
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
                    <FormatCategoryIcon skill={skill} size={13} />
                    <span className="pending-format-option-name">{FORMAT_NAMES[skill]}</span>
                  </span>
                  {occupied.has(skill) && (
                    <small id={`pending-format-${skill}`}>已提交或已生成</small>
                  )}
                </label>
              ))}
            </div>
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
        <div className="button-row">
          {hasReference && (
            <button
              type="button"
              className={`pending-compare-toggle${compareActive ? " is-active" : ""}`}
              aria-pressed={compareActive}
              onClick={() => setShowCompare((prev) => !prev)}
            >
              <Columns2 size={14} />
              <span>{compareActive ? "收起逐字稿对比" : "对照原始逐字稿"}</span>
            </button>
          )}
          {item.publish_derivative && onTeleprompter && (
            <button type="button" disabled={busy} onClick={onTeleprompter}>
              提词器
            </button>
          )}
          {item.publish_derivative && onUpload && (
            <button type="button" className="primary" aria-haspopup="dialog" disabled={busy} onClick={onUpload}>
              {formatGenerateButtonLabel(item.skill)}
            </button>
          )}
        </div>
      </div>

      {originMaterialInfo && (
        <div className="draft-origin-material" data-testid="pending-origin-material" style={{ margin: "10px 0 6px" }}>
          <span className="draft-origin-label">
            <FileText size={13} />
            原始素材：
          </span>
          {originMaterialInfo.canJump ? (
            <button
              type="button"
              className="draft-origin-link"
              title={`${originMaterialInfo.title}（点击跳转至「${originMaterialInfo.targetLabel}」对应位置）`}
              onClick={() => onJumpToMaterial?.(originMaterialInfo.targetPage, originMaterialInfo.id)}
            >
              {originMaterialInfo.platform && originMaterialInfo.platform !== "其他" && (
                <span className={platformBadgeClass(originMaterialInfo.platform)}>
                  {originMaterialInfo.platform}
                </span>
              )}
              <span className="draft-origin-title">{originMaterialInfo.title}</span>
              <span className="draft-origin-jump">
                查看原素材（{originMaterialInfo.targetLabel}）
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

      {compareActive ? (
        <div className="pending-compare-grid" data-testid="pending-transcript-compare">
          <section className="pending-compare-pane is-draft" aria-label="当前稿件正文">
            <header className="pending-compare-head">
              <span className="pending-compare-title">
                {item.publish_derivative ? `${formatName(item.skill)}正文` : "当前通用稿件"}
              </span>
              <span className="pending-compare-count">{draftCharCount} 字</span>
            </header>
            <div className="pending-compare-body">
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
            </div>
          </section>
          <section className="pending-compare-pane is-transcript" aria-label="原始逐字稿对标参照">
            <header className="pending-compare-head">
              <span className="pending-compare-title">原始逐字稿（对标参照）</span>
              <span className="pending-compare-count">{referenceCharCount} 字</span>
            </header>
            <div className="pending-compare-body pending-transcript-text">{referenceText}</div>
          </section>
        </div>
      ) : canReview ? (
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
