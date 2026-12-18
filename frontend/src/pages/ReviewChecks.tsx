import { useEffect, useState } from "react";
import { Loader2, Sparkles } from "lucide-react";
import { api, post } from "../api";
import "./ReviewChecks.css";

type MatchState = "compared" | "missing_reference" | "missing_body" | "not_applicable" | "restricted";
type MatchedSentence = {
  text: string;
  matched: number;
  fragments: { text: string; length: number }[];
};

type CopyField = "title" | "cover" | "body" | "publish_copy";
export type CleanedFields = Partial<Record<CopyField, string>>;
const fieldNames: Record<CopyField, string> = { title: "标题", cover: "封面字", body: "正文", publish_copy: "简述" };

export interface DeliveryPack {
  verify_items?: { kind: string; excerpt: string; tip: string }[];
  pronunciation_glossary?: { term: string; reading: string; tip: string }[];
  detected_route?: { route: string; name: string; short_label: string; reason: string } | null;
}

export interface ReviewCheck {
  id: string;
  name: string;
  passed: boolean;
  blocking: boolean;
  count?: number;
  limit?: number;
  phrases?: string[];
  hit_count?: number;
  format_hits?: { field: CopyField; line: number; text: string; reason: string }[];
  style_hits?: { field: CopyField; field_label: string; category: string; matched: string; excerpt: string; suggestion: string }[];
  issues?: { type: string; matched: string; excerpt: string; suggestion: string }[];
  density_stats?: { flip_count?: number; step_word_count?: number; elevate_count?: number };
  cleaned_fields?: CleanedFields;
  dictionary_ready?: boolean;
  matches?: { word: string; replacement: string; note: string; fields: string[] }[];
  state?: MatchState;
  ratio?: number | null;
  min_match?: number;
  threshold?: number;
  matched?: number;
  total?: number;
  matched_sentences?: MatchedSentence[];
}

export interface EditableFields {
  draft_id?: string;
  version?: number;
  skill: string;
  title: string;
  body: string;
  reference?: string;
  cover?: string;
  publish_copy?: string;
  fact_status?: string;
}

interface AiSuggestResult {
  summary: string;
  changes: string[];
  suggestion: Record<CopyField, string>;
  issue_count_before: number;
  issue_count_after: number;
  blocking_before?: number;
  blocking_after?: number;
}

const missing: Partial<Record<MatchState, string>> = {
  missing_reference: "等待提供对标逐字稿",
  missing_body: "填写正文后计算重合度",
  not_applicable: "无对标来源，重合度不适用",
  restricted: "没有对标素材权限",
};
const percent = new Intl.NumberFormat("zh-CN", { style: "percent", maximumFractionDigits: 3 });

function OverlapReport({ check, live }: { check: ReviewCheck; live?: boolean }) {
  const summary = check.state === "compared" && check.ratio != null && check.threshold != null
    ? `${percent.format(check.ratio)} ${check.passed ? "未超过" : "超过"} ${percent.format(check.threshold)}`
    : null;
  const sentences = check.matched_sentences || [];
  return (
    <section className="review-overlap" aria-label="和对标逐字稿的重合度">
      <div className="review-check-heading">
        <h3>和对标逐字稿的重合度</h3>
        {summary && (
          <strong className={check.passed ? "review-pass-text" : "review-fail-text"}>
            {summary}
          </strong>
        )}
      </div>
      <p className="muted">
        去掉空白和标点后，连续 {check.min_match} 字及以上相同的正文位置只计一次。
        重合度 = 命中字数 ÷ 处理后的正文字数，等于上限可以通过。
        {live && "编辑正文或对标逐字稿时实时更新。"}
      </p>
      {summary ? <>
        <p className={check.passed ? "muted" : "review-fail-text"}>
          命中 {check.matched} / {check.total} 字。{!check.passed && "请改写命中片段，降至阈值以内后再批准。"}
        </p>
        {sentences.length ? <>
          <p className="muted">按每句命中字数由多到少排列。跨句命中按所在原句展示。</p>
          <ul className="review-snippets" aria-label="命中原句">
            {sentences.map((sentence, index) => (
              <li key={index}>
                <p>{sentence.text}</p>
                {sentence.fragments.map((fragment, fragmentIndex) => (
                  <div className="review-fragment" key={fragmentIndex}>
                    <span>重合片段（{fragment.length} 字）</span>
                    <mark>{fragment.text}</mark>
                  </div>
                ))}
              </li>
            ))}
          </ul>
        </> : <p className="muted">未发现达到连续长度要求的片段。</p>}
      </> : (
        <p className={check.blocking ? "review-fail-text" : "muted"}>{check.state ? missing[check.state] : "重合度暂不可用"}</p>
      )}
    </section>
  );
}

export function ReviewChecks({
  checks,
  deliveryPack,
  onCleanFormat,
  live,
  draftData,
  onApplyAiSuggestion,
}: {
  checks?: ReviewCheck[];
  deliveryPack?: DeliveryPack | null;
  onReviewFacts?: () => void;
  onCleanFormat?: (fields: CleanedFields) => void;
  live?: boolean;
  draftData?: EditableFields;
  onApplyAiSuggestion?: (fields: CleanedFields) => void;
}) {
  const [aiBusy, setAiBusy] = useState(false);
  const [aiError, setAiError] = useState("");
  const [aiResult, setAiResult] = useState<AiSuggestResult | null>(null);

  // Reset AI suggestion panel when switching to a different draft
  useEffect(() => {
    setAiResult(null);
    setAiError("");
  }, [draftData?.draft_id]);

  if (!checks?.length) return null;
  const overlap = checks.find(check => check.id === "overlap");
  const rules = checks.filter(check => check.id !== "overlap");
  const failures = checks.filter(check => !check.passed && check.blocking).length;
  const advisories = checks.filter(check => !check.passed && !check.blocking).length;
  const hasIssues = failures > 0 || advisories > 0;
  const groups = [
    { label: "需修正", items: rules.filter(check => !check.passed && check.blocking) },
    { label: "改稿提示", items: rules.filter(check => !check.passed && !check.blocking) },
    { label: "已通过", items: rules.filter(check => check.passed) },
  ];

  async function requestAiSuggestion() {
    if (!draftData || aiBusy) return;
    setAiBusy(true);
    setAiError("");
    try {
      const res = (await post("/drafts/ai-suggest-fix", {
        draft_id: draftData.draft_id,
        version: draftData.version,
        skill: draftData.skill || "original-video-writer",
        title: draftData.title ?? "",
        cover: draftData.cover ?? "",
        body: draftData.body ?? "",
        publish_copy: draftData.publish_copy ?? "",
        ...(draftData.reference !== undefined ? { reference: draftData.reference } : {}),
      })) as AiSuggestResult;
      setAiResult(res);
    } catch (err) {
      setAiError(err instanceof Error ? err.message : "生成 AI 修改建议失败，请稍后重试");
    } finally {
      setAiBusy(false);
    }
  }

  function applySuggestion() {
    if (!aiResult || !onApplyAiSuggestion) return;
    onApplyAiSuggestion(aiResult.suggestion);
    setAiResult(null);
  }

  function ruleItem(check: ReviewCheck) {
    const status = check.passed ? "通过" : check.blocking ? "需修正" : "提示";
    const cleaned = check.cleaned_fields;
    return (
      <div key={check.id} className={"check-result " + (check.passed ? "pass" : check.blocking ? "fail" : "advisory")}>
        <span aria-hidden="true">{check.passed ? "✓" : "!"}</span>
        <div>
          <strong>{check.name}</strong>
          {check.count != null && check.limit != null && <small>已填写 {check.count} 字，上限 {check.limit} 字</small>}
          {check.count != null && check.limit == null && <small>当前已填写 {check.count} 字</small>}
          {!!check.phrases?.length && <small>命中：{check.phrases.join("、")}</small>}
          {!!check.format_hits?.length && <>
            <small>发现 {check.hit_count ?? check.format_hits.length} 处。清理后可在编辑器核对，再保存新版本。</small>
            <ul className="review-format-hits" aria-label="排版标记位置">
              {check.format_hits.map((hit, index) => <li key={index}>
                <span>{fieldNames[hit.field]}第 {hit.line} 行 · {hit.reason}</span>
                <code>{hit.text}</code>
              </li>)}
            </ul>
            {cleaned && onCleanFormat && <button type="button" className="review-fact-action"
              onClick={() => onCleanFormat(cleaned)}>清理排版标记</button>}
          </>}
          {!!check.style_hits?.length && <>
            <small>发现 {check.hit_count ?? check.style_hits.length} 处高频模板词、AI 指纹或密度超标，建议改用自然平实的业务表达：</small>
            <ul className="review-format-hits" aria-label="去 AI 味改稿提示">
              {check.style_hits.map((hit, index) => <li key={`${hit.field}-${hit.matched}-${index}`}>
                <span>{hit.field_label || fieldNames[hit.field]} · {hit.category} · 命中「{hit.matched}」</span>
                <code>{hit.excerpt}</code>
                <small>{hit.suggestion}</small>
              </li>)}
            </ul>
          </>}
          {check.id === "anti_ai_style" && check.density_stats && (
            <small className="muted">
              密度监测：翻转句式 {check.density_stats.flip_count ?? 0}/3 · 台阶词 {check.density_stats.step_word_count ?? 0}/2 · 升维词 {check.density_stats.elevate_count ?? 0}/1
            </small>
          )}
          {!!check.issues?.length && <>
            <small>发现 {check.hit_count ?? check.issues.length} 处复审提示，建议核对后再发布或录制：</small>
            <ul className="review-format-hits" aria-label={`${check.name}明细`}>
              {check.issues.map((issue, index) => <li key={`${issue.type}-${index}`}>
                <span>{issue.type} · {issue.matched}</span>
                {issue.excerpt && <code>{issue.excerpt}</code>}
                <small>{issue.suggestion}</small>
              </li>)}
            </ul>
            {check.id === "koubo_oral_hygiene" && cleaned && onCleanFormat && (
              <button type="button" className="review-fact-action" onClick={() => onCleanFormat(cleaned)}>
                一键清理正文分号
              </button>
            )}
          </>}
          {check.id === "sensitive_words" && check.dictionary_ready === false && (
            <small>敏感词表暂未就绪，请联系管理员检查词表配置。</small>
          )}
          {check.matches?.map(match => (
            <small key={match.word}>
              {match.fields.join("、")}命中：{match.word}{match.replacement && `，建议替换为「${match.replacement}」`}{match.note && `。 ${match.note}`}
            </small>
          ))}
          {check.id === "reference_title" && !check.passed && <small>可以借鉴标题公式，请改用自己的标题。</small>}
          {check.id === "reference_opening" && !check.passed && <small>可以借鉴开场结构，请重新写正文首句。</small>}
          {check.id === "resource_hook" && !check.passed && <small>如有可提供的真实资料，可在结尾说明资料用途。</small>}
        </div>
        <strong>{status}</strong>
      </div>
    );
  }

  return (
    <div className="checks review-checks">
      <section aria-label="规则体检">
        <div className="review-check-heading">
          <h3>规则体检</h3>
          <div className="review-check-heading-right">
            <strong className={failures ? "review-fail-text" : advisories ? "review-warning-text" : "review-pass-text"}>
              {failures ? `${failures} 项需修正` : advisories ? `${advisories} 项改稿提示` : "全部通过"}
            </strong>
            {hasIssues && draftData && onApplyAiSuggestion && (
              <button
                type="button"
                className="review-ai-btn"
                disabled={aiBusy || (!draftData.title?.trim() && !draftData.body?.trim())}
                onClick={() => void requestAiSuggestion()}
              >
                {aiBusy ? <Loader2 size={13} className="spin" /> : <Sparkles size={13} />}
                <span>{aiBusy ? "正在生成 AI 修改建议…" : "AI 修改建议"}</span>
              </button>
            )}
          </div>
        </div>
        {aiError && <p className="error-text" role="alert" style={{ marginTop: 8 }}>{aiError}</p>}
        {aiResult && (
          <div className="review-ai-suggestion" role="region" aria-label="AI 修改建议">
            <div className="review-ai-suggestion-head">
              <strong><Sparkles size={14} /> AI 修改建议已生成</strong>
              <span className="badge good">
                待处理规则 {aiResult.issue_count_before} 项 → {aiResult.issue_count_after} 项
              </span>
            </div>
            <p className="review-ai-summary">{aiResult.summary}</p>
            {!!aiResult.changes?.length && (
              <ul className="review-ai-changes">
                {aiResult.changes.map((item, idx) => <li key={idx}>{item}</li>)}
              </ul>
            )}
            <div className="review-ai-fields">
              {(["title", "cover", "body", "publish_copy"] as CopyField[]).map((field) => {
                const nextVal = aiResult.suggestion[field] ?? "";
                const prevVal = (draftData?.[field] ?? "") as string;
                const changed = nextVal.trim() !== prevVal.trim();
                if (!nextVal && !changed) return null;
                return (
                  <div className="review-ai-field" key={field}>
                    <div className="review-ai-field-label">
                      <span>{fieldNames[field]}</span>
                      {changed && <span className="badge good">已调整</span>}
                    </div>
                    <p className="review-ai-field-value">{nextVal}</p>
                  </div>
                );
              })}
            </div>
            <div className="review-ai-confirm">
              <span>是否将以上 AI 修改建议应用到当前稿件？</span>
              <div className="button-row">
                <button type="button" onClick={() => setAiResult(null)}>暂不应用</button>
                <button type="button" className="primary" onClick={applySuggestion}>应用到稿件</button>
              </div>
            </div>
          </div>
        )}
        {groups.filter(group => group.items.length).map(group => (
          <div key={group.label} className="review-check-group">
            <h4>{group.label} <span>{group.items.length}</span></h4>
            {group.items.map(ruleItem)}
          </div>
        ))}
      </section>
      {deliveryPack && (deliveryPack.detected_route || (deliveryPack.verify_items?.length ?? 0) > 0 || (deliveryPack.pronunciation_glossary?.length ?? 0) > 0) && (
        <section className="draft-output-details" aria-label="录制与交付辅助清单" style={{ marginTop: 12 }}>
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap", marginBottom: 6 }}>
            <strong style={{ fontSize: 13 }}>录制与交付辅助清单（五关复审）</strong>
            {deliveryPack.detected_route && (
              <span className="badge">{deliveryPack.detected_route.name}</span>
            )}
          </div>
          {(deliveryPack.verify_items?.length ?? 0) > 0 && (
            <details open={!live} style={{ marginBottom: 6 }}>
              <summary style={{ cursor: "pointer", fontSize: 12, fontWeight: 600 }}>
                录制前待核实数据清单（{deliveryPack.verify_items!.length} 项）
              </summary>
              <ul className="review-format-hits" style={{ marginTop: 6 }}>
                {deliveryPack.verify_items!.map((item, idx) => (
                  <li key={idx}>
                    <span>{item.kind}</span>
                    <code>{item.excerpt}</code>
                    <small>{item.tip}</small>
                  </li>
                ))}
              </ul>
            </details>
          )}
          {(deliveryPack.pronunciation_glossary?.length ?? 0) > 0 && (
            <details open={!live}>
              <summary style={{ cursor: "pointer", fontSize: 12, fontWeight: 600 }}>
                配音易错词表（{deliveryPack.pronunciation_glossary!.length} 项）
              </summary>
              <ul className="review-format-hits" style={{ marginTop: 6 }}>
                {deliveryPack.pronunciation_glossary!.map((entry, idx) => (
                  <li key={idx}>
                    <span><strong>{entry.term}</strong> → {entry.reading}</span>
                    <small>{entry.tip}</small>
                  </li>
                ))}
              </ul>
            </details>
          )}
        </section>
      )}
      {overlap && <OverlapReport check={overlap} live={live} />}
    </div>
  );
}

export function LiveReviewChecks({
  data,
  onCleanFormat,
  onApplyAiSuggestion,
}: {
  data: EditableFields;
  onCleanFormat?: (fields: CleanedFields) => void;
  onApplyAiSuggestion?: (fields: CleanedFields) => void;
}) {
  const body = JSON.stringify(data);
  const [result, setResult] = useState<{ body: string; checks?: ReviewCheck[]; delivery_pack?: DeliveryPack; error?: string }>();
  useEffect(() => {
    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      try {
        const report = await api<{ checks: ReviewCheck[]; delivery_pack?: DeliveryPack }>("/drafts/checks", { method: "POST", body, signal: controller.signal });
        if (!controller.signal.aborted) setResult({ body, checks: report.checks, delivery_pack: report.delivery_pack });
      } catch (error) {
        if (!controller.signal.aborted) setResult({ body, error: error instanceof Error ? error.message : "请稍后重试" });
      }
    }, 220);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [body]);

  if (!result) return <p className="muted">正在检查当前改动…</p>;
  if (result.error && !result.checks) return <p className="error-text">检查暂不可用。{result.error}</p>;
  return (
    <>
      {result.body !== body && <p className="muted" style={{ margin: "6px 0 4px", fontSize: 12 }}>正在更新规则体检…</p>}
      <ReviewChecks
        checks={result.checks}
        deliveryPack={result.delivery_pack}
        onCleanFormat={onCleanFormat}
        draftData={data}
        onApplyAiSuggestion={onApplyAiSuggestion}
        live
      />
    </>
  );
}
