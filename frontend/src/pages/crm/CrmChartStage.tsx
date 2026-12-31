import { useId, useMemo, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { BarChart3, PieChart, TrendingUp } from "lucide-react";

export type ChartKind = "line" | "bar" | "pie";

export interface ChartSeries {
  key: string;
  label: string;
  color: string;
  colorLight?: string;
  values: number[];
  unit?: string;
  isCurrency?: boolean;
}

export interface PieDatum {
  name: string;
  value: number;
  color?: string;
  share?: number;
}

export interface ChartStageProps {
  chartKind: ChartKind;
  labels: string[];
  fullLabels?: string[];
  series: ChartSeries[];
  pieData?: PieDatum[];
  pieCenterLabel?: string;
  unit?: string;
  isCurrency?: boolean;
  height?: number;
  emptyText?: string;
}

export const JEWEL_PALETTE: { solid: string; light: string }[] = [
  { solid: "#0d9488", light: "#2dd4bf" }, // Emerald Jade
  { solid: "#2563eb", light: "#60a5fa" }, // Royal Sapphire
  { solid: "#d97706", light: "#fbbf24" }, // Champagne Gold
  { solid: "#7c3aed", light: "#a78bfa" }, // Amethyst Violet
  { solid: "#e11d48", light: "#fb7185" }, // Ruby Coral
  { solid: "#0284c7", light: "#38bdf8" }, // Cerulean Cyan
  { solid: "#059669", light: "#34d399" }, // Viridian Mint
  { solid: "#ea580c", light: "#fb923c" }, // Amber Tangerine
  { solid: "#4f46e5", light: "#818cf8" }, // Indigo
  { solid: "#64748b", light: "#94a3b8" }, // Slate
];

export function formatMetricValue(val: number, options?: { isCurrency?: boolean; unit?: string; compact?: boolean }): string {
  const num = Number.isFinite(val) ? val : 0;
  const { isCurrency, unit, compact } = options || {};
  if (isCurrency) {
    if (compact && Math.abs(num) >= 10000) {
      return `¥${(num / 10000).toFixed(num >= 100000 ? 1 : 2).replace(/\.?0+$/, "")}万`;
    }
    const formatted = Math.abs(num) >= 100 || Number.isInteger(num)
      ? Math.round(num).toLocaleString("zh-CN")
      : num.toLocaleString("zh-CN", { maximumFractionDigits: 2 });
    return `¥${formatted}`;
  }
  let body: string;
  if (compact && Math.abs(num) >= 10000) {
    body = `${(num / 10000).toFixed(1).replace(/\.0$/, "")}万`;
  } else if (Number.isInteger(num)) {
    body = num.toLocaleString("zh-CN");
  } else {
    body = num.toLocaleString("zh-CN", { maximumFractionDigits: 1 });
  }
  return unit ? `${body}${unit}` : body;
}

function niceUpperBound(rawMax: number, integerTicks = true): number {
  if (!Number.isFinite(rawMax) || rawMax <= 0) return 4;
  if (integerTicks && rawMax <= 4) return 4;
  if (integerTicks && rawMax <= 8) return 8;
  if (integerTicks && rawMax <= 12) return 12;
  if (integerTicks && rawMax <= 16) return 16;
  if (integerTicks && rawMax <= 20) return 20;
  const exp = Math.floor(Math.log10(rawMax));
  const pow = Math.pow(10, exp);
  const norm = rawMax / pow;
  const steps = integerTicks
    ? [1.2, 1.6, 2, 2.4, 2.8, 3.2, 4, 4.8, 6, 8, 10]
    : [1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10];
  for (const s of steps) {
    if (norm <= s) return Math.round(s * pow * 1000) / 1000;
  }
  return 10 * pow;
}

/** Monotone Fritsch-Carlson cubic spline SVG path that never overshoots below baseline. */
function buildMonotonePath(points: { x: number; y: number }[], baselineY: number): string {
  if (points.length === 0) return "";
  if (points.length === 1) return `M ${points[0].x.toFixed(2)} ${points[0].y.toFixed(2)}`;
  const n = points.length;
  const d: number[] = [];
  const dx: number[] = [];
  for (let i = 0; i < n - 1; i++) {
    const h = Math.max(1e-6, points[i + 1].x - points[i].x);
    dx.push(h);
    d.push((points[i + 1].y - points[i].y) / h);
  }
  const m: number[] = new Array(n).fill(0);
  m[0] = d[0];
  m[n - 1] = d[n - 2];
  for (let i = 1; i < n - 1; i++) {
    if (d[i - 1] * d[i] <= 0) {
      m[i] = 0;
    } else {
      const w1 = 2 * dx[i] + dx[i - 1];
      const w2 = dx[i] + 2 * dx[i - 1];
      m[i] = (w1 + w2) / (w1 / d[i - 1] + w2 / d[i]);
    }
  }
  for (let i = 0; i < n - 1; i++) {
    if (Math.abs(d[i]) < 1e-9) {
      m[i] = 0;
      m[i + 1] = 0;
    } else {
      const a = m[i] / d[i];
      const b = m[i + 1] / d[i];
      const sq = a * a + b * b;
      if (sq > 9) {
        const t = 3 / Math.sqrt(sq);
        m[i] = t * a * d[i];
        m[i + 1] = t * b * d[i];
      }
    }
  }
  let path = `M ${points[0].x.toFixed(2)} ${points[0].y.toFixed(2)}`;
  for (let i = 0; i < n - 1; i++) {
    const h = dx[i] / 3;
    const cp1x = points[i].x + h;
    const cp1y = Math.min(baselineY, points[i].y + m[i] * h);
    const cp2x = points[i + 1].x - h;
    const cp2y = Math.min(baselineY, points[i + 1].y - m[i + 1] * h);
    path += ` C ${cp1x.toFixed(2)} ${cp1y.toFixed(2)}, ${cp2x.toFixed(2)} ${cp2y.toFixed(2)}, ${points[i + 1].x.toFixed(2)} ${points[i + 1].y.toFixed(2)}`;
  }
  return path;
}

function buildAreaPath(points: { x: number; y: number }[], baselineY: number): string {
  if (points.length === 0) return "";
  const line = buildMonotonePath(points, baselineY);
  const last = points[points.length - 1];
  const first = points[0];
  return `${line} L ${last.x.toFixed(2)} ${baselineY.toFixed(2)} L ${first.x.toFixed(2)} ${baselineY.toFixed(2)} Z`;
}

export function ChartKindToggle({
  value,
  onChange,
  compact = false,
}: {
  value: ChartKind;
  onChange: (next: ChartKind) => void;
  compact?: boolean;
}) {
  const options: { key: ChartKind; label: string; Icon: typeof TrendingUp }[] = [
    { key: "line", label: "折线图", Icon: TrendingUp },
    { key: "bar", label: "柱状图", Icon: BarChart3 },
    { key: "pie", label: "饼图", Icon: PieChart },
  ];
  return (
    <div className={"crm-an-kind-toggle" + (compact ? " compact" : "")} role="group" aria-label="图表类型切换">
      {options.map(({ key, label, Icon }) => (
        <button
          key={key}
          type="button"
          className={value === key ? "active" : ""}
          onClick={() => onChange(key)}
          title={label}
        >
          <Icon size={13} />
          <span>{label}</span>
        </button>
      ))}
    </div>
  );
}

export function MiniSparkline({
  values,
  color,
  colorLight,
}: {
  values: number[];
  color: string;
  colorLight?: string;
}) {
  const uid = useId().replace(/:/g, "");
  const width = 104;
  const height = 34;
  const padX = 3;
  const padY = 4;
  const safeVals = values.length ? values : [0, 0];
  const maxVal = Math.max(1, ...safeVals);
  const step = safeVals.length > 1 ? (width - padX * 2) / (safeVals.length - 1) : 0;
  const pts = safeVals.map((v, i) => ({
    x: padX + i * step,
    y: height - padY - (Math.max(0, v) / maxVal) * (height - padY * 2),
  }));
  const baseline = height - padY;
  const lineD = buildMonotonePath(pts, baseline);
  const areaD = buildAreaPath(pts, baseline);
  const lastPt = pts[pts.length - 1];
  const hasSignal = safeVals.some((v) => v > 0);

  return (
    <svg viewBox={`0 0 ${width} ${height}`} className="crm-an-sparkline" aria-hidden="true">
      <defs>
        <linearGradient id={`spk-${uid}`} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopColor={colorLight || color} stopOpacity={hasSignal ? 0.34 : 0.12} />
          <stop offset="100%" stopColor={color} stopOpacity={0} />
        </linearGradient>
      </defs>
      <path d={areaD} fill={`url(#spk-${uid})`} />
      <path
        d={lineD}
        fill="none"
        stroke={color}
        strokeWidth={2}
        strokeLinecap="round"
        strokeLinejoin="round"
        opacity={hasSignal ? 0.95 : 0.35}
      />
      {lastPt && hasSignal && (
        <>
          <circle cx={lastPt.x} cy={lastPt.y} r={4.2} fill={color} opacity={0.22} />
          <circle cx={lastPt.x} cy={lastPt.y} r={2.3} fill={color} stroke="#ffffff" strokeWidth={1.1} />
        </>
      )}
    </svg>
  );
}

export default function CrmChartStage({
  chartKind,
  labels,
  fullLabels,
  series,
  pieData,
  pieCenterLabel = "累计合计",
  unit = "",
  isCurrency = false,
  height = 280,
  emptyText = "当前统计周期暂无可展示数据",
}: ChartStageProps) {
  const uid = useId().replace(/:/g, "");
  const [hiddenKeys, setHiddenKeys] = useState<string[]>([]);
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);
  const [hoverSlice, setHoverSlice] = useState<number | null>(null);

  const activeSeries = useMemo(() => {
    const visible = series.filter((s) => !hiddenKeys.includes(s.key));
    return visible.length ? visible : series;
  }, [series, hiddenKeys]);

  const toggleSeries = (key: string) => {
    setHiddenKeys((prev) => {
      if (prev.includes(key)) return prev.filter((k) => k !== key);
      if (series.length - prev.length <= 1) return prev;
      return [...prev, key];
    });
  };

  // Derive pie items when switching any time-series or categorical chart to pie mode
  const resolvedPieItems = useMemo(() => {
    let raw: PieDatum[];
    if (pieData && pieData.length > 0) {
      raw = pieData;
    } else if (activeSeries.length > 1) {
      raw = activeSeries.map((s) => ({
        name: s.label,
        value: s.values.reduce((acc, v) => acc + (Number(v) || 0), 0),
        color: s.color,
      }));
    } else if (activeSeries.length === 1) {
      const s = activeSeries[0];
      raw = labels.map((lbl, idx) => ({
        name: (fullLabels && fullLabels[idx]) || lbl,
        value: Number(s.values[idx] || 0),
      }));
    } else {
      raw = [];
    }
    const positive = raw.filter((item) => Number(item.value) > 0);
    const total = positive.reduce((acc, it) => acc + Number(it.value), 0);
    return positive.map((item, idx) => {
      const pal = JEWEL_PALETTE[idx % JEWEL_PALETTE.length];
      return {
        name: item.name,
        value: Number(item.value),
        color: item.color || pal.solid,
        colorLight: pal.light,
        share: total > 0 ? Math.round((Number(item.value) / total) * 1000) / 10 : 0,
      };
    });
  }, [pieData, activeSeries, labels, fullLabels]);

  const pieTotal = useMemo(
    () => resolvedPieItems.reduce((acc, item) => acc + item.value, 0),
    [resolvedPieItems],
  );

  // Render Pie / Donut mode
  if (chartKind === "pie") {
    if (!resolvedPieItems.length || pieTotal <= 0) {
      return (
        <div className="crm-an-empty-stage" style={{ minHeight: height }}>
          <div className="crm-an-empty-ring" />
          <p>{emptyText}</p>
        </div>
      );
    }
    const cx = 118;
    const cy = 118;
    const outerR = 96;
    const innerR = 58;
    let startAngle = -Math.PI / 2;
    const slices = resolvedPieItems.map((item, idx) => {
      const angle = (item.value / pieTotal) * Math.PI * 2;
      const endAngle = startAngle + angle;
      const midAngle = startAngle + angle / 2;
      const largeArc = angle > Math.PI ? 1 : 0;
      const x1 = cx + outerR * Math.cos(startAngle);
      const y1 = cy + outerR * Math.sin(startAngle);
      const x2 = cx + outerR * Math.cos(endAngle);
      const y2 = cy + outerR * Math.sin(endAngle);
      const ix1 = cx + innerR * Math.cos(endAngle);
      const iy1 = cy + innerR * Math.sin(endAngle);
      const ix2 = cx + innerR * Math.cos(startAngle);
      const iy2 = cy + innerR * Math.sin(startAngle);
      const path =
        resolvedPieItems.length === 1
          ? ""
          : `M ${x1.toFixed(2)} ${y1.toFixed(2)} A ${outerR} ${outerR} 0 ${largeArc} 1 ${x2.toFixed(2)} ${y2.toFixed(2)} L ${ix1.toFixed(2)} ${iy1.toFixed(2)} A ${innerR} ${innerR} 0 ${largeArc} 0 ${ix2.toFixed(2)} ${iy2.toFixed(2)} Z`;
      const popX = Math.cos(midAngle) * 7.5;
      const popY = Math.sin(midAngle) * 7.5;
      startAngle = endAngle;
      return { ...item, idx, path, popX, popY };
    });

    const activeSlice = hoverSlice !== null ? slices[hoverSlice] : null;
    const centerTitle = activeSlice
      ? formatMetricValue(activeSlice.value, { isCurrency, unit, compact: true })
      : formatMetricValue(pieTotal, { isCurrency, unit, compact: true });
    const centerSub = activeSlice ? `${activeSlice.name} · ${activeSlice.share}%` : pieCenterLabel;

    return (
      <motion.div
        key="pie-stage"
        initial={{ opacity: 0, scale: 0.98 }}
        animate={{ opacity: 1, scale: 1 }}
        transition={{ duration: 0.28, ease: "easeOut" }}
        className="crm-an-pie-layout"
        style={{ minHeight: height }}
      >
        <div className="crm-an-pie-canvas">
          <svg viewBox="0 0 236 236" className="crm-an-pie-svg" role="img" aria-label="环形占比图">
            <defs>
              {slices.map((sl) => (
                <linearGradient key={sl.idx} id={`pie-${uid}-${sl.idx}`} x1="0" y1="0" x2="1" y2="1">
                  <stop offset="0%" stopColor={sl.colorLight} />
                  <stop offset="100%" stopColor={sl.color} />
                </linearGradient>
              ))}
              <filter id={`pie-glow-${uid}`} x="-20%" y="-20%" width="140%" height="140%">
                <feDropShadow dx="0" dy="5" stdDeviation="6" floodColor="#0f172a" floodOpacity="0.16" />
              </filter>
            </defs>
            {/* Ambient subtle outer guide ring */}
            <circle cx={cx} cy={cy} r={outerR + 8} fill="none" stroke="#e2e8f0" strokeWidth={1} strokeDasharray="3 4" opacity={0.75} />
            {slices.length === 1 ? (
              <circle
                cx={cx}
                cy={cy}
                r={(outerR + innerR) / 2}
                fill="none"
                stroke={`url(#pie-${uid}-0)`}
                strokeWidth={outerR - innerR}
                onMouseEnter={() => setHoverSlice(0)}
                onMouseLeave={() => setHoverSlice(null)}
                style={{ cursor: "pointer" }}
              />
            ) : (
              slices.map((sl) => {
                const isActive = hoverSlice === sl.idx;
                const dimmed = hoverSlice !== null && !isActive;
                return (
                  <path
                    key={sl.idx}
                    d={sl.path}
                    fill={`url(#pie-${uid}-${sl.idx})`}
                    stroke="#ffffff"
                    strokeWidth={2.4}
                    strokeLinejoin="round"
                    filter={isActive ? `url(#pie-glow-${uid})` : undefined}
                    style={{
                      cursor: "pointer",
                      opacity: dimmed ? 0.55 : 1,
                      transform: isActive ? `translate(${sl.popX.toFixed(1)}px, ${sl.popY.toFixed(1)}px)` : "translate(0px, 0px)",
                      transition: "transform 0.24s cubic-bezier(0.22, 1, 0.36, 1), opacity 0.2s ease",
                    }}
                    onMouseEnter={() => setHoverSlice(sl.idx)}
                    onMouseLeave={() => setHoverSlice(null)}
                  />
                );
              })
            )}
            {/* Inner porcelain medallion */}
            <circle cx={cx} cy={cy} r={innerR - 4} fill="#ffffff" />
            <circle cx={cx} cy={cy} r={innerR - 4} fill="none" stroke="#f1f5f9" strokeWidth={1.2} />
          </svg>
          <div className="crm-an-pie-center" style={{ pointerEvents: "none" }}>
            <strong style={activeSlice ? { color: activeSlice.color } : undefined}>{centerTitle}</strong>
            <span title={centerSub}>{centerSub}</span>
          </div>
        </div>

        <div className="crm-an-pie-legend">
          {slices.slice(0, 8).map((sl) => {
            const isActive = hoverSlice === sl.idx;
            return (
              <button
                key={sl.idx}
                type="button"
                className={"crm-an-pie-row" + (isActive ? " active" : "")}
                onMouseEnter={() => setHoverSlice(sl.idx)}
                onMouseLeave={() => setHoverSlice(null)}
                onClick={() => setHoverSlice(isActive ? null : sl.idx)}
              >
                <div className="crm-an-pie-row-top">
                  <span className="crm-an-pie-name">
                    <i style={{ background: sl.color, boxShadow: `0 0 0 3px ${sl.color}22` }} />
                    <b>{sl.name}</b>
                  </span>
                  <span className="crm-an-pie-nums">
                    <strong>{formatMetricValue(sl.value, { isCurrency, unit })}</strong>
                    <em>{sl.share}%</em>
                  </span>
                </div>
                <div className="crm-an-pie-bar">
                  <div
                    style={{
                      width: `${Math.max(4, sl.share)}%`,
                      background: `linear-gradient(90deg, ${sl.colorLight}, ${sl.color})`,
                    }}
                  />
                </div>
              </button>
            );
          })}
        </div>
      </motion.div>
    );
  }

  // Cartesian Line / Bar modes
  const nPoints = labels.length;
  const allValues = activeSeries.flatMap((s) => s.values.map((v) => Number(v) || 0));
  const rawMax = Math.max(0, ...allValues);
  const yMax = niceUpperBound(rawMax, !isCurrency);
  const hasAnyData = nPoints > 0 && rawMax > 0;

  const vw = 720;
  const vh = Math.max(220, height);
  const padLeft = isCurrency ? 64 : 46;
  const padRight = 22;
  const padTop = 24;
  const padBottom = 38;
  const plotW = vw - padLeft - padRight;
  const plotH = vh - padTop - padBottom;
  const baselineY = padTop + plotH;
  const yTicks = [0, 0.25, 0.5, 0.75, 1];

  const xForIndex = (idx: number) => {
    if (chartKind === "bar") {
      const slotW = plotW / Math.max(1, nPoints);
      return padLeft + slotW * idx + slotW / 2;
    }
    if (nPoints <= 1) return padLeft + plotW / 2;
    return padLeft + (idx / (nPoints - 1)) * plotW;
  };
  const yForValue = (val: number) => baselineY - (Math.max(0, val) / yMax) * plotH;

  // Smart X-axis tick interval so labels stay spacious and crisp
  const maxVisibleTicks = nPoints > 16 ? 8 : nPoints > 10 ? 12 : nPoints;
  const tickStep = Math.max(1, Math.ceil(nPoints / Math.max(1, maxVisibleTicks)));
  const slotW = plotW / Math.max(1, nPoints);

  const hoveredLabel = hoverIdx !== null ? (fullLabels?.[hoverIdx] || labels[hoverIdx] || "") : "";
  const tooltipAlignRight = hoverIdx !== null && hoverIdx >= Math.floor(nPoints * 0.62);
  const tooltipPctX = hoverIdx !== null ? Math.min(92, Math.max(8, (xForIndex(hoverIdx) / vw) * 100)) : 50;

  return (
    <motion.div
      key={chartKind + "-stage"}
      initial={{ opacity: 0, y: 6 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.24, ease: "easeOut" }}
      className="crm-an-cartesian-wrap"
    >
      {series.length > 1 && (
        <div className="crm-an-series-bar">
          {series.map((s) => {
            const hidden = hiddenKeys.includes(s.key);
            const sum = s.values.reduce((acc, v) => acc + (Number(v) || 0), 0);
            return (
              <button
                key={s.key}
                type="button"
                className={"crm-an-series-pill" + (hidden ? " muted" : "")}
                onClick={() => toggleSeries(s.key)}
              >
                <i style={{ background: hidden ? "#cbd5e1" : s.color }} />
                <span>{s.label}</span>
                <strong>{formatMetricValue(sum, { isCurrency: s.isCurrency ?? isCurrency, unit: s.unit ?? unit, compact: true })}</strong>
              </button>
            );
          })}
        </div>
      )}

      <div className="crm-an-svg-shell" onMouseLeave={() => setHoverIdx(null)}>
        <svg viewBox={`0 0 ${vw} ${vh}`} className="crm-an-chart-svg" role="img" aria-label={chartKind === "line" ? "趋势折线图" : "对比柱状图"}>
          <defs>
            {activeSeries.map((s, si) => {
              const light = s.colorLight || JEWEL_PALETTE[si % JEWEL_PALETTE.length].light;
              return (
                <linearGradient key={s.key} id={`grad-${uid}-${si}`} x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor={light} stopOpacity={chartKind === "bar" ? 0.96 : 0.34} />
                  <stop offset="100%" stopColor={s.color} stopOpacity={chartKind === "bar" ? 0.88 : 0.01} />
                </linearGradient>
              );
            })}
            <filter id={`bar-glow-${uid}`} x="-20%" y="-20%" width="140%" height="140%">
              <feDropShadow dx="0" dy="4" stdDeviation="4" floodColor="#0f172a" floodOpacity="0.16" />
            </filter>
          </defs>

          {/* Subtle horizontal gridlines + Y labels */}
          {yTicks.map((ratio, ti) => {
            const y = baselineY - ratio * plotH;
            const tickVal = yMax * ratio;
            return (
              <g key={ti}>
                <line
                  x1={padLeft}
                  y1={y}
                  x2={vw - padRight}
                  y2={y}
                  stroke={ti === 0 ? "#cbd5e1" : "#e8eef5"}
                  strokeWidth={ti === 0 ? 1.2 : 1}
                  strokeDasharray={ti === 0 ? undefined : "4 4"}
                />
                <text
                  x={padLeft - 10}
                  y={y + 4}
                  textAnchor="end"
                  className="crm-an-axis-text"
                >
                  {formatMetricValue(tickVal, { isCurrency, compact: true })}
                </text>
              </g>
            );
          })}

          {/* Hover spotlight vertical band */}
          {hoverIdx !== null && nPoints > 0 && (
            chartKind === "bar" ? (
              <rect
                x={padLeft + slotW * hoverIdx + 2}
                y={padTop - 4}
                width={Math.max(4, slotW - 4)}
                height={plotH + 4}
                rx={8}
                fill="#0f766e"
                opacity={0.055}
              />
            ) : (
              <line
                x1={xForIndex(hoverIdx)}
                y1={padTop}
                x2={xForIndex(hoverIdx)}
                y2={baselineY}
                stroke="#0f766e"
                strokeWidth={1.25}
                strokeDasharray="3 3"
                opacity={0.55}
              />
            )
          )}

          {/* BAR MODE */}
          {chartKind === "bar" && nPoints > 0 && (
            <g>
              {labels.map((_, idx) => {
                const groupW = Math.min(slotW * 0.72, activeSeries.length === 1 ? 42 : 56);
                const gap = activeSeries.length > 1 ? 3 : 0;
                const barW = Math.max(5, (groupW - gap * (activeSeries.length - 1)) / activeSeries.length);
                const groupLeft = padLeft + slotW * idx + (slotW - groupW) / 2;
                const isGroupHovered = hoverIdx === idx;
                const dimOthers = hoverIdx !== null && !isGroupHovered;

                return (
                  <g key={idx}>
                    {activeSeries.map((s, si) => {
                      const val = Number(s.values[idx] || 0);
                      const barH = val > 0 ? Math.max(3, (val / yMax) * plotH) : 0;
                      const bx = groupLeft + si * (barW + gap);
                      const by = baselineY - barH;
                      const radius = Math.min(7, barW / 2, barH);
                      return (
                        <g key={s.key} style={{ opacity: dimOthers ? 0.48 : 1, transition: "opacity 0.18s ease" }}>
                          {barH > 0 && (
                            <>
                              <path
                                d={`M ${bx} ${baselineY} L ${bx} ${by + radius} Q ${bx} ${by} ${bx + radius} ${by} L ${bx + barW - radius} ${by} Q ${bx + barW} ${by} ${bx + barW} ${by + radius} L ${bx + barW} ${baselineY} Z`}
                                fill={`url(#grad-${uid}-${si})`}
                                filter={isGroupHovered ? `url(#bar-glow-${uid})` : undefined}
                              />
                              {/* Specular crisp top rim */}
                              <rect
                                x={bx + 1.5}
                                y={by + 1}
                                width={Math.max(0, barW - 3)}
                                height={Math.min(2.2, barH)}
                                rx={1.1}
                                fill="#ffffff"
                                opacity={0.35}
                              />
                            </>
                          )}
                          {activeSeries.length === 1 && nPoints <= 14 && val > 0 && (
                            <text
                              x={bx + barW / 2}
                              y={Math.max(padTop - 5, by - 6)}
                              textAnchor="middle"
                              className={"crm-an-bar-val" + (isGroupHovered ? " active" : "")}
                            >
                              {formatMetricValue(val, { isCurrency: s.isCurrency ?? isCurrency, compact: true })}
                            </text>
                          )}
                        </g>
                      );
                    })}
                  </g>
                );
              })}
            </g>
          )}

          {/* LINE MODE */}
          {chartKind === "line" && nPoints > 0 && (
            <g>
              {activeSeries.map((s, si) => {
                const pts = labels.map((_, idx) => ({
                  x: xForIndex(idx),
                  y: yForValue(Number(s.values[idx] || 0)),
                }));
                const lineD = buildMonotonePath(pts, baselineY);
                const areaD = buildAreaPath(pts, baselineY);
                return (
                  <g key={s.key}>
                    <path d={areaD} fill={`url(#grad-${uid}-${si})`} />
                    <path
                      d={lineD}
                      fill="none"
                      stroke={s.color}
                      strokeWidth={2.6}
                      strokeLinecap="round"
                      strokeLinejoin="round"
                    />
                    {pts.map((pt, idx) => {
                      const val = Number(s.values[idx] || 0);
                      const isActive = hoverIdx === idx;
                      const showStaticDot = nPoints <= 14 && (val > 0 || nPoints <= 6);
                      if (!isActive && !showStaticDot) return null;
                      return (
                        <g key={idx}>
                          {isActive && (
                            <circle cx={pt.x} cy={pt.y} r={9} fill={s.color} opacity={0.18} />
                          )}
                          <circle
                            cx={pt.x}
                            cy={pt.y}
                            r={isActive ? 4.8 : 3.1}
                            fill="#ffffff"
                            stroke={s.color}
                            strokeWidth={isActive ? 2.6 : 2}
                          />
                        </g>
                      );
                    })}
                  </g>
                );
              })}
            </g>
          )}

          {/* X-axis tick labels */}
          {labels.map((lbl, idx) => {
            const show = idx === 0 || idx === nPoints - 1 || idx % tickStep === 0;
            if (!show) return null;
            const isActive = hoverIdx === idx;
            return (
              <text
                key={idx}
                x={xForIndex(idx)}
                y={vh - 12}
                textAnchor="middle"
                className={"crm-an-axis-text" + (isActive ? " active" : "")}
              >
                {lbl.length > 8 ? lbl.slice(0, 7) + "…" : lbl}
              </text>
            );
          })}

          {/* Invisible full-height interactive hit targets */}
          {labels.map((_, idx) => {
            const hitX = chartKind === "bar"
              ? padLeft + slotW * idx
              : Math.max(padLeft, xForIndex(idx) - (plotW / Math.max(1, nPoints - 1)) / 2);
            const hitW = chartKind === "bar"
              ? slotW
              : plotW / Math.max(1, nPoints - 1);
            return (
              <rect
                key={`hit-${idx}`}
                x={hitX}
                y={padTop - 8}
                width={Math.max(12, hitW)}
                height={plotH + 34}
                fill="transparent"
                style={{ cursor: "crosshair" }}
                onMouseEnter={() => setHoverIdx(idx)}
                onClick={() => setHoverIdx(hoverIdx === idx ? null : idx)}
              />
            );
          })}
        </svg>

        {!hasAnyData && (
          <div className="crm-an-zero-overlay">
            <span>{emptyText}</span>
          </div>
        )}

        <AnimatePresence>
          {hoverIdx !== null && nPoints > 0 && (
            <motion.div
              key="tooltip"
              initial={{ opacity: 0, y: 4, scale: 0.97 }}
              animate={{ opacity: 1, y: 0, scale: 1 }}
              exit={{ opacity: 0, y: 2, scale: 0.97 }}
              transition={{ duration: 0.14 }}
              className={"crm-an-tooltip" + (tooltipAlignRight ? " align-right" : "")}
              style={{ left: `${tooltipPctX}%` }}
            >
              <div className="crm-an-tooltip-title">{hoveredLabel}</div>
              <div className="crm-an-tooltip-rows">
                {activeSeries.map((s) => {
                  const val = Number(s.values[hoverIdx] || 0);
                  return (
                    <div key={s.key} className="crm-an-tooltip-row">
                      <span>
                        <i style={{ background: s.color }} />
                        {s.label}
                      </span>
                      <strong>
                        {formatMetricValue(val, {
                          isCurrency: s.isCurrency ?? isCurrency,
                          unit: s.unit ?? unit,
                        })}
                      </strong>
                    </div>
                  );
                })}
              </div>
            </motion.div>
          )}
        </AnimatePresence>
      </div>
    </motion.div>
  );
}
