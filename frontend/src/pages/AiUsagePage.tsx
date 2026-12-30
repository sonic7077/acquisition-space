import { useEffect, useMemo, useState } from "react";
import { Activity, Bot, Coins, Cpu, RefreshCw, Search } from "lucide-react";
import { api, type Row } from "../api";
import CartoonLoading from "../components/CartoonLoading";
import { Card, Empty, getError } from "../components/ui";
import type { Ctx } from "../context";

const RANGE_OPTIONS = [
  { value: 7, label: "近 7 天" },
  { value: 30, label: "近 30 天" },
  { value: 90, label: "近 90 天" },
  { value: 0, label: "全部" },
];

const fmtNum = (n: unknown) => Number(n || 0).toLocaleString("zh-CN");
const fmtTokens = (n: unknown) => {
  const v = Number(n || 0);
  if (v >= 1_000_000) return `${(v / 1_000_000).toFixed(2)}M`;
  if (v >= 10_000) return `${(v / 1000).toFixed(1)}K`;
  return fmtNum(v);
};
const fmtTime = (s: unknown) => {
  const raw = String(s || "");
  if (!raw) return "—";
  const d = new Date(raw);
  return Number.isNaN(d.getTime()) ? raw.slice(0, 16) : d.toLocaleString("zh-CN", { hour12: false }).slice(0, 16);
};

export default function AiUsagePage(c: Ctx) {
  const [days, setDays] = useState(30);
  const [data, setData] = useState<Row | null>(null);
  const [loading, setLoading] = useState(true);
  const [q, setQ] = useState("");
  const [onlyActive, setOnlyActive] = useState(false);
  const [nonce, setNonce] = useState(0);

  useEffect(() => {
    let active = true;
    setLoading(true);
    api<Row>(`/admin/ai-usage?days=${days}`, { cache: "no-store" })
      .then((res) => active && setData(res))
      .catch((err) => active && c.notify(getError(err)))
      .finally(() => active && setLoading(false));
    return () => {
      active = false;
    };
  }, [days, nonce]);

  const features: Row[] = useMemo(() => {
    const list: Row[] = Array.isArray(data?.features) ? data!.features : [];
    const kw = q.trim().toLowerCase();
    return list
      .filter((r) => !onlyActive || Number(r.ops) > 0 || Number(r.ai_calls) > 0)
      .filter((r) => !kw || `${r.module} ${r.feature} ${(r.configured_models || []).map((m: Row) => m.model).join(" ")}`.toLowerCase().includes(kw));
  }, [data, q, onlyActive]);
  const models: Row[] = Array.isArray(data?.models) ? data!.models : [];
  const settings: Row[] = Array.isArray(data?.model_settings) ? data!.model_settings : [];
  const totals: Row = data?.totals || {};
  const maxTokens = Math.max(1, ...features.map((r) => Number(r.input_tokens || 0) + Number(r.output_tokens || 0)));

  if (loading && !data) return <CartoonLoading />;

  return (
    <div className="ai-usage-page" data-testid="ai-usage-page">
      <div className="button-row" style={{ marginBottom: 14, gap: 10, flexWrap: "wrap", alignItems: "center" }}>
        <select value={days} onChange={(e) => setDays(Number(e.target.value))} data-testid="ai-usage-range">
          {RANGE_OPTIONS.map((o) => (
            <option key={o.value} value={o.value}>{o.label}</option>
          ))}
        </select>
        <div className="search-box" style={{ display: "flex", alignItems: "center", gap: 6 }}>
          <Search size={15} />
          <input placeholder="搜索模块 / 功能 / 模型…" value={q} onChange={(e) => setQ(e.target.value)} />
        </div>
        <label style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
          <input type="checkbox" checked={onlyActive} onChange={(e) => setOnlyActive(e.target.checked)} />
          仅看有消耗的功能
        </label>
        <button className="ghost" onClick={() => setNonce((n) => n + 1)} disabled={loading}>
          <RefreshCw size={15} /> 刷新
        </button>
      </div>

      <div className="stats-grid">
        <div className="stat">
          <div className="stat-icon"><Bot size={20} /></div>
          <div>
            <span>AI 功能总数</span>
            <strong>{fmtNum(totals.features)}</strong>
            <small>区间内有消耗 {fmtNum(totals.active_features)} 项</small>
          </div>
        </div>
        <div className="stat">
          <div className="stat-icon"><Activity size={20} /></div>
          <div>
            <span>业务操作 / 模型调用</span>
            <strong>{fmtNum(totals.ops)} / {fmtNum(totals.ai_calls)}</strong>
            <small>1 次业务操作可包含多次模型请求</small>
          </div>
        </div>
        <div className="stat">
          <div className="stat-icon"><Cpu size={20} /></div>
          <div>
            <span>Token 消耗（输入 / 输出）</span>
            <strong>{fmtTokens(totals.input_tokens)} / {fmtTokens(totals.output_tokens)}</strong>
            <small>来自各模型接口返回的真实 usage</small>
          </div>
        </div>
        <div className="stat">
          <div className="stat-icon"><Coins size={20} /></div>
          <div>
            <span>实扣积分</span>
            <strong>{fmtNum(totals.billed_credits)}</strong>
            <small>收费外功能只统计消耗，不扣积分</small>
          </div>
        </div>
      </div>

      <Card title="当前模型分配" subtitle="与「系统设置 › AI 模型」实时同步">
        <div className="ai-usage-model-chips">
          {settings.map((s) => (
            <div key={s.section} className={"ai-usage-chip" + (s.enabled ? "" : " off")}>
              <span>{s.label}</span>
              <strong>{s.model || "未配置"}</strong>
            </div>
          ))}
        </div>
      </Card>

      <Card title="功能消耗明细" subtitle="系统中所有调用 AI 的功能，按真实调用遥测汇总">
        {features.length === 0 ? (
          <Empty title="暂无匹配的功能" body="调整时间范围或搜索条件后再试。" />
        ) : (
          <div className="table-scroll">
            <table className="ai-usage-table">
              <thead>
                <tr>
                  <th style={{ textAlign: "left" }}>模块 / 功能</th>
                  <th>配置模型</th>
                  <th>计费</th>
                  <th>业务操作</th>
                  <th>模型调用</th>
                  <th>Token（输入 / 输出）</th>
                  <th>实际调用模型</th>
                  <th>使用人数</th>
                  <th>最近使用</th>
                </tr>
              </thead>
              <tbody>
                {features.map((r) => {
                  const tok = Number(r.input_tokens || 0) + Number(r.output_tokens || 0);
                  return (
                    <tr key={r.id} className={Number(r.ops) || Number(r.ai_calls) ? "" : "muted-row"}>
                      <td style={{ textAlign: "left" }}>
                        <strong>{r.module}</strong>
                        <small style={{ display: "block", maxWidth: 360 }}>{r.feature}</small>
                        <small style={{ display: "block", opacity: 0.7 }}>{r.trigger}</small>
                      </td>
                      <td>
                        {(r.configured_models || []).map((m: Row) => (
                          <div key={m.section} className="ai-usage-cfg">
                            <span>{m.label}</span> <b>{m.model || "—"}</b>
                          </div>
                        ))}
                      </td>
                      <td>
                        <span className={"badge" + (String(r.billing).startsWith("B") ? " badge-blue" : "")}>{r.billing}</span>
                      </td>
                      <td>
                        {fmtNum(r.ops)}
                        {Number(r.failed) > 0 && <small style={{ display: "block", color: "#c0392b" }}>失败 {fmtNum(r.failed)}</small>}
                      </td>
                      <td>{fmtNum(r.ai_calls)}{Number(r.images) > 0 && <small style={{ display: "block" }}>生图 {fmtNum(r.images)} 张</small>}</td>
                      <td>
                        {fmtTokens(r.input_tokens)} / {fmtTokens(r.output_tokens)}
                        <div className="ai-usage-bar"><i style={{ width: `${Math.round((tok / maxTokens) * 100)}%` }} /></div>
                      </td>
                      <td>
                        {(r.models_used || []).length === 0 ? "—" : (r.models_used || []).slice(0, 4).map((m: Row) => (
                          <div key={m.model} className="ai-usage-cfg"><b>{m.model}</b> <span>×{fmtNum(m.calls)}</span></div>
                        ))}
                      </td>
                      <td>{fmtNum(r.active_users)}</td>
                      <td>{fmtTime(r.last_used_at)}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <Card title="按模型汇总" subtitle="各模型调用次数与 Token 消耗">
        {models.length === 0 ? (
          <Empty title="区间内暂无模型调用" body="切换为更长时间范围查看历史消耗。" />
        ) : (
          <div className="table-scroll">
            <table className="ai-usage-table">
              <thead>
                <tr>
                  <th style={{ textAlign: "left" }}>模型</th>
                  <th>类型</th>
                  <th>调用次数</th>
                  <th>失败次数</th>
                  <th>输入 Token</th>
                  <th>输出 Token</th>
                </tr>
              </thead>
              <tbody>
                {models.map((m) => (
                  <tr key={m.model}>
                    <td style={{ textAlign: "left" }}><strong>{m.model}</strong></td>
                    <td>{m.provider}</td>
                    <td>{fmtNum(m.calls)}</td>
                    <td>{fmtNum(m.failed_calls)}</td>
                    <td>{fmtTokens(m.input_tokens)}</td>
                    <td>{fmtTokens(m.output_tokens)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  );
}
