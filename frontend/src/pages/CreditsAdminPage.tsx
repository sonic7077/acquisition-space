import { useCallback, useEffect, useState, type FormEvent } from "react";
import {
  Activity,
  Coins,
  Download,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  Sliders,
  Trash2,
  Users,
  Wallet,
} from "lucide-react";
import { api, del, post, put, type Row } from "../api";
import { Card, Empty, Field, Modal, ROLE, fmt } from "../components/ui";
import { type Ctx } from "../context";

type TabId = "overview" | "users" | "actions" | "operations" | "rules" | "funding";

const BILLING_STATUS_META: Record<string, { label: string; cls: string }> = {
  BILLED: { label: "正常计费", cls: "badge good" },
  NON_BILLABLE: { label: "收费外 / 免扣", cls: "badge" },
  FAILED_WAIVED: { label: "失败免扣损费", cls: "badge warn" },
};

const PROVIDER_LABELS: Record<string, string> = {
  apikey_fan: "AI 中转站 (apikey.fan)",
  tikhub: "TikHub 采集接口",
  chanjing: "蝉镜数字人 (禅豆)",
  minimax_tts: "MiniMax 语音",
  apikey_fan_text: "AI 中转站 · 文本模型",
  apikey_fan_image: "AI 中转站 · 生图模型",
  cloud_asr: "云端 ASR 语音转写",
  justoneapi: "JustOneAPI 备源",
  "302ai": "302.AI 备源",
};

function notifyCreditsChanged() {
  if (typeof window !== "undefined") {
    window.dispatchEvent(new Event("acq-credits-updated"));
  }
}

export default function CreditsAdminPage(c: Ctx) {
  const [tab, setTab] = useState<TabId>("overview");
  const [startDate, setStartDate] = useState("");
  const [endDate, setEndDate] = useState("");
  const [loading, setLoading] = useState(false);

  // Overview state
  const [overview, setOverview] = useState<Row | null>(null);
  // Users state
  const [usersList, setUsersList] = useState<Row[]>([]);
  const [userSearch, setUserSearch] = useState("");
  const [userRoleFilter, setUserRoleFilter] = useState("");
  // Actions state
  const [actionsList, setActionsList] = useState<Row[]>([]);
  // Operations drill-down state
  const [opsFilter, setOpsFilter] = useState({
    user_id: "",
    action_key: "",
    billing_status: "all",
    channel_mode: "all",
    has_external_usage: "all",
    search: "",
    page: 1,
  });
  const [opsData, setOpsData] = useState<{ total: number; items: Row[] }>({ total: 0, items: [] });
  const [opDetail, setOpDetail] = useState<Row | null>(null);

  // Rules state
  const [rules, setRules] = useState<Row | null>(null);
  // Funding batches state
  const [batches, setBatches] = useState<Row[]>([]);

  // Reset / Adjust modal state
  const [creditModal, setCreditModal] = useState<{ user: Row; mode: "reset" | "recharge" | "grant" | "deduct" } | null>(null);
  const [modalValue, setModalValue] = useState("100");
  const [modalRemark, setModalRemark] = useState("");

  // New funding batch modal state
  const [showBatchModal, setShowBatchModal] = useState(false);

  const loadTab = useCallback(async () => {
    setLoading(true);
    try {
      const dr = new URLSearchParams();
      if (startDate) dr.set("start_date", startDate);
      if (endDate) dr.set("end_date", endDate);

      if (tab === "overview") {
        const res = await api<Row>(`/credits/admin/overview?${dr.toString()}`);
        setOverview(res);
      } else if (tab === "users") {
        if (userSearch) dr.set("search", userSearch);
        if (userRoleFilter) dr.set("role", userRoleFilter);
        const res = await api<{ items: Row[] }>(`/credits/admin/users?${dr.toString()}`);
        setUsersList(res.items || []);
      } else if (tab === "actions") {
        const res = await api<{ items: Row[] }>(`/credits/admin/actions?${dr.toString()}`);
        setActionsList(res.items || []);
      } else if (tab === "operations") {
        const q = new URLSearchParams(dr);
        if (opsFilter.user_id) q.set("user_id", opsFilter.user_id);
        if (opsFilter.action_key) q.set("action_key", opsFilter.action_key);
        if (opsFilter.billing_status !== "all") q.set("billing_status", opsFilter.billing_status);
        if (opsFilter.channel_mode !== "all") q.set("channel_mode", opsFilter.channel_mode);
        if (opsFilter.has_external_usage !== "all") q.set("has_external_usage", opsFilter.has_external_usage);
        if (opsFilter.search) q.set("search", opsFilter.search);
        q.set("page", String(opsFilter.page));
        q.set("page_size", "20");
        const res = await api<{ total: number; items: Row[] }>(`/credits/admin/operations?${q.toString()}`);
        setOpsData(res);
      } else if (tab === "rules") {
        const res = await api<Row>("/credits/admin/rules");
        setRules(res);
      } else if (tab === "funding") {
        const res = await api<{ items: Row[] }>("/credits/admin/funding-batches");
        setBatches(res.items || []);
      }
    } finally {
      setLoading(false);
    }
  }, [tab, startDate, endDate, userSearch, userRoleFilter, opsFilter]);

  useEffect(() => {
    void loadTab();
  }, [loadTab, c.version]);

  function drillToOperations(patch: Partial<typeof opsFilter>) {
    setOpsFilter((prev) => ({
      ...prev,
      user_id: "",
      action_key: "",
      billing_status: "all",
      channel_mode: "all",
      has_external_usage: "all",
      search: "",
      page: 1,
      ...patch,
    }));
    setTab("operations");
  }

  async function submitCreditModal(e: FormEvent) {
    e.preventDefault();
    if (!creditModal) return;
    const val = Number(modalValue);
    if (!Number.isFinite(val) || val < 0) return;
    await c.run(async () => {
      if (creditModal.mode === "reset") {
        await post(`/credits/admin/users/${creditModal.user.user_id}/reset`, {
          target_credits: val,
          remark: modalRemark,
        });
      } else {
        await post(`/credits/admin/users/${creditModal.user.user_id}/adjust`, {
          amount: val,
          mode: creditModal.mode,
          remark: modalRemark,
        });
      }
      setCreditModal(null);
      notifyCreditsChanged();
      await loadTab();
    }, "用户积分已更新");
  }

  async function saveRules() {
    if (!rules) return;
    await c.run(async () => {
      await put("/credits/admin/rules", {
        enabled: Boolean(rules.enabled),
        fail_open: Boolean(rules.fail_open),
        new_user_default_credits: Number(rules.new_user_default_credits || 0),
        non_official_ratio: Number(rules.non_official_ratio || 0),
        rounding_mode: rules.rounding_mode || "round_2",
        action_configs: rules.action_configs || {},
      });
      notifyCreditsChanged();
      await loadTab();
    }, "积分规则已保存");
  }

  async function submitFundingBatch(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const d = Object.fromEntries(new FormData(e.currentTarget));
    await c.run(async () => {
      await post("/credits/admin/funding-batches", {
        provider: String(d.provider || ""),
        purchase_date: String(d.purchase_date || ""),
        billing_mode: String(d.billing_mode || "prepaid_quota"),
        paid_cny: Number(d.paid_cny || 0),
        granted_units: Number(d.granted_units || 1),
        unit_name: String(d.unit_name || "USD"),
        remark: String(d.remark || ""),
      });
      setShowBatchModal(false);
      await loadTab();
    }, "采购充值批次已登记");
  }

  function exportOperationsCsv() {
    const q = new URLSearchParams();
    if (startDate) q.set("start_date", startDate);
    if (endDate) q.set("end_date", endDate);
    if (opsFilter.user_id) q.set("user_id", opsFilter.user_id);
    if (opsFilter.action_key) q.set("action_key", opsFilter.action_key);
    if (opsFilter.billing_status !== "all") q.set("billing_status", opsFilter.billing_status);
    if (opsFilter.channel_mode !== "all") q.set("channel_mode", opsFilter.channel_mode);
    if (opsFilter.has_external_usage !== "all") q.set("has_external_usage", opsFilter.has_external_usage);
    if (opsFilter.search) q.set("search", opsFilter.search);
    window.open(`/api/credits/admin/operations/export?${q.toString()}`, "_blank", "noopener");
  }

  return (
    <>
      <div className="tabs" role="group" aria-label="积分管理模块">
        <button type="button" className={tab === "overview" ? "active" : ""} onClick={() => setTab("overview")}>概览与外部余额</button>
        <button type="button" className={tab === "users" ? "active" : ""} onClick={() => setTab("users")}>按用户统计</button>
        <button type="button" className={tab === "actions" ? "active" : ""} onClick={() => setTab("actions")}>按操作项统计</button>
        <button type="button" className={tab === "operations" ? "active" : ""} onClick={() => setTab("operations")}>外部操作与成本明细</button>
        <button type="button" className={tab === "rules" ? "active" : ""} onClick={() => setTab("rules")}>积分规则配置</button>
        <button type="button" className={tab === "funding" ? "active" : ""} onClick={() => setTab("funding")}>采购与对账台账</button>
      </div>

      {tab !== "rules" && tab !== "funding" && (
        <div className="button-row" style={{ marginBottom: 14, flexWrap: "wrap", gap: 10 }}>
          <input type="date" value={startDate} onChange={(e) => setStartDate(e.target.value)} aria-label="开始日期" />
          <span style={{ color: "var(--muted)" }}>至</span>
          <input type="date" value={endDate} onChange={(e) => setEndDate(e.target.value)} aria-label="结束日期" />
          {(startDate || endDate) && (
            <button type="button" className="text-button" onClick={() => { setStartDate(""); setEndDate(""); }}>
              清空日期
            </button>
          )}
          <button type="button" className="text-button" onClick={() => void loadTab()} disabled={loading}>
            <RotateCcw size={15} /> {loading ? "加载中…" : "刷新"}
          </button>
        </div>
      )}

      {tab === "overview" && overview && (
        <>
          <div className="stats-grid">
            <div className="stat">
              <div className="stat-icon"><Coins size={20} /></div>
              <div>
                <span>区间实扣积分</span>
                <strong>{overview.kpis?.total_consumed_credits ?? 0}</strong>
                <small>有效计费 {overview.kpis?.billed_ops ?? 0} 次 · 收费外 {overview.kpis?.non_billable_ops ?? 0} 次</small>
              </div>
            </div>
            <div className="stat">
              <div className="stat-icon"><Activity size={20} /></div>
              <div>
                <span>失败免扣损费</span>
                <strong>{overview.kpis?.total_lost_credits ?? 0}</strong>
                <small>失败退回 {overview.kpis?.failed_waived_ops ?? 0} 次（仅触达外部接口计入损费）</small>
              </div>
            </div>
            <div className="stat">
              <div className="stat-icon"><ShieldCheck size={20} /></div>
              <div>
                <span>Blnk 账本状态</span>
                <strong>{overview.blnk_healthy ? "在线" : "降级放行"}</strong>
                <small>待补偿队列：{overview.pending_compensations ?? 0} 条 · Fail-Open {overview.fail_open ? "开启" : "关闭"}</small>
              </div>
            </div>
            <div className="stat">
              <div className="stat-icon"><Wallet size={20} /></div>
              <div>
                <span>全平台外部操作</span>
                <strong>{overview.kpis?.total_ops ?? 0}</strong>
                <small>真实金额换算能力：第一期预留（明细展示 —）</small>
              </div>
            </div>
          </div>

          <Card
            title="外部供应商只读余额快照"
            subtitle="实时查询各外部平台官网接口余额，用于内部消耗核对"
            action={
              <div className="button-row">
                <button
                  type="button"
                  className="text-button"
                  onClick={() =>
                    c.run(async () => {
                      const res = await post("/credits/admin/compensations/retry", {});
                      await loadTab();
                      c.notify(`超时回收 ${res.swept_holds} 条，补偿 ${res.resolved_compensations} 条`);
                    })
                  }
                >
                  补偿与超时回收
                </button>
                <button
                  type="button"
                  className="primary"
                  onClick={() =>
                    c.run(async () => {
                      await post("/credits/admin/reconcile/sync", {});
                      await loadTab();
                    }, "外部余额快照已同步")
                  }
                >
                  <RefreshCw size={15} /> 同步外部余额
                </button>
              </div>
            }
          >
            {Array.isArray(overview.provider_snapshots) && overview.provider_snapshots.length > 0 ? (
              <div className="three-columns">
                {overview.provider_snapshots.map((snap: Row) => (
                  <Card
                    key={snap.provider}
                    title={PROVIDER_LABELS[snap.provider] || snap.provider}
                    subtitle={snap.synced_at ? `同步时间：${fmt(snap.synced_at)}` : "尚未同步"}
                  >
                    <p style={{ fontSize: 22, fontWeight: 700, margin: "6px 0" }}>
                      {snap.balance !== null && snap.balance !== undefined ? `${snap.balance} ${snap.unit}` : "—"}
                    </p>
                    <p style={{ color: "var(--muted)", fontSize: 13 }}>{snap.message || "—"}</p>
                  </Card>
                ))}
              </div>
            ) : (
              <Empty title="尚未同步外部供应商余额" body="点击右上角「同步外部余额」即可拉取 AI 中转站、TikHub、蝉镜只读余额。" />
            )}
          </Card>

          <div className="two-columns" style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(340px, 1fr))", gap: 16 }}>
            <Card title="高频操作排行榜">
              {overview.top_actions?.length ? (
                <div className="table-scroll">
                  <table>
                    <thead><tr><th>操作项</th><th>次数</th><th>实扣积分</th><th>失败损费</th></tr></thead>
                    <tbody>
                      {overview.top_actions.map((a: Row) => (
                        <tr key={a.action_key}>
                          <td><button type="button" className="text-button" onClick={() => drillToOperations({ action_key: a.action_key })}>{a.action_label}</button></td>
                          <td>{a.count}</td>
                          <td>{a.billed}</td>
                          <td>{a.lost}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : <Empty title="暂无数据" body="运行业务操作后会在此聚合。" />}
            </Card>
            <Card title="高消耗成员排行榜">
              {overview.top_users?.length ? (
                <div className="table-scroll">
                  <table>
                    <thead><tr><th>成员</th><th>角色</th><th>操作次数</th><th>实扣积分</th></tr></thead>
                    <tbody>
                      {overview.top_users.map((u: Row) => (
                        <tr key={u.user_id}>
                          <td><button type="button" className="text-button" onClick={() => drillToOperations({ user_id: u.user_id })}>{u.user_name}</button></td>
                          <td>{ROLE[u.user_role] || u.user_role}</td>
                          <td>{u.count}</td>
                          <td>{u.billed}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : <Empty title="暂无数据" body="运行业务操作后会在此聚合。" />}
            </Card>
          </div>
        </>
      )}

      {tab === "users" && (
        <Card
          title={`按用户积分统计 · ${usersList.length}`}
          subtitle="团队长与队员适用相同扣费规则；管理员免扣费免拦截，仍记录外部调用成本"
          action={
            <button
              type="button"
              className="primary"
              onClick={() =>
                c.run(async () => {
                  const res = await post("/credits/admin/users/batch-init", {});
                  await loadTab();
                  notifyCreditsChanged();
                  c.notify(`已初始化 ${res.initialized} 个存量非管理员账户，跳过 ${res.skipped} 个`);
                })
              }
            >
              <Users size={15} /> 一键初始化存量成员积分
            </button>
          }
        >
          <div className="button-row" style={{ marginBottom: 12, flexWrap: "wrap", gap: 10 }}>
            <input
              placeholder="搜索姓名或登录名…"
              value={userSearch}
              onChange={(e) => setUserSearch(e.target.value)}
            />
            <select value={userRoleFilter} onChange={(e) => setUserRoleFilter(e.target.value)}>
              <option value="">全部角色</option>
              <option value="member">队员</option>
              <option value="leader">团队长</option>
              <option value="admin">管理员（免扣）</option>
            </select>
          </div>
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>成员</th>
                  <th>角色 / 团队</th>
                  <th>当前余额</th>
                  <th>冻结中</th>
                  <th>可用余额</th>
                  <th>区间消耗</th>
                  <th>失败免扣次数/损费</th>
                  <th>总调用次</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {usersList.map((u) => (
                  <tr key={u.user_id}>
                    <td>
                      <strong>{u.name}</strong>
                      <small>{u.username}</small>
                    </td>
                    <td>
                      {ROLE[u.role] || u.role}
                      <small>{u.role === "admin" ? "免扣费" : u.team_name || "直属"}</small>
                    </td>
                    <td>{u.exempt ? "免限额" : u.balance}</td>
                    <td>{u.exempt ? "—" : u.inflight}</td>
                    <td style={{ fontWeight: 700 }}>{u.exempt ? "免限额" : u.available}</td>
                    <td>{u.consumed_credits}</td>
                    <td>{u.failed_waived_count} 次 / {u.lost_credits}</td>
                    <td>{u.op_count}</td>
                    <td>
                      <div className="button-row">
                        <button type="button" className="text-button" onClick={() => drillToOperations({ user_id: u.user_id })}>
                          穿透明细
                        </button>
                        {!u.exempt && (
                          <>
                            <button
                              type="button"
                              className="text-button"
                              onClick={() => {
                                setModalValue("100");
                                setModalRemark("");
                                setCreditModal({ user: u, mode: "reset" });
                              }}
                            >
                              重置积分
                            </button>
                            <button
                              type="button"
                              className="text-button"
                              onClick={() => {
                                setModalValue("50");
                                setModalRemark("");
                                setCreditModal({ user: u, mode: "recharge" });
                              }}
                            >
                              充值/赠送
                            </button>
                          </>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      )}

      {tab === "actions" && (
        <Card title="按操作项维度统计" subtitle="包含 B01–B09 计费业务点及全部收费外外部接口调用">
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>编号</th>
                  <th>操作名称</th>
                  <th>分类</th>
                  <th>当前单价配置</th>
                  <th>总调用次</th>
                  <th>失败免扣次</th>
                  <th>实扣积分</th>
                  <th>失败损耗积分</th>
                  <th>用量汇总</th>
                  <th>明细</th>
                </tr>
              </thead>
              <tbody>
                {actionsList.map((a) => (
                  <tr key={a.action_key}>
                    <td><span className="badge">{a.code}</span></td>
                    <td><strong>{a.action_label}</strong></td>
                    <td>{a.category}</td>
                    <td>
                      {a.billable_rule
                        ? `${a.configured_credits} / ${a.billing_unit === "per_image" ? "张" : "次"}${a.enabled ? "" : "（停用）"}`
                        : "收费外（0积分）"}
                    </td>
                    <td>{a.op_count}</td>
                    <td>{a.failed_waived_count}</td>
                    <td>{a.billed_credits}</td>
                    <td>{a.lost_credits}</td>
                    <td>
                      {a.input_tokens + a.output_tokens > 0 ? `${a.input_tokens + a.output_tokens} tok ` : ""}
                      {a.images > 0 ? `${a.images} 图 ` : ""}
                      {a.chars > 0 ? `${a.chars} 字` : ""}
                      {a.input_tokens + a.output_tokens === 0 && a.images === 0 && a.chars === 0 ? `${a.sub_calls} 子调用` : ""}
                    </td>
                    <td>
                      <button type="button" className="text-button" onClick={() => drillToOperations({ action_key: a.action_key })}>
                        穿透明细
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      )}

      {tab === "operations" && (
        <Card
          title={`全平台外部操作与成本明细 · ${opsData.total}`}
          subtitle="覆盖计费操作、个人凭证免扣、收费外调用与失败退回；真实人民币成本列将在第二期接入 CostDriver"
          action={
            <button type="button" className="primary" onClick={exportOperationsCsv}>
              <Download size={15} /> 导出 CSV
            </button>
          }
        >
          <div className="button-row" style={{ marginBottom: 14, flexWrap: "wrap", gap: 10 }}>
            <input
              placeholder="搜索记录ID / 业务对象 / 错误…"
              value={opsFilter.search}
              onChange={(e) => setOpsFilter((p) => ({ ...p, search: e.target.value, page: 1 }))}
            />
            <select
              value={opsFilter.billing_status}
              onChange={(e) => setOpsFilter((p) => ({ ...p, billing_status: e.target.value, page: 1 }))}
            >
              <option value="all">全部计费分类</option>
              <option value="BILLED">正常计费</option>
              <option value="NON_BILLABLE">收费外 / 免扣</option>
              <option value="FAILED_WAIVED">失败免扣损费</option>
            </select>
            <select
              value={opsFilter.channel_mode}
              onChange={(e) => setOpsFilter((p) => ({ ...p, channel_mode: e.target.value, page: 1 }))}
            >
              <option value="all">全部凭证通道</option>
              <option value="platform_official">平台官方凭证</option>
              <option value="personal_credential">个人凭证通道</option>
            </select>
            <select
              value={opsFilter.has_external_usage}
              onChange={(e) => setOpsFilter((p) => ({ ...p, has_external_usage: e.target.value, page: 1 }))}
            >
              <option value="all">是否触达外部</option>
              <option value="true">已触发外部调用</option>
              <option value="false">未触发外部调用</option>
            </select>
            {(opsFilter.user_id || opsFilter.action_key) && (
              <button
                type="button"
                className="text-button"
                onClick={() => drillToOperations({})}
              >
                清除用户/操作过滤
              </button>
            )}
          </div>

          {opsData.items.length === 0 ? (
            <Empty title="暂无匹配操作明细" body="调整筛选条件或触发外部操作后再查看。" />
          ) : (
            <>
              <div className="table-scroll">
                <table>
                  <thead>
                    <tr>
                      <th>时间</th>
                      <th>操作人</th>
                      <th>操作项 / 供应商</th>
                      <th>计费分类</th>
                      <th>实扣 / 损耗</th>
                      <th>底层用量</th>
                      <th>AI成本(¥)</th>
                      <th>外部成本(¥)</th>
                      <th>详情</th>
                    </tr>
                  </thead>
                  <tbody>
                    {opsData.items.map((op) => {
                      const bs = BILLING_STATUS_META[op.billing_status] || { label: op.billing_status, cls: "badge" };
                      const usg = op.usage_summary || {};
                      return (
                        <tr key={op.id}>
                          <td>{fmt(op.started_at)}</td>
                          <td>
                            <strong>{op.user_name}</strong>
                            <small>{ROLE[op.user_role] || op.user_role}</small>
                          </td>
                          <td>
                            <strong>{op.action_label}</strong>
                            <small>{(op.providers || []).join(", ") || "未触发外部"}</small>
                          </td>
                          <td><span className={bs.cls}>{bs.label}</span></td>
                          <td>
                            {op.billed_credits}
                            {Number(op.lost_credits) > 0 ? <small style={{ color: "#b42318" }}>损耗 {op.lost_credits}</small> : null}
                          </td>
                          <td>
                            {op.sub_call_count} 次
                            {Number(usg.total_tokens || 0) > 0 ? <small>{usg.total_tokens} tok</small> : null}
                            {Number(usg.images || 0) > 0 ? <small>{usg.images} 张</small> : null}
                            {Number(usg.chars || 0) > 0 ? <small>{usg.chars} 字</small> : null}
                          </td>
                          <td>{op.ai_cost_cny ?? "—"}</td>
                          <td>{op.external_cost_cny ?? "—"}</td>
                          <td>
                            <button
                              type="button"
                              className="text-button"
                              onClick={async () => {
                                const res = await api<Row>(`/credits/admin/operations/${op.id}`);
                                setOpDetail(res);
                              }}
                            >
                              子调用穿透
                            </button>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
              <div className="button-row" style={{ marginTop: 12, justifyContent: "space-between" }}>
                <span style={{ color: "var(--muted)", fontSize: 13 }}>共 {opsData.total} 条 · 第 {opsFilter.page} 页</span>
                <div className="button-row">
                  <button type="button" className="text-button" disabled={opsFilter.page <= 1} onClick={() => setOpsFilter((p) => ({ ...p, page: p.page - 1 }))}>上一页</button>
                  <button type="button" className="text-button" disabled={opsFilter.page * 20 >= opsData.total} onClick={() => setOpsFilter((p) => ({ ...p, page: p.page + 1 }))}>下一页</button>
                </div>
              </div>
            </>
          )}
        </Card>
      )}

      {tab === "rules" && rules && (
        <Card
          title="积分规则与个人通道配置"
          subtitle="统一设置新成员默认积分、失败兜底策略、个人凭证比例与 B01–B09 单价"
          action={
            <button type="button" className="primary" onClick={() => void saveRules()}>
              <Sliders size={15} /> 保存规则配置
            </button>
          }
        >
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))", gap: 14, marginBottom: 18 }}>
            <Field label="系统积分总开关">
              <label style={{ display: "flex", gap: 8, alignItems: "center" }}>
                <input
                  type="checkbox"
                  checked={Boolean(rules.enabled)}
                  onChange={(e) => setRules({ ...rules, enabled: e.target.checked })}
                />
                启用积分扣费与校验（关闭则全站仅统计不拦截）
              </label>
            </Field>
            <Field label="Blnk 异常降级策略">
              <label style={{ display: "flex", gap: 8, alignItems: "center" }}>
                <input
                  type="checkbox"
                  checked={Boolean(rules.fail_open)}
                  onChange={(e) => setRules({ ...rules, fail_open: e.target.checked })}
                />
                Fail-Open（账本失联时放行主业务并记入补偿队列）
              </label>
            </Field>
            <Field label="新用户默认初始积分">
              <input
                type="number"
                step="0.01"
                min="0"
                value={rules.new_user_default_credits ?? 100}
                onChange={(e) => setRules({ ...rules, new_user_default_credits: Number(e.target.value) })}
              />
            </Field>
            <Field label="非官方/个人凭证默认计费比例（0=全免）">
              <input
                type="number"
                step="0.05"
                min="0"
                max="10"
                value={rules.non_official_ratio ?? 0}
                onChange={(e) => setRules({ ...rules, non_official_ratio: Number(e.target.value) })}
              />
            </Field>
          </div>

          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>编号</th>
                  <th>操作名称</th>
                  <th>启用扣费</th>
                  <th>积分单价</th>
                  <th>计费方式</th>
                  <th>个人凭证策略</th>
                </tr>
              </thead>
              <tbody>
                {(rules.catalog || []).map((item: Row) => {
                  const cfg = (rules.action_configs || {})[item.action_key] || {};
                  const patchAction = (patch: Row) =>
                    setRules({
                      ...rules,
                      action_configs: {
                        ...(rules.action_configs || {}),
                        [item.action_key]: { ...cfg, ...patch },
                      },
                    });
                  return (
                    <tr key={item.action_key}>
                      <td><span className="badge">{item.code}</span></td>
                      <td>
                        <strong>{item.label}</strong>
                        <small>{item.ai_usage}</small>
                      </td>
                      <td>
                        <input
                          type="checkbox"
                          checked={cfg.enabled !== false}
                          onChange={(e) => patchAction({ enabled: e.target.checked })}
                        />
                      </td>
                      <td>
                        <input
                          type="number"
                          step="0.5"
                          min="0"
                          style={{ width: 90 }}
                          value={cfg.credits ?? item.default_credits}
                          onChange={(e) => patchAction({ credits: Number(e.target.value) })}
                        />
                      </td>
                      <td>
                        {item.supports_per_unit ? (
                          <select
                            value={cfg.billing_unit || "per_image"}
                            onChange={(e) => patchAction({ billing_unit: e.target.value })}
                          >
                            <option value="per_image">按张计费 (per_image)</option>
                            <option value="per_call">按次计费 (per_call)</option>
                          </select>
                        ) : "按次 (per_call)"}
                      </td>
                      <td>
                        {item.supports_personal_channel ? (
                          <div className="button-row" style={{ gap: 6 }}>
                            <select
                              value={cfg.personal_override_mode || "inherit_global"}
                              onChange={(e) => patchAction({ personal_override_mode: e.target.value })}
                            >
                              <option value="inherit_global">跟随全局比例</option>
                              <option value="percent">单独比例</option>
                              <option value="fixed">固定积分</option>
                            </select>
                            {cfg.personal_override_mode === "percent" && (
                              <input
                                type="number"
                                step="0.05"
                                min="0"
                                style={{ width: 70 }}
                                value={cfg.personal_percent ?? 0}
                                onChange={(e) => patchAction({ personal_percent: Number(e.target.value) })}
                              />
                            )}
                            {cfg.personal_override_mode === "fixed" && (
                              <input
                                type="number"
                                step="0.5"
                                min="0"
                                style={{ width: 70 }}
                                value={cfg.personal_fixed_credits ?? 0}
                                onChange={(e) => patchAction({ personal_fixed_credits: Number(e.target.value) })}
                              />
                            )}
                          </div>
                        ) : "仅平台官方通道"}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </Card>
      )}

      {tab === "funding" && (
        <Card
          title={`采购充值批次与对账台账 · ${batches.length}`}
          subtitle="手工登记 API 中转站/TikHub/MiniMax/蝉镜人民币充值订单，为第二期精确换算 CostDriver 提供真实折扣单价依据"
          action={
            <button type="button" className="primary" onClick={() => setShowBatchModal(true)}>
              + 登记采购批次
            </button>
          }
        >
          {batches.length === 0 ? (
            <Empty title="尚未登记采购充值批次" body="点击「登记采购批次」录入每次付款的人民币金额与对应平台授予额度（USD / 禅豆 / 字符）。" />
          ) : (
            <div className="table-scroll">
              <table>
                <thead>
                  <tr>
                    <th>采购日期</th>
                    <th>供应商</th>
                    <th>计费方式</th>
                    <th>实付人民币(¥)</th>
                    <th>到账额度</th>
                    <th>折算单价(¥/单位)</th>
                    <th>备注</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {batches.map((b) => (
                    <tr key={b.id}>
                      <td>{b.purchase_date}</td>
                      <td>{PROVIDER_LABELS[b.provider] || b.provider}</td>
                      <td>{b.billing_mode === "subscription" ? "包月/订阅" : "预付额度"}</td>
                      <td>¥{b.paid_cny}</td>
                      <td>{b.granted_units} {b.unit_name}</td>
                      <td>¥{Number(b.effective_cny_per_unit || 0).toFixed(4)}</td>
                      <td>{b.remark || "—"}</td>
                      <td>
                        <button
                          type="button"
                          className="text-button danger"
                          onClick={() =>
                            c.run(async () => {
                              await del(`/credits/admin/funding-batches/${b.id}`);
                              await loadTab();
                            }, "批次已删除")
                          }
                        >
                          <Trash2 size={14} /> 删除
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>
      )}

      {creditModal && (
        <Modal
          title={`${creditModal.mode === "reset" ? "重置用户积分" : "调整/充值用户积分"} · ${creditModal.user.name}`}
          onClose={() => setCreditModal(null)}
        >
          <form onSubmit={submitCreditModal}>
            <Field label={creditModal.mode === "reset" ? "目标积分余额（将直接重置到该值）" : "调整积分数量"}>
              <input
                type="number"
                step="0.01"
                min={creditModal.mode === "reset" ? "0" : "0.01"}
                required
                value={modalValue}
                onChange={(e) => setModalValue(e.target.value)}
              />
            </Field>
            {creditModal.mode !== "reset" && (
              <Field label="调整方向">
                <select
                  value={creditModal.mode}
                  onChange={(e) => setCreditModal({ ...creditModal, mode: e.target.value as "recharge" | "grant" | "deduct" })}
                >
                  <option value="recharge">管理员充值（增加）</option>
                  <option value="grant">管理员赠送（增加）</option>
                  <option value="deduct">管理员扣减（减少）</option>
                </select>
              </Field>
            )}
            <Field label="备注说明（选填）">
              <input
                placeholder="例如：月度内部额度重置 / 活动补发"
                value={modalRemark}
                onChange={(e) => setModalRemark(e.target.value)}
              />
            </Field>
            <div className="modal-actions">
              <button type="submit" className="primary">确认提交</button>
            </div>
          </form>
        </Modal>
      )}

      {showBatchModal && (
        <Modal title="登记供应商采购充值批次" onClose={() => setShowBatchModal(false)}>
          <form onSubmit={submitFundingBatch}>
            <Field label="供应商">
              <select name="provider" defaultValue="apikey_fan_text">
                <option value="apikey_fan_text">AI 中转站 (apikey.fan)</option>
                <option value="tikhub">TikHub 采集接口</option>
                <option value="minimax_tts">MiniMax 语音</option>
                <option value="chanjing">蝉镜数字人</option>
                <option value="justoneapi">JustOneAPI 备源</option>
              </select>
            </Field>
            <Field label="采购日期">
              <input name="purchase_date" type="date" required defaultValue={new Date().toISOString().slice(0, 10)} />
            </Field>
            <Field label="计费模式">
              <select name="billing_mode" defaultValue="prepaid_quota">
                <option value="prepaid_quota">按量预付额度</option>
                <option value="subscription">包月/订阅周期</option>
              </select>
            </Field>
            <Field label="实付金额 (人民币 ¥)">
              <input name="paid_cny" type="number" step="0.01" min="0" required defaultValue="100" />
            </Field>
            <Field label="到账额度数量">
              <input name="granted_units" type="number" step="0.01" min="0.01" required defaultValue="20" />
            </Field>
            <Field label="额度单位（如 USD / 禅豆 / 字符）">
              <input name="unit_name" required defaultValue="USD" />
            </Field>
            <Field label="备注">
              <input name="remark" placeholder="如：官网折扣券充值 / 账号备注" />
            </Field>
            <div className="modal-actions">
              <button type="submit" className="primary">保存批次</button>
            </div>
          </form>
        </Modal>
      )}

      {opDetail && (
        <Modal title={`外部操作子调用穿透 · ${opDetail.operation?.action_label || ""}`} onClose={() => setOpDetail(null)}>
          <div style={{ display: "grid", gap: 10 }}>
            <div style={{ fontSize: 13, color: "var(--muted)" }}>
              记录 ID：{opDetail.operation?.id} · 操作人：{opDetail.operation?.user_name} · 计费：{BILLING_STATUS_META[opDetail.operation?.billing_status]?.label || opDetail.operation?.billing_status}
              · 实扣：{opDetail.operation?.billed_credits} · 失败损费：{opDetail.operation?.lost_credits}
              {opDetail.operation?.blnk_tx_id ? ` · Blnk Tx: ${opDetail.operation.blnk_tx_id}` : ""}
              {opDetail.operation?.error_message ? <div style={{ color: "#b42318", marginTop: 4 }}>错误：{opDetail.operation.error_message}</div> : null}
            </div>
            {Array.isArray(opDetail.sub_calls) && opDetail.sub_calls.length > 0 ? (
              <div className="table-scroll">
                <table>
                  <thead>
                    <tr>
                      <th>供应商</th>
                      <th>端点 / 模型</th>
                      <th>凭证范围</th>
                      <th>用量</th>
                      <th>状态码</th>
                      <th>耗时</th>
                    </tr>
                  </thead>
                  <tbody>
                    {opDetail.sub_calls.map((sc: Row) => (
                      <tr key={sc.id}>
                        <td>{sc.provider}</td>
                        <td>{sc.model || sc.endpoint}</td>
                        <td>{sc.credential_scope === "personal" ? "个人凭证" : "平台系统"}</td>
                        <td>
                          {sc.input_tokens || sc.output_tokens
                            ? `in ${sc.input_tokens} / out ${sc.output_tokens}`
                            : `${sc.units} ${sc.unit_type}`}
                        </td>
                        <td>{sc.http_status}</td>
                        <td>{sc.duration_ms} ms</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <Empty title="未产生外部子调用" body="校验/预检失败或空跑操作未触达任何外部接口。" />
            )}
          </div>
        </Modal>
      )}
    </>
  );
}
