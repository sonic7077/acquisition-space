import { useEffect, useState } from "react";
import { api } from "../api";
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

export function ReviewChecks({ checks, onReviewFacts, onCleanFormat, live, wordSync, syncingWords, onRefreshWords }: {
  checks?: ReviewCheck[];
  onReviewFacts?: () => void;
  onCleanFormat?: (fields: CleanedFields) => void;
  live?: boolean;
  wordSync?: string;
  syncingWords?: boolean;
  onRefreshWords?: () => void;
}) {
  if (!checks?.length) return null;
  const overlap = checks.find(check => check.id === "overlap");
  const rules = checks.filter(check => check.id !== "overlap");
  const failures = checks.filter(check => !check.passed && check.blocking).length;
  const advisories = checks.filter(check => !check.passed && !check.blocking).length;
  const groups = [
    { label: "需修正", items: rules.filter(check => !check.passed && check.blocking) },
    { label: "改稿提示", items: rules.filter(check => !check.passed && !check.blocking) },
    { label: "已通过", items: rules.filter(check => check.passed) },
  ];
  function ruleItem(check: ReviewCheck) {
    const status = check.passed ? "通过" : check.blocking ? "需修正" : "提示";
    const cleaned = check.cleaned_fields;
    return (
      <div key={check.id} className={"check-result " + (check.passed ? "pass" : check.blocking ? "fail" : "advisory")}>
        <span aria-hidden="true">{check.passed ? "✓" : "!"}</span>
        <div>
          <strong>{check.name}</strong>
          {check.count != null && <small>已填写 {check.count} 字，上限 {check.limit} 字</small>}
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
            <small>发现 {check.hit_count ?? check.style_hits.length} 处高频模板词或禁用句式，建议改用自然平实的业务表达：</small>
            <ul className="review-format-hits" aria-label="去 AI 味改稿提示">
              {check.style_hits.map((hit, index) => <li key={`${hit.field}-${hit.matched}-${index}`}>
                <span>{hit.field_label || fieldNames[hit.field]} · {hit.category} · 命中「{hit.matched}」</span>
                <code>{hit.excerpt}</code>
                <small>{hit.suggestion}</small>
              </li>)}
            </ul>
          </>}
          {check.id === "sensitive_words" && check.dictionary_ready === false && (
            <small>尚未读取飞书词表，请先更新词表。</small>
          )}
          {check.matches?.map(match => (
            <small key={match.word}>
              {match.fields.join("、")}命中：{match.word}{match.replacement && `，建议替换为「${match.replacement}」`}{match.note && `。 ${match.note}`}
            </small>
          ))}
          {check.id === "facts" && !check.passed && <>
            <small>待核实。核对正文中的数据、政策、产品条款或案例，确认事实状态并保存新版本后再批准。</small>
            {onReviewFacts && <button type="button" className="review-fact-action" onClick={onReviewFacts}>去核验事实</button>}
          </>}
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
          <strong className={failures ? "review-fail-text" : advisories ? "review-warning-text" : "review-pass-text"}>
            {failures ? `${failures} 项需修正` : advisories ? `${advisories} 项改稿提示` : "全部通过"}
          </strong>
        </div>
        {(rules.some(check => check.id === "sensitive_words") || wordSync) && onRefreshWords && (
          <div className="button-row">
            <button type="button" disabled={syncingWords} onClick={onRefreshWords}>
              {syncingWords ? "正在读取飞书词表…" : "更新飞书词表"}
            </button>
            {wordSync && <small role="status">{wordSync}</small>}
          </div>
        )}
        {groups.filter(group => group.items.length).map(group => (
          <div key={group.label} className="review-check-group">
            <h4>{group.label} <span>{group.items.length}</span></h4>
            {group.items.map(ruleItem)}
          </div>
        ))}
      </section>
      {overlap && <OverlapReport check={overlap} live={live} />}
    </div>
  );
}

interface EditableFields {
  draft_id?: string;
  version?: number;
  skill: string;
  title: string;
  body: string;
  reference?: string;
  cover?: string;
  publish_copy?: string;
  fact_status: string;
}

export function LiveReviewChecks({ data, onCleanFormat }: {
  data: EditableFields;
  onCleanFormat?: (fields: CleanedFields) => void;
}) {
  const body = JSON.stringify(data);
  const [result, setResult] = useState<{ body: string; checks?: ReviewCheck[]; error?: string }>();
  useEffect(() => {
    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      try {
        const report = await api<{ checks: ReviewCheck[] }>("/drafts/checks", { method: "POST", body, signal: controller.signal });
        if (!controller.signal.aborted) setResult({ body, checks: report.checks });
      } catch (error) {
        if (!controller.signal.aborted) setResult({ body, error: error instanceof Error ? error.message : "请稍后重试" });
      }
    }, 220);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [body]);

  if (result?.body !== body) return <p className="muted">正在检查当前改动…</p>;
  if (result.error) return <p className="error-text">检查暂不可用。{result.error}</p>;
  return <ReviewChecks checks={result.checks} onCleanFormat={onCleanFormat} live />;
}
