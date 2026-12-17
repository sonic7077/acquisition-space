import { PaginatedList } from "../components/Pagination";
import { useEffect, useState } from "react";
import { Plus, FileText, SlidersHorizontal, ArrowRight } from "lucide-react";
import { api, post, type Row } from "../api";
import { Badge, Empty, Card, Modal, Field, fmt } from "../components/ui";
import { type Ctx, useRows } from "../context";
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
      <WriterProfiles
        c={c}
        onRewrite={onRewrite}
        learning={(writer) =>
          writer && writer.status !== "archived" ? (
            <WriterLearning key={`learning-${writer.id}`} {...c} writer={writer} />
          ) : null
        }
      />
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

function WriterLearning(c: Ctx & { writer: Row }) {
  const { writer } = c;
  const rules = useRows("/records/rules", c.version).filter((rule) => rule.writer_id === writer.id);
  const drafts = useRows(c.can("drafts") ? "/drafts" : "", c.version).filter(
    (draft) =>
      draft.writer_snapshot?.id === writer.id &&
      draft.history?.some((entry: Row) => entry.body && entry.body !== draft.body),
  );
  const [uploadLearning, setUploadLearning] = useState(false);
  const [learningMode, setLearningMode] = useState("style");
  const [learningBusy, setLearningBusy] = useState("");
  const [ruleModal, setRuleModal] = useState<Row | null>(null);
  return (
    <>
      <Card
        title="档案学习与规则"
        subtitle={writer.name}
        action={
          !writer.read_only && (
            <div className="button-row">
              <button
                type="button"
                onClick={() => {
                  setLearningMode("style");
                  setUploadLearning(true);
                }}
              >
                <FileText size={16} /> 上传学习文件
              </button>
              <button
                type="button"
                onClick={() => setRuleModal({ title: "", body: "", evidence_ids: [] })}
              >
                <Plus size={16} /> 新增候选规律
              </button>
            </div>
          )
        }
      >
        {rules.length ? (
          <div className="rule-list">
            <PaginatedList items={rules} label="档案学习与规则">
              {(items) =>
                items.map((r) => (
                  <div key={r.id}>
                    <div>
                      <strong>{r.title}</strong>
                      {r.body && <p className="ip-profile-text">{r.body}</p>}
                      {r.status === "uploaded" ? (
                        <span className="muted">待生成规则</span>
                      ) : (
                        <Badge value={r.status} />
                      )}
                    </div>
                    {!r.read_only && (
                      <div className="button-row">
                        {r.status === "uploaded" && (
                          <button
                            type="button"
                            disabled={!!learningBusy}
                            onClick={async () => {
                              setLearningBusy(r.id);
                              try {
                                await c.run(
                                  () => post(`/rules/${r.id}/generate`, {}),
                                  "候选规则已生成",
                                );
                              } finally {
                                setLearningBusy("");
                              }
                            }}
                          >
                            {learningBusy === r.id ? "正在生成规则…" : "生成学习规则"}
                          </button>
                        )}
                        {c.me.role !== "member" && r.status === "candidate" && (
                          <button
                            onClick={() =>
                              r.source === "learning_file"
                                ? c.run(
                                    () => post(`/rules/${r.id}/adopt`, {}),
                                    "当前档案规则已采纳",
                                  )
                                : setRuleModal({ ...r, evidence_ids: [] })
                            }
                          >
                            {r.source === "learning_file" ? "采纳学习规则" : "选择证据并采纳"}
                          </button>
                        )}
                        {c.me.role !== "member" &&
                          (r.status === "adopted" ||
                            (r.source === "learning_file" && r.status !== "archived")) && (
                            <button
                              onClick={() =>
                                c.run(() => post(`/rules/${r.id}/archive`, {}), "规则已归档")
                              }
                            >
                              归档规则
                            </button>
                          )}
                      </div>
                    )}
                  </div>
                ))
              }
            </PaginatedList>
          </div>
        ) : (
          <Empty
            title="尚未形成专属规律"
            body="积累真实改稿证据或上传学习文件，保持每条规则可解释、可回溯。"
          />
        )}
      </Card>
      {uploadLearning && (
        <Modal title="上传学习文件" onClose={() => setUploadLearning(false)}>
          <form
            onSubmit={(event) => {
              event.preventDefault();
              const form = new FormData(event.currentTarget);
              form.set("writer_id", writer.id);
              setLearningBusy("upload");
              void c
                .run(async () => {
                  const result = await api("/rules/files", { method: "POST", body: form });
                  setUploadLearning(false);
                  return result;
                }, "文件已上传，可生成学习规则")
                .finally(() => setLearningBusy(""));
            }}
          >
            <Field label="学习内容">
              <select
                name="mode"
                value={learningMode}
                onChange={(event) => setLearningMode(event.target.value)}
              >
                <option value="style">表达口吻</option>
                <option value="requirements">写作要求</option>
              </select>
            </Field>
            <Field label="学习文件">
              <input name="file" type="file" accept=".pdf,.docx,.txt,.md,.csv,.json" required />
            </Field>
            {learningMode === "style" && (
              <Field label="发言人（可选）">
                <input
                  name="speaker"
                  maxLength={100}
                  placeholder="多人录音请填写发言人，例如说话人 1"
                />
              </Field>
            )}
            <div className="modal-actions">
              <button className="primary" disabled={!!learningBusy}>
                {learningBusy === "upload" ? "正在上传…" : "上传文件"}
              </button>
            </div>
          </form>
        </Modal>
      )}
      {ruleModal && (
        <Modal
          title={ruleModal.id ? "选择独立证据" : "新增候选规律"}
          onClose={() => setRuleModal(null)}
        >
          <form
            onSubmit={(e) => {
              e.preventDefault();
              const d = Object.fromEntries(new FormData(e.currentTarget));
              c.run(async () => {
                if (ruleModal.id)
                  await post(`/rules/${ruleModal.id}/adopt`, {
                    evidence_ids: ruleModal.evidence_ids,
                  });
                else await post("/records/rules", { ...d, writer_id: writer.id });
                setRuleModal(null);
              }, "规则已保存");
            }}
          >
            {!ruleModal.id ? (
              <>
                <Field label="规律名称">
                  <input name="title" required />
                </Field>
                <Field label="规则内容">
                  <textarea name="body" required rows={4} />
                </Field>
              </>
            ) : (
              <>
                <p>选择至少3篇独立根内容，不能用同稿改版凑数。</p>
                {drafts.map((d) => (
                  <label className="check-row" key={d.id}>
                    <input
                      type="checkbox"
                      checked={ruleModal.evidence_ids.includes(d.id)}
                      onChange={(e) =>
                        setRuleModal({
                          ...ruleModal,
                          evidence_ids: e.target.checked
                            ? [...ruleModal.evidence_ids, d.id]
                            : ruleModal.evidence_ids.filter((id: string) => id !== d.id),
                        })
                      }
                    />
                    {d.title} · {fmt(d.updated_at || d.created_at)}
                  </label>
                ))}
              </>
            )}
            <div className="modal-actions">
              <button className="primary">
                {ruleModal.id ? "人工采纳规则" : "保存候选"}
              </button>
            </div>
          </form>
        </Modal>
      )}
    </>
  );
}
