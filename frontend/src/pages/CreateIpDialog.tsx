import { useState, type FormEvent } from "react";
import { post, type Row } from "../api";
import { Field, Modal, getError } from "../components/ui";
import { type Ctx, useRows } from "../context";

export default function CreateIpDialog({
  c, onClose, onCreated,
}: {
  c: Ctx;
  onClose: () => void;
  onCreated?: (ip: Row) => void;
}) {
  const teams = useRows("/teams", c.version);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = Object.fromEntries(new FormData(event.currentTarget));
    setBusy(true);
    setError("");
    try {
      const ip = await c.run(async () => {
        try {
          return await post("/ips", fields);
        } catch (failure) {
          setError(getError(failure));
          throw failure;
        }
      }, "IP 已创建");
      if (ip) {
        onCreated?.(ip);
        onClose();
      }
    } finally {
      setBusy(false);
    }
  }

  return <Modal title="创建IP" onClose={() => { if (!busy) onClose(); }}>
    <form onSubmit={submit}>
      <Field label="名称"><input name="name" autoFocus required /></Field>
      <Field label="所属团队">
        <select name="team_id" aria-label="所属团队" required defaultValue="">
          <option value="">请选择团队</option>
          {teams.map(team => <option key={team.id} value={team.id}>{team.name}</option>)}
        </select>
      </Field>
      {!teams.length && <p className="muted">若还没有团队，请先在用户管理中创建团队。</p>}
      <Field label="身份档案">
        <textarea name="profile" rows={3} placeholder="可稍后完善产品、受众和表达习惯" />
      </Field>
      {error && <p className="error-text" role="alert">{error}</p>}
      <button className="primary" disabled={busy || !teams.length}>保存</button>
    </form>
  </Modal>;
}
