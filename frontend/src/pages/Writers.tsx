import { useEffect, useState } from "react";
import { SlidersHorizontal, ArrowRight } from "lucide-react";
import { api, type Row } from "../api";
import { Card } from "../components/ui";
import { type Ctx } from "../context";
import DefaultWriters from "./DefaultWriters";
import WriterProfiles from "./WriterProfiles";
import LeadEvalRulesModal from "./LeadEvalRulesModal";
import WritingEvolutionPanel from "./WritingEvolutionPanel";

export default function Writers({
  onRewrite,
  ...c
}: Ctx & { onRewrite: (writerId: string) => void }) {
  const [evalMeta, setEvalMeta] = useState<Row | null>(null);
  const [evalOpen, setEvalOpen] = useState(false);

  const loadEvalMeta = () => {
    api<Row>("/leads/evaluation-rules")
      .then((res) => setEvalMeta(res))
      .catch(() => {});
  };

  useEffect(() => {
    loadEvalMeta();
  }, [c.version]);

  const rubric = evalMeta?.rubric;
  const stats = evalMeta?.stats;

  return (
    <div className="ip-writer-page">
      <WriterProfiles c={c} onRewrite={onRewrite} />
      <div className="ip-writer-tools">
        <WritingEvolutionPanel {...c} />
        <details open>
          <summary>默认写手表达规则</summary>
          <DefaultWriters {...c} />
        </details>
        <Card
          title="客户线索评价体系"
          subtitle={
            rubric
              ? `当前启用：${rubric.name} · 自定义规则 ${rubric.custom_rules?.length || 0} 条 · 黑名单排除词 ${rubric.exclude_keywords?.length || 0} 个 · 有效门槛 ≥ ${rubric.min_effective_score} 分`
              : "按客户自身行业与成交标准配置 S/A/B/C 线索分级、命中词、黑名单与 AI 语义复判口径。"
          }
          action={
            <div className="button-row">
              <button type="button" className="primary" onClick={() => setEvalOpen(true)}>
                <SlidersHorizontal size={15} /> 配置评价体系
              </button>
              {c.can("materials") && (
                <button type="button" onClick={() => c.go("materials")}>
                  前往选题库查看评论 <ArrowRight size={14} />
                </button>
              )}
            </div>
          }
        >
          {stats ? (
            <div className="eval-summary-strip">
              <span>线索总量 <strong>{stats.total}</strong></span>
              <span>有效需求 <strong>{stats.effective}</strong></span>
              <span className="lead-grade-chip lead-grade-S">S级 {stats.grades?.S ?? 0}</span>
              <span className="lead-grade-chip lead-grade-A">A级 {stats.grades?.A ?? 0}</span>
              <span className="lead-grade-chip lead-grade-B">B级 {stats.grades?.B ?? 0}</span>
              <span className="lead-grade-chip lead-grade-C">C级 {stats.grades?.C ?? 0}</span>
              <span className="muted">灰区待 AI 复判：{stats.gray_zone_count ?? 0} 条</span>
            </div>
          ) : (
            <p className="muted" style={{ margin: 0 }}>
              支持一键套用行业模板、预览重算前后差异，并结合知识库《老板说明书》对灰区长评论做 AI 语义复判。
            </p>
          )}
        </Card>
      </div>
      {evalOpen && (
        <LeadEvalRulesModal
          c={c}
          onClose={() => setEvalOpen(false)}
          onSaved={loadEvalMeta}
        />
      )}
    </div>
  );
}
