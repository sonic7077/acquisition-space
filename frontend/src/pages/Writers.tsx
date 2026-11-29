import { PaginatedList } from "../components/Pagination";
import DeleteRecordButton from "../components/DeleteRecordButton";
import { useState } from "react";
import {
  BookOpen,
  Plus,
  ArrowRight,
  Download,
  Sparkles,
  FileText,
} from "lucide-react";
import { post, patch, saveText, type Row } from "../api";
import { Badge, Empty, Card, Modal, Field, Notice } from "../components/ui";
import { type Ctx, useRows, IpSelect } from "../context";
import DefaultWriters from "./DefaultWriters";
import WriterProfiles from "./WriterProfiles";
import CreateIpDialog from "./CreateIpDialog";
import LeadDemandSelect, { effectiveLeadsForIp } from "./LeadDemandSelect";

export default function Writers({
  onRewrite,
  ...c
}: Ctx & { onRewrite: (ipId: string, writerId: string) => void }) {
  const [selection, setSelection] = useState<string | null>(null);
  const [createIp, setCreateIp] = useState(false);
  const target = selection ?? (c.ip || (c.ips.length === 1 ? c.ips[0].id : ""));
  const ip = c.ips.find((item) => item.id === target);
  return (
    <div className="ip-writer-page">
      <Card className="ip-writer-target">
        <div className="ip-writer-target-row">
          <Field label="目标IP">
            <IpSelect ips={c.ips} value={target} onChange={setSelection} />
          </Field>
          {c.me.role === "admin" && <div className="button-row">
            <button type="button" onClick={() => setCreateIp(true)}>
              <Plus size={16} /> 新增IP
            </button>
            {ip && <DeleteRecordButton key={ip.id} run={c.run} url={`/ips/${ip.id}`} label="IP" name={ip.name}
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
      <WriterTools key={`tools-${target}`} {...c} ip={ip?.id || ""} />
      {createIp && <CreateIpDialog c={c} onClose={() => setCreateIp(false)} onCreated={item => setSelection(item.id)} />}
    </div>
  );
}

function WriterTools(c: Ctx) {
  const target = c.ip;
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
  const [skill, setSkill] = useState("original-video-writer"),
    [writerId, setWriterId] = useState(""),
    [needId, setNeedId] = useState(""),
    [topic, setTopic] = useState(""),
    [context, setContext] = useState<Row | null>(null),
    [busy, setBusy] = useState(false),
    [profile, setProfile] = useState(false),
    [ruleModal, setRuleModal] = useState<Row | null>(null);
  const demands = effectiveLeadsForIp(leads, target);
  const selectedNeedId = demands.some((lead) => lead.id === needId) ? needId : "";
  const personalWriter = writers.find((writer) => writer.id === writerId && writer.ip_id === target && writer.status === "active");
  const availableSkills = personalWriter?.kind === "content"
    ? skills.filter(item => item.kind === "content")
    : skills;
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
          <p className="ip-profile-text">
            {c.ips.find((i) => i.id === target)?.profile ||
              "尚未填写 IP 身份档案。"}
          </p>
          {c.me.role !== "member" && (
            <button onClick={() => setProfile(true)}>编辑档案</button>
          )}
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
                      {w.name} · v{w.version}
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
            <div className="button-row">
              <button disabled={busy} onClick={() => action()}>
                <FileText size={16} />
                生成上下文预览
              </button>
              <button
                disabled={busy}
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
                  {a.knowledge_snapshot
                    ? ` · 知识版本 ${a.knowledge_snapshot.fingerprint.slice(0, 8)}`
                    : ""}{" "}
                  · 报告 {a.id.slice(0, 8)}
                  {a.material_id ? ` · 素材 ${a.material_id.slice(0, 8)}` : ""}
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
        <DefaultWriters {...c} />
        {target && (
          <Card
            title="写手学习与规则"
            subtitle="至少3篇独立根内容支持，再由团队长或管理员采纳"
            action={
              <button
                onClick={() =>
                  setRuleModal({ title: "", body: "", evidence_ids: [] })
                }
              >
                <Plus size={16} />
                新增候选规律
              </button>
            }
          >
            {rules.length ? (
              <div className="rule-list">
                <PaginatedList items={rules} label="写手学习与规则" resetKey={target}>
                  {items => items.map(r => (
                  <div key={r.id}>
                    <div>
                      <strong>{r.title}</strong>
                      <p>{r.body}</p>
                      <Badge value={r.status} />
                    </div>
                    {c.me.role !== "member" && (
                      <div className="button-row">
                        {r.status === "candidate" && (
                          <button
                            onClick={() =>
                              setRuleModal({ ...r, evidence_ids: [] })
                            }
                          >
                            选择证据并采纳
                          </button>
                        )}
                        {r.status === "adopted" && (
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
      {profile && (
        <Modal title="编辑IP身份档案" onClose={() => setProfile(false)}>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              const d = Object.fromEntries(new FormData(e.currentTarget));
              c.run(async () => {
                await patch("/ips/" + target, d);
                setProfile(false);
              }, "档案已保存");
            }}
          >
            <Field label="身份、产品、受众与表达要求">
              <textarea
                name="profile"
                rows={9}
                defaultValue={c.ips.find((i) => i.id === target)?.profile}
                required
              />
            </Field>
            <button className="primary">保存档案</button>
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
                      {d.title} · {d.id.slice(0, 8)}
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
