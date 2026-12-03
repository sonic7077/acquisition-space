import { PaginatedList } from "../components/Pagination";
import DeleteRecordButton from "../components/DeleteRecordButton";
import { useState } from "react";
import {
  BookOpen,
  Plus,
  Pencil,
  ArrowRight,
  Download,
  Sparkles,
  FileText,
} from "lucide-react";
import { api, post, saveText, type Row } from "../api";
import { Badge, Empty, Card, Modal, Field, Notice, fmt } from "../components/ui";
import { type Ctx, useRows, IpSelect } from "../context";
import DefaultWriters from "./DefaultWriters";
import WriterProfiles from "./WriterProfiles";
import IpDialog from "./IpDialog";
import LeadDemandSelect, { effectiveLeadsForIp } from "./LeadDemandSelect";

export default function Writers({
  onRewrite,
  ...c
}: Ctx & { onRewrite: (ipId: string, writerId: string) => void }) {
  const [selection, setSelection] = useState<string | null>(null);
  const [ipDialog, setIpDialog] = useState<"create" | "edit" | null>(null);
  const contentSkills = useRows("/default-writers/options", c.version).filter(skill => skill.kind === "content");
  const target = selection ?? (c.ip || (c.ips.length === 1 ? c.ips[0].id : ""));
  const ip = c.ips.find((item) => item.id === target);
  return (
    <div className="ip-writer-page">
      <Card className="ip-writer-target">
        <div className="ip-writer-target-row">
          <Field label="目标IP">
            <IpSelect ips={c.ips} value={target} onChange={setSelection} />
          </Field>
          {c.me.role !== "member" && <div className="button-row">
            {c.me.role === "admin" && <button type="button" onClick={() => setIpDialog("create")}>
              <Plus size={16} /> 新增IP
            </button>}
            {ip && <button type="button" onClick={() => setIpDialog("edit")}>
              <Pencil size={16} /> 编辑IP
            </button>}
            {ip && c.me.role === "admin" && <DeleteRecordButton key={ip.id} run={c.run} url={`/ips/${ip.id}`} label="IP" name={ip.name}
              description="删除后，此 IP 及其业务记录将从工作页面移除。"
              onDeleted={() => setSelection("")} />}
          </div>}
        </div>
        {!c.ips.length && (
          <p className="muted">
            {c.me.role === "admin" ? "新增 IP 后，可为它配置专属写手。" : "请联系管理员分配目标 IP。"}
          </p>
        )}
      </Card>
      {ip && (
        <WriterProfiles
          key={`profile-${ip.id}`}
          c={c}
          ipId={ip.id}
          onRewrite={(writerId) => onRewrite(ip.id, writerId)}
        />
      )}
      <WriterTools key={`tools-${target}`} {...c} targetIp={ip}
        writingSkillName={contentSkills.find(skill => skill.skill === ip?.writing_skill_id)?.name} />
      {ipDialog && (ipDialog === "create" || ip) && (
        <IpDialog c={c} ip={ipDialog === "edit" ? ip : undefined} skills={contentSkills}
          onClose={() => setIpDialog(null)} onSaved={item => setSelection(item.id)} />
      )}
    </div>
  );
}

function WriterTools(c: Ctx & { targetIp?: Row; writingSkillName?: string }) {
  const target = c.targetIp?.id || "";
  const skills = useRows("/skills", c.version),
    rules = useRows("/records/rules", c.version).filter(
      (rule) => rule.ip_id === target,
    ),
    drafts = useRows("/drafts", c.version),
    leads = useRows("/records/leads", c.version),
    writers = useRows("/writers", c.version),
    analyses = useRows("/writing/analyses", c.version).filter(
      (result) => !target || result.ip_id === target,
    );
  const [selectedSkill, setSkill] = useState<string | null>(null),
    [writerId, setWriterId] = useState(""),
    [needId, setNeedId] = useState(""),
    [topic, setTopic] = useState(""),
    [reference, setReference] = useState(""),
    [uploadLearning, setUploadLearning] = useState(false),
    [learningMode, setLearningMode] = useState("style"),
    [learningBusy, setLearningBusy] = useState(""),
    [context, setContext] = useState<Row | null>(null),
    [busy, setBusy] = useState(false),
    [ruleModal, setRuleModal] = useState<Row | null>(null);
  const demands = effectiveLeadsForIp(leads, target);
  const selectedNeedId = demands.some((lead) => lead.id === needId) ? needId : "";
  const personalWriter = writers.find((writer) => writer.id === writerId && writer.ip_id === target && writer.status === "active");
  const availableSkills = personalWriter?.kind === "content"
    ? skills.filter(item => item.kind === "content")
    : skills;
  const skill = selectedSkill ?? (c.targetIp?.writing_skill_id || "original-video-writer");
  const effectiveSkill = personalWriter && (personalWriter.kind === "assistant" || !availableSkills.some(item => item.id === skill))
    ? personalWriter.skill
    : skill;
  async function action(generate = false) {
    if (!target || !topic.trim()) {
      c.notify("请选择目标IP并填写主题");
      return;
    }
    setBusy(true);
    const r = await c.run(
      () =>
        post(generate ? "/writing/generate" : "/writing/context", {
          ip_id: target,
          topic,
          reference: effectiveSkill === "viral-rewrite-writer" ? reference : "",
          skill: effectiveSkill,
          need_id: selectedNeedId || null,
          writer_id: personalWriter?.id || "default:" + skill,
          writer_version: personalWriter?.version ?? 1,
        }),
      generate ? "写作任务已提交，可在工作台查看进度" : undefined,
    );
    if (r && !generate) setContext(r);
    setBusy(false);
  }
  return (
    <div className="ip-writer-tools">
      {target && (
        <details>
          <summary>IP 身份档案</summary>
          <p className="ip-profile-text">{c.targetIp?.profile || "尚未填写 IP 身份档案。"}</p>
          {c.writingSkillName && <p>关联写作 Skill · {c.writingSkillName}</p>}
          {c.targetIp?.writing_skill && <p className="ip-profile-text">{c.targetIp.writing_skill}</p>}
        </details>
      )}
      <details>
        <summary>写作与分析</summary>
        {target && (
          <Card
            title="创建内容任务"
            subtitle="按写手能力和任务检索共享知识，使用目标IP已采纳的规则"
          >
            <div className="form-grid">
              <Field label="写手能力">
                <select
                  aria-label="写手能力"
                  value={effectiveSkill}
                  disabled={personalWriter?.kind === "assistant"}
                  onChange={(e) => setSkill(e.target.value)}
                >
                  {availableSkills.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.name}
                    </option>
                  ))}
                </select>
              </Field>
            </div>
            <Field label="使用专属写手（可选）">
              <select
                value={writerId}
                onChange={(e) => setWriterId(e.target.value)}
              >
                <option value="">使用所选能力对应的默认写手</option>
                {writers
                  .filter((w) => w.ip_id === target && w.status === "active")
                  .map((w) => (
                    <option key={w.id} value={w.id}>
                      {w.name}
                    </option>
                  ))}
              </select>
            </Field>
            <LeadDemandSelect
              leads={demands}
              label="关联需求（可选）"
              value={selectedNeedId}
              onChange={(id) => {
                setNeedId(id);
                setContext(null);
              }}
            />
            <Field label="内容主题与要求">
              <textarea
                rows={4}
                value={topic}
                onChange={(e) => setTopic(e.target.value)}
                placeholder="例如：客户常问服务包含什么，希望用真实场景讲清楚选择标准。"
              />
            </Field>
            {effectiveSkill === "viral-rewrite-writer" && (
              <Field label="对标逐字稿">
                <textarea rows={5} maxLength={20000} value={reference}
                  onChange={event => setReference(event.target.value)}
                  placeholder="粘贴完整口播正文。新稿比原文缩短或加长 10%–20%。" />
              </Field>
            )}
            <div className="button-row">
              <button disabled={busy} onClick={() => action()}>
                <FileText size={16} />
                生成上下文预览
              </button>
              <button
                disabled={busy || (effectiveSkill === "viral-rewrite-writer" && !reference.trim())}
                className="primary"
                onClick={() => action(true)}
              >
                <Sparkles size={16} />
                提交AI写作任务
              </button>
            </div>
            <Notice>
              模型由管理员在系统设置中统一配置。未配置时可导出提示包，在外部完成写作后手工创建稿件。
            </Notice>
          </Card>
        )}
        {context && (
          <Card
            title="写作上下文"
            subtitle={`已引用 ${context.sources.length} 条已核验知识；未命中时不要编造资料。`}
            action={
              <button
                onClick={() => saveText("写作上下文.txt", context.prompt)}
              >
                <Download size={16} />
                导出提示包
              </button>
            }
          >
            <div className="source-list">
              {context.sources.map((s: Row) => (
                <span className="source-chip" key={s.id}>
                  <BookOpen size={14} />
                  {s.title}
                </span>
              ))}
            </div>
            <textarea
              className="context-text"
              aria-label="写作上下文预览"
              readOnly
              value={context.prompt}
            />
            <button className="text-button" onClick={() => c.go("drafts")}>
              去审稿页面导入成稿 <ArrowRight size={15} />
            </button>
          </Card>
        )}
        {analyses.length > 0 && (
          <Card title="辅助分析结果" subtitle="需求挖掘、写手初始化与进化结果">
            <PaginatedList items={analyses} label="辅助分析结果" resetKey={target}>
              {items => items.map(a => (
              <details key={a.id}>
                <summary>
                  {a.title} · {skills.find((s) => s.id === a.skill)?.name}
                </summary>
                <p className="muted">
                  {a.writer_snapshot?.name || "通用分析"} ·{" "}
                  {a.ip_id ? c.ips.find((i) => i.id === a.ip_id)?.name : ""}
                  {a.knowledge_snapshot && ` · 有效知识 ${a.knowledge_snapshot.count} 条`}
                  {a.created_at && ` · ${fmt(a.created_at)}`}
                </p>
                <pre className="writer-history">{a.body}</pre>
                <button onClick={() => saveText(a.title + ".md", a.body)}>
                  导出分析结果
                </button>
              </details>
            ))}
            </PaginatedList>
          </Card>
        )}
        {!target && !analyses.length && (
          <p className="muted">选择目标 IP 后可创建内容任务。</p>
        )}
      </details>
      <details>
        <summary>默认写手与表达规则</summary>
        <DefaultWriters {...c} ip={target} />
        {target && (
          <Card
            title="写手学习与规则"
            subtitle="学习文件可生成候选规则。手改规律需至少 3 篇独立根内容。采纳后用于本 IP 写作。"
            action={
              <div className="button-row">
                <button type="button" onClick={() => { setLearningMode("style"); setUploadLearning(true); }}>
                  <FileText size={16} /> 上传学习文件
                </button>
                <button type="button" onClick={() => setRuleModal({ title: "", body: "", evidence_ids: [] })}>
                  <Plus size={16} /> 新增候选规律
                </button>
              </div>
            }
          >
            {rules.length ? (
              <div className="rule-list">
                <PaginatedList items={rules} label="写手学习与规则" resetKey={target}>
                  {items => items.map(r => (
                  <div key={r.id}>
                    <div>
                      <strong>{r.title}</strong>
                      {r.body && <p className="ip-profile-text">{r.body}</p>}
                      {r.status === "uploaded" ? <span className="muted">待生成规则</span> : <Badge value={r.status} />}
                    </div>
                    {!r.read_only && (
                      <div className="button-row">
                        {r.status === "uploaded" && (
                          <button type="button" disabled={!!learningBusy} onClick={async () => {
                            setLearningBusy(r.id);
                            try {
                              await c.run(() => post(`/rules/${r.id}/generate`, {}), "候选规则已生成，写手进化已同步");
                            } finally {
                              setLearningBusy("");
                            }
                          }}>
                            {learningBusy === r.id ? "正在生成规则…" : "生成学习规则"}
                          </button>
                        )}
                        {c.me.role !== "member" && r.status === "candidate" && (
                          <button
                            onClick={() => r.source === "learning_file"
                              ? c.run(() => post(`/rules/${r.id}/adopt`, {}), "规则已采纳，写手进化已同步")
                              : setRuleModal({ ...r, evidence_ids: [] })}
                          >
                            {r.source === "learning_file" ? "采纳学习规则" : "选择证据并采纳"}
                          </button>
                        )}
                        {c.me.role !== "member" && (r.status === "adopted" ||
                          (r.source === "learning_file" && r.status !== "archived")) && (
                          <button
                            onClick={() =>
                              c.run(
                                () => post(`/rules/${r.id}/archive`, {}),
                                "规则已归档",
                              )
                            }
                          >
                            归档规则
                          </button>
                        )}
                      </div>
                    )}
                  </div>
                ))}
                </PaginatedList>
              </div>
            ) : (
              <Empty
                title="尚未形成写手规律"
                body="积累真实改稿证据，保持每条规则可解释、可回溯。"
              />
            )}
          </Card>
        )}
      </details>
      {uploadLearning && (
        <Modal title="上传学习文件" onClose={() => setUploadLearning(false)}>
          <form onSubmit={event => {
            event.preventDefault();
            const form = new FormData(event.currentTarget);
            form.set("ip_id", target);
            setLearningBusy("upload");
            void c.run(async () => {
              const result = await api("/rules/files", { method: "POST", body: form });
              setUploadLearning(false);
              return result;
            }, "文件已上传，可生成学习规则").finally(() => setLearningBusy(""));
          }}>
            <Field label="学习内容">
              <select name="mode" value={learningMode} onChange={event => setLearningMode(event.target.value)}>
                <option value="style">表达口吻</option>
                <option value="requirements">写作要求</option>
              </select>
            </Field>
            <Field label="学习文件">
              <input name="file" type="file" accept=".pdf,.docx,.txt,.md,.csv,.json" required />
            </Field>
            {learningMode === "style" && (
              <Field label="发言人（可选）">
                <input name="speaker" maxLength={100} placeholder="多人录音请填写发言人，例如说话人 1" />
              </Field>
            )}
            <button className="primary" disabled={!!learningBusy}>
              {learningBusy === "upload" ? "正在上传…" : "上传文件"}
            </button>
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
                else await post("/records/rules", { ...d, ip_id: target });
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
                {drafts
                  .filter((d) => d.ip_id === ruleModal.ip_id)
                  .map((d) => (
                    <label className="check-row" key={d.id}>
                      <input
                        type="checkbox"
                        checked={ruleModal.evidence_ids.includes(d.id)}
                        onChange={(e) =>
                          setRuleModal({
                            ...ruleModal,
                            evidence_ids: e.target.checked
                              ? [...ruleModal.evidence_ids, d.id]
                              : ruleModal.evidence_ids.filter(
                                  (id: string) => id !== d.id,
                                ),
                          })
                        }
                      />
                      {d.title} · {fmt(d.updated_at || d.created_at)}
                    </label>
                  ))}
              </>
            )}
            <button className="primary">
              {ruleModal.id ? "人工采纳规则" : "保存候选"}
            </button>
          </form>
        </Modal>
      )}
    </div>
  );
}
