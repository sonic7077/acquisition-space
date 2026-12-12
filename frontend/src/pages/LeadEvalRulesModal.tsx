import { useEffect, useState, type FormEvent } from "react";
import { Plus, Trash2, Eye, Save, Sparkles, RotateCcw } from "lucide-react";
import { api, post, type Row } from "../api";
import { Field, Modal, Notice, getError } from "../components/ui";
import CartoonLoading from "../components/CartoonLoading";
import { type Ctx } from "../context";

const GRADES = ["S", "A", "B", "C"] as const;
const INTENTS = ["问方案", "问价格", "要资料", "无关", "待核实"];
const TYPES = ["需求", "追问", "共鸣", "反对", "待核实"];

function parseWords(raw: string): string[] {
  return Array.from(
    new Set(
      raw
        .split(/[\n,，、;；]+/)
        .map((s) => s.trim())
        .filter(Boolean),
    ),
  );
}

function joinWords(arr?: string[]): string {
  return Array.isArray(arr) ? arr.join("、") : "";
}

interface CustomRuleDraft {
  id: string;
  name: string;
  grade: "S" | "A" | "B" | "C";
  score: number;
  intent: string;
  content_type: string;
  effective: boolean;
  keywordsText: string;
  comboKeywordsText: string;
  description: string;
}

interface RubricDraft {
  preset_id: string;
  name: string;
  industry: string;
  min_effective_score: number;
  enable_base_rules: boolean;
  grade_thresholds: { S: number; A: number; B: number };
  excludeText: string;
  custom_rules: CustomRuleDraft[];
  ai_review_criteria: string;
}

function toDraft(r: Row): RubricDraft {
  const th = r.grade_thresholds || {};
  return {
    preset_id: String(r.preset_id || "custom"),
    name: String(r.name || "自定义评价体系"),
    industry: String(r.industry || ""),
    min_effective_score: Number(r.min_effective_score ?? 2),
    enable_base_rules: r.enable_base_rules !== false,
    grade_thresholds: {
      S: Number(th.S ?? 5),
      A: Number(th.A ?? 3),
      B: Number(th.B ?? 2),
    },
    excludeText: joinWords(r.exclude_keywords),
    custom_rules: (Array.isArray(r.custom_rules) ? r.custom_rules : []).map((item: Row, idx: number) => ({
      id: String(item.id || `rule-${idx + 1}`),
      name: String(item.name || ""),
      grade: (GRADES.includes(item.grade) ? item.grade : "A") as "S" | "A" | "B" | "C",
      score: Number(item.score ?? 3),
      intent: String(item.intent || "问方案"),
      content_type: String(item.content_type || "需求"),
      effective: item.effective !== false,
      keywordsText: joinWords(item.keywords),
      comboKeywordsText: joinWords(item.combo_keywords),
      description: String(item.description || ""),
    })),
    ai_review_criteria: String(r.ai_review_criteria || ""),
  };
}

function toPayload(d: RubricDraft) {
  return {
    preset_id: d.preset_id || "custom",
    name: d.name.trim() || "自定义评价体系",
    industry: d.industry.trim(),
    min_effective_score: Number(d.min_effective_score) || 2,
    enable_base_rules: Boolean(d.enable_base_rules),
    grade_thresholds: {
      S: Number(d.grade_thresholds.S) || 5,
      A: Number(d.grade_thresholds.A) || 3,
      B: Number(d.grade_thresholds.B) || 2,
    },
    exclude_keywords: parseWords(d.excludeText),
    custom_rules: d.custom_rules
      .map((r) => ({
        id: r.id,
        name: r.name.trim(),
        grade: r.grade,
        score: Number(r.score) || 0,
        intent: r.intent,
        content_type: r.content_type,
        effective: r.effective,
        keywords: parseWords(r.keywordsText),
        combo_keywords: parseWords(r.comboKeywordsText),
        description: r.description.trim(),
      }))
      .filter((r) => r.name && r.keywords.length > 0),
    ai_review_criteria: d.ai_review_criteria.trim(),
  };
}

export default function LeadEvalRulesModal({
  c,
  onClose,
  onSaved,
}: {
  c: Ctx;
  onClose: () => void;
  onSaved?: () => void;
}) {
  const [loading, setLoading] = useState(true);
  const [presets, setPresets] = useState<Row[]>([]);
  const [ownerManualTitle, setOwnerManualTitle] = useState("");
  const [draft, setDraft] = useState<RubricDraft | null>(null);
  const [preview, setPreview] = useState<Row | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  useEffect(() => {
    let active = true;
    setLoading(true);
    api<Row>("/leads/evaluation-rules")
      .then((res) => {
        if (!active) return;
        setPresets(Array.isArray(res.presets) ? res.presets : []);
        setOwnerManualTitle(String(res.owner_manual_title || ""));
        setDraft(toDraft(res.rubric || {}));
      })
      .catch((e) => {
        if (active) setErr(getError(e));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  function applyPreset(p: Row) {
    setDraft(toDraft(p));
    setPreview(null);
    setErr("");
  }

  function resetSystemDefault() {
    setDraft({
      preset_id: "default",
      name: "系统默认评价体系",
      industry: "通用 / 保险咨询",
      min_effective_score: 2,
      enable_base_rules: true,
      grade_thresholds: { S: 5, A: 3, B: 2 },
      excludeText: "",
      custom_rules: [],
      ai_review_criteria:
        "结合《老板说明书》中的目标客群、主营产品和禁区，重点识别真实询价、求方案、带自身处境咨询或索取资料的潜在客户；排除同行灌水、招聘广告、@AI助手总结和纯情绪吐槽。",
    });
    setPreview(null);
  }

  function addRule() {
    if (!draft) return;
    setDraft({
      ...draft,
      custom_rules: [
        ...draft.custom_rules,
        {
          id: `rule-${Date.now()}`,
          name: "",
          grade: "A",
          score: 4,
          intent: "问方案",
          content_type: "需求",
          effective: true,
          keywordsText: "",
          comboKeywordsText: "",
          description: "",
        },
      ],
    });
    setPreview(null);
  }

  function updateRule(idx: number, patchRule: Partial<CustomRuleDraft>) {
    if (!draft) return;
    setDraft({
      ...draft,
      custom_rules: draft.custom_rules.map((r, i) => (i === idx ? { ...r, ...patchRule } : r)),
    });
    setPreview(null);
  }

  function removeRule(idx: number) {
    if (!draft) return;
    setDraft({
      ...draft,
      custom_rules: draft.custom_rules.filter((_, i) => i !== idx),
    });
    setPreview(null);
  }

  async function runPreview() {
    if (!draft || busy) return;
    setBusy(true);
    setErr("");
    try {
      const res = await post("/leads/evaluation-rules/preview", toPayload(draft));
      setPreview(res);
    } catch (e) {
      setErr(getError(e));
    } finally {
      setBusy(false);
    }
  }

  async function handleSave(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!draft || busy) return;
    setBusy(true);
    setErr("");
    try {
      await c.run(async () => {
        await api("/leads/evaluation-rules", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(toPayload(draft)),
        });
        await post("/comments/analyze", {});
      }, "客户线索评价体系已保存，并已按新标准重算全部线索（人工标注已保留）");
      onSaved?.();
      onClose();
    } catch (ex) {
      setErr(getError(ex));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal title="客户线索自定义评价体系" onClose={() => { if (!busy) onClose(); }}>
      {loading || !draft ? (
        <CartoonLoading compact text="正在加载评价体系配置…" />
      ) : (
        <form className="eval-rubric-form" onSubmit={handleSave}>
          <Notice>
            按客户自身行业与转化漏斗定制线索分级、得分权重、命中词与黑名单；本地规则毫秒跑批（0 Token），灰区长评论可结合
            {ownerManualTitle ? `《${ownerManualTitle}》` : "《老板说明书》"}执行 AI 语义复判。
          </Notice>

          <div className="eval-presets-bar">
            <span className="muted">行业预设模板：</span>
            {presets.map((p) => (
              <button
                key={p.preset_id}
                type="button"
                className={draft.preset_id === p.preset_id ? "primary" : undefined}
                disabled={busy}
                onClick={() => applyPreset(p)}
              >
                {p.name}
              </button>
            ))}
            <button type="button" disabled={busy} onClick={resetSystemDefault}>
              <RotateCcw size={13} /> 恢复默认
            </button>
          </div>

          <div className="form-grid">
            <Field label="评价体系名称">
              <input
                aria-label="评价体系名称"
                required
                maxLength={80}
                value={draft.name}
                onChange={(e) => setDraft({ ...draft, name: e.target.value })}
              />
            </Field>
            <Field label="适用行业">
              <input
                aria-label="适用行业"
                maxLength={80}
                placeholder="例如：保险咨询 / 教培 / 家装"
                value={draft.industry}
                onChange={(e) => setDraft({ ...draft, industry: e.target.value })}
              />
            </Field>
          </div>

          <div className="eval-thresholds-grid">
            <Field label="有效需求最低分（1–5）">
              <input
                aria-label="有效需求最低分"
                type="number"
                min={1}
                max={5}
                value={draft.min_effective_score}
                onChange={(e) => setDraft({ ...draft, min_effective_score: Number(e.target.value) || 2 })}
              />
            </Field>
            <Field label="S级门槛分">
              <input
                aria-label="S级门槛分"
                type="number"
                min={2}
                max={5}
                value={draft.grade_thresholds.S}
                onChange={(e) =>
                  setDraft({ ...draft, grade_thresholds: { ...draft.grade_thresholds, S: Number(e.target.value) || 5 } })
                }
              />
            </Field>
            <Field label="A级门槛分">
              <input
                aria-label="A级门槛分"
                type="number"
                min={1}
                max={5}
                value={draft.grade_thresholds.A}
                onChange={(e) =>
                  setDraft({ ...draft, grade_thresholds: { ...draft.grade_thresholds, A: Number(e.target.value) || 3 } })
                }
              />
            </Field>
            <Field label="B级门槛分">
              <input
                aria-label="B级门槛分"
                type="number"
                min={1}
                max={5}
                value={draft.grade_thresholds.B}
                onChange={(e) =>
                  setDraft({ ...draft, grade_thresholds: { ...draft.grade_thresholds, B: Number(e.target.value) || 2 } })
                }
              />
            </Field>
          </div>

          <label className="check-row" style={{ marginBottom: 10 }}>
            <input
              type="checkbox"
              checked={draft.enable_base_rules}
              onChange={(e) => setDraft({ ...draft, enable_base_rules: e.target.checked })}
            />
            <span>未命中自定义规则时，启用系统内置基础规则兜底</span>
          </label>

          <div className="section-head" style={{ marginTop: 8 }}>
            <h3>自定义分类规则 · {draft.custom_rules.length}</h3>
            <button type="button" disabled={busy} onClick={addRule}>
              <Plus size={14} /> 新增规则
            </button>
          </div>

          {draft.custom_rules.length === 0 ? (
            <p className="muted" style={{ marginTop: 4 }}>
              当前未添加自定义规则（将按系统内置优化规则运行）；可点击上方「行业预设模板」一键加载，或点「新增规则」自定义。
            </p>
          ) : (
            <div className="eval-rules-list">
              {draft.custom_rules.map((rule, idx) => (
                <div className="eval-rule-card" key={rule.id}>
                  <div className="eval-rule-card-head">
                    <input
                      aria-label={`规则${idx + 1}名称`}
                      placeholder="规则名称，如：带病核保高意向"
                      required
                      maxLength={60}
                      value={rule.name}
                      onChange={(e) => updateRule(idx, { name: e.target.value })}
                    />
                    <select
                      aria-label={`规则${idx + 1}等级`}
                      value={rule.grade}
                      onChange={(e) => updateRule(idx, { grade: e.target.value as "S" | "A" | "B" | "C" })}
                    >
                      {GRADES.map((g) => (
                        <option key={g} value={g}>
                          {g} 级
                        </option>
                      ))}
                    </select>
                    <input
                      aria-label={`规则${idx + 1}分值`}
                      type="number"
                      min={0}
                      max={5}
                      style={{ width: 72 }}
                      value={rule.score}
                      onChange={(e) => updateRule(idx, { score: Number(e.target.value) || 0 })}
                    />
                    <select
                      aria-label={`规则${idx + 1}意向`}
                      value={rule.intent}
                      onChange={(e) => updateRule(idx, { intent: e.target.value })}
                    >
                      {INTENTS.map((it) => (
                        <option key={it} value={it}>
                          {it}
                        </option>
                      ))}
                    </select>
                    <select
                      aria-label={`规则${idx + 1}类型`}
                      value={rule.content_type}
                      onChange={(e) => updateRule(idx, { content_type: e.target.value })}
                    >
                      {TYPES.map((tp) => (
                        <option key={tp} value={tp}>
                          {tp}
                        </option>
                      ))}
                    </select>
                    <button
                      type="button"
                      className="text-button"
                      aria-label={`删除规则${idx + 1}`}
                      onClick={() => removeRule(idx)}
                    >
                      <Trash2 size={14} />
                    </button>
                  </div>
                  <div className="form-grid" style={{ marginTop: 8 }}>
                    <Field label="正向命中词（顿号/逗号分隔，命中任意一个）">
                      <input
                        aria-label={`规则${idx + 1}正向命中词`}
                        required
                        placeholder="如：结节、高血压、糖尿病、核保"
                        value={rule.keywordsText}
                        onChange={(e) => updateRule(idx, { keywordsText: e.target.value })}
                      />
                    </Field>
                    <Field label="组合触发词（可选：填了则需同时命中）">
                      <input
                        aria-label={`规则${idx + 1}组合触发词`}
                        placeholder="如：能买、投保、推荐、怎么配"
                        value={rule.comboKeywordsText}
                        onChange={(e) => updateRule(idx, { comboKeywordsText: e.target.value })}
                      />
                    </Field>
                  </div>
                  <Field label="规则说明（同时供 AI 语义复判参考）">
                    <input
                      maxLength={240}
                      placeholder="说明此类线索的业务价值与判定口径"
                      value={rule.description}
                      onChange={(e) => updateRule(idx, { description: e.target.value })}
                    />
                  </Field>
                </div>
              ))}
            </div>
          )}

          <Field label="全局黑名单排除词（命中直接判 C 级 / 无关，顿号或逗号分隔）">
            <textarea
              aria-label="全局黑名单排除词"
              rows={2}
              placeholder="例如：@豆包、@deepseek、招聘、业务经理、六险二金、资源互换、建议全国推广"
              value={draft.excludeText}
              onChange={(e) => {
                setDraft({ ...draft, excludeText: e.target.value });
                setPreview(null);
              }}
            />
          </Field>

          <Field label="AI 语义复判口径（结合老板说明书用于灰区/长评论精准定级）">
            <textarea
              aria-label="AI 语义复判口径"
              rows={3}
              maxLength={1500}
              value={draft.ai_review_criteria}
              onChange={(e) => setDraft({ ...draft, ai_review_criteria: e.target.value })}
            />
          </Field>

          {preview && (
            <div className="eval-preview-diff">
              <div className="eval-preview-head">
                <strong>
                  <Sparkles size={14} /> 预览重算对比（共 {preview.total} 条线索，将变更 {preview.changed_total} 条）
                </strong>
                <span>
                  有效需求：{preview.before_effective} → <strong>{preview.after_effective}</strong>
                </span>
              </div>
              <div className="eval-preview-grades">
                {GRADES.map((g) => (
                  <span key={g} className={`lead-grade-chip lead-grade-${g}`}>
                    {g}级：{preview.before_grades?.[g] ?? 0} → {preview.after_grades?.[g] ?? 0}
                  </span>
                ))}
              </div>
              {preview.changed_samples?.length > 0 && (
                <ul className="eval-preview-samples">
                  {preview.changed_samples.slice(0, 6).map((s: Row) => (
                    <li key={s.id}>
                      <span className="muted">「{s.body}」</span>
                      <span>
                        {s.before.grade}级({s.before.intent}) → <strong>{s.after.grade}级({s.after.intent})</strong>
                        {s.after.matched_rule ? ` · ${s.after.matched_rule}` : ""}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}

          {err && (
            <p role="alert" className="error-text">
              {err}
            </p>
          )}

          <div className="modal-actions">
            <button type="button" disabled={busy} onClick={runPreview}>
              <Eye size={14} /> {busy ? "计算中…" : "预览重算效果"}
            </button>
            <button className="primary" type="submit" disabled={busy}>
              <Save size={14} /> {busy ? "保存中…" : "保存并重算全部线索"}
            </button>
          </div>
        </form>
      )}
    </Modal>
  );
}
