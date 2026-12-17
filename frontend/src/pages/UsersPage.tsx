import { Pagination, usePagination } from "../components/Pagination";
import { useEffect, useState, type FormEvent } from "react";
import { Plus } from "lucide-react";
import { api, post, patch, type Row } from "../api";
import { Badge, Card, Modal, Field, fmt, ROLE } from "../components/ui";
import { type Ctx, useRows } from "../context";
import { DataSharing, RolePermissions } from "./AccessControls";
export default function UsersPage(c: Ctx) {
  const [tab, setTab] = useState<"accounts" | "permissions">("accounts");
  if (c.me.role === "leader") return <DataSharing {...c} />;
  return <>
    <div className="tabs" role="group" aria-label="用户管理子页">
      <button type="button" className={tab === "accounts" ? "active" : ""} aria-pressed={tab === "accounts"} onClick={() => setTab("accounts")}>账号与团队</button>
      <button type="button" className={tab === "permissions" ? "active" : ""} aria-pressed={tab === "permissions"} onClick={() => setTab("permissions")}>权限控制</button>
    </div>
    {tab === "permissions" ? <RolePermissions {...c} /> : <AccountManagement {...c} />}
  </>;
}

function AccountManagement(c: Ctx) {
  const users = useRows("/users", c.version),
    teams = useRows("/teams", c.version),
    audit = useRows("/audit", c.version),
    [showUser, setShowUser] = useState(false),
    [target, setTarget] = useState<Row | null>(null),
    [team, setTeam] = useState(""),
    [role, setRole] = useState("member"),
    [creditMap, setCreditMap] = useState<Record<string, Row>>({}),
    [creditTarget, setCreditTarget] = useState<{ user: Row; mode: "reset" | "recharge" } | null>(null),
    [creditAmount, setCreditAmount] = useState("100"),
    [creditRemark, setCreditRemark] = useState("");
  useEffect(() => {
    api<{ items: Row[] }>("/credits/admin/users")
      .then((res) => {
        const next: Record<string, Row> = {};
        for (const item of res.items || []) next[item.user_id] = item;
        setCreditMap(next);
      })
      .catch(() => {});
  }, [c.version]);
  async function submitCredit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!creditTarget) return;
    const val = Number(creditAmount);
    if (!Number.isFinite(val) || val < 0) return;
    await c.run(async () => {
      if (creditTarget.mode === "reset") {
        await post(`/credits/admin/users/${creditTarget.user.id}/reset`, { target_credits: val, remark: creditRemark });
      } else {
        await post(`/credits/admin/users/${creditTarget.user.id}/adjust`, { amount: val, mode: "recharge", remark: creditRemark });
      }
      setCreditTarget(null);
      window.dispatchEvent(new Event("acq-credits-updated"));
    }, "积分已更新");
  }
  const userPage = usePagination(users);
  const auditPage = usePagination(audit);
  function openUser(u?: Row) {
    setTarget(u || null);
    setTeam(u?.role === "member" ? u.team_id || "" : "");
    setRole(u?.role || "member");
    setShowUser(true);
  }
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const d = Object.fromEntries(new FormData(e.currentTarget));
    await c.run(async () => {
      const body: Row = { ...d, role };
      if (role === "member") body.team_id = team || null;
      if (target) {
        delete body.username;
        if (!body.password) delete body.password;
        await patch("/users/" + target.id, body);
      } else {
        await post("/users", body);
      }
      setShowUser(false);
    }, "保存成功");
  }
  return (
    <>
      <div className="three-columns">
        <Card title="管理员" subtitle="系统和组织管理">
          <p>配置模型与API Key，管理用户和团队，执行全局业务操作。</p>
        </Card>
        <Card title="团队长" subtitle="团队业务管理">
          <p>查看本人及本团队队员数据，管理本人数据分享，并审核团队内容。</p>
        </Card>
        <Card title="队员" subtitle="授权功能与内容制作">
          <p>查看本人和已获分享的数据，在获授权的功能中制作内容。</p>
        </Card>
      </div>
      <Card
        title={`用户账号 · ${users.length}`}
        subtitle="管理系统成员、团队归属与登录会话"
        action={
          <button className="primary" onClick={() => openUser()}>
            <Plus size={16} />
            新增用户
          </button>
        }
      >
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>用户</th>
                <th>角色</th>
                <th>团队</th>
                <th>可用积分</th>
                <th>状态 / 会话</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {userPage.items.map((u) => (
                <tr key={u.id}>
                  <td>
                    <strong>{u.name}</strong>
                    <small>
                      {u.username}
                      {u.id === c.me.id ? " · 我" : ""}
                    </small>
                  </td>
                  <td>{ROLE[u.role]}</td>
                  <td>
                    {u.role === "admin" ? "—" : teams.find((t) => t.id === u.team_id)?.name || "直属管理员"}
                  </td>
                  <td>
                    {u.role === "admin" ? (
                      <span className="badge">免扣费</span>
                    ) : creditMap[u.id] ? (
                      <span>
                        <strong>{creditMap[u.id].available}</strong>
                        {Number(creditMap[u.id].inflight || 0) > 0 ? <small>冻结 {creditMap[u.id].inflight}</small> : null}
                      </span>
                    ) : "—"}
                  </td>
                  <td>
                    <Badge value={u.active ? "正常" : "已停用"} /> ·{" "}
                    {u.sessions}个会话
                  </td>
                  <td>
                    <div className="button-row">
                      <button
                        className="text-button"
                        onClick={() => openUser(u)}
                      >
                        编辑
                      </button>
                      {u.role !== "admin" && (
                        <>
                          <button
                            type="button"
                            className="text-button"
                            onClick={() => {
                              setCreditAmount("100");
                              setCreditRemark("");
                              setCreditTarget({ user: u, mode: "reset" });
                            }}
                          >
                            重置积分
                          </button>
                          <button
                            type="button"
                            className="text-button"
                            onClick={() => {
                              setCreditAmount("50");
                              setCreditRemark("");
                              setCreditTarget({ user: u, mode: "recharge" });
                            }}
                          >
                            充值
                          </button>
                        </>
                      )}
                      <button
                        className="text-button"
                        onClick={() =>
                          c.run(
                            () => post(`/users/${u.id}/revoke`, {}),
                            "登录会话已撤销",
                          )
                        }
                      >
                        撤销会话
                      </button>
                      <button
                        className="text-button danger"
                        onClick={() =>
                          c.run(
                            () =>
                              patch("/users/" + u.id, { active: !u.active }),
                            "账号状态已更新",
                          )
                        }
                      >
                        {u.active ? "停用" : "启用"}
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <Pagination label="用户账号" state={userPage} />
      </Card>
      <Card title="操作日志" subtitle="最近200条；系统设置日志不包含密钥值">
        <table>
          <thead>
            <tr>
              <th>时间</th>
              <th>操作人</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            {auditPage.items.map((a) => (
              <tr key={a.id}>
                <td>{fmt(a.created_at)}</td>
                <td>{a.actor}</td>
                <td>{a.action}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <Pagination label="操作日志" state={auditPage} />
      </Card>
      {showUser && (
        <Modal title={target ? "编辑用户（保存后撤销其会话）" : "新增用户"}
          onClose={() => setShowUser(false)}
        >
          <form onSubmit={submit}>
            <Field label="姓名">
              <input name="name" required defaultValue={target?.name || ""} />
            </Field>
                <Field label="登录名">
                  <input
                    name="username"
                    required={!target}
                    disabled={!!target}
                    defaultValue={target?.username || ""}
                  />
                </Field>
                <Field
                  label={target ? "新密码（留空保留）" : "初始密码（至少10位）"}
                >
                  <input
                    name="password"
                    type="password"
                    minLength={10}
                    required={!target}
                    autoComplete="new-password"
                  />
                </Field>
                <Field label="角色">
                  <select
                    value={role}
                    onChange={(e) => setRole(e.target.value)}
                  >
                    {Object.entries(ROLE).map(([k, v]) => (
                      <option key={k} value={k}>
                        {v}
                      </option>
                    ))}
                  </select>
                </Field>
                {role === "member" && (
                  <Field label="所属团队">
                    <select value={team} onChange={(e) => setTeam(e.target.value)}>
                      <option value="">未分配团队</option>
                      {teams.map((t) => (
                        <option key={t.id} value={t.id}>
                          {t.name}
                        </option>
                      ))}
                    </select>
                  </Field>
                )}
            <div className="modal-actions">
              <button className="primary">保存</button>
            </div>
          </form>
        </Modal>
      )}
      {creditTarget && (
        <Modal
          title={`${creditTarget.mode === "reset" ? "重置积分" : "充值积分"} · ${creditTarget.user.name}`}
          onClose={() => setCreditTarget(null)}
        >
          <form onSubmit={submitCredit}>
            <Field label={creditTarget.mode === "reset" ? "目标积分余额" : "充值积分数量"}>
              <input
                type="number"
                step="0.01"
                min={creditTarget.mode === "reset" ? "0" : "0.01"}
                required
                value={creditAmount}
                onChange={(e) => setCreditAmount(e.target.value)}
              />
            </Field>
            <Field label="备注说明（选填）">
              <input
                placeholder="例如：内部重置 / 补发"
                value={creditRemark}
                onChange={(e) => setCreditRemark(e.target.value)}
              />
            </Field>
            <div className="modal-actions">
              <button className="primary">确认</button>
            </div>
          </form>
        </Modal>
      )}
    </>
  );
}
