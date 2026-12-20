import { Pagination, usePagination } from "../components/Pagination";
import { useEffect, useState } from "react";
import {
  FileCheck,
  Clapperboard,
  BookOpen,
  BrainCircuit,
  ArrowRight,
  Sparkles,
  Users,
  MessageSquareText,
  Rocket,
  Layers,
} from "lucide-react";
import { api, saveText, type Row } from "../api";
import { Badge, Empty, Card, Notice, fmt, getError } from "../components/ui";
import CartoonLoading from "../components/CartoonLoading";
import { type Ctx, useRows } from "../context";

export default function Dashboard(c: Ctx) {
  const [data, setData] = useState<Row | null>(null);
  useEffect(() => {
    api("/dashboard")
      .then(setData)
      .catch((e) => {
        setData((cur) => cur ?? {});
        c.notify(getError(e));
      });
  }, [c.version]);
  const jobs = useRows("/jobs", c.version);
  const jobPage = usePagination(jobs);
  const stats = data || {};
  const crm = stats.crm || {};
  const canCrm =
    c.can("crm-overview") ||
    c.can("crm-customers") ||
    c.can("crm-inbox") ||
    c.can("crm-wechat-sync");

  return (
    <>
      {/* Parallel Systems Entry Cards */}
      <div className="parallel-systems-section">
        <div className="parallel-section-head">
          <div>
            <span className="hero-tag">
              <Layers size={13} /> 双平行系统工作台 · 共用知识库底座
            </span>
            <h2>选择进入平行系统</h2>
          </div>
          {c.can("knowledge") && (
            <div className="shared-kb-pills">
              <button onClick={() => c.go("knowledge")}>
                <BookOpen size={14} /> 共享知识库（{stats.knowledge || 0} 份）
              </button>
              <button onClick={() => c.go("knowledge", "customers")}>
                <Users size={14} /> 7-客户档案（{crm.customer_kb_docs_count || 0} 份）
              </button>
            </div>
          )}
        </div>

        <div className="parallel-systems-grid">
          {/* System 1: Customer Acquisition System */}
          <div className="system-entry-card acquisition" data-testid="entry-card-acquisition">
            <div className="system-entry-top">
              <div className="system-entry-icon acquisition">
                <Rocket size={22} />
              </div>
              <span className="system-entry-badge acquisition">平行系统 01 · 公域增长</span>
            </div>
            <h3>获客系统（获客空间）</h3>
            <p>
              从爆款选题发现、对标拆解、AI 写手创作到多平台发布与数据复盘，持续把专业知识转化为精准线索。
            </p>
            <div className="system-entry-metrics">
              <div>
                <span>待审核稿件</span>
                <strong>{stats.pending || 0}</strong>
              </div>
              <div>
                <span>待发布内容</span>
                <strong>{stats.shooting || 0}</strong>
              </div>
              <div>
                <span>共享知识资产</span>
                <strong>{stats.knowledge || 0}</strong>
              </div>
            </div>
            <div className="system-entry-actions">
              {c.can("materials") && (
                <button className="primary" onClick={() => c.go("materials")}>
                  进入获客系统 <ArrowRight size={15} />
                </button>
              )}
              {c.can("drafts") && (
                <button onClick={() => c.go("drafts")}>去审稿</button>
              )}
              {c.can("writers") && (
                <button onClick={() => c.go("writers")}>规则管理</button>
              )}
            </div>
          </div>

          {/* System 2: Parallel Customer Relationship Management (CRM) System */}
          {canCrm && (
            <div className="system-entry-card crm" data-testid="entry-card-crm">
              <div className="system-entry-top">
                <div className="system-entry-icon crm">
                  <Users size={22} />
                </div>
                <span className="system-entry-badge crm">平行系统 02 · 私域经营</span>
              </div>
              <h3>客户关系管理系统（CRM）</h3>
              <p>
                集成 WorkBuddy 微信聊天自动归纳、家庭成员与体检报告 AI 总结、家庭保单续保预警及联动「2-产品库」智能出方案。
              </p>
              <div className="system-entry-metrics">
                <div>
                  <span>私域客户总数</span>
                  <strong>{crm.total_customers ?? 0}</strong>
                </div>
                <div>
                  <span>今日待跟进</span>
                  <strong>{crm.due_followups_count ?? 0}</strong>
                </div>
                <div>
                  <span>待检阅微信AI</span>
                  <strong className={Number(crm.pending_reviews_count || 0) > 0 ? "highlight-teal" : ""}>
                    {crm.pending_reviews_count ?? 0}
                  </strong>
                </div>
                <div>
                  <span>30天续保预警</span>
                  <strong>{crm.renewals_30d_count ?? 0}</strong>
                </div>
              </div>
              <div className="system-entry-actions">
                <button
                  className="primary crm-primary-btn"
                  onClick={() => c.go(c.can("crm-overview") ? "crm-overview" : "crm-customers")}
                >
                  进入客户管理系统 <ArrowRight size={15} />
                </button>
                {c.can("crm-wechat-sync") && (
                  <button onClick={() => c.go("crm-wechat-sync")}>
                    <MessageSquareText size={14} /> WorkBuddy / 微信同步
                  </button>
                )}
                {c.can("crm-inbox") && Number(crm.pending_reviews_count || 0) > 0 && (
                  <button onClick={() => c.go("crm-inbox")}>
                    待检阅 ({crm.pending_reviews_count})
                  </button>
                )}
              </div>
            </div>
          )}
        </div>
      </div>

      <div className="hero">
        <div>
          <span className="hero-tag">
            <Sparkles size={14} /> 内容增长，从这里开始
          </span>
          <h2>
            沉淀一次知识，
            <br />
            持续创造有价值的内容与客户信任。
          </h2>
          <p>获客系统与客户关系管理系统共享同一套知识库：公域获客读「1~6」目录，私域客户按微信名称自动归档到末尾「7-客户档案」。</p>
          {c.can("knowledge") && (
            <button className="primary" onClick={() => c.go("knowledge")}>
              建立共享知识资产 <ArrowRight size={16} />
            </button>
          )}
        </div>
        <div className="hero-graphic">
          <div className="orb orb-a" />
          <div className="orb orb-b" />
          <div className="graphic-card">
            <BookOpen size={25} />
            <span>共享知识底座</span>
            <small>产品库 · 案例 · 7-客户档案</small>
          </div>
          <div className="graphic-card second">
            <BrainCircuit size={25} />
            <span>双系统协同</span>
            <small>公域获客 + 私域 CRM 闭环</small>
          </div>
          <div className="graphic-line" />
        </div>
      </div>

      {!data && <CartoonLoading compact text="正在同步工作台数据，请稍等…" />}

      <div className="stats-grid">
        {[
          ["待审核稿件", stats.pending || 0, FileCheck, "drafts", "条"],
          ["待发布内容", stats.shooting || 0, Clapperboard, "assets", "条"],
          ["共享知识资产", stats.knowledge || 0, BookOpen, "knowledge", "条"],
          ...(canCrm ? [["私域客户档案", crm.total_customers || 0, Users, "crm-customers", "位"]] : []),
        ]
          .filter(([, , , feature]) => c.can(feature as string))
          .map(([label, n, Icon, p, unit]: any) => (
            <button key={p} className="stat card" onClick={() => c.go(p)}>
              <div>
                <span>{label}</span>
                <strong>
                  {n}
                  <small>{unit}</small>
                </strong>
              </div>
              <span className="stat-icon">
                <Icon size={22} />
              </span>
            </button>
          ))}
      </div>

      <div className="two-columns">
        <Card title="内容生产路径" subtitle="从选题到发表，让每一步都有据可循">
          {[
            ["01", "发现值得做的选题", "关键词、对标素材与客户原话", "materials"],
            ["02", "用自己的知识写内容", "按写手与文体匹配知识", "writers"],
            ["03", "审核、拍摄与发表", "版本批准，明确资产与发表凭证", "drafts"],
          ]
            .filter(([, , , feature]) => c.can(feature))
            .map(([n, t, s, p]) => (
              <button className="path-step" onClick={() => c.go(p)} key={n}>
                <span>{n}</span>
                <div>
                  <strong>{t}</strong>
                  <p>{s}</p>
                </div>
                <ArrowRight size={17} />
              </button>
            ))}
        </Card>
        <Card title="工作空间状态" subtitle="区分本地运行与外部真实接入">
          <div className="status-row">
            <span>本地数据库</span>
            <Badge value="已连接" />
          </div>
          <div className="status-row">
            <span>写作执行器最近心跳</span>
            <small>{fmt(stats.worker)}</small>
          </div>
          <div className="status-row">
            <span>平行 CRM 系统</span>
            <Badge value="已就绪 · 共享知识库" />
          </div>
          <div className="status-row">
            <span>外部集成</span>
            <Badge value="待管理员配置并验证" />
          </div>
          <Notice>未配置模型时，获客系统支持导出提示包，CRM 同步与体检总结自动降级为本地结构化规则引擎。</Notice>
        </Card>
      </div>

      <Card title="写作任务" subtitle="持久保存任务进度；失败不会伪造生成结果">
        {jobs.length ? (
          <table>
            <thead>
              <tr>
                <th>任务</th>
                <th>状态</th>
                <th>更新时间</th>
                <th>结果</th>
              </tr>
            </thead>
            <tbody>
              {jobPage.items.map((j) => (
                <tr key={j.id}>
                  <td>
                    <strong>{j.analysis_id ? "辅助分析" : j.draft_id ? "稿件生成" : "写作任务"}</strong>
                  </td>
                  <td>
                    <Badge value={j.status} />
                  </td>
                  <td>{fmt(j.updated_at)}</td>
                  <td>
                    {j.error ||
                      (j.draft_id && "稿件已进入审稿") ||
                      (j.analysis_id && "辅助分析已保存到写手管理") ||
                      "等待执行器处理"}
                    {j.raw_output && (
                      <details>
                        <summary>查看模型原始结果</summary>
                        <pre className="writer-history">{j.raw_output}</pre>
                        <button onClick={() => saveText("模型原始结果.txt", j.raw_output)}>下载原始结果</button>
                      </details>
                    )}
                    {j.draft_id && (
                      <button className="text-button" onClick={() => c.go("drafts")}>
                        去审稿
                      </button>
                    )}
                    {j.analysis_id && (
                      <button className="text-button" onClick={() => c.go("writers")}>
                        查看分析
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <Empty title="暂时没有写作任务" body="在写手管理页面提交内容主题，或先导出写作上下文。" />
        )}
        <Pagination label="后台任务" state={jobPage} />
      </Card>
    </>
  );
}
