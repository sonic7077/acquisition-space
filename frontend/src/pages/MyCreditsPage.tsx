import { useCallback, useEffect, useState } from "react";
import { Coins, Lock, ReceiptText, RotateCcw, Wallet } from "lucide-react";
import { api, type Row } from "../api";
import { Card, Empty, Modal, fmt } from "../components/ui";
import { type Ctx } from "../context";

const ENTRY_TYPE_LABEL: Record<string, string> = {
  INIT_GRANT: "初始发放",
  ADMIN_RECHARGE: "管理员充值",
  ADMIN_GRANT: "管理员赠送",
  ADMIN_RESET: "管理员重置",
  ADMIN_ADJUST: "管理员调整",
  CONSUME_HOLD: "执行冻结",
  CONSUME_COMMIT: "执行扣减",
  HOLD_VOID_REFUND: "失败解冻退回",
};

const BILLING_STATUS_LABEL: Record<string, { label: string; cls: string }> = {
  BILLED: { label: "正常计费", cls: "badge good" },
  NON_BILLABLE: { label: "免费/收费外", cls: "badge" },
  FAILED_WAIVED: { label: "失败免扣退回", cls: "badge warn" },
};

const OP_STATUS_LABEL: Record<string, string> = {
  running: "进行中",
  succeeded: "成功",
  partial: "部分完成",
  failed: "失败",
  cancelled: "已取消",
};

export default function MyCreditsPage(c: Ctx) {
  const [tab, setTab] = useState<"ledger" | "operations">("ledger");
  const [summary, setSummary] = useState<Row | null>(null);
  const [category, setCategory] = useState("all");
  const [billingStatus, setBillingStatus] = useState("all");
  const [startDate, setStartDate] = useState("");
  const [endDate, setEndDate] = useState("");
  const [ledgerPage, setLedgerPage] = useState(1);
  const [opsPage, setOpsPage] = useState(1);
  const [ledgerData, setLedgerData] = useState<{ total: number; items: Row[] }>({ total: 0, items: [] });
  const [opsData, setOpsData] = useState<{ total: number; items: Row[] }>({ total: 0, items: [] });
  const [loading, setLoading] = useState(false);
  const [detail, setDetail] = useState<Row | null>(null);

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const bal = await api<Row>("/credits/my/balance");
      setSummary(bal);
      const q = new URLSearchParams();
      if (startDate) q.set("start_date", startDate);
      if (endDate) q.set("end_date", endDate);
      if (tab === "ledger") {
        q.set("category", category);
        q.set("page", String(ledgerPage));
        q.set("page_size", "20");
        const res = await api<{ total: number; items: Row[] }>(`/credits/my/ledger?${q.toString()}`);
        setLedgerData(res);
      } else {
        q.set("billing_status", billingStatus);
        q.set("page", String(opsPage));
        q.set("page_size", "20");
        const res = await api<{ total: number; items: Row[] }>(`/credits/my/operations?${q.toString()}`);
        setOpsData(res);
      }
    } finally {
      setLoading(false);
    }
  }, [tab, category, billingStatus, startDate, endDate, ledgerPage, opsPage]);

  useEffect(() => {
    void loadAll();
  }, [loadAll, c.version]);

  async function openDetail(opId: string) {
    const res = await api<Row>(`/credits/my/operations/${opId}`);
    setDetail(res);
  }

  return (
    <>
      <div className="stats-grid">
        <div className="stat">
          <div className="stat-icon"><Wallet size={20} /></div>
          <div>
            <span>当前可用积分</span>
            <strong>{summary ? Number(summary.available || 0).toFixed(2).replace(/\.00$/, "") : "—"}</strong>
            <small>{summary?.blnk_connected === false ? "离线缓存镜像（Fail-Open）" : "Blnk 实时账本余额"}</small>
          </div>
        </div>
        <div className="stat">
          <div className="stat-icon"><Coins size={20} /></div>
          <div>
            <span>账户总余额</span>
            <strong>{summary ? Number(summary.balance || 0).toFixed(2).replace(/\.00$/, "") : "—"}</strong>
            <small>包含进行中任务预扣金额</small>
          </div>
        </div>
        <div className="stat">
          <div className="stat-icon"><Lock size={20} /></div>
          <div>
            <span>进行中冻结</span>
            <strong>{summary ? Number(summary.inflight || 0).toFixed(2).replace(/\.00$/, "") : "—"}</strong>
            <small>异步任务成功后扣减，失败自动释放</small>
          </div>
        </div>
        <div className="stat">
          <div className="stat-icon"><ReceiptText size={20} /></div>
          <div>
            <span>累计账务流水</span>
            <strong>{ledgerData.total}</strong>
            <small>{summary?.credits_enabled === false ? "当前计费开关已暂停" : "队员与团队长同规则计费"}</small>
          </div>
        </div>
      </div>

      <Card
        title="我的积分与外部操作记录"
        subtitle="每次消耗、冻结、失败释放、充值/重置均完整留痕；使用个人凭证通道按平台配置计费"
        action={
          <button type="button" className="text-button" onClick={() => void loadAll()} disabled={loading}>
            <RotateCcw size={15} /> {loading ? "加载中…" : "刷新"}
          </button>
        }
      >
        <div className="tabs" style={{ marginBottom: 14 }}>
          <button type="button" className={tab === "ledger" ? "active" : ""} onClick={() => setTab("ledger")}>
            积分账户流水
          </button>
          <button type="button" className={tab === "operations" ? "active" : ""} onClick={() => setTab("operations")}>
            我的业务与外部调用明细
          </button>
        </div>

        <div className="button-row" style={{ marginBottom: 14, flexWrap: "wrap", gap: 10 }}>
          {tab === "ledger" ? (
            <select value={category} onChange={(e) => { setCategory(e.target.value); setLedgerPage(1); }}>
              <option value="all">全部流水类型</option>
              <option value="consume">消耗扣减</option>
              <option value="hold">进行中冻结</option>
              <option value="refund">失败解冻退回</option>
              <option value="recharge">初始/充值/重置/赠送</option>
            </select>
          ) : (
            <select value={billingStatus} onChange={(e) => { setBillingStatus(e.target.value); setOpsPage(1); }}>
              <option value="all">全部计费分类</option>
              <option value="BILLED">正常计费</option>
              <option value="FAILED_WAIVED">失败免扣退回</option>
              <option value="NON_BILLABLE">免费 / 个人凭证 / 收费外</option>
            </select>
          )}
          <input type="date" value={startDate} onChange={(e) => { setStartDate(e.target.value); setLedgerPage(1); setOpsPage(1); }} />
          <span style={{ color: "var(--muted)" }}>至</span>
          <input type="date" value={endDate} onChange={(e) => { setEndDate(e.target.value); setLedgerPage(1); setOpsPage(1); }} />
          {(startDate || endDate) && (
            <button type="button" className="text-button" onClick={() => { setStartDate(""); setEndDate(""); }}>
              清空日期
            </button>
          )}
        </div>

        {tab === "ledger" ? (
          ledgerData.items.length === 0 ? (
            <Empty title="暂无积分流水" body="触发素材采集、文案生成、审稿建议、视频或生图操作后会在此展示流水明细。" />
          ) : (
            <>
              <div className="table-scroll">
                <table>
                  <thead>
                    <tr>
                      <th>时间</th>
                      <th>类型</th>
                      <th>关联操作</th>
                      <th>通道</th>
                      <th>变动积分</th>
                      <th>结算后余额</th>
                      <th>状态</th>
                      <th>备注</th>
                    </tr>
                  </thead>
                  <tbody>
                    {ledgerData.items.map((item) => (
                      <tr key={item.id}>
                        <td>{fmt(item.created_at)}</td>
                        <td>{ENTRY_TYPE_LABEL[item.entry_type] || item.entry_type}</td>
                        <td>{item.action_label || "—"}</td>
                        <td>{item.channel_mode === "personal_credential" ? "个人凭证" : "平台官方"}</td>
                        <td style={{ fontWeight: 600, color: Number(item.signed_delta) < 0 ? "#b42318" : Number(item.signed_delta) > 0 ? "#067647" : undefined }}>
                          {Number(item.signed_delta) > 0 ? `+${item.signed_delta}` : item.signed_delta}
                        </td>
                        <td>{item.balance_after}</td>
                        <td>
                          <span className={item.status === "APPLIED" ? "badge good" : item.status === "INFLIGHT" ? "badge warn" : "badge"}>
                            {item.status === "APPLIED" ? "已入账" : item.status === "INFLIGHT" ? "冻结中" : "已解冻退回"}
                          </span>
                        </td>
                        <td>{item.remark || "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <div className="button-row" style={{ marginTop: 12, justifyContent: "space-between" }}>
                <span style={{ color: "var(--muted)", fontSize: 13 }}>共 {ledgerData.total} 条 · 第 {ledgerPage} 页</span>
                <div className="button-row">
                  <button type="button" className="text-button" disabled={ledgerPage <= 1} onClick={() => setLedgerPage((p) => p - 1)}>上一页</button>
                  <button type="button" className="text-button" disabled={ledgerPage * 20 >= ledgerData.total} onClick={() => setLedgerPage((p) => p + 1)}>下一页</button>
                </div>
              </div>
            </>
          )
        ) : opsData.items.length === 0 ? (
          <Empty title="暂无外部操作明细" body="您发起的外部 AI 与接口调用会按业务操作聚合并展示于此。" />
        ) : (
          <>
            <div className="table-scroll">
              <table>
                <thead>
                  <tr>
                    <th>时间</th>
                    <th>业务操作</th>
                    <th>计费分类</th>
                    <th>执行结果</th>
                    <th>通道</th>
                    <th>实扣积分</th>
                    <th>触发外部用量</th>
                    <th>明细</th>
                  </tr>
                </thead>
                <tbody>
                  {opsData.items.map((op) => {
                    const bs = BILLING_STATUS_LABEL[op.billing_status] || { label: op.billing_status, cls: "badge" };
                    const usg = op.usage_summary || {};
                    return (
                      <tr key={op.id}>
                        <td>{fmt(op.started_at)}</td>
                        <td>
                          <strong>{op.action_label}</strong>
                          <small>{(op.providers || []).join(", ") || "—"}</small>
                        </td>
                        <td><span className={bs.cls}>{bs.label}</span></td>
                        <td>{OP_STATUS_LABEL[op.op_status] || op.op_status}</td>
                        <td>{op.channel_mode === "personal_credential" ? "个人凭证" : "平台官方"}</td>
                        <td>{op.billed_credits}</td>
                        <td>
                          {op.has_external_usage ? (
                            <span>
                              {op.sub_call_count} 次调用
                              {Number(usg.total_tokens || 0) > 0 ? ` · ${usg.total_tokens} tok` : ""}
                              {Number(usg.images || 0) > 0 ? ` · ${usg.images} 图` : ""}
                              {Number(usg.chars || 0) > 0 ? ` · ${usg.chars} 字` : ""}
                            </span>
                          ) : "未触发"}
                        </td>
                        <td>
                          <button type="button" className="text-button" onClick={() => void openDetail(op.id)}>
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
              <span style={{ color: "var(--muted)", fontSize: 13 }}>共 {opsData.total} 条 · 第 {opsPage} 页</span>
              <div className="button-row">
                <button type="button" className="text-button" disabled={opsPage <= 1} onClick={() => setOpsPage((p) => p - 1)}>上一页</button>
                <button type="button" className="text-button" disabled={opsPage * 20 >= opsData.total} onClick={() => setOpsPage((p) => p + 1)}>下一页</button>
              </div>
            </div>
          </>
        )}
      </Card>

      {detail && (
        <Modal title={`操作穿透 · ${detail.operation?.action_label || ""}`} onClose={() => setDetail(null)}>
          <div style={{ display: "grid", gap: 10 }}>
            <div style={{ fontSize: 13, color: "var(--muted)" }}>
              记录 ID：{detail.operation?.id} · 计费：{BILLING_STATUS_LABEL[detail.operation?.billing_status]?.label || detail.operation?.billing_status} · 实扣：{detail.operation?.billed_credits} 积分
              {detail.operation?.error_message ? <div style={{ color: "#b42318", marginTop: 4 }}>错误：{detail.operation.error_message}</div> : null}
            </div>
            {Array.isArray(detail.sub_calls) && detail.sub_calls.length > 0 ? (
              <div className="table-scroll">
                <table>
                  <thead>
                    <tr>
                      <th>供应商</th>
                      <th>接口/模型</th>
                      <th>用量</th>
                      <th>状态码</th>
                      <th>耗时</th>
                    </tr>
                  </thead>
                  <tbody>
                    {detail.sub_calls.map((sc: Row) => (
                      <tr key={sc.id}>
                        <td>{sc.provider}</td>
                        <td>{sc.model || sc.endpoint}</td>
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
              <Empty title="本次操作未实际发起外部子调用" body="校验拦截或任务尚未触达外部接口时不会产生子调用记录。" />
            )}
          </div>
        </Modal>
      )}
    </>
  );
}
