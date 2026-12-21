import { useEffect, useState } from 'react';
import {
  ArrowRight,
  Award,
  CheckCircle2,
  Circle,
  Crown,
  Sparkles,
  Sprout,
  TrendingUp,
  Wand2,
} from 'lucide-react';
import { post, type Row } from '../api';
import { Modal, getError } from './ui';
import CartoonLoading from './CartoonLoading';
import type { Ctx } from '../context';

export type CareerStageId = 'novice' | 'rising' | 'veteran' | 'master';

export interface CareerStageMeta {
  id: CareerStageId;
  level: number;
  label: string;
  tagline: string;
  badgeTone: 'emerald' | 'blue' | 'amber' | 'violet';
  summary: string;
  personaMode: string;
  requiredCount: number;
}

export const CAREER_STAGE_LIST: CareerStageMeta[] = [
  {
    id: 'novice',
    level: 1,
    label: '初出茅庐',
    tagline: '行业新人 · 真诚拆解',
    badgeTone: 'emerald',
    summary: '无历史案例也能起号，仅需 4 项核心问题即可生成新人版老板说明书。',
    personaMode: '极简新人版（4 项核心）',
    requiredCount: 4,
  },
  {
    id: 'rising',
    level: 2,
    label: '渐入佳境',
    tagline: '实战成长 · 沉淀方法',
    badgeTone: 'blue',
    summary: '已有初步咨询答疑与内容产出，5 项核心问题聚焦方法论与常见避坑。',
    personaMode: '成长进阶版（5 项核心）',
    requiredCount: 5,
  },
  {
    id: 'veteran',
    level: 3,
    label: '久经打拼',
    tagline: '经验老手 · 案例说话',
    badgeTone: 'amber',
    summary: '深耕行业多年、实战案例扎实，6 项核心 + 背书立场打造高信任人设。',
    personaMode: '完整实战版（6 项核心）',
    requiredCount: 6,
  },
  {
    id: 'master',
    level: 4,
    label: '独当一面',
    tagline: '行业标杆 · 专家 IP',
    badgeTone: 'violet',
    summary: '具备顶层决策框架与强个人风格印记，完善全量 12 问打造标杆专家 IP。',
    personaMode: '旗舰专家版（全量 IP 体系）',
    requiredCount: 6,
  },
];

export function getCareerStageMeta(stage?: string | null): CareerStageMeta {
  const found = CAREER_STAGE_LIST.find((s) => s.id === stage);
  return found || CAREER_STAGE_LIST[0];
}

export function CareerStageIcon({ stage, size = 15 }: { stage?: string | null; size?: number }) {
  switch (stage) {
    case 'rising':
      return <TrendingUp size={size} />;
    case 'veteran':
      return <Award size={size} />;
    case 'master':
      return <Crown size={size} />;
    default:
      return <Sprout size={size} />;
  }
}

export function CareerStageBadge({
  stage,
  canUpgrade,
  onClick,
  compact = false,
}: {
  stage?: string | null;
  canUpgrade?: boolean;
  onClick?: () => void;
  compact?: boolean;
}) {
  const meta = getCareerStageMeta(stage);
  const cls = `career-stage-pill tone-${meta.badgeTone}${compact ? ' is-compact' : ''}${canUpgrade ? ' has-upgrade' : ''}`;
  const content = (
    <>
      <CareerStageIcon stage={meta.id} size={compact ? 13 : 14} />
      <span>Lv.{meta.level} {meta.label}</span>
      {canUpgrade && <span className="career-upgrade-dot">可升级</span>}
    </>
  );
  if (onClick) {
    return (
      <button
        type="button"
        className={cls}
        onClick={onClick}
        title={canUpgrade ? `当前「${meta.label}」，内容沉淀已达晋级标准，点击查看成长升级建议` : `当前职业级别：${meta.label}（${meta.personaMode}），点击管理人设`}
      >
        {content}
      </button>
    );
  }
  return <span className={cls}>{content}</span>;
}

interface CareerGrowthModalProps {
  c: Ctx;
  open: boolean;
  onClose: () => void;
  writerId?: string;
  writerVersion?: number;
  onApplied?: (result: { profile: Row; writer?: Row | null }) => void;
}

export function CareerGrowthModal({
  c,
  open,
  onClose,
  writerId,
  writerVersion,
  onApplied,
}: CareerGrowthModalProps) {
  const [loading, setLoading] = useState(false);
  const [aiLoading, setAiLoading] = useState(false);
  const [applying, setApplying] = useState(false);
  const [error, setError] = useState('');
  const [report, setReport] = useState<Row | null>(null);
  const [targetStage, setTargetStage] = useState<CareerStageId>('rising');
  const [editedAnswers, setEditedAnswers] = useState<Record<string, string>>({});
  const [selectedKeys, setSelectedKeys] = useState<Record<string, boolean>>({});

  async function runAnalyze(opts?: { useLlm?: boolean; stageOverride?: CareerStageId }) {
    const useLlm = Boolean(opts?.useLlm);
    if (useLlm) setAiLoading(true);
    else setLoading(true);
    setError('');
    try {
      const res: Row = await post('/career/analyze', {
        use_llm: useLlm,
        target_stage: opts?.stageOverride || null,
      });
      setReport(res);
      const prop = res?.upgrade_proposal || {};
      const nextTarget = (prop.target_stage || res?.recommended_stage || 'rising') as CareerStageId;
      setTargetStage(nextTarget);
      const suggested: Record<string, string> = prop.suggested_answers || {};
      setEditedAnswers({ ...suggested });
      const initChecked: Record<string, boolean> = {};
      Object.keys(suggested).forEach((k) => {
        initChecked[k] = true;
      });
      setSelectedKeys(initChecked);
    } catch (err) {
      setError(getError(err));
    } finally {
      setLoading(false);
      setAiLoading(false);
    }
  }

  useEffect(() => {
    if (!open) return;
    void runAnalyze();
  }, [open]);

  if (!open) return null;

  const curMeta = getCareerStageMeta(report?.stage || c.me.career?.stage);
  const targetMeta = getCareerStageMeta(targetStage);
  const metrics: Row = report?.metrics || {};
  const diffItems: Array<{ index: number; label: string; before: string; after: string }> =
    report?.upgrade_proposal?.diff_items || [];
  const milestones: Array<{ label: string; current: number; target: number; done: boolean }> =
    report?.milestones || [];
  const topTopics: string[] = report?.top_topics || [];
  const strengths: string[] = report?.strengths || [];
  const nextActions: string[] = report?.next_actions || [];
  const stageHistory: Row[] = report?.stage_history || [];

  async function applyUpgrade() {
    if (applying) return;
    setApplying(true);
    setError('');
    try {
      const answersPatch: Record<string, string> = {};
      for (const item of diffItems) {
        const key = String(item.index);
        if (selectedKeys[key] && (editedAnswers[key] || '').trim()) {
          answersPatch[key] = editedAnswers[key].trim();
        }
      }
      const res: { profile: Row; writer?: Row | null } | null = await c.run(
        () =>
          post('/career/apply-upgrade', {
            target_stage: targetStage,
            writer_id: writerId || report?.writer_id || null,
            expected_version: writerId ? writerVersion : report?.writer_version || null,
            answers_patch: answersPatch,
            regenerate_manual: true,
          }),
        `已升级至「${targetMeta.label}」${Object.keys(answersPatch).length ? '并同步更新老板说明书' : ''}`,
      );
      if (res) {
        onApplied?.(res);
        onClose();
      }
    } catch (err) {
      setError(getError(err));
    } finally {
      setApplying(false);
    }
  }

  return (
    <Modal title="内容沉淀分析 & 老板人设成长升级" onClose={onClose} className="career-growth-modal">
      {loading && !report ? (
        <CartoonLoading compact text="正在分析你参与过的稿件、手改记录、选题与客户线索…" />
      ) : error && !report ? (
        <div className="button-row">
          <p className="error-text" role="alert">{error}</p>
          <button type="button" onClick={() => void runAnalyze()}>重试分析</button>
        </div>
      ) : report ? (
        <div className="career-modal-body">
          {/* Top summary & progress */}
          <div className="career-summary-banner">
            <div className="career-summary-left">
              <div className="career-summary-badges">
                <CareerStageBadge stage={report.stage} />
                {report.next_stage && (
                  <>
                    <ArrowRight size={14} className="muted" />
                    <CareerStageBadge stage={report.next_stage} />
                  </>
                )}
                {report.can_upgrade && (
                  <span className="badge good">已达到「{report.recommended_label}」晋级标准</span>
                )}
              </div>
              <div className="career-score-row">
                <strong>当前成长值：{report.growth_score ?? 0} 分</strong>
                <span className="muted">
                  {report.next_label
                    ? `距离「${report.next_label}」综合进度 ${report.progress_percent ?? 0}%`
                    : '已达到最高资历等级'}
                </span>
              </div>
              <progress className="career-progress-bar" max={100} value={report.progress_percent ?? 0} />
            </div>
            <button
              type="button"
              disabled={aiLoading || loading || applying}
              onClick={() => void runAnalyze({ useLlm: true, stageOverride: targetStage })}
              title="结合你的历史定稿与手改记录，调用大模型深度润色升级人设草稿"
            >
              <Wand2 size={14} />
              {aiLoading ? 'AI 深度提炼中…' : 'AI 深度提炼人设'}
            </button>
          </div>

          {/* Metrics grid */}
          <div className="career-metrics-grid">
            <div className="career-metric-box">
              <span>过审稿件</span>
              <strong>{metrics.drafts_approved ?? 0}</strong>
            </div>
            <div className="career-metric-box">
              <span>手改打磨</span>
              <strong>{metrics.manual_edits_count ?? 0}</strong>
            </div>
            <div className="career-metric-box">
              <span>媒体 / 发布</span>
              <strong>{metrics.published_or_assets_count ?? 0}</strong>
            </div>
            <div className="career-metric-box">
              <span>参与素材</span>
              <strong>{metrics.materials_count ?? 0}</strong>
            </div>
            <div className="career-metric-box">
              <span>沉淀知识</span>
              <strong>{metrics.knowledge_docs_count ?? 0}</strong>
            </div>
            <div className="career-metric-box">
              <span>线索 / 客户</span>
              <strong>{(metrics.reviewed_leads_count ?? 0) + (metrics.crm_customers_count ?? 0)}</strong>
            </div>
          </div>

          {/* Topics + Milestones */}
          <div className="career-insights-grid">
            <div className="career-insight-panel">
              <h4>晋级里程碑检查</h4>
              <ul className="career-milestone-list">
                {milestones.map((m, idx) => (
                  <li key={idx} className={m.done ? 'is-done' : ''}>
                    {m.done ? <CheckCircle2 size={14} /> : <Circle size={14} />}
                    <span>{m.label}</span>
                    <small>{m.current}/{m.target}</small>
                  </li>
                ))}
              </ul>
            </div>
            <div className="career-insight-panel">
              <h4>系统内部分析结论</h4>
              {topTopics.length > 0 && (
                <div className="career-topic-chips">
                  <span className="muted">高频深耕领域：</span>
                  {topTopics.map((t) => (
                    <span key={t} className="badge">{t}</span>
                  ))}
                </div>
              )}
              {report.upgrade_proposal?.ai_insight && (
                <p className="career-ai-insight">
                  <Sparkles size={13} /> {report.upgrade_proposal.ai_insight}
                </p>
              )}
              <ul className="career-bullet-list">
                {strengths.map((s, idx) => <li key={`s-${idx}`}>{s}</li>)}
              </ul>
              {nextActions.length > 0 && (
                <div className="career-next-actions">
                  <strong>下一步成长建议：</strong>
                  <ul>
                    {nextActions.slice(0, 3).map((a, idx) => <li key={`n-${idx}`}>{a}</li>)}
                  </ul>
                </div>
              )}
            </div>
          </div>

          {/* Upgrade target picker + diff editor */}
          <div className="career-upgrade-editor">
            <div className="career-upgrade-editor-head">
              <div>
                <h4>
                  {report.writer_name
                    ? `一键升级老板档案「${report.writer_name}」`
                    : '选择升级后的目标职业级别与人设建议'}
                </h4>
                <small className="muted">
                  严格基于你在系统内参与过的真实内容提炼，绝不编造虚假年限或案例；勾选并可自由微调后一键应用。
                </small>
              </div>
              <div className="career-target-select-wrap">
                <label htmlFor="career-target-stage-select">目标级别：</label>
                <select
                  id="career-target-stage-select"
                  value={targetStage}
                  disabled={loading || aiLoading || applying}
                  onChange={(e) => {
                    const next = e.target.value as CareerStageId;
                    setTargetStage(next);
                    void runAnalyze({ stageOverride: next });
                  }}
                >
                  {CAREER_STAGE_LIST.map((s) => (
                    <option key={s.id} value={s.id}>
                      Lv.{s.level} {s.label} · {s.personaMode}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            {diffItems.length > 0 && (
              <div className="career-diff-list">
                {diffItems.map((item) => {
                  const key = String(item.index);
                  const checked = Boolean(selectedKeys[key]);
                  return (
                    <div key={key} className={`career-diff-card${checked ? ' is-selected' : ''}`}>
                      <label className="career-diff-check">
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={(e) => setSelectedKeys((prev) => ({ ...prev, [key]: e.target.checked }))}
                        />
                        <strong>{item.label}</strong>
                      </label>
                      <div className="career-diff-before">
                        <span>原内容：</span>
                        <span>{item.before}</span>
                      </div>
                      <textarea
                        rows={2}
                        disabled={!checked || applying}
                        value={editedAnswers[key] ?? item.after}
                        onChange={(e) => setEditedAnswers((prev) => ({ ...prev, [key]: e.target.value }))}
                      />
                    </div>
                  );
                })}
              </div>
            )}
          </div>

          {stageHistory.length > 0 && (
            <details className="career-history-details">
              <summary>查看职业成长履历（{stageHistory.length} 条记录）</summary>
              <ul>
                {[...stageHistory].reverse().map((h, idx) => {
                  const fromLabel = h.from_stage ? getCareerStageMeta(h.from_stage).label : '初始设定';
                  const toLabel = getCareerStageMeta(h.to_stage).label;
                  return (
                    <li key={idx}>
                      <strong>{fromLabel} → {toLabel}</strong>
                      <span> · {h.reason || '阶段调整'}</span>
                      {h.at && <small className="muted">（{String(h.at).slice(0, 10)}）</small>}
                    </li>
                  );
                })}
              </ul>
            </details>
          )}

          {error && <p className="error-text" role="alert">{error}</p>}

          <div className="modal-actions">
            <button type="button" disabled={applying} onClick={onClose}>暂不升级</button>
            <button
              type="button"
              className="primary"
              disabled={applying || loading || aiLoading}
              onClick={() => void applyUpgrade()}
            >
              <Sparkles size={15} />
              {applying
                ? '正在升级并同步说明书…'
                : targetStage === curMeta.id
                  ? `更新「${targetMeta.label}」老板人设`
                  : `升级至「${targetMeta.label}」并同步人设`}
            </button>
          </div>
        </div>
      ) : null}
    </Modal>
  );
}
