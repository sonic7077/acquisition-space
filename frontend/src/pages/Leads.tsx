import { useEffect, useState, type FormEvent } from "react";
import { Search, Plus, SlidersHorizontal, Sparkles } from "lucide-react";
import { api, patch, post, type Row } from "../api";
import { Card, Field, Modal, Notice, STATE, getError } from "../components/ui";
import CartoonLoading from "../components/CartoonLoading";
import { useRowsState, type Ctx } from "../context";
import LeadTree from "./LeadTree";
import LeadEvalRulesModal from "./LeadEvalRulesModal";

const TYPES = ["需求", "反对", "追问", "共鸣", "待核实"];
const INTENTS = ["问价格", "要资料", "问方案", "无关", "待核实", "有意向"];
const GRADES = ["S", "A", "B", "C"];
const FOLLOWUP = ["new", "待回复", "已回复", "咨询中", "已成交", "已流失"];

export default function Leads(c: Ctx) {
  const { rows, loading, error, reload } = useRowsState("/records/leads", c.version);
  const [evalMeta, setEvalMeta] = useState<Row | null>(null);
  const [query, setQuery] = useState("");
  const [intent, setIntent] = useState("all");
  const [contentType, setContentType] = useState("all");
  const [leadType, setLeadType] = useState("all");
  const [grade, setGrade] = useState("all");
  const [grayOnly, setGrayOnly] = useState(false);
  const [editing, setEditing] = useState<Row | null>(null);
  const [topicLead, setTopicLead] = useState<Row | null>(null);
  const [rulesOpen, setRulesOpen] = useState(false);
  const [aiModalOpen, setAiModalOpen] = useState(false);
  const [aiScope, setAiScope] = useState<"gray_zone" | "unreviewed">("gray_zone");
  const [aiLimit, setAiLimit] = useState(15);
  const [aiBusy, setAiBusy] = useState(false);
  const [aiResult, setAiResult] = useState<Row | null>(null);
  const [aiError, setAiError] = useState("");
  const [saving, setSaving] = useState(false);

  const loadEvalMeta = () => {
    api<Row>("/leads/evaluation-rules")
      .then((res) => setEvalMeta(res))
      .catch(() => {});
  };

  useEffect(() => {
    loadEvalMeta();
  }, [c.version]);

  const rubric = evalMeta?.rubric || null;
  const grayZoneCount = rows.filter((r) => r.needs_ai_review).length;
  const aiReviewedCount = rows.filter((r) => r.ai_reviewed).length;
  const gradeCounts = {
    S: rows.filter((r) => r.lead_grade === "S").length,
    A: rows.filter((r) => r.lead_grade === "A").length,
    B: rows.filter((r) => r.lead_grade === "B").length,
    C: rows.filter((r) => (r.lead_grade || "C") === "C").length,
  };

  async function saveLead(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!editing) return;
    const data = Object.fromEntries(new FormData(event.currentTarget));
    for (const field of ["content_type", "intent", "lead_grade"]) {
      if (!data[field] || data[field] === editing[field]) delete data[field];
    }
    setSaving(true);
    try {
      await c.run(async () => {
        if (editing.id) await patch("/records/leads/" + editing.id, data);
        else await post("/records/leads", data);
        setEditing(null);
      }, "线索已保存");
    } finally {
      setSaving(false);
    }
  }

  async function createTopic(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!topicLead) return;
    const title = String(new FormData(event.currentTarget).get("title") ?? "").trim();
    if (!title) return;
    setSaving(true);
    try {
      const draft = await c.run(
        () =>
          post("/drafts", {
            need_id: topicLead.id,
            title,
            body: "",
            skill: "original-video-writer",
          }),
        "已创建选题稿并关联来源线索",
      );
      if (draft) {
        setTopicLead(null);
        c.go("drafts", draft.id);
      }
    } finally {
      setSaving(false);
    }
  }

  async function runBatchAiReview(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (aiBusy) return;
    setAiBusy(true);
    setAiError("");
    setAiResult(null);
    try {
      const res = await post("/leads/ai-review", {
        scope: aiScope,
        limit: aiLimit,
      });
      setAiResult(res);
      reload();
      loadEvalMeta();
      c.notify(
        res.reviewed > 0
          ? `AI 语义复判完成，已精准定级 ${res.reviewed} 条线索`
          : res.notice || "暂无待复判线索",
      );
    } catch (ex) {
      setAiError(getError(ex));
    } finally {
      setAiBusy(false);
    }
  }

  async function runSingleAiReview(lead: Row) {
    if (!lead?.id || aiBusy) return;
    setAiBusy(true);
    try {
      const res = await c.run(
        () => post("/leads/ai-review", { lead_ids: [lead.id], scope: "selected", limit: 1 }),
        "单条线索 AI 语义复判已完成",
      );
      if (res) {
        reload();
        loadEvalMeta();
      }
    } finally {
      setAiBusy(false);
    }
  }

  return (
    <>
      <Card
        title="来源博主与客户线索"
        subtitle={
          loading && !rows.length
            ? "正在读取客户线索…"
            : `共 ${rows.length} 条 · 有效需求 ${rows.filter((r) => r.effective_demand).length} 条 · S级 ${gradeCounts.S} / A级 ${gradeCounts.A} / B级 ${gradeCounts.B} · 已AI复判 ${aiReviewedCount} 条`
        }
        action={
          <div className="button-row">
            <button type="button" onClick={() => setRulesOpen(true)}>
              <SlidersHorizontal size={15} /> 评价体系配置
            </button>
            <button
              type="button"
              onClick={() => {
                setAiResult(null);
                setAiError("");
                setAiModalOpen(true);
              }}
            >
              <Sparkles size={15} /> AI 语义复判{grayZoneCount > 0 ? `（灰区 ${grayZoneCount}）` : ""}
            </button>
            <button className="primary" onClick={() => setEditing({})}>
              <Plus size={16} /> 新增线索
            </button>
          </div>
        }
      >
        <details className="lead-standards">
          <summary>
            当前评价体系：{rubric?.name || "系统默认评价体系"}
            {rubric
              ? ` · 自定义规则 ${rubric.custom_rules?.length || 0} 条 · 排除词 ${rubric.exclude_keywords?.length || 0} 个 · 有效门槛 ≥ ${rubric.min_effective_score} 分`
              : ""}
          </summary>
          <p>
            <strong>分层判定顺序</strong>：① 人工修正标签最高优先（重分析永久保留）→ ② 已完成的 AI 语义复判 → ③ 客户自定义黑名单排除词 → ④ 客户自定义分类规则（按分值从高到低匹配）→ ⑤ 内置基础规则兜底。
          </p>
          <p>
            <strong>分级与有效需求</strong>：S 级（≥{rubric?.grade_thresholds?.S ?? 5}分 · 高意向优先跟进）、A 级（≥{rubric?.grade_thresholds?.A ?? 3}分 · 重点咨询）、B 级（≥{rubric?.grade_thresholds?.B ?? 2}分 · 索资料潜客）、C 级（无关/待核实）。得分 ≥ {rubric?.min_effective_score ?? 2} 且非反对即计入有效需求。
          </p>
          <p>
            <strong>AI 语义复判（档位 3）</strong>：针对字数较长、仅凭宽泛问号命中或待核实的「灰区评论」，自动结合知识库
            {evalMeta?.owner_manual_title ? `《${evalMeta.owner_manual_title}》` : "《老板说明书》"}
            与您的自定义评价体系做精准语义复判。
          </p>
        </details>

        <div className="ops-filter-tabs" role="tablist" aria-label="线索等级筛选" style={{ marginTop: 10 }}>
          <button
            type="button"
            className={`ops-filter-pill ${grade === "all" && !grayOnly ? "active" : ""}`}
            onClick={() => {
              setGrade("all");
              setGrayOnly(false);
            }}
          >
            全部等级 <span>{rows.length}</span>
          </button>
          {GRADES.map((g) => (
            <button
              key={g}
              type="button"
              className={`ops-filter-pill ${grade === g ? "active" : ""}`}
              onClick={() => {
                setGrade(g);
                setGrayOnly(false);
              }}
            >
              {g} 级 <span>{gradeCounts[g as keyof typeof gradeCounts]}</span>
            </button>
          ))}
          <button
            type="button"
            className={`ops-filter-pill ${grayOnly ? "active" : ""}`}
            onClick={() => {
              setGrayOnly((v) => !v);
              setGrade("all");
            }}
          >
            灰区待复判 <span>{grayZoneCount}</span>
          </button>
        </div>

        <div className="toolbar">
          <div className="tabs" aria-label="客户意向筛选">
            {["all", ...INTENTS].map((value) => (
              <button
                key={value}
                className={intent === value ? "active" : ""}
                onClick={() => setIntent(value)}
              >
                {value === "all" ? "全部" : value}
              </button>
            ))}
          </div>
          <select aria-label="线索类型" value={leadType} onChange={(e) => setLeadType(e.target.value)}>
            <option value="all">全部线索与评论</option>
            <option value="research">研究评论</option>
            <option value="contactable">人工登记/已标记</option>
          </select>
          <select aria-label="评论类型筛选" value={contentType} onChange={(e) => setContentType(e.target.value)}>
            <option value="all">全部评论类型</option>
            {TYPES.map((value) => (
              <option key={value}>{value}</option>
            ))}
          </select>
          <div className="search-box">
            <Search size={16} />
            <input
              aria-label="搜索记录"
              placeholder="搜索原话、博主或作品"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
          </div>
          <button
            onClick={() =>
              c.run(async () => {
                await post("/comments/analyze", {});
                loadEvalMeta();
              }, "已按当前评价体系完成本地重分析，人工标签保留")
            }
          >
            本地重分析评论
          </button>
        </div>
        {error && !rows.length && (
          <div className="button-row" style={{ marginBottom: 12 }}>
            <p className="error-text" role="alert">
              客户线索加载失败：{error}
            </p>
            <button type="button" onClick={reload}>
              重新加载
            </button>
          </div>
        )}
        {loading && !rows.length ? (
          <CartoonLoading text="正在加载客户线索，请稍等…" />
        ) : (
          <LeadTree
            c={c}
            rows={rows}
            q={query}
            type={leadType}
            intent={intent}
            contentType={contentType}
            grade={grade}
            grayOnly={grayOnly}
            aiBusy={aiBusy}
            onEdit={setEditing}
            onTopic={setTopicLead}
            onAiReviewOne={runSingleAiReview}
          />
        )}
      </Card>

      {rulesOpen && (
        <LeadEvalRulesModal
          c={c}
          onClose={() => setRulesOpen(false)}
          onSaved={() => {
            reload();
            loadEvalMeta();
          }}
        />
      )}

      {aiModalOpen && (
        <Modal title="AI 语义复判（灰区 / 长评论精准定级）" onClose={() => { if (!aiBusy) setAiModalOpen(false); }}>
          <Notice>
            系统将结合当前评价体系「{rubric?.name || "系统默认评价体系"}」
            {evalMeta?.owner_manual_title
              ? `与知识库《${evalMeta.owner_manual_title}》`
              : "（建议先在规则管理生成《老板说明书》以获得更精准的业务匹配）"}
            ，对灰区/长评论做语义复判，排除同行灌水与语境歧义，已有人工修正标签不会被覆盖。
          </Notice>
          <form onSubmit={runBatchAiReview}>
            <div className="form-grid">
              <Field label="复判范围">
                <select
                  aria-label="复判范围"
                  value={aiScope}
                  disabled={aiBusy}
                  onChange={(e) => setAiScope(e.target.value as "gray_zone" | "unreviewed")}
                >
                  <option value="gray_zone">优先复判灰区/长评论（当前 {grayZoneCount} 条）</option>
                  <option value="unreviewed">全部未复判线索</option>
                </select>
              </Field>
              <Field label="单次复判上限">
                <select
                  aria-label="单次复判上限"
                  value={aiLimit}
                  disabled={aiBusy}
                  onChange={(e) => setAiLimit(Number(e.target.value))}
                >
                  <option value={10}>10 条（快速）</option>
                  <option value={15}>15 条（推荐）</option>
                  <option value={30}>30 条（批量）</option>
                </select>
              </Field>
            </div>
            {aiBusy && <CartoonLoading compact text="正在结合老板说明书与评价体系进行 AI 语义复判，请稍等…" />}
            {aiError && (
              <p role="alert" className="error-text">
                {aiError}
              </p>
            )}
            {aiResult && (
              <div className="eval-preview-diff">
                <div className="eval-preview-head">
                  <strong>
                    已完成 {aiResult.reviewed} / {aiResult.total_candidates} 条复判
                    {aiResult.owner_manual_used ? ` · 已参考《${aiResult.owner_manual_used}》` : ""}
                  </strong>
                </div>
                {aiResult.results?.length > 0 && (
                  <ul className="eval-preview-samples">
                    {aiResult.results.map((item: Row) => (
                      <li key={item.id}>
                        <span className="muted">「{item.body}」</span>
                        <span>
                          <strong className={`lead-grade-chip lead-grade-${item.lead_grade}`}>
                            {item.lead_grade}级 · {item.lead_score}分
                          </strong>{" "}
                          {item.content_type}/{item.intent} · {item.reason}
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )}
            <div className="modal-actions">
              <button type="button" disabled={aiBusy} onClick={() => setAiModalOpen(false)}>
                关闭
              </button>
              <button className="primary" type="submit" disabled={aiBusy}>
                <Sparkles size={14} /> {aiBusy ? "AI 复判中…" : "开始 AI 语义复判"}
              </button>
            </div>
          </form>
        </Modal>
      )}

      {editing && (
        <Modal
          title={editing.read_only ? "查看共享线索" : editing.id ? "编辑线索" : "新增线索"}
          onClose={() => setEditing(null)}
        >
          <form onSubmit={saveLead}>
            <fieldset className="record-fields" disabled={editing.read_only}>
              <Field label="标题">
                <input name="title" required defaultValue={editing.title} />
              </Field>
              <Field label="评论或咨询原话">
                <textarea name="body" rows={4} defaultValue={editing.body} />
              </Field>
              <Field label="来源链接或说明">
                <input name="source" defaultValue={editing.source} />
              </Field>
              <div className="form-grid">
                <Field label="评论类型">
                  <select name="content_type" defaultValue={editing.content_type || ""}>
                    {!editing.id && <option value="">自动判断</option>}
                    {TYPES.map((value) => (
                      <option key={value}>{value}</option>
                    ))}
                  </select>
                </Field>
                <Field label="客户意向">
                  <select name="intent" defaultValue={editing.intent || ""}>
                    {!editing.id && <option value="">自动判断</option>}
                    {INTENTS.map((value) => (
                      <option key={value}>{value}</option>
                    ))}
                  </select>
                </Field>
              </div>
              <div className="form-grid">
                <Field label="线索等级（可选人工定级）">
                  <select name="lead_grade" defaultValue={editing.lead_grade || ""}>
                    <option value="">按评价体系自动计算</option>
                    {GRADES.map((g) => (
                      <option key={g} value={g}>
                        {g} 级
                      </option>
                    ))}
                  </select>
                </Field>
                {editing.id && (
                  <Field label="跟进阶段">
                    <select name="status" defaultValue={editing.status || "new"}>
                      {editing.status && !FOLLOWUP.includes(editing.status) && (
                        <option>{editing.status}</option>
                      )}
                      {FOLLOWUP.map((value) => (
                        <option key={value} value={value}>
                          {STATE[value] || value}
                        </option>
                      ))}
                    </select>
                  </Field>
                )}
              </div>
              <Field label="建议回复 / 回复记录">
                <textarea name="reply" defaultValue={editing.reply} />
              </Field>
              <div className="form-grid">
                <Field label="负责人">
                  <input name="owner" defaultValue={editing.owner} />
                </Field>
                <Field label="下次跟进">
                  <input name="next_followup" type="date" defaultValue={editing.next_followup} />
                </Field>
              </div>
              {!editing.read_only && (
                <div className="modal-actions">
                  <button className="primary" disabled={saving}>
                    保存线索
                  </button>
                </div>
              )}
            </fieldset>
          </form>
        </Modal>
      )}

      {topicLead && (
        <Modal title="从线索转为选题" onClose={() => setTopicLead(null)}>
          <form onSubmit={createTopic}>
            <Field label="线索原话">
              <textarea rows={3} readOnly value={topicLead.body || ""} />
            </Field>
            <Field label="选题标题">
              <input
                name="title"
                required
                maxLength={200}
                defaultValue={`客户${topicLead.intent}选题`}
              />
            </Field>
            <div className="modal-actions">
              <button className="primary" disabled={saving}>
                创建选题稿
              </button>
            </div>
          </form>
        </Modal>
      )}
    </>
  );
}
