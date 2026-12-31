import { useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  Check,
  CheckCircle2,
  Copy,
  Download,
  Image as ImageIcon,
  Layers,
  Link2,
  Palette,
  RefreshCw,
  Save,
  Sparkles,
  Trash2,
  Wand2,
} from "lucide-react";
import { api, post, type Row } from "../api";
import AdaptiveSelect from "../components/AdaptiveSelect";
import CartoonLoading from "../components/CartoonLoading";
import { Field, getError } from "../components/ui";
import type { Ctx } from "../context";

type MofangTheme = {
  id: string;
  name: string;
  group: string;
  description: string;
  custom?: boolean;
  palette: Record<string, string>;
};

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
  coarse_recognition?: boolean;
  dimensions: {
    variety: number;
    consistency: number;
    svg_safety: number;
    color_discipline: number;
  };
  risks: string[];
  recommendation: string;
};

type ComponentCatalogItem = {
  type: string;
  num: number;
  label: string;
};

type PaletteMode = "theme" | "source" | "image" | "brand" | "desc";

const PALETTE_LABELS: Array<{ key: string; label: string }> = [
  { key: "primary", label: "主色 primary" },
  { key: "accent", label: "辅色 accent" },
  { key: "bg_main", label: "正文背景 bg_main" },
  { key: "bg_outer", label: "外框色 bg_outer" },
  { key: "text_main", label: "正文字 text_main" },
  { key: "text_dark_bg", label: "深底文字 text_dark_bg" },
  { key: "card_bg", label: "卡片底 card_bg" },
  { key: "quote_bg", label: "深色引言 quote_bg" },
  { key: "highlight_bg", label: "高亮底 highlight_bg" },
  { key: "divider", label: "分割线 divider" },
];

export default function MofangWechatPanel({
  draft,
  run,
  onSaved,
}: {
  draft: Row;
  run: Ctx["run"];
  onSaved: () => void;
}) {
  const [loading, setLoading] = useState(true);
  const [themes, setThemes] = useState<MofangTheme[]>([]);
  const [catalog, setCatalog] = useState<ComponentCatalogItem[]>([]);
  const [recDomain, setRecDomain] = useState("");
  const [recs, setRecs] = useState<Array<{ id: string; name: string; reason: string; palette: Record<string, string> }>>([]);

  // Step state: 1=Skeleton, 2=Palette, 3=Generate & Edit
  const [step, setStep] = useState<1 | 2 | 3>(1);

  // Step 1: Skeleton extraction & 4-dim feasibility
  const [refUrl, setRefUrl] = useState("");
  const [refHtml, setRefHtml] = useState("");
  const [refTitle, setRefTitle] = useState("");
  const [refBodyHtml, setRefBodyHtml] = useState("");
  const [analyzing, setAnalyzing] = useState(false);
  const [skeleton, setSkeleton] = useState<SkeletonItem[]>([]);
  const [feasibility, setFeasibility] = useState<Feasibility | null>(null);
  const [sourcePalette, setSourcePalette] = useState<Record<string, string> | null>(null);
  const [redConfirmed, setRedConfirmed] = useState(false);

  // Step 2: 5 Palette Modes
  const [paletteMode, setPaletteMode] = useState<PaletteMode>("theme");
  const [themeId, setThemeId] = useState("yuelu-zaowu");
  const [palette, setPalette] = useState<Record<string, string>>({});
  const [brandPrimary, setBrandPrimary] = useState("#b8623a");
  const [brandText, setBrandText] = useState("#3e3830");
  const [brandBg, setBrandBg] = useState("#f4efe6");
  const [imgSwatches, setImgSwatches] = useState<string[]>([]);
  const [styleDesc, setStyleDesc] = useState("");
  const [descCandidates, setDescCandidates] = useState<Array<{ name: string; reason: string; palette: Record<string, string> }>>([]);
  const [paletteBusy, setPaletteBusy] = useState(false);
  const [saveThemeName, setSaveThemeName] = useState("");
  const [showPaletteTune, setShowPaletteTune] = useState(false);
  const imgInputRef = useRef<HTMLInputElement>(null);

  // Step 3: Generation, Preview & Local Edit
  const [strategy, setStrategy] = useState<"template" | "replicate">("template");
  const [generating, setGenerating] = useState(false);
  const [saving, setSaving] = useState(false);
  const [renderedHtml, setRenderedHtml] = useState("");
  const [renderedBlocks, setRenderedBlocks] = useState<Array<{ index: number; type: string; label: string; preview: string }>>([]);
  const [editBlockIdx, setEditBlockIdx] = useState<string>("");
  const [editKeyword, setEditKeyword] = useState("");
  const [editInstruction, setEditInstruction] = useState("");
  const [editing, setEditing] = useState(false);

  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError("");
    Promise.all([
      api<Row>(`/mofang/themes?draft_id=${encodeURIComponent(String(draft.id))}`),
      api<Row>(`/mofang/drafts/${encodeURIComponent(String(draft.id))}`),
    ])
      .then(([themeRes, draftRes]) => {
        if (!active) return;
        const loadedThemes: MofangTheme[] = themeRes.themes || [];
        setThemes(loadedThemes);
        setCatalog(themeRes.component_catalog || []);
        const rec = themeRes.recommendation || draftRes.recommendation || {};
        setRecDomain(String(rec.domain || ""));
        setRecs(Array.isArray(rec.recommendations) ? rec.recommendations : []);

        const saved = draftRes.saved_layout;
        if (saved && saved.engine === "mofang_full") {
          setThemeId(String(saved.theme_id || themeRes.default_theme_id || "yuelu-zaowu"));
          if (saved.palette) setPalette(saved.palette);
          if (saved.palette_mode) setPaletteMode(saved.palette_mode as PaletteMode);
          if (Array.isArray(saved.skeleton)) setSkeleton(saved.skeleton);
          if (saved.reference_url) setRefUrl(String(saved.reference_url));
          if (saved.reference_title) setRefTitle(String(saved.reference_title));
          if (saved.strategy === "replicate" || saved.strategy === "template") setStrategy(saved.strategy);
          if (saved.html) {
            setRenderedHtml(String(saved.html));
            setRenderedBlocks(Array.isArray(saved.blocks) ? saved.blocks : []);
            setStep(3);
          }
        } else {
          const recFirst = Array.isArray(rec.recommendations) && rec.recommendations[0];
          const initTheme =
            loadedThemes.find((t) => t.id === (recFirst?.id || themeRes.default_theme_id)) || loadedThemes[0];
          if (initTheme) {
            setThemeId(initTheme.id);
            setPalette(initTheme.palette);
            setBrandPrimary(initTheme.palette.primary || "#b8623a");
          }
        }
      })
      .catch((err) => {
        if (active) setError(getError(err));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [draft.id]);

  const themeOptions = useMemo(
    () =>
      themes.map((t) => ({
        value: t.id,
        label: t.custom ? `★ ${t.name}` : t.name,
        group: t.group,
      })),
    [themes],
  );

  const componentOptions = useMemo(
    () => catalog.filter((c) => c.type !== "image_chart").map((c) => ({ value: c.type, label: c.label })),
    [catalog],
  );

  async function extractSkeleton() {
    if (!refUrl.trim() && !refHtml.trim()) {
      setError("请先粘贴参考公众号文章 URL，或在下方粘贴网页 HTML 源码。");
      return;
    }
    setAnalyzing(true);
    setError("");
    setNotice("");
    setRedConfirmed(false);
    try {
      const res = await post("/mofang/skeleton", {
        url: refUrl.trim(),
        html: refHtml.trim(),
      });
      setRefTitle(String(res.title || ""));
      setRefBodyHtml(String(res.reference_body_html || ""));
      setSkeleton(Array.isArray(res.skeleton) ? res.skeleton : []);
      setFeasibility(res.feasibility || null);
      if (res.extracted_palette) setSourcePalette(res.extracted_palette);
      if (res.notice) setNotice(String(res.notice));
      else if (res.ok) setNotice(`已抽出 ${res.skeleton?.length || 0} 个结构组件，请核对四维自评并确认骨架。`);
    } catch (err) {
      setError(getError(err));
    } finally {
      setAnalyzing(false);
    }
  }

  function updateSkeletonItemType(idx: number, nextType: string) {
    const label = catalog.find((c) => c.type === nextType)?.label || nextType;
    setSkeleton((prev) => prev.map((it, i) => (i === idx ? { ...it, type: nextType, label } : it)));
  }

  function moveSkeletonItem(idx: number, delta: -1 | 1) {
    setSkeleton((prev) => {
      const target = idx + delta;
      if (target < 0 || target >= prev.length) return prev;
      const copy = [...prev];
      const [item] = copy.splice(idx, 1);
      copy.splice(target, 0, item);
      return copy.map((x, i) => ({ ...x, index: i + 1 }));
    });
  }

  function removeSkeletonItem(idx: number) {
    setSkeleton((prev) => prev.filter((_, i) => i !== idx).map((x, i) => ({ ...x, index: i + 1 })));
  }

  function selectBuiltinTheme(id: string) {
    setThemeId(id);
    setPaletteMode("theme");
    const found = themes.find((t) => t.id === id);
    if (found) {
      setPalette(found.palette);
      setBrandPrimary(found.palette.primary || "#b8623a");
    }
  }

  async function deriveBrandPalette() {
    if (!brandPrimary.trim()) return;
    setPaletteBusy(true);
    setError("");
    try {
      const res = await post("/mofang/palette/derive", {
        primary: brandPrimary.trim(),
        text_main: brandText.trim(),
        bg_main: brandBg.trim(),
      });
      if (res?.palette) {
        setPalette(res.palette);
        setPaletteMode("brand");
        setNotice("已根据品牌色自动推导完整 10 维色板。");
      }
    } catch (err) {
      setError(getError(err));
    } finally {
      setPaletteBusy(false);
    }
  }

  async function uploadPaletteImage(file: File | null) {
    if (!file) return;
    setPaletteBusy(true);
    setError("");
    try {
      const fd = new FormData();
      fd.append("file", file);
      const res = await fetch("/api/mofang/palette/from-image", {
        method: "POST",
        credentials: "include",
        body: fd,
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data?.detail || "图片抽色失败");
      setPalette(data.palette || {});
      setImgSwatches(Array.isArray(data.swatches) ? data.swatches : []);
      setPaletteMode("image");
      setNotice("已从上传图片提取主色并生成 10 维公众号色板。");
    } catch (err) {
      setError(getError(err));
    } finally {
      setPaletteBusy(false);
    }
  }

  async function generatePaletteFromDescription() {
    if (!styleDesc.trim()) {
      setError("请输入风格描述，例如「性冷淡黑白灰」「温暖杂志棕」");
      return;
    }
    setPaletteBusy(true);
    setError("");
    try {
      const res = await post("/mofang/palette/from-description", { description: styleDesc.trim() });
      const list = Array.isArray(res?.candidates) ? res.candidates : [];
      setDescCandidates(list);
      if (list[0]?.palette) {
        setPalette(list[0].palette);
        setPaletteMode("desc");
        setNotice(`已按「${styleDesc.trim()}」生成 ${list.length} 套候选色板，默认选中第 1 套。`);
      }
    } catch (err) {
      setError(getError(err));
    } finally {
      setPaletteBusy(false);
    }
  }

  async function saveAsCustomTheme() {
    if (!saveThemeName.trim()) {
      setError("请填写要保存的自定义主题名称");
      return;
    }
    setPaletteBusy(true);
    setError("");
    try {
      const res = await post("/mofang/themes", {
        name: saveThemeName.trim(),
        display: saveThemeName.trim(),
        palette,
      });
      if (res?.theme) {
        setThemes((prev) => [res.theme, ...prev.filter((t) => t.id !== res.theme.id)]);
        setThemeId(res.theme.id);
        setSaveThemeName("");
        setNotice(`已保存自定义主题「${res.theme.name}」为 YAML 文件，后续可直接复用。`);
      }
    } catch (err) {
      setError(getError(err));
    } finally {
      setPaletteBusy(false);
    }
  }

  async function runGenerate(opts?: { save?: boolean; overrideStrategy?: "template" | "replicate"; overrideSkeleton?: SkeletonItem[]; overridePalette?: Record<string, string> }) {
    const save = Boolean(opts?.save);
    const effStrategy = opts?.overrideStrategy || strategy;
    if (save) setSaving(true);
    else setGenerating(true);
    setError("");
    setNotice("");
    try {
      const res = await post("/mofang/generate", {
        draft_id: draft.id,
        theme_id: themeId,
        theme_name: themes.find((t) => t.id === themeId)?.name || themeId,
        palette: opts?.overridePalette || palette,
        palette_mode: paletteMode,
        skeleton: opts?.overrideSkeleton !== undefined ? opts.overrideSkeleton : skeleton,
        strategy: effStrategy,
        reference_body_html: effStrategy === "replicate" ? refBodyHtml : "",
        reference_url: refUrl.trim(),
        reference_title: refTitle.trim(),
        html: save && renderedHtml ? renderedHtml : undefined,
        blocks: save && renderedBlocks.length ? renderedBlocks : undefined,
        save_to_draft: save,
      });
      setRenderedHtml(String(res.html || ""));
      setRenderedBlocks(Array.isArray(res.blocks) ? res.blocks : []);
      setStep(3);
      if (save) {
        setNotice("已保存 42-魔方完全体排版到当前公众号稿件，点击右上角「发送到发布任务」即可直推草稿箱。");
        onSaved();
      } else {
        setNotice(
          res.strategy === "replicate"
            ? "已完成高还原度逐组件 AI 复刻，可在下方预览或按段号局部修改。"
            : `已按 42-魔方 18 组件规范生成纯内联微信 HTML（共 ${res.component_count || 0} 个组件）。`,
        );
      }
    } catch (err) {
      setError(getError(err));
    } finally {
      setGenerating(false);
      setSaving(false);
    }
  }

  async function runLocalEdit() {
    if (!editInstruction.trim() || !renderedHtml) return;
    setEditing(true);
    setError("");
    setNotice("");
    try {
      const res = await post("/mofang/edit", {
        html: renderedHtml,
        palette,
        block_index: editBlockIdx ? Number(editBlockIdx) : undefined,
        keyword: editKeyword.trim(),
        instruction: editInstruction.trim(),
      });
      if (res?.html) {
        setRenderedHtml(String(res.html));
        if (Array.isArray(res.blocks)) setRenderedBlocks(res.blocks);
        setEditInstruction("");
        setNotice("局部修订已完成，请查看预览并点击「保存到公众号稿件」。");
      }
    } catch (err) {
      setError(getError(err));
    } finally {
      setEditing(false);
    }
  }

  async function copyWechatHtml() {
    if (!renderedHtml) return;
    try {
      if (navigator.clipboard && typeof ClipboardItem !== "undefined") {
        await navigator.clipboard.write([
          new ClipboardItem({
            "text/html": new Blob([renderedHtml], { type: "text/html" }),
            "text/plain": new Blob([renderedHtml], { type: "text/plain" }),
          }),
        ]);
      } else {
        await navigator.clipboard.writeText(renderedHtml);
      }
      setNotice("已复制富文本 HTML，可直接 Ctrl/Cmd+V 粘贴到微信公众号编辑器。");
    } catch {
      setError("浏览器剪贴板写入受限，请点击「下载 HTML」文件打开复制。");
    }
  }

  function downloadHtmlFile() {
    if (!renderedHtml) return;
    const fullDoc = `<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>${String(draft.title || "wechat")}</title></head><body style="margin:0;padding:16px;background:#f5f5f5;">${renderedHtml}</body></html>`;
    const blob = new Blob([fullDoc], { type: "text/html;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${String(draft.title || "article").replace(/[\\/:*?"<>|]/g, "_")}-wechat.html`;
    a.click();
    URL.revokeObjectURL(url);
  }

  if (loading) {
    return <CartoonLoading compact text="正在加载 42-魔方排版完全体（50 套官方主题与骨架引擎）…" />;
  }

  const isRed = feasibility?.level === "red";
  const canProceedFromSkeleton = !feasibility || !isRed || redConfirmed;

  return (
    <section className="mf-full-shell" aria-label="42-魔方排版完全体">
      {/* Header & Stepper */}
      <div className="mf-full-header">
        <div>
          <strong className="mf-full-title">
            <Layers size={15} /> 42-魔方排版（完全体 · 公众号专属）
          </strong>
          <small className="muted" style={{ display: "block", marginTop: 2 }}>
            骨架 + 皮肤两层解耦 · 50 套官方 YAML 主题 · 爆款骨架抽取与四维红黄绿灯自评 · 5 种配色 · 18 组件 / 逐组件复刻
          </small>
        </div>
        <button
          type="button"
          className="primary small"
          disabled={generating || saving}
          onClick={() => void runGenerate({ save: false })}
        >
          <Sparkles size={13} />
          {generating ? "生成中…" : "一键按推荐生成排版"}
        </button>
      </div>

      <div className="mf-stepper" role="tablist" aria-label="魔方排版步骤">
        <button type="button" role="tab" aria-selected={step === 1} className={step === 1 ? "is-active" : ""} onClick={() => setStep(1)}>
          1. 骨架抽取与自评{skeleton.length ? `（${skeleton.length}）` : ""}
        </button>
        <button type="button" role="tab" aria-selected={step === 2} className={step === 2 ? "is-active" : ""} onClick={() => setStep(2)}>
          2. 配色选择与确认（5 方式）
        </button>
        <button type="button" role="tab" aria-selected={step === 3} className={step === 3 ? "is-active" : ""} onClick={() => setStep(3)}>
          3. 预览、局部修订与保存
        </button>
      </div>

      {error && <div className="mofang-alert is-error" role="alert">{error}</div>}
      {notice && <div className="mofang-alert is-ok" role="status">{notice}</div>}

      {/* STEP 1: Skeleton Extraction + 4-Dim Feasibility + Editable Skeleton */}
      {step === 1 && (
        <div className="mf-step-card">
          <div className="mf-step-head">
            <strong>第一步：参考爆款文章抽骨架（可选）</strong>
            <button
              type="button"
              className="text-button small"
              onClick={() => {
                setSkeleton([]);
                setFeasibility(null);
                setStep(2);
              }}
            >
              跳过参考文章，直接选 50 套内置主题 →
            </button>
          </div>
          <p className="muted" style={{ margin: "0 0 10px", fontSize: 12 }}>
            粘贴一篇结构规整的爆款公众号链接（或手动保存的 HTML 源码），运行官方 <code>extract_skeleton.py</code> 抽取组件节奏并做四维可行性自评。只抄骨架节奏，不抄原文内容。
          </p>
          <div className="mf-url-row">
            <input
              value={refUrl}
              placeholder="输入参考公众号文章 URL（如 https://mp.weixin.qq.com/s/...）"
              disabled={analyzing}
              onChange={(e) => setRefUrl(e.target.value)}
            />
            <button type="button" className="primary" disabled={analyzing || (!refUrl.trim() && !refHtml.trim())} onClick={() => void extractSkeleton()}>
              <Link2 size={14} />
              {analyzing ? "抽取与自评中…" : "抽取骨架并自评"}
            </button>
          </div>
          <details className="mf-fold-box">
            <summary>若微信链接提示「环境异常」，可展开直接粘贴网页 HTML 源码</summary>
            <textarea
              rows={4}
              value={refHtml}
              placeholder="在浏览器打开参考文章 → 查看网页源代码（或从 135 编辑器复制 HTML）粘贴到此处…"
              disabled={analyzing}
              onChange={(e) => setRefHtml(e.target.value)}
            />
          </details>

          {feasibility && (
            <div className={`mf-feasibility-card is-${feasibility.level}`}>
              <div className="mf-feasibility-head">
                <span className="mf-feasibility-badge">
                  {feasibility.level === "green" ? (
                    <CheckCircle2 size={15} />
                  ) : feasibility.level === "yellow" ? (
                    <AlertTriangle size={15} />
                  ) : (
                    <AlertCircle size={15} />
                  )}
                  <strong>预估相似度：{feasibility.similarity_pct}%</strong>
                  {refTitle && <small>（{refTitle}）</small>}
                </span>
                <small>
                  组件种类 {feasibility.component_types} 类 · 总计 {feasibility.component_total} 块 · SVG {feasibility.svg_count} 处 · 主色约 {feasibility.major_colors} 种
                </small>
              </div>
              <div className="mf-dims-grid">
                <span>组件种类：{feasibility.dimensions.variety}/5</span>
                <span>样式统一：{feasibility.dimensions.consistency}/5</span>
                <span>SVG/布局安全：{feasibility.dimensions.svg_safety}/5</span>
                <span>主色克制：{feasibility.dimensions.color_discipline}/5</span>
              </div>
              <p style={{ margin: "6px 0", fontSize: 12.5 }}>{feasibility.recommendation}</p>
              {!!feasibility.risks.length && (
                <ul className="mf-risk-list">
                  {feasibility.risks.map((r, i) => (
                    <li key={i}>{r}</li>
                  ))}
                </ul>
              )}
              {isRed && (
                <label className="check-row" style={{ marginTop: 8, fontSize: 12 }}>
                  <input type="checkbox" checked={redConfirmed} onChange={(e) => setRedConfirmed(e.target.checked)} />
                  我已了解该文章属红灯高复杂度类型（还原度有限），仍坚持使用此骨架
                </label>
              )}
            </div>
          )}

          {!!skeleton.length && (
            <div className="mf-skeleton-editor">
              <div className="mf-step-head">
                <strong>确认骨架清单（可换组件 / 调整顺序 / 删减）</strong>
                <button type="button" className="text-button small" onClick={() => setSkeleton([])}>
                  清空骨架
                </button>
              </div>
              <div className="mf-skeleton-list">
                {skeleton.map((item, idx) => (
                  <div key={`${item.index}-${idx}`} className="mf-skeleton-row">
                    <span className="mf-skel-idx">#{idx + 1}</span>
                    <div className="mf-skel-select">
                      <AdaptiveSelect
                        ariaLabel={`第 ${idx + 1} 块组件类型`}
                        value={item.type === "image_chart" ? "paragraph" : item.type}
                        options={componentOptions}
                        onChange={(val) => updateSkeletonItemType(idx, val)}
                      />
                    </div>
                    <span className="mf-skel-preview" title={item.preview}>
                      {item.preview || "（空）"}
                    </span>
                    <div className="mf-skel-ops">
                      <button type="button" className="icon-button small" title="上移" disabled={idx === 0} onClick={() => moveSkeletonItem(idx, -1)}>
                        <ArrowUp size={13} />
                      </button>
                      <button type="button" className="icon-button small" title="下移" disabled={idx === skeleton.length - 1} onClick={() => moveSkeletonItem(idx, 1)}>
                        <ArrowDown size={13} />
                      </button>
                      <button type="button" className="icon-button small" title="删除" onClick={() => removeSkeletonItem(idx)}>
                        <Trash2 size={13} />
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}

          <div className="mf-step-footer">
            <button
              type="button"
              className="primary"
              disabled={!canProceedFromSkeleton}
              onClick={() => setStep(2)}
            >
              {skeleton.length ? "确认此骨架，进入配色 →" : "使用默认结构，进入配色 →"}
            </button>
          </div>
        </div>
      )}

      {/* STEP 2: All 5 Official Palette Modes + 10-Token Preview + Save Custom YAML */}
      {step === 2 && (
        <div className="mf-step-card">
          <div className="mf-step-head">
            <strong>第二步：5 种配色方式任选其一</strong>
            <small className="muted">确认色板后即可生成纯内联微信 HTML</small>
          </div>

          <div className="mf-palette-modes" role="tablist" aria-label="5 种配色方式">
            <button type="button" role="tab" aria-selected={paletteMode === "theme"} className={paletteMode === "theme" ? "is-active" : ""} onClick={() => setPaletteMode("theme")}>
              🎨 内置 50 套主题
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={paletteMode === "source"}
              className={paletteMode === "source" ? "is-active" : ""}
              disabled={!sourcePalette}
              onClick={() => {
                if (sourcePalette) {
                  setPaletteMode("source");
                  setPalette(sourcePalette);
                }
              }}
            >
              📰 参考文章抽色{!sourcePalette ? "（需先抽骨架）" : ""}
            </button>
            <button type="button" role="tab" aria-selected={paletteMode === "image"} className={paletteMode === "image" ? "is-active" : ""} onClick={() => setPaletteMode("image")}>
              🖼️ 上传图片抽色
            </button>
            <button type="button" role="tab" aria-selected={paletteMode === "brand"} className={paletteMode === "brand" ? "is-active" : ""} onClick={() => setPaletteMode("brand")}>
              🏢 品牌色推导
            </button>
            <button type="button" role="tab" aria-selected={paletteMode === "desc"} className={paletteMode === "desc" ? "is-active" : ""} onClick={() => setPaletteMode("desc")}>
              💬 描述风格配色
            </button>
          </div>

          {paletteMode === "theme" && (
            <div className="mf-mode-pane">
              {!!recs.length && (
                <div className="mf-rec-block">
                  <small className="muted">
                    按当前文章内容（<strong>{recDomain}</strong>）智能推荐 Top 3：
                  </small>
                  <div className="mf-rec-grid">
                    {recs.map((r) => (
                      <button
                        key={r.id}
                        type="button"
                        className={`mf-rec-card${themeId === r.id ? " is-active" : ""}`}
                        onClick={() => selectBuiltinTheme(r.id)}
                      >
                        <span className="mf-rec-dots">
                          <i style={{ background: r.palette.primary }} />
                          <i style={{ background: r.palette.accent }} />
                          <i style={{ background: r.palette.bg_main, border: "1px solid #cbd5e1" }} />
                        </span>
                        <strong>{r.name}</strong>
                        <small>{r.reason}</small>
                      </button>
                    ))}
                  </div>
                </div>
              )}
              <Field label={`全部官方与自定义主题（共 ${themes.length} 套）`}>
                <AdaptiveSelect
                  ariaLabel="选择 42-魔方主题"
                  value={themeId}
                  options={themeOptions}
                  onChange={selectBuiltinTheme}
                />
              </Field>
            </div>
          )}

          {paletteMode === "source" && sourcePalette && (
            <div className="mf-mode-pane">
              <p className="muted" style={{ margin: 0, fontSize: 12 }}>
                已由官方 <code>extract_palette.py</code> 从参考文章 HTML 源码中提取主/辅色与底色，可在下方色板中微调后确认。
              </p>
            </div>
          )}

          {paletteMode === "image" && (
            <div className="mf-mode-pane">
              <input
                ref={imgInputRef}
                type="file"
                accept="image/png,image/jpeg,image/webp"
                style={{ display: "none" }}
                onChange={(e) => {
                  const f = e.target.files?.[0] || null;
                  e.target.value = "";
                  void uploadPaletteImage(f);
                }}
              />
              <div className="button-row" style={{ flexWrap: "wrap", alignItems: "center" }}>
                <button type="button" className="primary" disabled={paletteBusy} onClick={() => imgInputRef.current?.click()}>
                  <ImageIcon size={14} />
                  {paletteBusy ? "正在提取色板…" : "上传封面图 / 参考截图抽色"}
                </button>
                {!!imgSwatches.length && (
                  <span className="mf-swatches-inline">
                    提取主色：
                    {imgSwatches.map((hex) => (
                      <button
                        key={hex}
                        type="button"
                        className="mf-swatch-pill"
                        title={`以 ${hex} 作为主色重算`}
                        onClick={() => {
                          setBrandPrimary(hex);
                          void post("/mofang/palette/derive", { primary: hex }).then((r) => {
                            if (r?.palette) setPalette(r.palette);
                          });
                        }}
                      >
                        <i style={{ background: hex }} />
                        <span>{hex}</span>
                      </button>
                    ))}
                  </span>
                )}
              </div>
            </div>
          )}

          {paletteMode === "brand" && (
            <div className="mf-mode-pane">
              <div className="mf-brand-grid">
                <Field label="主色 primary（必填）">
                  <div className="mf-color-input">
                    <input type="color" value={brandPrimary.startsWith("#") && brandPrimary.length === 7 ? brandPrimary : "#b8623a"} onChange={(e) => setBrandPrimary(e.target.value)} />
                    <input value={brandPrimary} onChange={(e) => setBrandPrimary(e.target.value)} placeholder="#b8623a" />
                  </div>
                </Field>
                <Field label="正文字色 text_main（可选）">
                  <input value={brandText} onChange={(e) => setBrandText(e.target.value)} placeholder="#3e3830" />
                </Field>
                <Field label="正文背景 bg_main（可选）">
                  <input value={brandBg} onChange={(e) => setBrandBg(e.target.value)} placeholder="#f4efe6" />
                </Field>
              </div>
              <button type="button" className="primary small" disabled={paletteBusy} onClick={() => void deriveBrandPalette()}>
                <Palette size={13} />
                {paletteBusy ? "推导中…" : "调用 extract_palette.py --derive 生成 10 维色板"}
              </button>
            </div>
          )}

          {paletteMode === "desc" && (
            <div className="mf-mode-pane">
              <div className="mf-url-row">
                <input
                  value={styleDesc}
                  placeholder="输入风格描述，例如：性冷淡黑白灰 / 温暖杂志焦糖棕 / 专业保险深海蓝金"
                  disabled={paletteBusy}
                  onChange={(e) => setStyleDesc(e.target.value)}
                />
                <button type="button" className="primary" disabled={paletteBusy || !styleDesc.trim()} onClick={() => void generatePaletteFromDescription()}>
                  <Wand2 size={14} />
                  {paletteBusy ? "配色中…" : "生成候选色板"}
                </button>
              </div>
              {!!descCandidates.length && (
                <div className="mf-rec-grid" style={{ marginTop: 8 }}>
                  {descCandidates.map((cand, idx) => (
                    <button
                      key={idx}
                      type="button"
                      className={`mf-rec-card${palette.primary === cand.palette.primary ? " is-active" : ""}`}
                      onClick={() => setPalette(cand.palette)}
                    >
                      <span className="mf-rec-dots">
                        <i style={{ background: cand.palette.primary }} />
                        <i style={{ background: cand.palette.accent }} />
                        <i style={{ background: cand.palette.bg_main, border: "1px solid #cbd5e1" }} />
                      </span>
                      <strong>{cand.name}</strong>
                      <small>{cand.reason}</small>
                    </button>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* 10-Token Palette Confirmation Box (Official SKILL.md Checkpoint) */}
          <div className="mf-palette-confirm-box">
            <div className="mf-step-head">
              <strong>当前 10 维色板确认</strong>
              <button type="button" className="text-button small" onClick={() => setShowPaletteTune((v) => !v)}>
                {showPaletteTune ? "收起单色微调" : "调色（展开微调每个色值）"}
              </button>
            </div>
            <div className="mf-palette-chips">
              {PALETTE_LABELS.map(({ key, label }) => (
                <div key={key} className="mf-pal-chip">
                  <span className="mf-pal-dot" style={{ background: palette[key] || "#ccc" }} />
                  <div className="mf-pal-meta">
                    <small>{label}</small>
                    {showPaletteTune ? (
                      <input
                        value={palette[key] || ""}
                        onChange={(e) => setPalette((prev) => ({ ...prev, [key]: e.target.value }))}
                      />
                    ) : (
                      <code>{palette[key] || "—"}</code>
                    )}
                  </div>
                </div>
              ))}
            </div>

            <div className="mf-save-theme-row">
              <input
                value={saveThemeName}
                placeholder="可选：把这套配色另存为自定义主题 YAML（如 我的品牌风）"
                onChange={(e) => setSaveThemeName(e.target.value)}
              />
              <button type="button" className="small" disabled={paletteBusy || !saveThemeName.trim()} onClick={() => void saveAsCustomTheme()}>
                <Save size={13} /> 存为主题
              </button>
            </div>
          </div>

          {/* Generation Strategy Selector */}
          <div className="mf-strategy-row">
            <label className="check-row" style={{ margin: 0 }}>
              <input type="radio" name="mf-strategy" checked={strategy === "template"} onChange={() => setStrategy("template")} />
              <span><strong>标准 18 组件模板</strong>（快速稳定，严格套用官方 components.md）</span>
            </label>
            <label className="check-row" style={{ margin: 0 }}>
              <input
                type="radio"
                name="mf-strategy"
                checked={strategy === "replicate"}
                disabled={!refBodyHtml}
                onChange={() => setStrategy("replicate")}
              />
              <span>
                <strong>高还原度逐组件 AI 源码复刻</strong>
                {!refBodyHtml && <small className="muted">（需在第 1 步提供参考文章）</small>}
              </span>
            </label>
          </div>

          <div className="mf-step-footer">
            <button type="button" onClick={() => setStep(1)}>← 返回骨架步</button>
            <button type="button" className="primary" disabled={generating} onClick={() => void runGenerate({ save: false })}>
              <Check size={14} />
              {generating ? "正在生成微信 HTML…" : "确认这套配色，生成排版 HTML"}
            </button>
          </div>
        </div>
      )}

      {/* STEP 3: Mobile Preview + Local Paragraph/Keyword Edit + Save to Draft */}
      {step === 3 && (
        <div className="mf-step-card">
          <div className="mf-step-head" style={{ flexWrap: "wrap", gap: 8 }}>
            <strong>第三步：公众号排版预览、局部修订与保存</strong>
            <div className="button-row" style={{ gap: 6, flexWrap: "wrap" }}>
              <button type="button" className="small" onClick={() => setStep(2)}>重选配色</button>
              <button type="button" className="small" disabled={generating} onClick={() => void runGenerate({ save: false })}>
                <RefreshCw size={13} /> 重新生成
              </button>
              <button type="button" className="small" disabled={!renderedHtml} onClick={() => void copyWechatHtml()}>
                <Copy size={13} /> 复制公众号 HTML
              </button>
              <button type="button" className="small" disabled={!renderedHtml} onClick={downloadHtmlFile}>
                <Download size={13} /> 下载 HTML
              </button>
              <button
                type="button"
                className="primary small"
                disabled={!renderedHtml || saving}
                onClick={() => void run(async () => { await runGenerate({ save: true }); })}
              >
                <Check size={13} />
                {saving ? "保存中…" : "保存到公众号稿件"}
              </button>
            </div>
          </div>

          {!renderedHtml ? (
            <div style={{ padding: 20, textAlign: "center" }}>
              <p className="muted">尚未生成排版 HTML，点击上方按钮或「一键按推荐生成排版」。</p>
            </div>
          ) : (
            <div className="mf-preview-layout">
              <div className="mf-phone-frame" aria-label="公众号手机排版预览">
                <div className="mf-phone-top">微信公众号阅读预览 · {themes.find((t) => t.id === themeId)?.name || themeId}</div>
                <div className="mf-phone-body">
                  <h1 className="mf-phone-article-title">{String(draft.title || "未命名文章")}</h1>
                  <div dangerouslySetInnerHTML={{ __html: renderedHtml }} />
                </div>
              </div>

              <div className="mf-local-edit-panel">
                <strong>按段号 / 关键字局部微调（Step 6）</strong>
                <p className="muted" style={{ margin: "4px 0 10px", fontSize: 12 }}>
                  某段版式不满意？选定段号或输入关键字，告诉魔方你想怎么改（如“把第 3 块改成对比双栏”“给这句核心结论加高亮”），其余段落保持原样。
                </p>
                {!!renderedBlocks.length && (
                  <Field label="定位组件段号（可选）">
                    <AdaptiveSelect
                      ariaLabel="选择局部修订段号"
                      value={editBlockIdx}
                      options={[
                        { value: "", label: "自动按指令/关键字定位" },
                        ...renderedBlocks.map((b) => ({
                          value: String(b.index),
                          label: `#${b.index} ${b.label} — ${b.preview.slice(0, 18)}`,
                        })),
                      ]}
                      onChange={setEditBlockIdx}
                    />
                  </Field>
                )}
                <Field label="关键字定位（可选）">
                  <input value={editKeyword} placeholder="输入该段中的几个字定位" onChange={(e) => setEditKeyword(e.target.value)} />
                </Field>
                <Field label="修改要求">
                  <textarea
                    rows={3}
                    value={editInstruction}
                    placeholder="例如：把这段改成带左边框的引用框，并把「326万」用主色加粗"
                    onChange={(e) => setEditInstruction(e.target.value)}
                  />
                </Field>
                <button
                  type="button"
                  className="primary"
                  disabled={editing || !editInstruction.trim()}
                  onClick={() => void runLocalEdit()}
                >
                  <Wand2 size={14} />
                  {editing ? "正在局部修订…" : "执行局部修订"}
                </button>
              </div>
            </div>
          )}
        </div>
      )}
    </section>
  );
}
