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
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Compass,
} from "lucide-react";
import { api, saveText, type Row } from "../api";
import { Badge, Empty, Card, Notice, fmt, getError } from "../components/ui";
import CartoonLoading from "../components/CartoonLoading";
import {
  CAREER_STAGE_LIST,
  CareerGrowthModal,
  CareerStageBadge,
  CareerStageIcon,
  getCareerStageMeta,
} from "../components/CareerStageKit";
import { isTourAutoOnDashboard, setTourAutoOnDashboard } from "../components/OnboardingTour";
import { type Ctx, useRows } from "../context";

export default function Dashboard(c: Ctx) {
  const [data, setData] = useState<Row | null>(null);
  const [growthOpen, setGrowthOpen] = useState(false);
  const [guideCollapsed, setGuideCollapsed] = useState<boolean>(() => {
    try {
      return window.localStorage.getItem("acq_dashboard_guide_collapsed") === "1";
    } catch {
      return false;
    }
  });
  const [autoTourOnDashboard, setAutoTourOnDashboard] = useState<boolean>(() =>
    isTourAutoOnDashboard(String(c.me.id || "")),
  );
  useEffect(() => {
    setAutoTourOnDashboard(isTourAutoOnDashboard(String(c.me.id || "")));
  }, [c.me.id]);
  const toggleAutoTour = (checked: boolean) => {
    setAutoTourOnDashboard(checked);
    setTourAutoOnDashboard(String(c.me.id || ""), checked);
    c.notify(
      checked
        ? "已开启：每次进入或刷新工作台将自动弹出新手引导"
        : "已关闭：进入或刷新工作台不再自动弹出新手引导",
    );
  };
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
  const ob = stats.onboarding || {};
  const career = stats.career || c.me.career || null;
  const careerMeta = getCareerStageMeta(career?.stage);
  const toggleGuide = () => {
    setGuideCollapsed((prev) => {
      const next = !prev;
      try {
        window.localStorage.setItem("acq_dashboard_guide_collapsed", next ? "1" : "0");
      } catch {
        // ignore storage errors
      }
      return next;
    });
  };
  const guideSteps = [
    {
      num: 1,
      title: "建立你的专业人设",
      desc: "去「规则管理」填写姓名与所属行业并确认，按当前阶段（如 Lv.0 破土萌芽仅需 2 项核心）生成《老板说明书》。",
      done: Boolean(ob.has_boss_manual),
      statusText: ob.has_boss_manual ? "已建立老板说明书" : "建议第 1 步完成",
      cta: ob.has_boss_manual ? "查看 / 管理档案" : "去建老板说明书",
      canGo: c.can("writers"),
      onGo: () => c.go("writers"),
    },
    {
      num: 2,
      title: "搜一条小号高赞爆款",
      desc: "去「选题库」输入业务词（已默认开启小号高赞爆款筛选），一键入库并提取逐字稿。",
      done: Number(ob.materials_count || 0) > 0,
      statusText: Number(ob.materials_count || 0) > 0 ? `已入库 ${ob.materials_count} 条素材` : "输入关键词即可搜",
      cta: "去选题库",
      canGo: c.can("materials"),
      onGo: () => c.go("materials"),
    },
    {
      num: 3,
      title: "AI 改写成稿并审稿通过",
      desc: "选一条对标素材一键调用写手生成文案，在「审稿」确认事实无误并点通过。",
      done: Number(ob.approved_drafts || 0) > 0,
      statusText: Number(ob.approved_drafts || 0) > 0
        ? `已通过 ${ob.approved_drafts} 篇稿件`
        : Number(ob.drafts_count || 0) > 0
          ? `待审 ${stats.pending || 0} 篇稿件`
          : "基于爆款一键改写",
      cta: Number(ob.drafts_count || 0) > 0 ? "去审稿" : "去调用写手",
      canGo: Number(ob.drafts_count || 0) > 0 ? c.can("drafts") : c.can("materials"),
      onGo: () => c.go(Number(ob.drafts_count || 0) > 0 ? "drafts" : "materials"),
    },
    {
      num: 4,
      title: "生成视频 / 图文并发布",
      desc: "在「待发布任务」根据文案一键生成动画或数字人视频（也可上传素材），推草稿或定时发布。",
      done: Number(ob.media_or_publish_count || 0) > 0,
      statusText: Number(ob.media_or_publish_count || 0) > 0 ? "已生成媒体 / 排期" : "审稿通过即可生成",
      cta: "去待发布任务",
      canGo: c.can("assets"),
      onGo: () => c.go("assets"),
    },
  ];
  const completedSteps = guideSteps.filter((s) => s.done).length;
  const nextStepNum = guideSteps.find((s) => !s.done)?.num ?? null;
  const canCrm =
    c.can("crm-overview") ||
    c.can("crm-customers") ||
    c.can("crm-wechat-sync");

  return (
    <>
      {/* 4-Step Beginner Onboarding Guide */}
      <section className="onboarding-guide-card" data-testid="dashboard-onboarding-guide">
        <div className="onboarding-guide-head">
          <div className="onboarding-guide-title">
            <span className="onboarding-guide-badge">
              <Compass size={14} /> 新手 4 步获客指引
            </span>
            <strong>
              {completedSteps >= 4
                ? "核心 4 步流程已全部跑通，可随时按需重复创作获客"
                : `跟着做，10 分钟跑通第一条获客内容（已完成 ${completedSteps} / 4 步）`}
            </strong>
          </div>
          <div className="onboarding-guide-controls">
            <label
              className="onboarding-auto-tour-toggle"
              title="勾选后，每次进入或刷新工作台页面（#dashboard）都会重新弹出全流程操作引导"
            >
              <input
                type="checkbox"
                checked={autoTourOnDashboard}
                onChange={(e) => toggleAutoTour(e.target.checked)}
              />
              <span>每次进入/刷新工作台开启新手引导</span>
            </label>
            <button
              type="button"
              className="text-button"
              onClick={toggleGuide}
              aria-expanded={!guideCollapsed}
            >
              {guideCollapsed ? (
                <>展开指引 <ChevronDown size={14} /></>
              ) : (
                <>收起指引 <ChevronUp size={14} /></>
              )}
            </button>
          </div>
        </div>
        {!guideCollapsed && (
          <div className="onboarding-steps-grid">
            {guideSteps.map((step) => {
              const isCurrent = nextStepNum === step.num;
              return (
                <div
                  key={step.num}
                  className={
                    "onboarding-step-item"
                    + (step.done ? " is-done" : "")
                    + (isCurrent ? " is-current" : "")
                  }
                >
                  <div className="onboarding-step-top">
                    <span className="onboarding-step-num">
                      {step.done ? <CheckCircle2 size={15} /> : `0${step.num}`}
                    </span>
                    <span className="onboarding-step-status">{step.statusText}</span>
                  </div>
                  <h4>{step.title}</h4>
                  <p>{step.desc}</p>
                  {step.canGo && (
                    <button
                      type="button"
                      className={isCurrent ? "primary" : ""}
                      onClick={step.onGo}
                    >
                      {step.cta} <ArrowRight size={14} />
                    </button>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </section>

      {/* Career Stage & Content-Driven Growth Progression Banner */}
      {career && (
        <section
          className={`career-growth-banner tone-${careerMeta.badgeTone}${career.can_upgrade ? " is-upgradable" : ""}`}
          data-testid="dashboard-career-growth"
        >
          <div className="career-growth-main">
            <div className="career-growth-title-row">
              <CareerStageBadge stage={career.stage} canUpgrade={Boolean(career.can_upgrade)} />
              <strong>{careerMeta.personaMode}</strong>
              {career.can_upgrade ? (
                <span className="career-upgrade-callout">
                  <Sparkles size={13} /> 已具备升级至「{career.recommended_label}」的实战沉淀
                </span>
              ) : career.next_label ? (
                <span className="muted">
                  成长值 {career.growth_score ?? 0} 分 · 距离「{career.next_label}」进度 {career.progress_percent ?? 0}%
                </span>
              ) : (
                <span className="muted">成长值 {career.growth_score ?? 0} 分 · 已达最高资历阶段</span>
              )}
            </div>
            <div className="career-stage-ladder" aria-label="职业资历进阶路径">
              {CAREER_STAGE_LIST.map((stage) => {
                const isCur = stage.id === careerMeta.id;
                const isPassed = stage.level < careerMeta.level;
                return (
                  <div
                    key={stage.id}
                    className={`career-ladder-step tone-${stage.badgeTone}${isCur ? " is-current" : isPassed ? " is-passed" : " is-upcoming"}`}
                    title={`${stage.label} · ${stage.personaMode}：${stage.summary}`}
                  >
                    <span className="career-ladder-icon">
                      <CareerStageIcon stage={stage.id} size={13} />
                    </span>
                    <span className="career-ladder-lv">Lv.{stage.level}</span>
                    <strong>{stage.label}</strong>
                  </div>
                );
              })}
            </div>
            <div className="career-growth-progress-row">
              <progress className="career-progress-bar" max={100} value={career.progress_percent ?? 0} />
              <div className="career-growth-mini-stats">
                <span>过审稿件 <strong>{career.metrics?.drafts_approved ?? 0}</strong></span>
                <span>手改打磨 <strong>{career.metrics?.manual_edits_count ?? 0}</strong></span>
                <span>媒体/发布 <strong>{career.metrics?.published_or_assets_count ?? 0}</strong></span>
                {Array.isArray(career.top_topics) && career.top_topics.length > 0 && (
                  <span className="career-mini-topics">
                    深耕：{career.top_topics.slice(0, 3).join(" / ")}
                  </span>
                )}
              </div>
            </div>
          </div>
          <div className="career-growth-actions">
            <button
              type="button"
              className={career.can_upgrade ? "primary" : ""}
              onClick={() => setGrowthOpen(true)}
            >
              <Sparkles size={14} /> {career.can_upgrade ? "立即分析并升级人设" : "内容成长分析"}
            </button>
            {c.can("writers") && (
              <button type="button" onClick={() => c.go("writers")}>
                调整老板人设 <ArrowRight size={14} />
              </button>
            )}
          </div>
        </section>
      )}

      <CareerGrowthModal
        c={c}
        open={growthOpen}
        onClose={() => setGrowthOpen(false)}
        onApplied={() => {
          api("/dashboard").then(setData).catch(() => {});
        }}
      />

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
                  <span>A级高意向</span>
                  <strong className={Number(crm.high_intent_count || 0) > 0 ? "highlight-teal" : ""}>
                    {crm.high_intent_count ?? 0}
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
