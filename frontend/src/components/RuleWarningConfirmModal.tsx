import { AlertTriangle, Loader2 } from "lucide-react";
import { Modal } from "./ui";
import type { ReviewCheck } from "../pages/ReviewChecks";

export interface UnifiedWarningItem {
  id: string;
  title: string;
  detail?: string;
  level: "required" | "warning";
}

const pctFormatter = new Intl.NumberFormat("zh-CN", {
  style: "percent",
  maximumFractionDigits: 1,
});

function formatCheckDetail(check: ReviewCheck): string | undefined {
  if (check.count != null && check.limit != null) {
    return `已填写 ${check.count} 字，上限 ${check.limit} 字`;
  }
  if (check.id === "overlap") {
    if (check.state === "compared" && check.ratio != null && check.threshold != null) {
      return `与对标逐字稿重合度 ${pctFormatter.format(check.ratio)}，超过上限 ${pctFormatter.format(check.threshold)}（命中 ${check.matched ?? 0}/${check.total ?? 0} 字）`;
    }
    if (check.state === "missing_reference") {
      return "等待提供对标逐字稿";
    }
    if (check.state === "missing_body") {
      return "尚未填写正文内容";
    }
  }
  if (check.phrases?.length) {
    return `命中导流话术：${check.phrases.join("、")}`;
  }
  if (check.matches?.length) {
    return `敏感词命中：${check.matches.map((m) => m.word).join("、")}`;
  }
  if (check.id === "sensitive_words" && check.dictionary_ready === false) {
    return "敏感词表暂未就绪";
  }
  if (check.format_hits?.length) {
    return `发现 ${check.hit_count ?? check.format_hits.length} 处 Markdown / 排版标记`;
  }
  if (check.style_hits?.length) {
    const sample = check.style_hits
      .slice(0, 3)
      .map((h) => `「${h.matched}」`)
      .join("、");
    return `发现 ${check.hit_count ?? check.style_hits.length} 处高频模板词或 AI 指纹（如 ${sample}）`;
  }
  if (check.issues?.length) {
    const sample = check.issues
      .slice(0, 3)
      .map((i) => `${i.type}：${i.matched}`)
      .join("；");
    return `发现 ${check.hit_count ?? check.issues.length} 处复审提示（${sample}）`;
  }
  if (check.id === "reference_title") {
    return "标题与对标作品重复，建议改用自己的标题";
  }
  if (check.id === "reference_opening") {
    return "正文首句与对标逐字稿重复，建议重写开场句";
  }
  if (check.id === "resource_hook") {
    return "如有可提供的真实资料，可在结尾说明资料用途";
  }
  if (check.id === "body_length" && check.count != null) {
    return `当前正文 ${check.count} 字，建议按规则调整字数区间`;
  }
  if (check.id === "body_present") {
    return "正文内容为空，建议补充后再进入发布流程";
  }
  return undefined;
}

/**
 * Convert ReviewChecks + any extra domain warnings into the unified warning list.
 * All future warning gates should use this format + RuleWarningConfirmModal so users
 * always get a consistent choice between editing or confirming to proceed.
 */
export function collectDraftRuleWarnings(
  checks?: ReviewCheck[],
  extra?: UnifiedWarningItem[],
): UnifiedWarningItem[] {
  const items: UnifiedWarningItem[] = [];
  for (const check of checks || []) {
    if (check.passed || check.id === "analysis") continue;
    items.push({
      id: check.id,
      title: check.name,
      detail: formatCheckDetail(check),
      level: check.blocking ? "required" : "warning",
    });
  }
  if (extra?.length) {
    for (const item of extra) {
      if (item && !items.some((existing) => existing.id === item.id)) {
        items.push(item);
      }
    }
  }
  return items;
}

export default function RuleWarningConfirmModal({
  title = "规则检查提示 · 确认是否通过",
  subtitle,
  warnings,
  busy = false,
  editLabel = "去修改",
  confirmLabel = "直接确认通过",
  onEdit,
  onConfirm,
  onClose,
}: {
  title?: string;
  subtitle?: string;
  warnings: UnifiedWarningItem[];
  busy?: boolean;
  editLabel?: string;
  confirmLabel?: string;
  onEdit: () => void;
  onConfirm: () => void;
  onClose: () => void;
}) {
  const requiredItems = warnings.filter((w) => w.level === "required");
  const advisoryItems = warnings.filter((w) => w.level === "warning");

  const summaryParts: string[] = [];
  if (requiredItems.length > 0) summaryParts.push(`${requiredItems.length} 项需修正`);
  if (advisoryItems.length > 0) summaryParts.push(`${advisoryItems.length} 项警告提示`);

  return (
    <Modal title={title} onClose={() => { if (!busy) onClose(); }}>
      <div style={{ display: "grid", gap: 14 }}>
        <div
          role="alert"
          style={{
            display: "flex",
            alignItems: "flex-start",
            gap: 10,
            padding: "11px 14px",
            borderRadius: 10,
            background: requiredItems.length ? "#fef2f2" : "#fffbeb",
            border: requiredItems.length ? "1px solid #fecaca" : "1px solid #fde68a",
            color: requiredItems.length ? "#991b1b" : "#92400e",
            fontSize: 13,
            lineHeight: 1.55,
          }}
        >
          <AlertTriangle size={18} style={{ flexShrink: 0, marginTop: 2 }} />
          <div>
            <strong>
              当前存在 {summaryParts.join("、")}
            </strong>
            <p style={{ margin: "4px 0 0", opacity: 0.92 }}>
              {subtitle || "请核对以下提示内容。你可以选择「去修改」完善稿件，或「直接确认通过」继续进入下一轮流程。"}
            </p>
          </div>
        </div>

        <div style={{ display: "grid", gap: 12, maxHeight: 340, overflowY: "auto", paddingRight: 2 }}>
          {requiredItems.length > 0 && (
            <div style={{ display: "grid", gap: 8 }}>
              <div style={{ fontSize: 12, fontWeight: 600, color: "#b91c1c" }}>
                需修正（{requiredItems.length}）
              </div>
              {requiredItems.map((item) => (
                <div
                  key={item.id}
                  style={{
                    padding: "9px 12px",
                    borderRadius: 8,
                    background: "#fff5f5",
                    border: "1px solid #fecaca",
                    display: "flex",
                    alignItems: "flex-start",
                    justifyContent: "space-between",
                    gap: 10,
                  }}
                >
                  <div style={{ minWidth: 0 }}>
                    <div style={{ fontWeight: 600, fontSize: 13, color: "#991b1b" }}>{item.title}</div>
                    {item.detail && (
                      <div style={{ fontSize: 12, color: "#7f1d1d", marginTop: 3, lineHeight: 1.5 }}>
                        {item.detail}
                      </div>
                    )}
                  </div>
                  <span
                    style={{
                      flexShrink: 0,
                      fontSize: 11,
                      fontWeight: 600,
                      padding: "2px 8px",
                      borderRadius: 999,
                      background: "#fee2e2",
                      color: "#b91c1c",
                    }}
                  >
                    需修正
                  </span>
                </div>
              ))}
            </div>
          )}

          {advisoryItems.length > 0 && (
            <div style={{ display: "grid", gap: 8 }}>
              <div style={{ fontSize: 12, fontWeight: 600, color: "#b45309" }}>
                警告 / 改稿提示（{advisoryItems.length}）
              </div>
              {advisoryItems.map((item) => (
                <div
                  key={item.id}
                  style={{
                    padding: "9px 12px",
                    borderRadius: 8,
                    background: "#fffbeb",
                    border: "1px solid #fde68a",
                    display: "flex",
                    alignItems: "flex-start",
                    justifyContent: "space-between",
                    gap: 10,
                  }}
                >
                  <div style={{ minWidth: 0 }}>
                    <div style={{ fontWeight: 600, fontSize: 13, color: "#92400e" }}>{item.title}</div>
                    {item.detail && (
                      <div style={{ fontSize: 12, color: "#78350f", marginTop: 3, lineHeight: 1.5 }}>
                        {item.detail}
                      </div>
                    )}
                  </div>
                  <span
                    style={{
                      flexShrink: 0,
                      fontSize: 11,
                      fontWeight: 600,
                      padding: "2px 8px",
                      borderRadius: 999,
                      background: "#fef3c7",
                      color: "#b45309",
                    }}
                  >
                    警告
                  </span>
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="modal-actions">
          <button type="button" disabled={busy} onClick={onEdit}>
            {editLabel}
          </button>
          <button type="button" className="primary" disabled={busy} onClick={onConfirm}>
            {busy && <Loader2 size={14} className="spin" />}
            {busy ? "正在通过…" : confirmLabel}
          </button>
        </div>
      </div>
    </Modal>
  );
}
