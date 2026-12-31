import { useEffect, useState } from "react";
import {
  Users,
  Clock,
  ShieldAlert,
  ArrowRight,
  RefreshCw,
  BookOpen,
  BellRing,
  Sparkles,
  Plus,
  MessageSquareText,
  ChartNoAxesCombined,
} from "lucide-react";
import { api, post, type Row } from "../../api";
import { Badge, Card, Empty, Modal, Notice, fmt, getError } from "../../components/ui";
import CartoonLoading from "../../components/CartoonLoading";
import type { Ctx } from "../../context";

const CHANNEL_LABEL: Record<string, string> = {
  folder_daily_sync: "本地文件夹按天导入跟进",
  upload_daily_sync: "手动选文件夹按天导入",
  workbuddy_mcp: "WorkBuddy MCP 同步",
  workbuddy_skill: "WorkBuddy Skill 推送",
  local_dir_scan: "本地导出目录扫描",
  manual_upload: "手动文件导入",
  manual_paste: "手动粘贴按天导入",
};

export default function CrmOverview(c: Ctx) {
  const [data, setData] = useState<Row | null>(null);
  const [sendingReminder, setSendingReminder] = useState(false);
  const [reminderResult, setReminderResult] = useState<Row | null>(null);

  useEffect(() => {
    api<Row>("/crm/overview")
      .then(setData)
      .catch((e) => {
        setData((cur) => cur ?? {});
        c.notify(getError(e));
      });
  }, [c.version]);

  async function triggerWecomReminder() {
    setSendingReminder(true);
    try {
      const res = await post("/crm/reminders/wecom-send", {});
      setReminderResult(res);
      c.notify(res.message || "已生成每日主动提醒");
    } catch (e) {
      c.notify(getError(e));
    } finally {
      setSendingReminder(false);
    }
  }

  const stats = data || {};
  const sources: Row[] = stats.source_breakdown || [];
  const maxSource = Math.max(1, ...sources.map((s) => Number(s.count || 0)));
  const levels: Row[] = stats.level_breakdown || [];
  const maxLevel = Math.max(1, ...levels.map((l) => Number(l.count || 0)));
  const dueList: Row[] = stats.due_followups || [];
  const renewals: Row[] = stats.upcoming_renewals || [];
  const runs: Row[] = stats.recent_sync_runs || [];

  return (
    <>
      <div className="hero crm-hero">
        <div>
          <span className="hero-tag crm-hero-tag">
            <Sparkles size={14} /> 平行系统 · 客户关系管理（CRM）
          </span>
          <h2>
            微信沟通自动沉淀，
            <br />
            用共享知识库精准成交与长期服务。
          </h2>
          <p>
            与「获客空间」共用同一套知识库：自动读取 <code>1-老板说明书</code> 与 <code>2-产品库</code>，
            微信聊天记录按微信通讯录标签精准识别、AI 剖析想法与意图，并按天自动导入客户跟进与 <code>客户档案</code>。
          </p>
          <div className="crm-hero-actions">
            {c.can("crm-customers") && (
              <button className="primary" onClick={() => c.go("crm-customers")}>
                <Plus size={15} /> 进入客户档案
              </button>
            )}
            {c.can("crm-analytics") && (
              <button onClick={() => c.go("crm-analytics")}>
                <ChartNoAxesCombined size={15} /> 打开经营看板
              </button>
            )}
            {c.can("crm-wechat-sync") && (
              <button onClick={() => c.go("crm-wechat-sync")}>
                <MessageSquareText size={15} /> WorkBuddy / 微信同步
              </button>
            )}
            {c.can("knowledge") && (
              <button onClick={() => c.go("knowledge", "customers")}>
                <BookOpen size={15} /> 打开客户档案目录
              </button>
            )}
            <button onClick={() => void triggerWecomReminder()} disabled={sendingReminder}>
              <BellRing size={15} /> {sendingReminder ? "推送中…" : "企微今日提醒"}
            </button>
          </div>
        </div>
        <div className="crm-hero-summary">
          <div className="crm-mini-pill">
            <span>共享客户知识文档</span>
            <strong>{stats.customer_kb_docs_count ?? 0} 份</strong>
          </div>
          <div className="crm-mini-pill">
            <span>在管家庭保单</span>
            <strong>{stats.total_policies ?? 0} 单</strong>
          </div>
          <div className="crm-mini-pill">
            <span>年缴总保费统计</span>
            <strong>¥{Number(stats.total_annual_premium || 0).toLocaleString()}</strong>
          </div>
          <div className="crm-mini-pill">
            <span>最近微信同步</span>
            <strong>{stats.sync_status?.last_sync_at ? fmt(stats.sync_status.last_sync_at) : "尚未同步"}</strong>
          </div>
        </div>
      </div>

      {!data && <CartoonLoading compact text="正在加载客户看板数据…" />}

      <div className="stats-grid">
        <button className="stat card" onClick={() => c.go("crm-customers")}>
          <div>
            <span>私域客户总数</span>
            <strong>
              {stats.total_customers ?? 0}
              <small>位</small>
            </strong>
          </div>
          <span className="stat-icon">
            <Users size={22} />
          </span>
        </button>
        <button className="stat card" onClick={() => c.go("crm-customers")}>
          <div>
            <span>今日/逾期待跟进</span>
            <strong>
              {stats.due_followups_count ?? 0}
              <small>位</small>
            </strong>
          </div>
          <span className="stat-icon">
            <Clock size={22} />
          </span>
        </button>
        <button className="stat card" onClick={() => c.go("crm-customers", "level:A")}>
          <div>
            <span>S/A级高意向客户</span>
            <strong>
              {stats.high_intent_count ?? 0}
              <small>位</small>
            </strong>
          </div>
          <span className="stat-icon">
            <Sparkles size={22} />
          </span>
        </button>
        <button className="stat card" onClick={() => c.go("crm-customers")}>
          <div>
            <span>30天内续保预警</span>
            <strong>
              {stats.renewals_30d_count ?? 0}
              <small>单</small>
            </strong>
          </div>
          <span className="stat-icon">
            <ShieldAlert size={22} />
          </span>
        </button>
      </div>

      <div className="two-columns">
        <Card title="今日 / 逾期待跟进客户" subtitle="按计划跟进时间排序，点击直达客户 360° 档案">
          {dueList.length ? (
            <div className="crm-list-stack">
              {dueList.map((item) => (
                <button
                  key={item.id}
                  className="crm-list-row"
                  onClick={() => c.go("crm-customers", item.id)}
                >
                  <div>
                    <div className="crm-row-title">
                      <strong>{item.name}</strong>
                      <span className={"crm-chip " + (item.overdue ? "danger" : "warn")}>
                        {item.overdue ? "已逾期" : "今日"} {item.next_follow_up_at}
                      </span>
                      <span className="crm-chip neutral">{item.follow_level}</span>
                    </div>
                    <p className="crm-row-sub">
                      {item.source && item.source !== "微信私域" ? `来源：${item.source} · ` : ""}
                      {item.summary || "点击查看历史跟进记录"}
                    </p>
                  </div>
                  <ArrowRight size={16} />
                </button>
              ))}
            </div>
          ) : (
            <Empty title="今日暂无逾期或到期跟进" body="可通过微信同步自动识别下次跟进时间，或在客户档案中维护。" />
          )}
        </Card>

        <Card title="30天内即将续保保单" subtitle="联动家庭保单记录，支持企微主动提醒与二期机器人查询">
          {renewals.length ? (
            <div className="crm-list-stack">
              {renewals.map((pol) => (
                <button
                  key={pol.id}
                  className="crm-list-row"
                  onClick={() => c.go("crm-customers", pol.customer_id)}
                >
                  <div>
                    <div className="crm-row-title">
                      <strong>{pol.product_name}</strong>
                      <span className="crm-chip warn">到期 {pol.renewal_date}</span>
                    </div>
                    <p className="crm-row-sub">
                      客户：{pol.customer_name}（被保人：{pol.member_name}）
                      {pol.insurer ? ` · ${pol.insurer}` : ""}
                      {pol.annual_premium ? ` · 年交 ¥${pol.annual_premium}` : ""}
                    </p>
                  </div>
                  <ArrowRight size={16} />
                </button>
              ))}
            </div>
          ) : (
            <Empty title="未来 30 天内暂无续保到期保单" body="在客户 360° 档案中录入家庭保单后，系统自动跟踪到期提醒。" />
          )}
        </Card>
      </div>

      <div className="two-columns">
        <Card title="客户来源分布" subtitle="由微信标签/备注自动识别，或手动标注来源渠道">
          {sources.length ? (
            <div className="crm-bars">
              {sources.map((s) => (
                <div className="crm-bar-item" key={s.source}>
                  <div className="crm-bar-label">
                    <span>{s.source}</span>
                    <strong>{s.count} 位</strong>
                  </div>
                  <div className="crm-bar-track">
                    <div
                      className="crm-bar-fill"
                      style={{ width: `${Math.max(8, Math.round((Number(s.count) / maxSource) * 100))}%` }}
                    />
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <Empty title="暂无来源统计数据" body="同步微信客户或新建客户档案后自动汇总各平台获客分布。" />
          )}
        </Card>

        <Card title="跟进意向分级" subtitle="按客户意向与成交阶段分布">
          {levels.length ? (
            <div className="crm-bars">
              {levels.map((l) => (
                <div className="crm-bar-item" key={l.level}>
                  <div className="crm-bar-label">
                    <span>{l.level}</span>
                    <strong>{l.count} 位</strong>
                  </div>
                  <div className="crm-bar-track">
                    <div
                      className="crm-bar-fill teal"
                      style={{ width: `${Math.max(8, Math.round((Number(l.count) / maxLevel) * 100))}%` }}
                    />
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <Empty title="暂无意向分级数据" body="同步微信客户或新建客户档案后，系统自动识别并统计各意向等级。" />
          )}
        </Card>
      </div>

      <Card
        title="最近 WorkBuddy / 微信聊天同步记录"
        subtitle="每次同步自动按微信标签识别客户、分析想法与意图，并按天导入「客户档案与跟进」及共享知识库「客户档案」"
        action={
          c.can("crm-wechat-sync") ? (
            <button onClick={() => c.go("crm-wechat-sync")}>
              <RefreshCw size={14} /> 管理同步中心
            </button>
          ) : null
        }
      >
        {runs.length ? (
          <table>
            <thead>
              <tr>
                <th>同步时间</th>
                <th>接入通道</th>
                <th>扫描会话</th>
                <th>同步客户</th>
                <th>按天跟进记录</th>
                <th>写入知识库</th>
              </tr>
            </thead>
            <tbody>
              {runs.map((r) => (
                <tr key={r.id}>
                  <td>{fmt(r.synced_at || r.created_at)}</td>
                  <td>
                    <Badge value={CHANNEL_LABEL[r.channel] || r.channel} />
                  </td>
                  <td>{r.scanned ?? 0}</td>
                  <td>
                    <strong>{r.customers_synced ?? r.business_matched ?? 0}</strong> 位
                  </td>
                  <td>
                    新增 {r.days_created ?? r.auto_approved ?? 0} 天
                    {Number(r.days_updated || 0) > 0 ? ` / 更新 ${r.days_updated} 天` : ""}
                  </td>
                  <td>{r.kb_docs_written ?? 0} 份</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <Empty
            title="尚未执行微信聊天记录同步"
            body="前往「微信与 WorkBuddy 同步」下载客户端技能包、扫描本地 wx4-chat-reader 目录或手动上传聊天文件。"
          />
        )}
      </Card>

      {reminderResult && (
        <Modal title="企微主动提醒结果与内容预览" onClose={() => setReminderResult(null)}>
          <div style={{ display: "grid", gap: 12 }}>
            <Notice>{reminderResult.message}</Notice>
            <pre className="crm-code-pre">{reminderResult.preview}</pre>
            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <button
                onClick={() => {
                  void navigator.clipboard?.writeText(reminderResult.preview || "");
                  c.notify("已复制提醒内容");
                }}
              >
                复制内容
              </button>
              <button className="primary" onClick={() => setReminderResult(null)}>
                知道了
              </button>
            </div>
          </div>
        </Modal>
      )}
    </>
  );
}
