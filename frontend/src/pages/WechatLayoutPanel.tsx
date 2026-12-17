import { useEffect, useMemo, useState } from "react";
import { Check, Copy, Link2, Palette, RefreshCw, Sparkles } from "lucide-react";
import { api, post, type Row } from "../api";
import { Field, getError } from "../components/ui";
import CartoonLoading from "../components/CartoonLoading";
import type { Ctx } from "../context";

type MofangTheme = {
  id: string;
  name: string;
  category: string;
  group?: string;
  featured?: boolean;
  industries: string[];
  description: string;
  palette: Record<string, string>;
};

type FormatStats = {
  spaces_added: number;
  punct_normalized: number;
  quotes_converted: number;
  bold_fixed: number;
};

const THEME_GROUPS = ["全部", "精选推荐", "雅致系列", "简约系列", "聚焦系列", "醒目系列", "科技极简", "品牌与创意"] as const;

const BRAND_PRIMARY_OPTIONS: ReadonlyArray<{ hex: string; label: string }> = [
  { hex: "", label: "跟随当前主题主色（默认）" },
  { hex: "#B68944", label: "古铜金（#B68944 · 金融 / 保险）" },
  { hex: "#1F4F8A", label: "深海蓝（#1F4F8A · 商务专业）" },
  { hex: "#B8623A", label: "月鹿橘棕（#B8623A · 专栏暖调）" },
  { hex: "#8B1E22", label: "国风朱砂（#8B1E22 · 文化品牌）" },
  { hex: "#07C160", label: "微信生态绿（#07C160 · 清爽通用）" },
  { hex: "#0071E3", label: "苹果科技蓝（#0071E3 · 科技极简）" },
  { hex: "#D71A1B", label: "少数派红（#D71A1B · 测评避坑）" },
  { hex: "#1A7A5A", label: "薄荷健康绿（#1A7A5A · 医疗健康）" },
  { hex: "#6F4E37", label: "暖棕咖啡（#6F4E37 · 案例叙事）" },
  { hex: "#002FA7", label: "克莱因蓝（#002FA7 · 醒目数据）" },
  { hex: "#D97724", label: "活力暖阳橙（#D97724 · 干货清单）" },
  { hex: "#6B4C9A", label: "薰衣草紫（#6B4C9A · 温柔美学）" },
  { hex: "#2C2C2C", label: "炭灰极简（#2C2C2C · 极简黑白）" },
];

type SkeletonItem = {
  index: number;
  type: string;
  label: string;
  preview: string;
};

type Feasibility = {
  similarity_pct: number;
  level: "green" | "yellow" | "red";
  component_types: number;
  component_total: number;
  svg_count: number;
  major_colors: number;
  risks: string[];
  recommendation: string;
};

function buildPreviewDoc(title: string, innerHtml: string): string {
  const safeTitle = title
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
  const baseOrigin = typeof window !== "undefined" && window.location?.origin ? `${window.location.origin}/` : "/";
  const safeBase = baseOrigin.replace(/"/g, "&quot;");
  return `<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<base href="${safeBase}" />
<style>
  body { margin: 0; padding: 14px 12px 24px; background: #f3f4f6; font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Helvetica Neue", sans-serif; }
  .wx-header { max-width: 780px; margin: 0 auto 12px; padding: 0 4px; }
  .wx-title { font-size: 20px; font-weight: 700; color: #111827; line-height: 1.4; margin: 0 0 6px; }
  .wx-meta { font-size: 12px; color: #6b7280; }
</style>
</head>
<body>
  <div class="wx-header">
    <h1 class="wx-title">${safeTitle || "公众号文章预览"}</h1>
    <div class="wx-meta">微信公众号移动端排版预览</div>
  </div>
  ${innerHtml}
</body>
</html>`;
}

export default function WechatLayoutPanel({
  draft,
  run,
  onSaved,
}: {
  draft: Row;
  run: Ctx["run"];
  onSaved?: () => void;
}) {
  const savedCfg = (draft.wechat_layout && typeof draft.wechat_layout === "object" ? draft.wechat_layout : {}) as Row;
  const [themes, setThemes] = useState<MofangTheme[]>([]);
  const [themeId, setThemeId] = useState<string>(String(savedCfg.theme_id || "elegant-gold"));
  const [themeGroup, setThemeGroup] = useState<string>("全部");
  const [baoyuCjkFormat, setBaoyuCjkFormat] = useState<boolean>(
    savedCfg.baoyu_cjk_format !== undefined ? Boolean(savedCfg.baoyu_cjk_format) : true,
  );
  const [formatStats, setFormatStats] = useState<FormatStats | null>(null);
  const [customPrimary, setCustomPrimary] = useState<string>(String(savedCfg.custom_primary || ""));
  const [customPalette, setCustomPalette] = useState<Record<string, string> | null>(
    savedCfg.custom_palette && typeof savedCfg.custom_palette === "object" ? savedCfg.custom_palette : null,
  );
  const [skeleton, setSkeleton] = useState<SkeletonItem[]>(Array.isArray(savedCfg.skeleton) ? savedCfg.skeleton : []);
  const [refUrl, setRefUrl] = useState<string>(String(savedCfg.reference_url || ""));
  const [refHtml, setRefHtml] = useState<string>("");
  const [refTitle, setRefTitle] = useState<string>(String(savedCfg.reference_title || ""));
  const [feasibility, setFeasibility] = useState<Feasibility | null>(null);
  const [extractedPalette, setExtractedPalette] = useState<Record<string, string> | null>(null);
  const [showRefTools, setShowRefTools] = useState<boolean>(Boolean(savedCfg.skeleton?.length));

  const [previewHtml, setPreviewHtml] = useState<string>("");
  const [componentsUsed, setComponentsUsed] = useState<string[]>([]);
  const [activePalette, setActivePalette] = useState<Record<string, string>>({});
  const [loadingInit, setLoadingInit] = useState<boolean>(true);
  const [rendering, setRendering] = useState<boolean>(false);
  const [analyzing, setAnalyzing] = useState<boolean>(false);
  const [saving, setSaving] = useState<boolean>(false);
  const [error, setError] = useState<string>("");
  const [notice, setNotice] = useState<string>("");

  const renderPreview = async (overrides?: {
    theme_id?: string;
    custom_primary?: string | null;
    custom_palette?: Record<string, string> | null;
    skeleton?: SkeletonItem[];
    baoyu_cjk_format?: boolean;
    save_to_draft?: boolean;
  }) => {
    const nextTheme = overrides?.theme_id ?? themeId;
    const nextPrimary = overrides?.custom_primary !== undefined ? overrides.custom_primary : customPrimary;
    const nextPalette = overrides?.custom_palette !== undefined ? overrides.custom_palette : customPalette;
    const nextSkeleton = overrides?.skeleton ?? skeleton;
    const nextCjkFormat = overrides?.baoyu_cjk_format !== undefined ? overrides.baoyu_cjk_format : baoyuCjkFormat;
    const isSave = Boolean(overrides?.save_to_draft);
    if (isSave) setSaving(true);
    else setRendering(true);
    setError("");
    try {
      const res = await post("/wechat/layout/preview", {
        draft_id: draft.id,
        theme_id: nextTheme,
        custom_primary: nextPrimary || null,
        custom_palette: nextPalette || null,
        skeleton: nextSkeleton,
        baoyu_cjk_format: nextCjkFormat,
        reference_title: refTitle,
        reference_url: refUrl,
        save_to_draft: isSave,
      });
      setPreviewHtml(String(res.html || ""));
      setComponentsUsed(Array.isArray(res.component_labels) ? res.component_labels : []);
      if (res.format_stats && typeof res.format_stats === "object") setFormatStats(res.format_stats as FormatStats);
      if (res.palette && typeof res.palette === "object") setActivePalette(res.palette);
      if (isSave) {
        setNotice(`已保存「${res.theme_name || nextTheme}」排版方案，推送微信公众号草稿箱或正式发表时将自动套用。`);
        onSaved?.();
      }
    } catch (err) {
      setError(getError(err));
    } finally {
      setRendering(false);
      setSaving(false);
    }
  };

  useEffect(() => {
    let active = true;
    setLoadingInit(true);
    setError("");
    const initCjk = savedCfg.baoyu_cjk_format !== undefined ? Boolean(savedCfg.baoyu_cjk_format) : true;
    Promise.all([
      api<{ themes: MofangTheme[]; default_theme_id?: string }>("/wechat/layout/themes"),
      post("/wechat/layout/preview", {
        draft_id: draft.id,
        theme_id: String(savedCfg.theme_id || "elegant-gold"),
        custom_primary: savedCfg.custom_primary || null,
        custom_palette: savedCfg.custom_palette || null,
        skeleton: Array.isArray(savedCfg.skeleton) ? savedCfg.skeleton : [],
        baoyu_cjk_format: initCjk,
      }),
    ])
      .then(([themeRes, prevRes]) => {
        if (!active) return;
        const loadedThemes = themeRes.themes || [];
        setThemes(loadedThemes);
        setPreviewHtml(String(prevRes.html || ""));
        setComponentsUsed(Array.isArray(prevRes.component_labels) ? prevRes.component_labels : []);
        if (prevRes.format_stats && typeof prevRes.format_stats === "object") {
          setFormatStats(prevRes.format_stats as FormatStats);
        }
        if (prevRes.palette && typeof prevRes.palette === "object") setActivePalette(prevRes.palette);
        if (prevRes.theme_id) {
          const tid = String(prevRes.theme_id);
          setThemeId(tid);
          const matched = loadedThemes.find((item) => item.id === tid);
          if (matched && !matched.featured && matched.group) {
            setThemeGroup(matched.group);
          }
        }
      })
      .catch((err) => {
        if (active) setError(getError(err));
      })
      .finally(() => {
        if (active) setLoadingInit(false);
      });
    return () => {
      active = false;
    };
  }, [draft.id, draft.version]);

  async function selectTheme(id: string) {
    setThemeId(id);
    setCustomPrimary("");
    setCustomPalette(null);
    setNotice("");
    await renderPreview({ theme_id: id, custom_primary: null, custom_palette: null });
  }

  async function selectBrandColor(hex: string) {
    const clean = hex.trim().toUpperCase();
    if (!clean) {
      await selectTheme(themeId);
      return;
    }
    setCustomPrimary(clean);
    setError("");
    try {
      const res = await post("/wechat/layout/derive-palette", { primary: clean });
      setCustomPalette(res.palette);
      setNotice(`已按品牌主色 ${clean} 自动推导完整 10 项微信安全色板`);
      await renderPreview({ custom_primary: clean, custom_palette: res.palette });
    } catch (err) {
      setError(getError(err));
    }
  }

  async function analyzeReference() {
    if (!refUrl.trim() && !refHtml.trim()) {
      setError("请输入对标公众号文章 URL 或粘贴网页 HTML 源码");
      return;
    }
    setAnalyzing(true);
    setError("");
    setNotice("");
    try {
      const res = await post("/wechat/layout/analyze", {
        url: refUrl.trim(),
        html: refHtml.trim(),
      });
      const skel: SkeletonItem[] = Array.isArray(res.skeleton) ? res.skeleton : [];
      setFeasibility(res.feasibility || null);
      setExtractedPalette(res.extracted_palette || null);
      setRefTitle(String(res.title || ""));
      if (res.notice && !skel.length) {
        setError(String(res.notice));
      } else if (skel.length) {
        setSkeleton(skel);
        setNotice(`已识别 ${skel.length} 个排版骨架节点${res.title ? `（${res.title}）` : ""}，并自动按参考节奏预览。`);
        await renderPreview({ skeleton: skel });
      }
    } catch (err) {
      setError(getError(err));
    } finally {
      setAnalyzing(false);
    }
  }

  async function applyExtractedPalette() {
    if (!extractedPalette) return;
    setCustomPalette(extractedPalette);
    setCustomPrimary(extractedPalette.primary || "");
    setNotice("已套用参考文章提取的配色方案");
    await renderPreview({ custom_primary: extractedPalette.primary || null, custom_palette: extractedPalette });
  }

  async function clearSkeleton() {
    setSkeleton([]);
    setFeasibility(null);
    setNotice("已恢复 18 组件智能自动排版模式");
    await renderPreview({ skeleton: [] });
  }

  async function copyRichWechatHtml() {
    if (!previewHtml) return;
    try {
      if (typeof ClipboardItem !== "undefined" && navigator.clipboard?.write) {
        await navigator.clipboard.write([
          new ClipboardItem({
            "text/html": new Blob([previewHtml], { type: "text/html" }),
            "text/plain": new Blob([previewHtml], { type: "text/plain" }),
          }),
        ]);
      } else {
        await navigator.clipboard.writeText(previewHtml);
      }
      setNotice("已复制微信兼容富文本，可直接粘贴到公众号后台编辑器");
    } catch {
      setError("浏览器拒绝访问剪贴板，请改用「复制 HTML 源码」");
    }
  }

  async function copyRawHtml() {
    if (!previewHtml) return;
    try {
      await navigator.clipboard.writeText(previewHtml);
      setNotice("已复制微信纯内联 HTML 源码");
    } catch {
      setError("复制失败，请检查浏览器剪贴板权限");
    }
  }

  const hasFeatured = useMemo(() => themes.some((t) => Boolean(t.featured)), [themes]);
  const visibleThemes = useMemo(() => {
    return themes.filter((t) => {
      if (themeGroup === "全部") return true;
      if (themeGroup === "精选推荐") return hasFeatured ? Boolean(t.featured) : true;
      return t.group === themeGroup;
    });
  }, [themes, themeGroup, hasFeatured]);

  const groupedAllThemes = useMemo(() => {
    const order = ["雅致系列", "简约系列", "聚焦系列", "醒目系列", "科技极简", "品牌与创意"];
    const buckets = new Map<string, MofangTheme[]>();
    for (const grp of order) buckets.set(grp, []);
    for (const t of themes) {
      const grp = t.group && buckets.has(t.group) ? t.group : "品牌与创意";
      buckets.get(grp)!.push(t);
    }
    return Array.from(buckets.entries()).filter(([, list]) => list.length > 0);
  }, [themes]);

  const selectedThemeObj = useMemo(
    () => themes.find((t) => t.id === themeId) || visibleThemes[0] || themes[0] || null,
    [themes, visibleThemes, themeId],
  );

  async function selectThemeGroup(nextGroup: string) {
    setThemeGroup(nextGroup);
    const nextList = themes.filter((t) => {
      if (nextGroup === "全部") return true;
      if (nextGroup === "精选推荐") return hasFeatured ? Boolean(t.featured) : true;
      return t.group === nextGroup;
    });
    if (nextList.length && !nextList.some((t) => t.id === themeId)) {
      await selectTheme(nextList[0].id);
    }
  }

  async function toggleBaoyuCjkFormat(checked: boolean) {
    setBaoyuCjkFormat(checked);
    setNotice("");
    await renderPreview({ baoyu_cjk_format: checked });
  }

  if (loadingInit) {
    return <CartoonLoading compact text="正在加载公众号魔方排版主题与预览…" />;
  }

  const totalFormatFixes = formatStats
    ? formatStats.spaces_added + formatStats.punct_normalized + formatStats.quotes_converted + formatStats.bold_fixed
    : 0;

  const levelBadge =
    feasibility?.level === "green"
      ? { cls: "good", text: `绿灯推荐 · 预估还原度 ${feasibility.similarity_pct}%` }
      : feasibility?.level === "yellow"
        ? { cls: "warn", text: `黄灯降级 · 预估还原度 ${feasibility.similarity_pct}%` }
        : feasibility
          ? { cls: "bad", text: `红灯警示 · 预估还原度 ${feasibility.similarity_pct}%` }
          : null;

  return (
    <div className="mofang-panel">
      <div className="mofang-header">
        <div>
          <strong>文章魔方排版（魔方 × 宝玉融合 · {themes.length || 50} 套主题 / 20 组件）</strong>
          <small className="muted" style={{ display: "block", marginTop: 2 }}>
            融合宝玉中文预清洗与魔方全量主题，自动识别导语、编号章节、多维度对比表、有序卡片与条款脚注，推送微信草稿箱时直接生效。
          </small>
        </div>
        <button
          type="button"
          className="text-button"
          onClick={() => setShowRefTools((v) => !v)}
        >
          <Link2 size={14} />
          {showRefTools ? "收起对标骨架模仿" : "模仿对标文章骨架"}
        </button>
      </div>

      <div className="mofang-cjk-bar">
        <label className="mofang-cjk-toggle">
          <input
            type="checkbox"
            checked={baoyuCjkFormat}
            disabled={rendering}
            onChange={(e) => void toggleBaoyuCjkFormat(e.target.checked)}
          />
          <span>启用中文精排预清洗（中英数字自动空格 · 全角标点与引号 · 粗体边界修复）</span>
        </label>
        {baoyuCjkFormat && formatStats && (
          <span className="mofang-cjk-stats" data-testid="mofang-cjk-stats">
            {totalFormatFixes > 0
              ? `本次自动规范：空格 +${formatStats.spaces_added} · 标点 +${formatStats.punct_normalized}${formatStats.quotes_converted ? ` · 引号 +${formatStats.quotes_converted}` : ""}${formatStats.bold_fixed ? ` · 粗体 +${formatStats.bold_fixed}` : ""}`
              : "正文排版格式已规范"}
          </span>
        )}
      </div>

      {error && <div className="mofang-alert is-error">{error}</div>}
      {notice && <div className="mofang-alert is-ok">{notice}</div>}

      <div className="mofang-select-grid">
        <Field label="风格分类">
          <select
            aria-label="选择魔方排版风格分类"
            disabled={rendering}
            value={themeGroup}
            onChange={(e) => void selectThemeGroup(e.target.value)}
          >
            {THEME_GROUPS.map((grp) => {
              const count = grp === "全部"
                ? themes.length
                : grp === "精选推荐"
                  ? themes.filter((t) => t.featured).length
                  : themes.filter((t) => t.group === grp).length;
              if (grp !== "全部" && count === 0) return null;
              return (
                <option key={grp} value={grp}>
                  {grp}（{count}）
                </option>
              );
            })}
          </select>
        </Field>
        <Field label="排版主题">
          <select
            aria-label="选择魔方排版主题"
            disabled={rendering}
            value={themeId}
            onChange={(e) => void selectTheme(e.target.value)}
          >
            {themeGroup === "全部" && groupedAllThemes.length > 1
              ? groupedAllThemes.map(([grp, list]) => (
                  <optgroup key={grp} label={`${grp}（${list.length}）`}>
                    {list.map((t) => (
                      <option key={t.id} value={t.id}>
                        {t.name} · {t.category}
                      </option>
                    ))}
                  </optgroup>
                ))
              : visibleThemes.map((t) => (
                  <option key={t.id} value={t.id}>
                    {t.name} · {t.category}
                  </option>
                ))}
          </select>
        </Field>
      </div>

      {selectedThemeObj && (
        <div className="mofang-selected-theme-bar">
          <div className="mofang-theme-swatches" aria-hidden="true">
            <span style={{ background: (customPalette || selectedThemeObj.palette).primary }} />
            <span style={{ background: (customPalette || selectedThemeObj.palette).accent }} />
            <span style={{ background: (customPalette || selectedThemeObj.palette).card_bg, border: "1px solid #e2e8f0" }} />
            <span style={{ background: (customPalette || selectedThemeObj.palette).quote_bg }} />
          </div>
          <small className="muted">
            <strong>{selectedThemeObj.name}</strong>（{selectedThemeObj.category}）
            {selectedThemeObj.description ? ` · ${selectedThemeObj.description}` : ""}
          </small>
        </div>
      )}

      <div className="mofang-brand-row">
        <label className="mofang-brand-label" htmlFor="mofang-brand-select">
          <Palette size={14} />
          <span>品牌主色</span>
        </label>
        <span
          className="mofang-brand-swatch"
          style={{ background: customPrimary || activePalette.primary || "#B68944" }}
          aria-hidden="true"
        />
        <select
          id="mofang-brand-select"
          aria-label="选择品牌主色"
          className="mofang-brand-select"
          disabled={rendering}
          value={customPrimary ? customPrimary.toUpperCase() : ""}
          onChange={(e) => void selectBrandColor(e.target.value)}
        >
          {BRAND_PRIMARY_OPTIONS.map((opt) => (
            <option key={opt.hex || "default"} value={opt.hex}>
              {opt.label}
            </option>
          ))}
          {customPrimary && !BRAND_PRIMARY_OPTIONS.some((o) => o.hex === customPrimary.toUpperCase()) && (
            <option value={customPrimary.toUpperCase()}>已套用色值（{customPrimary.toUpperCase()}）</option>
          )}
        </select>
        {customPalette && (
          <button type="button" className="text-button" onClick={() => void selectTheme(themeId)}>
            恢复预设主题
          </button>
        )}
      </div>

      {showRefTools && (
        <div className="mofang-ref-box">
          <div className="mofang-ref-head">
            <strong>对标公众号文章骨架模仿 &amp; 四维可行性自评</strong>
            {skeleton.length > 0 && (
              <button type="button" className="text-button" onClick={() => void clearSkeleton()}>
                清除参考骨架
              </button>
            )}
          </div>
          <Field label="参考公众号文章链接（选填，若遇微信验证请直接粘贴下方源码）">
            <input
              value={refUrl}
              onChange={(e) => setRefUrl(e.target.value)}
              placeholder="https://mp.weixin.qq.com/s/..."
            />
          </Field>
          <Field label="或直接粘贴网页 HTML / 编辑器源码（选填）">
            <textarea
              rows={3}
              value={refHtml}
              onChange={(e) => setRefHtml(e.target.value)}
              placeholder="浏览器右键查看源码或从排版编辑器复制 HTML 粘贴到此处，可绕过微信网页验证"
            />
          </Field>
          <div className="button-row">
            <button type="button" disabled={analyzing} onClick={() => void analyzeReference()}>
              <Sparkles size={14} />
              {analyzing ? "正在抽取骨架…" : "抽取骨架与可行性评估"}
            </button>
            {extractedPalette && (
              <button type="button" className="text-button" onClick={() => void applyExtractedPalette()}>
                <Palette size={14} />
                套用参考文章配色（{extractedPalette.primary}）
              </button>
            )}
          </div>

          {feasibility && levelBadge && (
            <div className={`mofang-feasibility is-${feasibility.level}`} data-testid="mofang-feasibility">
              <div className="mofang-feasibility-top">
                <span className={`badge ${levelBadge.cls}`}>{levelBadge.text}</span>
                <span className="muted">
                  组件 {feasibility.component_total} 个 · {feasibility.component_types} 类 · SVG {feasibility.svg_count} 处 · 主色 {feasibility.major_colors} 种
                </span>
              </div>
              <p style={{ margin: "6px 0 0", fontSize: 13 }}>{feasibility.recommendation}</p>
              {feasibility.risks.length > 0 && (
                <ul className="mofang-risk-list">
                  {feasibility.risks.map((r, i) => (
                    <li key={i}>{r}</li>
                  ))}
                </ul>
              )}
            </div>
          )}

          {skeleton.length > 0 && (
            <div className="mofang-skeleton-chips">
              <span className="muted">当前套用骨架（{skeleton.length} 块）：</span>
              {skeleton.slice(0, 12).map((s) => (
                <span key={s.index} className="mofang-chip" title={s.preview}>
                  {s.index}. {s.label}
                </span>
              ))}
              {skeleton.length > 12 && <span className="muted">…共 {skeleton.length} 块</span>}
            </div>
          )}
        </div>
      )}

      {componentsUsed.length > 0 && (
        <div className="mofang-used-row">
          <span className="muted">本次自动匹配组件：</span>
          {componentsUsed.map((lbl) => (
            <span key={lbl} className="mofang-chip is-used">
              {lbl}
            </span>
          ))}
        </div>
      )}

      <div className="mofang-preview-wrap">
        {rendering ? (
          <CartoonLoading compact text="正在实时生成公众号排版预览…" />
        ) : (
          <iframe
            title="公众号魔方排版预览"
            sandbox="allow-same-origin"
            className="mofang-preview-frame"
            srcDoc={buildPreviewDoc(String(draft.title || ""), previewHtml)}
          />
        )}
      </div>

      <div className="button-row" style={{ marginTop: 10 }}>
        <button
          type="button"
          className="primary"
          disabled={saving || rendering}
          onClick={() => void run(async () => { await renderPreview({ save_to_draft: true }); })}
        >
          <Check size={15} />
          {saving ? "保存中…" : "保存排版方案到稿件"}
        </button>
        <button type="button" disabled={!previewHtml} onClick={() => void copyRichWechatHtml()}>
          <Copy size={14} />
          复制微信富文本
        </button>
        <button type="button" className="text-button" disabled={!previewHtml} onClick={() => void copyRawHtml()}>
          复制 HTML 源码
        </button>
        <button type="button" className="text-button" disabled={rendering} onClick={() => void renderPreview()}>
          <RefreshCw size={14} />
          刷新预览
        </button>
      </div>
    </div>
  );
}
