import { useEffect, useMemo, useState } from "react";
import { motion } from "framer-motion";
import {
  Activity,
  ArrowDownRight,
  ArrowRight,
  ArrowUpRight,
  Award,
  BarChart3,
  BookOpen,
  Briefcase,
  CalendarRange,
  ChevronLeft,
  ChevronRight,
  Compass,
  FileCheck2,
  FolderArchive,
  Layers,
  MessageSquareText,
  PieChart,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  TrendingUp,
  Users,
  Wallet,
} from "lucide-react";
import { api, type Row } from "../../api";
import { Empty, getError } from "../../components/ui";
import CartoonLoading from "../../components/CartoonLoading";
import type { Ctx } from "../../context";
import CrmChartStage, {
  ChartKindToggle,
  JEWEL_PALETTE,
  MiniSparkline,
  formatMetricValue,
  type ChartKind,
  type ChartSeries,
  type PieDatum,
} from "./CrmChartStage";
import "./crm-analytics.css";

type PeriodKey = "day" | "month" | "quarter" | "year";
type GlobalMode = "smart" | ChartKind;
type CardId =
  | "core_trend"
  | "premium_mix"
  | "source_dist"
  | "funnel_dist"
  | "followup_eff"
  | "renewal_wave"
  | "archive_assets";

const PERIOD_OPTIONS: { key: PeriodKey; label: string; spans: { value: number; label: string }[] }[] = [
  {
    key: "day",
    label: "按日",
    spans: [
      { value: 7, label: "近7天" },
      { value: 14, label: "近14天" },
      { value: 30, label: "近30天" },
    ],
  },
  {
    key: "month",
    label: "按月",
    spans: [
      { value: 6, label: "近6月" },
      { value: 12, label: "近12月" },
    ],
  },
  {
    key: "quarter",
    label: "按季",
    spans: [
      { value: 4, label: "近4季" },
      { value: 8, label: "近8季" },
    ],
  },
  {
    key: "year",
    label: "按年",
    spans: [
      { value: 3, label: "近3年" },
      { value: 5, label: "近5年" },
    ],
  },
];

const DEFAULT_CARD_KINDS: Record<CardId, ChartKind> = {
  core_trend: "line",
  premium_mix: "bar",
  source_dist: "pie",
  funnel_dist: "bar",
  followup_eff: "line",
  renewal_wave: "bar",
  archive_assets: "pie",
};

const KPI_STYLE: Record<string, { color: string; light: string; soft: string; grad: string; Icon: typeof Users }> = {
  jade: {
    color: "#0f766e",
    light: "#2dd4bf",
    soft: "#e6faf7",
    grad: "linear-gradient(90deg, #14b8a6, #0f766e)",
    Icon: Users,
  },
  sapphire: {
    color: "#1d4ed8",
    light: "#60a5fa",
    soft: "#eaf2ff",
    grad: "linear-gradient(90deg, #3b82f6, #1d4ed8)",
    Icon: MessageSquareText,
  },
  gold: {
    color: "#b45309",
    light: "#fbbf24",
    soft: "#fef5df",
    grad: "linear-gradient(90deg, #f59e0b, #d97706)",
    Icon: Wallet,
  },
  coral: {
    color: "#be123c",
    light: "#fb7185",
    soft: "#ffe8ed",
    grad: "linear-gradient(90deg, #f43f5e, #be123c)",
    Icon: ShieldCheck,
  },
  violet: {
    color: "#6d28d9",
    light: "#a78bfa",
    soft: "#f1ebff",
    grad: "linear-gradient(90deg, #8b5cf6, #6d28d9)",
    Icon: FileCheck2,
  },
  cyan: {
    color: "#0e7490",
    light: "#38bdf8",
    soft: "#e6f8fd",
    grad: "linear-gradient(90deg, #06b6d4, #0e7490)",
    Icon: FolderArchive,
  },
};

function breakdownToPie(items: Row[] | undefined): PieDatum[] {
  return (items || [])
    .filter((i) => Number(i.value || 0) > 0)
    .map((i, idx) => ({
      name: String(i.name || "未分类"),
      value: Number(i.value || 0),
      color: JEWEL_PALETTE[idx % JEWEL_PALETTE.length].solid,
      share: Number(i.share || 0),
    }));
}

function breakdownToCartesian(items: Row[] | undefined, seriesLabel: string, color: string, colorLight: string, isCurrency = false, unit = "") {
  const list = items || [];
  return {
    labels: list.map((i) => String(i.name || "未分类")),
    fullLabels: list.map((i) => String(i.name || "未分类")),
    series: [
      {
        key: "cat",
        label: seriesLabel,
        color,
        colorLight,
        values: list.map((i) => Number(i.value || 0)),
        isCurrency,
        unit,
      },
    ] as ChartSeries[],
  };
}

export default function CrmAnalytics(c: Ctx) {
  const [period, setPeriod] = useState<PeriodKey>("month");
  const [span, setSpan] = useState<number>(12);
  const [offset, setOffset] = useState<number>(0);
  const [scope, setScope] = useState<"all" | "period">("all");
  const [globalMode, setGlobalMode] = useState<GlobalMode>("smart");
  const [cardKinds, setCardKinds] = useState<Record<CardId, ChartKind>>(DEFAULT_CARD_KINDS);

  // Per-card sub-dimension switches
  const [premiumView, setPremiumView] = useState<"category" | "trend">("category");
  const [funnelView, setFunnelView] = useState<"deal" | "level" | "proposal">("deal");
  const [renewalView, setRenewalView] = useState<"premium" | "count" | "status">("premium");
  const [archiveView, setArchiveView] = useState<"files" | "type" | "trend">("files");

  const [data, setData] = useState<Row | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshNonce, setRefreshNonce] = useState(0);

  useEffect(() => {
    let active = true;
    setLoading(true);
    const qs = new URLSearchParams({
      period,
      span: String(span),
      offset: String(offset),
    });
    api<Row>(`/crm/analytics?${qs.toString()}`)
      .then((res) => {
        if (!active) return;
        setData(res);
      })
      .catch((e) => {
        if (!active) return;
        c.notify(getError(e));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [period, span, offset, c.version, refreshNonce]);

  const handleSelectPeriod = (nextPeriod: PeriodKey) => {
    const defSpan = nextPeriod === "day" ? 14 : nextPeriod === "month" ? 12 : nextPeriod === "quarter" ? 8 : 5;
    setPeriod(nextPeriod);
    setSpan(defSpan);
    setOffset(0);
  };

  const applyGlobalMode = (mode: GlobalMode) => {
    setGlobalMode(mode);
    if (mode === "smart") {
      setCardKinds({ ...DEFAULT_CARD_KINDS });
    } else {
      setCardKinds({
        core_trend: mode,
        premium_mix: mode,
        source_dist: mode,
        funnel_dist: mode,
        followup_eff: mode,
        renewal_wave: mode,
        archive_assets: mode,
      });
    }
  };

  const setOneCardKind = (id: CardId, kind: ChartKind) => {
    setGlobalMode("smart");
    setCardKinds((prev) => ({ ...prev, [id]: kind }));
  };

  const periodMeta = PERIOD_OPTIONS.find((p) => p.key === period) || PERIOD_OPTIONS[1];
  const buckets: Row[] = data?.buckets || [];
  const bucketLabels = useMemo(() => buckets.map((b) => String(b.label || "")), [buckets]);
  const bucketFullLabels = useMemo(() => buckets.map((b) => String(b.full_label || b.label || "")), [buckets]);
  const seriesObj: Row = data?.series || {};
  const breakdowns: Row = data?.breakdowns || {};
  const kpis: Row[] = data?.kpis || [];
  const health: Row = data?.health_metrics || {};
  const renewals: Row[] = data?.renewals_schedule || [];
  const topCustomers: Row[] = data?.top_customers || [];
  const rangeInfo: Row = data?.range || {};

  // 1. Core Trend Series (pure CRM customer metrics)
  const coreTrendSeries: ChartSeries[] = useMemo(
    () => [
      {
        key: "customers_new",
        label: "新增客户",
        color: "#0d9488",
        colorLight: "#2dd4bf",
        values: seriesObj.customers_new || [],
        unit: "位",
      },
      {
        key: "customers_active",
        label: "活跃互动客户",
        color: "#7c3aed",
        colorLight: "#a78bfa",
        values: seriesObj.customers_active || [],
        unit: "位",
      },
      {
        key: "followups_total",
        label: "有效跟进",
        color: "#2563eb",
        colorLight: "#60a5fa",
        values: seriesObj.followups_total || [],
        unit: "次",
      },
      {
        key: "policies_count",
        label: "新增保单",
        color: "#d97706",
        colorLight: "#fbbf24",
        values: seriesObj.policies_count || [],
        unit: "单",
      },
    ],
    [seriesObj],
  );

  // 2. Premium Mix & Trend
  const premiumCategoryList: Row[] = (breakdowns.policy_category_premium?.[scope] || []) as Row[];
  const premiumCart = useMemo(() => {
    if (premiumView === "trend") {
      return {
        labels: bucketLabels,
        fullLabels: bucketFullLabels,
        series: [
          {
            key: "premium_amount",
            label: "生效保单保费",
            color: "#d97706",
            colorLight: "#fbbf24",
            values: seriesObj.premium_amount || [],
            isCurrency: true,
          },
        ] as ChartSeries[],
        pie: breakdownToPie(premiumCategoryList),
      };
    }
    const base = breakdownToCartesian(premiumCategoryList, "险种年缴保费", "#d97706", "#fbbf24", true);
    return { ...base, pie: breakdownToPie(premiumCategoryList) };
  }, [premiumView, bucketLabels, bucketFullLabels, seriesObj, premiumCategoryList]);

  // 3. Customer Source Distribution
  const sourceList: Row[] = (breakdowns.source?.[scope] || []) as Row[];
  const sourceCart = useMemo(
    () => ({
      ...breakdownToCartesian(sourceList, "客户数", "#0d9488", "#2dd4bf", false, "位"),
      pie: breakdownToPie(sourceList),
    }),
    [sourceList],
  );

  // 4. Intent & Conversion Funnel
  const funnelList: Row[] = useMemo(() => {
    if (funnelView === "level") return (breakdowns.follow_level?.[scope] || []) as Row[];
    if (funnelView === "proposal") return (breakdowns.proposal_need?.[scope] || []) as Row[];
    return (breakdowns.deal_status?.[scope] || []) as Row[];
  }, [funnelView, breakdowns, scope]);
  const funnelCart = useMemo(
    () => ({
      ...breakdownToCartesian(
        funnelList,
        funnelView === "level" ? "等级客户数" : funnelView === "proposal" ? "方案状态客户" : "阶段客户数",
        "#7c3aed",
        "#a78bfa",
        false,
        "位",
      ),
      pie: breakdownToPie(funnelList),
    }),
    [funnelList, funnelView],
  );

  // 5. Followup & Deliverable Activity
  const followupSeries: ChartSeries[] = useMemo(
    () => [
      {
        key: "followups_wechat",
        label: "微信按天导入",
        color: "#0d9488",
        colorLight: "#2dd4bf",
        values: seriesObj.followups_wechat || [],
        unit: "次",
      },
      {
        key: "followups_manual",
        label: "人工跟进纪要",
        color: "#2563eb",
        colorLight: "#60a5fa",
        values: seriesObj.followups_manual || [],
        unit: "次",
      },
      {
        key: "deliverables_total",
        label: "方案与体检交付",
        color: "#e11d48",
        colorLight: "#fb7185",
        values: seriesObj.deliverables_total || [],
        unit: "份",
      },
    ],
    [seriesObj],
  );

  // 6. Upcoming Renewals & Policy Status
  const policyStatusList: Row[] = (breakdowns.policy_status?.[scope] || []) as Row[];
  const renewalCart = useMemo(() => {
    if (renewalView === "status") {
      return {
        ...breakdownToCartesian(policyStatusList, "保单件数", "#e11d48", "#fb7185", false, "单"),
        pie: breakdownToPie(policyStatusList),
        isCurrency: false,
        unit: "单",
      };
    }
    const isPrem = renewalView === "premium";
    return {
      labels: renewals.map((r) => String(r.label || "")),
      fullLabels: renewals.map((r) => String(r.full_label || r.label || "")),
      series: [
        {
          key: isPrem ? "ren_prem" : "ren_cnt",
          label: isPrem ? "待续保保费" : "待续保件数",
          color: isPrem ? "#e11d48" : "#0284c7",
          colorLight: isPrem ? "#fb7185" : "#38bdf8",
          values: renewals.map((r) => Number(isPrem ? r.premium || 0 : r.count || 0)),
          isCurrency: isPrem,
          unit: isPrem ? "" : "单",
        },
      ] as ChartSeries[],
      pie: renewals
        .filter((r) => Number(isPrem ? r.premium || 0 : r.count || 0) > 0)
        .map((r, idx) => ({
          name: String(r.full_label || r.label),
          value: Number(isPrem ? r.premium || 0 : r.count || 0),
          color: JEWEL_PALETTE[idx % JEWEL_PALETTE.length].solid,
        })),
      isCurrency: isPrem,
      unit: isPrem ? "" : "单",
    };
  }, [renewalView, renewals, policyStatusList]);

  // 7. Pure CRM Customer Archive & Type Distribution
  const fileCategoryList: Row[] = (breakdowns.file_category?.[scope] || []) as Row[];
  const customerTypeList: Row[] = (breakdowns.customer_type?.[scope] || []) as Row[];
  const archiveCart = useMemo(() => {
    if (archiveView === "files") {
      return {
        ...breakdownToCartesian(fileCategoryList, "归档原件数", "#0284c7", "#38bdf8", false, "份"),
        pie: breakdownToPie(fileCategoryList),
        unit: "份",
      };
    }
    if (archiveView === "type") {
      return {
        ...breakdownToCartesian(customerTypeList, "客户数", "#0d9488", "#2dd4bf", false, "位"),
        pie: breakdownToPie(customerTypeList),
        unit: "位",
      };
    }
    const syncSeries: ChartSeries[] = [
      {
        key: "files_count",
        label: "归档原件",
        color: "#0284c7",
        colorLight: "#38bdf8",
        values: seriesObj.files_count || [],
        unit: "份",
      },
      {
        key: "sync_runs_count",
        label: "微信同步批次",
        color: "#0d9488",
        colorLight: "#2dd4bf",
        values: seriesObj.sync_runs_count || [],
        unit: "次",
      },
      {
        key: "customers_active",
        label: "活跃互动客户",
        color: "#7c3aed",
        colorLight: "#a78bfa",
        values: seriesObj.customers_active || [],
        unit: "位",
      },
    ];
    return {
      labels: bucketLabels,
      fullLabels: bucketFullLabels,
      series: syncSeries,
      pie: undefined,
      unit: "",
    };
  }, [archiveView, fileCategoryList, customerTypeList, seriesObj, bucketLabels, bucketFullLabels]);

  return (
    <div className="crm-an-page">
      {/* Executive Obsidian-Emerald Command Banner */}
      <section className="crm-an-hero">
        <div className="crm-an-hero-top">
          <div className="crm-an-hero-title-group">
            <span className="crm-an-live-pill">
              <span className="crm-an-live-dot" />
              CRM 经营驾驶舱 · 客户经营全维数据实时聚合
              {data?.generated_at ? ` · 更新于 ${String(data.generated_at).slice(11, 16)}` : ""}
            </span>
            <h2>经营看板 · 全周期客户资产与业绩洞察</h2>
            <p>
              聚焦当前账号客户档案、跟进转化、家庭保单与资料沉淀；支持按日 / 按月 / 按季 / 按年切换，全局或单卡自由切换折线图、柱状图与饼图。
            </p>
          </div>

          <div className="crm-an-hero-controls">
            <div className="crm-an-period-bar" role="tablist" aria-label="统计周期切换">
              {PERIOD_OPTIONS.map((opt) => (
                <button
                  key={opt.key}
                  type="button"
                  role="tab"
                  aria-selected={period === opt.key}
                  className={"crm-an-period-btn" + (period === opt.key ? " active" : "")}
                  onClick={() => handleSelectPeriod(opt.key)}
                >
                  {period === opt.key && (
                    <motion.span
                      layoutId="crm-an-period-pill"
                      className="crm-an-period-indicator"
                      transition={{ type: "spring", stiffness: 460, damping: 34 }}
                    />
                  )}
                  {opt.label}
                </button>
              ))}
            </div>
            <button
              type="button"
              className="crm-an-glass-btn"
              onClick={() => setRefreshNonce((n) => n + 1)}
              disabled={loading}
              title="刷新实时数据"
            >
              <RefreshCw size={13} className={loading ? "spin" : ""} />
              刷新
            </button>
          </div>
        </div>

        <div className="crm-an-hero-toolbar">
          <div className="crm-an-window-nav">
            <button
              type="button"
              className="crm-an-glass-btn"
              onClick={() => setOffset((o) => Math.max(-24, o - 1))}
              title="查看上一统计窗口"
            >
              <ChevronLeft size={14} /> 上一周期
            </button>
            <span className="crm-an-range-badge">
              <CalendarRange size={14} />
              {rangeInfo.label || "加载统计窗口…"}
            </span>
            <button
              type="button"
              className="crm-an-glass-btn"
              onClick={() => setOffset((o) => Math.min(0, o + 1))}
              disabled={!rangeInfo.can_next}
              title="查看下一统计窗口"
            >
              下一周期 <ChevronRight size={14} />
            </button>
            {offset < 0 && (
              <button type="button" className="crm-an-glass-btn" onClick={() => setOffset(0)}>
                回到本期
              </button>
            )}
            <div style={{ display: "inline-flex", gap: 4, marginLeft: 4 }}>
              {periodMeta.spans.map((sp) => (
                <button
                  key={sp.value}
                  type="button"
                  className={"crm-an-glass-btn" + (span === sp.value ? " active" : "")}
                  onClick={() => {
                    setSpan(sp.value);
                    setOffset(0);
                  }}
                >
                  {sp.label}
                </button>
              ))}
            </div>
          </div>

          <div className="crm-an-global-modes">
            <span className="crm-an-toolbar-label">全局图型</span>
            <button
              type="button"
              className={"crm-an-glass-btn" + (globalMode === "smart" ? " active" : "")}
              onClick={() => applyGlobalMode("smart")}
            >
              <Sparkles size={13} /> 智能混排
            </button>
            <button
              type="button"
              className={"crm-an-glass-btn" + (globalMode === "line" ? " active" : "")}
              onClick={() => applyGlobalMode("line")}
            >
              <TrendingUp size={13} /> 折线图
            </button>
            <button
              type="button"
              className={"crm-an-glass-btn" + (globalMode === "bar" ? " active" : "")}
              onClick={() => applyGlobalMode("bar")}
            >
              <BarChart3 size={13} /> 柱状图
            </button>
            <button
              type="button"
              className={"crm-an-glass-btn" + (globalMode === "pie" ? " active" : "")}
              onClick={() => applyGlobalMode("pie")}
            >
              <PieChart size={13} /> 饼图
            </button>
            <span className="crm-an-toolbar-label" style={{ marginLeft: 6 }}>结构口径</span>
            <button
              type="button"
              className={"crm-an-glass-btn" + (scope === "all" ? " active" : "")}
              onClick={() => setScope("all")}
            >
              全量累计
            </button>
            <button
              type="button"
              className={"crm-an-glass-btn" + (scope === "period" ? " active" : "")}
              onClick={() => setScope("period")}
            >
              仅本期
            </button>
          </div>
        </div>
      </section>

      {!data && loading && <CartoonLoading compact text="正在聚合全域经营数据与多维图表…" />}

      {/* 6 Executive KPI Cards with Inline Sparklines */}
      {kpis.length > 0 && (
        <section className="crm-an-kpi-grid" aria-label="核心经营指标">
          {kpis.map((kpi, idx) => {
            const st = KPI_STYLE[kpi.accent] || KPI_STYLE.jade;
            const Icon = st.Icon;
            const delta = Number(kpi.delta_pct ?? 0);
            const deltaClass = delta > 0 ? "up" : delta < 0 ? "down" : "flat";
            const formattedMain = kpi.is_currency
              ? formatMetricValue(Number(kpi.value || 0), { isCurrency: true, compact: true })
              : Number(kpi.value || 0).toLocaleString("zh-CN");
            const formattedTotal = kpi.is_currency
              ? formatMetricValue(Number(kpi.total || 0), { isCurrency: true, compact: true })
              : Number(kpi.total || 0).toLocaleString("zh-CN");
            return (
              <motion.div
                key={kpi.id}
                initial={{ opacity: 0, y: 12 }}
                animate={{ opacity: 1, y: 0 }}
                transition={{ duration: 0.28, delay: idx * 0.04 }}
                className="crm-an-kpi-card"
                style={
                  {
                    "--kpi-color": st.color,
                    "--kpi-soft": st.soft,
                    "--kpi-grad": st.grad,
                  } as React.CSSProperties
                }
              >
                <div className="crm-an-kpi-head">
                  <span className="crm-an-kpi-title">{kpi.title}</span>
                  <span className="crm-an-kpi-icon">
                    <Icon size={15} />
                  </span>
                </div>
                <div className="crm-an-kpi-body">
                  <div className="crm-an-kpi-value-col">
                    <div className="crm-an-kpi-value">
                      {formattedMain}
                      {!kpi.is_currency && kpi.unit && <small>{kpi.unit}</small>}
                    </div>
                  </div>
                  <MiniSparkline
                    values={kpi.sparkline || []}
                    color={st.color}
                    colorLight={st.light}
                  />
                </div>
                <div className="crm-an-kpi-foot">
                  <span className="crm-an-kpi-total">
                    {kpi.total_label} <strong>{formattedTotal}</strong>
                  </span>
                  <span className={`crm-an-delta ${deltaClass}`} title={`对比上一周期（${rangeInfo.prev_label || ""}）`}>
                    {delta > 0 ? <ArrowUpRight size={11} /> : delta < 0 ? <ArrowDownRight size={11} /> : null}
                    {delta > 0 ? `+${delta}%` : delta < 0 ? `${delta}%` : "持平"}
                  </span>
                </div>
              </motion.div>
            );
          })}
        </section>
      )}

      {/* Health Telemetry Ribbon */}
      {data && (
        <section className="crm-an-health-strip" aria-label="经营健康度指标">
          <div className="crm-an-health-item">
            <span>S/A 级高意向占比</span>
            <strong>{health.high_intent_rate ?? 0}%</strong>
            <em>{health.high_intent_count ?? 0} 位高意向客户</em>
          </div>
          <div className="crm-an-health-item">
            <span>私域成交转化率</span>
            <strong>{health.deal_conversion_rate ?? 0}%</strong>
            <em>已成交 {health.deal_closed_count ?? 0} 位</em>
          </div>
          <div className="crm-an-health-item">
            <span>客均生效年缴保费</span>
            <strong>{formatMetricValue(Number(health.avg_premium_per_customer || 0), { isCurrency: true })}</strong>
            <em>在管单客价值</em>
          </div>
          <div className="crm-an-health-item">
            <span>平均跟进密度</span>
            <strong>{health.avg_followups_per_customer ?? 0} 次/客</strong>
            <em>本期活跃率 {health.active_customer_rate ?? 0}%</em>
          </div>
          <div className="crm-an-health-item">
            <span>30天内续保预警</span>
            <strong>{formatMetricValue(Number(health.renewals_30d_premium || 0), { isCurrency: true })}</strong>
            <em>共 {health.renewals_30d_count ?? 0} 张即将到期</em>
          </div>
          <div className="crm-an-health-item">
            <span>共享客户知识资产</span>
            <strong>{health.kb_archive_docs ?? 0} 份</strong>
            <em>归档原件 {health.crm_files_total ?? 0} 份</em>
          </div>
        </section>
      )}

      {/* 12-Col Bento Visualization Grid */}
      {data && (
        <section className="crm-an-bento">
          {/* Chart 1: Full-width Hero Core Business Trend */}
          <article className="crm-an-card crm-an-span-12">
            <div className="crm-an-card-head">
              <div className="crm-an-card-title-row">
                <span className="crm-an-card-badge">
                  <Activity size={17} />
                </span>
                <div className="crm-an-card-titles">
                  <h3>客户经营核心趋势总览</h3>
                  <p>同屏联动观察新增客户、活跃互动客户、有效跟进与保单转化（点击下方图例可隐藏/对比单项指标）</p>
                </div>
              </div>
              <div className="crm-an-card-tools">
                <ChartKindToggle
                  value={cardKinds.core_trend}
                  onChange={(k) => setOneCardKind("core_trend", k)}
                />
              </div>
            </div>
            <CrmChartStage
              chartKind={cardKinds.core_trend}
              labels={bucketLabels}
              fullLabels={bucketFullLabels}
              series={coreTrendSeries}
              pieCenterLabel="本期业务活跃"
              height={300}
            />
          </article>

          {/* Chart 2: Premium Scale & Insurance Category Mix */}
          <article className="crm-an-card crm-an-span-6">
            <div className="crm-an-card-head">
              <div className="crm-an-card-title-row">
                <span className="crm-an-card-badge gold">
                  <Wallet size={17} />
                </span>
                <div className="crm-an-card-titles">
                  <h3>保费规模与险种结构</h3>
                  <p>
                    {premiumView === "category"
                      ? `各险种生效年缴保费结构（${scope === "all" ? "全量累计" : "仅本期生效"}）`
                      : `生效保单年缴保费${periodMeta.label}趋势`}
                  </p>
                </div>
              </div>
              <div className="crm-an-card-tools">
                <div className="crm-an-subtabs">
                  <button
                    type="button"
                    className={premiumView === "category" ? "active" : ""}
                    onClick={() => setPremiumView("category")}
                  >
                    按险种
                  </button>
                  <button
                    type="button"
                    className={premiumView === "trend" ? "active" : ""}
                    onClick={() => setPremiumView("trend")}
                  >
                    按时间
                  </button>
                </div>
                <ChartKindToggle
                  compact
                  value={cardKinds.premium_mix}
                  onChange={(k) => setOneCardKind("premium_mix", k)}
                />
              </div>
            </div>
            <CrmChartStage
              chartKind={cardKinds.premium_mix}
              labels={premiumCart.labels}
              fullLabels={premiumCart.fullLabels}
              series={premiumCart.series}
              pieData={premiumView === "category" ? premiumCart.pie : undefined}
              pieCenterLabel="生效年缴保费"
              isCurrency
              height={265}
              emptyText="暂无生效保单保费记录"
            />
          </article>

          {/* Chart 3: Customer Source Channel Breakdown */}
          <article className="crm-an-card crm-an-span-6">
            <div className="crm-an-card-head">
              <div className="crm-an-card-title-row">
                <span className="crm-an-card-badge">
                  <Compass size={17} />
                </span>
                <div className="crm-an-card-titles">
                  <h3>客户来源渠道分布</h3>
                  <p>识别抖音、小红书、视频号、转介绍等各平台获客贡献（{scope === "all" ? "全量客户" : "本期新增"}）</p>
                </div>
              </div>
              <div className="crm-an-card-tools">
                <ChartKindToggle
                  compact
                  value={cardKinds.source_dist}
                  onChange={(k) => setOneCardKind("source_dist", k)}
                />
              </div>
            </div>
            <CrmChartStage
              chartKind={cardKinds.source_dist}
              labels={sourceCart.labels}
              fullLabels={sourceCart.fullLabels}
              series={sourceCart.series}
              pieData={sourceCart.pie}
              pieCenterLabel="私域客户来源"
              unit="位"
              height={265}
              emptyText="暂无客户来源分布数据"
            />
          </article>

          {/* Chart 4: Conversion Funnel / Follow Level / Proposal Stage */}
          <article className="crm-an-card crm-an-span-6">
            <div className="crm-an-card-head">
              <div className="crm-an-card-title-row">
                <span className="crm-an-card-badge violet">
                  <Layers size={17} />
                </span>
                <div className="crm-an-card-titles">
                  <h3>客户意向与转化推进</h3>
                  <p>洞察客户当前跟进分级、商机转化阶段与方案推进分布</p>
                </div>
              </div>
              <div className="crm-an-card-tools">
                <div className="crm-an-subtabs">
                  <button
                    type="button"
                    className={funnelView === "deal" ? "active" : ""}
                    onClick={() => setFunnelView("deal")}
                  >
                    转化阶段
                  </button>
                  <button
                    type="button"
                    className={funnelView === "level" ? "active" : ""}
                    onClick={() => setFunnelView("level")}
                  >
                    意向分级
                  </button>
                  <button
                    type="button"
                    className={funnelView === "proposal" ? "active" : ""}
                    onClick={() => setFunnelView("proposal")}
                  >
                    方案进度
                  </button>
                </div>
                <ChartKindToggle
                  compact
                  value={cardKinds.funnel_dist}
                  onChange={(k) => setOneCardKind("funnel_dist", k)}
                />
              </div>
            </div>
            <CrmChartStage
              chartKind={cardKinds.funnel_dist}
              labels={funnelCart.labels}
              fullLabels={funnelCart.fullLabels}
              series={funnelCart.series}
              pieData={funnelCart.pie}
              pieCenterLabel={funnelView === "level" ? "意向分级" : funnelView === "proposal" ? "方案进度" : "转化阶段"}
              unit="位"
              height={265}
              emptyText="暂无客户转化推进数据"
            />
          </article>

          {/* Chart 5: Followup Efficiency & Deliverables */}
          <article className="crm-an-card crm-an-span-6">
            <div className="crm-an-card-head">
              <div className="crm-an-card-title-row">
                <span className="crm-an-card-badge sapphire">
                  <MessageSquareText size={17} />
                </span>
                <div className="crm-an-card-titles">
                  <h3>跟进活跃与专业交付节奏</h3>
                  <p>对比微信按天自动沉淀、人工跟进纪要与方案/体检解读产出</p>
                </div>
              </div>
              <div className="crm-an-card-tools">
                <ChartKindToggle
                  compact
                  value={cardKinds.followup_eff}
                  onChange={(k) => setOneCardKind("followup_eff", k)}
                />
              </div>
            </div>
            <CrmChartStage
              chartKind={cardKinds.followup_eff}
              labels={bucketLabels}
              fullLabels={bucketFullLabels}
              series={followupSeries}
              pieCenterLabel="跟进与交付占比"
              height={265}
              emptyText="当前周期暂无跟进或交付记录"
            />
          </article>

          {/* Chart 6: Upcoming Renewal Wave & Policy Status */}
          <article className="crm-an-card crm-an-span-6">
            <div className="crm-an-card-head">
              <div className="crm-an-card-title-row">
                <span className="crm-an-card-badge coral">
                  <ShieldCheck size={17} />
                </span>
                <div className="crm-an-card-titles">
                  <h3>未来续保波峰与保单状态</h3>
                  <p>提前锁定未来 6 个月续保高峰月及在管保单状态健康度</p>
                </div>
              </div>
              <div className="crm-an-card-tools">
                <div className="crm-an-subtabs">
                  <button
                    type="button"
                    className={renewalView === "premium" ? "active" : ""}
                    onClick={() => setRenewalView("premium")}
                  >
                    续保保费
                  </button>
                  <button
                    type="button"
                    className={renewalView === "count" ? "active" : ""}
                    onClick={() => setRenewalView("count")}
                  >
                    续保件数
                  </button>
                  <button
                    type="button"
                    className={renewalView === "status" ? "active" : ""}
                    onClick={() => setRenewalView("status")}
                  >
                    保单状态
                  </button>
                </div>
                <ChartKindToggle
                  compact
                  value={cardKinds.renewal_wave}
                  onChange={(k) => setOneCardKind("renewal_wave", k)}
                />
              </div>
            </div>
            <CrmChartStage
              chartKind={cardKinds.renewal_wave}
              labels={renewalCart.labels}
              fullLabels={renewalCart.fullLabels}
              series={renewalCart.series}
              pieData={renewalCart.pie}
              pieCenterLabel={renewalView === "status" ? "保单状态" : "未来6月续保"}
              isCurrency={renewalCart.isCurrency}
              unit={renewalCart.unit}
              height={265}
              emptyText="未来 6 个月暂无到期续保计划"
            />
          </article>

          {/* Chart 7: Customer Archive & Segment Structure (pure CRM) */}
          <article className="crm-an-card crm-an-span-6">
            <div className="crm-an-card-head">
              <div className="crm-an-card-title-row">
                <span className="crm-an-card-badge cyan">
                  <FolderArchive size={17} />
                </span>
                <div className="crm-an-card-titles">
                  <h3>客户资料沉淀与客群结构</h3>
                  <p>查看客户归档原件分类、新老客结构以及微信同步与客户活跃节奏</p>
                </div>
              </div>
              <div className="crm-an-card-tools">
                <div className="crm-an-subtabs">
                  <button
                    type="button"
                    className={archiveView === "files" ? "active" : ""}
                    onClick={() => setArchiveView("files")}
                  >
                    归档分类
                  </button>
                  <button
                    type="button"
                    className={archiveView === "type" ? "active" : ""}
                    onClick={() => setArchiveView("type")}
                  >
                    新老客
                  </button>
                  <button
                    type="button"
                    className={archiveView === "trend" ? "active" : ""}
                    onClick={() => setArchiveView("trend")}
                  >
                    同步节奏
                  </button>
                </div>
                <ChartKindToggle
                  compact
                  value={cardKinds.archive_assets}
                  onChange={(k) => setOneCardKind("archive_assets", k)}
                />
              </div>
            </div>
            <CrmChartStage
              chartKind={cardKinds.archive_assets}
              labels={archiveCart.labels}
              fullLabels={archiveCart.fullLabels}
              series={archiveCart.series}
              pieData={archiveCart.pie}
              pieCenterLabel={
                archiveView === "files" ? "归档原件构成" : archiveView === "type" ? "新老客占比" : "资料与同步活跃"
              }
              unit={archiveCart.unit}
              height={265}
              emptyText="当前周期暂无客户资料归档数据"
            />
          </article>

          {/* Bottom Left (7 cols): Top Customer Leaderboard */}
          <article className="crm-an-card crm-an-span-7">
            <div className="crm-an-card-head">
              <div className="crm-an-card-title-row">
                <span className="crm-an-card-badge gold">
                  <Award size={17} />
                </span>
                <div className="crm-an-card-titles">
                  <h3>高价值客户与重点经营排行</h3>
                  <p>按在管生效年缴保费与跟进互动深度排序，点击直达客户 360° 档案</p>
                </div>
              </div>
              {c.can("crm-customers") && (
                <button type="button" onClick={() => c.go("crm-customers")}>
                  全部客户 <ArrowRight size={13} />
                </button>
              )}
            </div>
            {topCustomers.length > 0 ? (
              <div className="crm-an-leader-list">
                {topCustomers.map((cust, idx) => (
                  <button
                    key={cust.id}
                    type="button"
                    className="crm-an-leader-row"
                    onClick={() => c.go("crm-customers", cust.id)}
                  >
                    <span className={"crm-an-rank" + (idx < 3 ? ` top-${idx + 1}` : "")}>{idx + 1}</span>
                    <div className="crm-an-leader-main">
                      <div className="crm-an-leader-name">
                        <strong>{cust.name}</strong>
                        <span className="crm-chip teal">{cust.follow_grade}级</span>
                        <span className="crm-chip neutral">{cust.deal_status}</span>
                      </div>
                      <div className="crm-an-leader-sub">
                        来源：{cust.source} · 最近互动：{cust.last_contact_at || "暂无"}
                      </div>
                    </div>
                    <div className="crm-an-leader-activity">
                      <span className="crm-an-mini-stat">跟进 {cust.followup_count}</span>
                      <span className="crm-an-mini-stat">交付 {cust.deliverable_count}</span>
                    </div>
                    <div className="crm-an-leader-prem">
                      <strong>{formatMetricValue(Number(cust.annual_premium || 0), { isCurrency: true })}</strong>
                      <span>生效 {cust.policy_count} 单</span>
                    </div>
                    <ArrowRight size={15} color="#94a3b8" />
                  </button>
                ))}
              </div>
            ) : (
              <Empty title="暂无客户排行数据" body="录入客户档案或通过 WorkBuddy 同步微信客户后自动生成经营榜单。" />
            )}
          </article>

          {/* Bottom Right (5 cols): Business Insights & Action Shortcuts */}
          <article className="crm-an-card crm-an-span-5">
            <div className="crm-an-card-head">
              <div className="crm-an-card-title-row">
                <span className="crm-an-card-badge">
                  <Sparkles size={17} />
                </span>
                <div className="crm-an-card-titles">
                  <h3>经营健康摘要与快捷调度</h3>
                  <p>基于当前实时指标自动提炼关键经营抓手</p>
                </div>
              </div>
            </div>
            <div className="crm-an-insight-grid">
              <div className="crm-an-insight-box">
                <header>
                  <span>保单资产与续保重心</span>
                  <span className="crm-chip warn">30天预警 {health.renewals_30d_count ?? 0} 单</span>
                </header>
                <p>
                  当前客均生效年缴保费{" "}
                  <strong>{formatMetricValue(Number(health.avg_premium_per_customer || 0), { isCurrency: true })}</strong>
                  ，未来 30 天内待续保保费规模{" "}
                  <strong>{formatMetricValue(Number(health.renewals_30d_premium || 0), { isCurrency: true })}</strong>
                  ，建议提前 2 周发送续保核对清单并附带家庭保障缺口复检。
                </p>
              </div>
              <div className="crm-an-insight-box">
                <header>
                  <span>客户档案沉淀与活跃度</span>
                  <span className="crm-chip teal">本期活跃率 {health.active_customer_rate ?? 0}%</span>
                </header>
                <p>
                  已累计沉淀 <strong>{health.kb_archive_docs ?? 0}</strong> 份客户知识库文档与{" "}
                  <strong>{health.crm_files_total ?? 0}</strong> 份客户归档原件，平均跟进密度{" "}
                  <strong>{health.avg_followups_per_customer ?? 0} 次/客</strong>，建议持续对高意向客户完善体检与保单建档。
                </p>
              </div>
              <div className="crm-an-quick-links">
                {c.can("crm-customers") && (
                  <button type="button" className="crm-an-quick-btn" onClick={() => c.go("crm-customers")}>
                    <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                      <Users size={14} /> 客户档案与跟进
                    </span>
                    <ArrowRight size={13} />
                  </button>
                )}
                {c.can("crm-overview") && (
                  <button type="button" className="crm-an-quick-btn" onClick={() => c.go("crm-overview")}>
                    <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                      <Briefcase size={14} /> 客户看板
                    </span>
                    <ArrowRight size={13} />
                  </button>
                )}
                {c.can("crm-wechat-sync") && (
                  <button type="button" className="crm-an-quick-btn" onClick={() => c.go("crm-wechat-sync")}>
                    <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                      <MessageSquareText size={14} /> 微信同步中心
                    </span>
                    <ArrowRight size={13} />
                  </button>
                )}
                {c.can("knowledge") && (
                  <button type="button" className="crm-an-quick-btn" onClick={() => c.go("knowledge", "customers")}>
                    <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                      <BookOpen size={14} /> 共享客户档案库
                    </span>
                    <ArrowRight size={13} />
                  </button>
                )}
              </div>
            </div>
          </article>
        </section>
      )}
    </div>
  );
}
