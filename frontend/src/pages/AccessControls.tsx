import { useEffect, useState } from "react";
import { api, type Row } from "../api";
import { Card, Empty, Notice, ROLE, getError } from "../components/ui";
import CartoonLoading from "../components/CartoonLoading";
import { Pagination, usePagination } from "../components/Pagination";
import type { Ctx } from "../context";

type BusinessRole = "leader" | "member";
type Feature = { id: string; label: string; group: string };
type Matrix = { features: Feature[]; roles: Record<BusinessRole, string[]> };
type Sharing = { members: { id: string; name: string; username: string }[]; member_ids: string[] };

function useAccessSettings<T>(path: string) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setError("");
    api<T>(path, { signal: controller.signal }).then(setData).catch(reason => {
      if (!controller.signal.aborted) setError(getError(reason));
    });
    return () => controller.abort();
  }, [path, attempt]);
  return { data, setData, error, retry: () => setAttempt(value => value + 1) };
}

export function RolePermissions(c: Ctx) {
  const path = "/users/role-permissions";
  const { data, setData, error, retry } = useAccessSettings<Matrix>(path);
  const [role, setRole] = useState<BusinessRole>("member");
  const [changes, setChanges] = useState<Partial<Record<BusinessRole, string[]>>>({});
  const [saving, setSaving] = useState(false);
  const selected = changes[role] ?? data?.roles[role] ?? [];
  const dirty = data?.features.some(feature => selected.includes(feature.id) !== data.roles[role].includes(feature.id));

  async function save() {
    setSaving(true);
    try {
      const result = await c.run(() => api<{ enabled: string[] }>(`${path}/${role}`, {
        method: "PUT", body: JSON.stringify({ enabled: selected }),
      }), `${ROLE[role]}功能权限已保存`);
      if (result) {
        setData(current => current && ({ ...current, roles: { ...current.roles, [role]: result.enabled } }));
        setChanges(current => ({ ...current, [role]: undefined }));
      }
    } finally {
      setSaving(false);
    }
  }

  return <Card title="权限控制" subtitle="选择角色，设置整个角色可以使用的功能。">
    <Notice>管理员拥有全部功能。用户管理、系统设置及操作日志仅供管理员使用。团队长可在数据分享页设置本人数据的共享对象。</Notice>
    {error ? <><p className="error-text" role="alert">{error}</p><button onClick={retry}>重试</button></> : !data ? <CartoonLoading compact text="正在读取权限配置，请稍等…" /> : <>
      <div className="toolbar">
        <label>角色 <select aria-label="配置角色" value={role} disabled={saving} onChange={event => setRole(event.target.value as BusinessRole)}>
          <option value="member">{ROLE.member}</option><option value="leader">{ROLE.leader}</option>
        </select></label>
        <span className="muted">已开启 {selected.length} / {data.features.length} 项</span>
      </div>
      <div className="permission-groups">
        {[...new Set(data.features.map(feature => feature.group))].map(group => (
          <fieldset key={group} disabled={saving}>
            <legend>{group}</legend>
            {data.features.filter(feature => feature.group === group).map(feature => (
              <label className="check-row" key={feature.id}>
                <input type="checkbox" checked={selected.includes(feature.id)} onChange={event => {
                  setChanges(current => ({ ...current, [role]: event.target.checked
                    ? [...selected, feature.id] : selected.filter(key => key !== feature.id) }));
                }} />
                {feature.label}
              </label>
            ))}
          </fieldset>
        ))}
      </div>
      <div className="form-actions">
        <button className="primary" disabled={!dirty || saving} onClick={save}>{saving ? "保存中…" : "保存权限"}</button>
      </div>
    </>}
  </Card>;
}

export function DataSharing(c: Ctx) {
  const path = "/users/data-sharing";
  const { data, setData, error, retry } = useAccessSettings<Sharing>(path);
  const [selection, setSelection] = useState<string[] | null>(null);
  const [saving, setSaving] = useState(false);
  const selected = selection ?? data?.member_ids ?? [];
  const dirty = data?.members.some(member => selected.includes(member.id) !== data.member_ids.includes(member.id));
  const membersPage = usePagination(data?.members ?? []);

  async function save() {
    setSaving(true);
    try {
      const result = await c.run(() => api<Row>(path, {
        method: "PUT", body: JSON.stringify({ member_ids: selected }),
      }), "数据分享已保存");
      if (result) {
        setData(current => current && ({ ...current, member_ids: result.member_ids }));
        setSelection(null);
      }
    } finally {
      setSaving(false);
    }
  }

  return <Card title="数据分享" subtitle="将本人名下的数据分享给本团队的指定队员。">
    <Notice>共享数据为只读。队员仍须拥有对应功能权限。取消勾选并保存即可撤回。</Notice>
    {error ? <><p className="error-text" role="alert">{error}</p><button onClick={retry}>重试</button></>
      : !data ? <CartoonLoading compact text="正在读取队员列表，请稍等…" />
      : !data.members.length ? <Empty title="本团队暂无启用的队员" body="管理员可在用户管理中添加队员。" />
      : <>
        <div className="table-scroll"><table>
          <thead><tr><th>队员</th><th>用户名</th><th>可查看本人数据</th></tr></thead>
          <tbody>{membersPage.items.map(member => <tr key={member.id}>
            <td>{member.name}</td><td>{member.username}</td>
            <td><input type="checkbox" aria-label={`分享给 ${member.name}（${member.username}）`}
              checked={selected.includes(member.id)} disabled={saving}
              onChange={event => setSelection(event.target.checked
                ? [...selected, member.id] : selected.filter(id => id !== member.id))} /></td>
          </tr>)}</tbody>
        </table></div>
        <Pagination label="团队队员" state={membersPage} />
        <div className="form-actions split">
          <span className="muted">已选择 {selected.length} 人</span>
          <button className="primary" disabled={!dirty || saving} onClick={save}>{saving ? "保存中…" : "保存分享"}</button>
        </div>
      </>}
  </Card>;
}
