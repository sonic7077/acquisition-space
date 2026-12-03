import { useState, type FormEvent } from "react";
import { patch, post, type Row } from "../api";
import { Field, Modal, getError } from "../components/ui";
import type { Ctx } from "../context";

export default function IpDialog({
  c, ip, skills, onClose, onSaved,
}: {
  c: Ctx;
  ip?: Row;
  skills: Row[];
  onClose: () => void;
  onSaved: (ip: Row) => void;
}) {
  const [skill, setSkill] = useState<string>(ip?.writing_skill_id || "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = {
      ...Object.fromEntries(new FormData(event.currentTarget)),
      ...(!ip || skill !== (ip.writing_skill_id || "") ? { writing_skill_id: skill } : {}),
    };
    setBusy(true);
    setError("");
    try {
      const saved = await c.run(async () => {
        try {
          return ip ? await patch("/ips/" + ip.id, fields) : await post("/ips", fields);
        } catch (failure) {
          setError(getError(failure));
          throw failure;
        }
      }, ip ? "IP 已更新" : "IP 已创建");
      if (saved) {
        onSaved(saved);
        onClose();
      }
    } finally {
      setBusy(false);
    }
  }

  return <Modal title={ip ? "编辑IP" : "新增IP"} onClose={() => { if (!busy) onClose(); }}>
    <form onSubmit={submit}>
      <Field label="名称"><input name="name" defaultValue={ip?.name} maxLength={120} autoFocus required /></Field>
      <Field label="身份档案">
        <textarea name="profile" rows={3} maxLength={10000} defaultValue={ip?.profile} placeholder="可稍后完善产品、受众和表达习惯" />
      </Field>
      <Field label="相关内容写作 Skill（可选）">
        <select value={skill} disabled={!skills.length || busy} onChange={(event) => setSkill(event.target.value)}>
          <option value="">不关联写作 Skill</option>
          {skills.map(item => <option key={item.id} value={item.skill}>{item.name}</option>)}
        </select>
      </Field>
      {error && <p className="error-text" role="alert">{error}</p>}
      <button className="primary" disabled={busy}>保存</button>
    </form>
  </Modal>;
}
