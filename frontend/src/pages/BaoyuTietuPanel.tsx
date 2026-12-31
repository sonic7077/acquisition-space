import { useEffect, useMemo, useRef, useState } from "react";
import {
  Check,
  FileCode2,
  Image as ImageIcon,
  Layers,
  LayoutGrid,
  Plus,
  RefreshCw,
  Sparkles,
  Trash2,
  Wand2,
} from "lucide-react";
import { api, post, type Row } from "../api";
import AdaptiveSelect from "../components/AdaptiveSelect";
import CartoonLoading from "../components/CartoonLoading";
import ImageLightbox, { type LightboxImage } from "../components/ImageLightbox";
import { Field, getError } from "../components/ui";
import type { Ctx } from "../context";

type BaoyuSubSkill = "baoyu-xhs-images" | "baoyu-infographic" | "baoyu-cover-image";

type XhsPage = {
  page: number;
  type: "cover" | "content" | "ending";
  title: string;
  subtitle?: string;
  points: string[];
  visual: string;
  layout: string;
  prompt_file?: string;
  prompt_text?: string;
  filename?: string;
  status?: string;
  ref_used?: boolean;
  preview_url?: string;
  ratio?: string;
  dimensions?: number[];
};

type XhsStrategy = {
  id: string;
  name: string;
  style: string;
  layout: string;
  style_reason: string;
  pages: XhsPage[];
};

export default function BaoyuTietuPanel({
  draft,
  run,
  onAttached,
}: {
  draft: Row;
  run: Ctx["run"];
  onAttached: () => void;
}) {
  const [loading, setLoading] = useState(true);
  const [catalog, setCatalog] = useState<Row | null>(null);
  const [session, setSession] = useState<Row | null>(null);
  const [activeSkill, setActiveSkill] = useState<BaoyuSubSkill>("baoyu-xhs-images");

  // XHS local editable state
  const [pageCount, setPageCount] = useState(5);
  const [audienceHint, setAudienceHint] = useState("");
  const [styleHint, setStyleHint] = useState("");
  const [selectedStrategy, setSelectedStrategy] = useState("b");
  const [xhsStyle, setXhsStyle] = useState("notion");
  const [xhsLayout, setXhsLayout] = useState("balanced");
  const [xhsBg, setXhsBg] = useState("default");
  const [xhsDecos, setXhsDecos] = useState<string[]>([]);
  const [xhsEmphasis, setXhsEmphasis] = useState("default");
  const [xhsWatermark, setXhsWatermark] = useState("");
  const [xhsPages, setXhsPages] = useState<XhsPage[]>([]);
  const [selectedXhsFiles, setSelectedXhsFiles] = useState<string[]>([]);
  const [editingPageNum, setEditingPageNum] = useState<number | null>(null);
  const [editPromptDraft, setEditPromptDraft] = useState("");
  const [editNoteDraft, setEditNoteDraft] = useState("");
  const [addingPage, setAddingPage] = useState(false);
  const [newPageTitle, setNewPageTitle] = useState("");
  const [newPagePoints, setNewPagePoints] = useState("");
  const [newPageVisual, setNewPageVisual] = useState("");

  // Infographic state
  const [infoLayout, setInfoLayout] = useState("bento-grid");
  const [infoStyle, setInfoStyle] = useState("craft-handmade");
  const [infoAspect, setInfoAspect] = useState("portrait");
  const [infoWatermark, setInfoWatermark] = useState("");

  // Cover 6-dimension state
  const [covTitle, setCovTitle] = useState(String(draft.title || ""));
  const [covSubtitle, setCovSubtitle] = useState("");
  const [covType, setCovType] = useState("conceptual");
  const [covPalette, setCovPalette] = useState("elegant");
  const [covRendering, setCovRendering] = useState("flat-vector");
  const [covTextLevel, setCovTextLevel] = useState("title-subtitle");
  const [covMood, setCovMood] = useState("balanced");
  const [covFont, setCovFont] = useState("clean");
  const [covAspect, setCovAspect] = useState("3:4");
  const [covWatermark, setCovWatermark] = useState("");
  const [covRefFile, setCovRefFile] = useState("");
  const refInputRef = useRef<HTMLInputElement>(null);

  const [busy, setBusy] = useState(false);
  const [attaching, setAttaching] = useState(false);
  const [zoomImg, setZoomImg] = useState<LightboxImage | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const syncFromSession = (sess: Row) => {
    setSession(sess);
    const xhs = sess.xhs || {};
    if (xhs.selected_strategy) setSelectedStrategy(String(xhs.selected_strategy));
    if (xhs.style) setXhsStyle(String(xhs.style));
    if (xhs.layout) setXhsLayout(String(xhs.layout));
    if (xhs.elements) {
      setXhsBg(String(xhs.elements.background || "default"));
      setXhsDecos(Array.isArray(xhs.elements.decorations) ? xhs.elements.decorations : []);
      setXhsEmphasis(String(xhs.elements.emphasis || "default"));
    }
    if (typeof xhs.watermark === "string") setXhsWatermark(xhs.watermark);
    if (Array.isArray(xhs.pages) && xhs.pages.length) {
      setXhsPages(xhs.pages);
      const readyFiles = xhs.pages.filter((p: XhsPage) => p.status === "ready" && p.filename).map((p: XhsPage) => String(p.filename));
      if (readyFiles.length) setSelectedXhsFiles((prev) => (prev.length ? prev : readyFiles));
    }

    const inf = sess.infographic || {};
    if (inf.layout) setInfoLayout(String(inf.layout));
    if (inf.style) setInfoStyle(String(inf.style));
    if (inf.aspect) setInfoAspect(String(inf.aspect));
    if (typeof inf.watermark === "string") setInfoWatermark(inf.watermark);

    const cov = sess.cover || {};
    const dims = cov.dimensions || cov.recommendation || {};
    if (dims.type) setCovType(String(dims.type));
    if (dims.palette) setCovPalette(String(dims.palette));
    if (dims.rendering) setCovRendering(String(dims.rendering));
    if (dims.text_level) setCovTextLevel(String(dims.text_level));
    if (dims.mood) setCovMood(String(dims.mood));
    if (dims.font) setCovFont(String(dims.font));
    if (dims.aspect) setCovAspect(String(dims.aspect));
    if (cov.title) setCovTitle(String(cov.title));
    if (typeof cov.subtitle === "string") setCovSubtitle(cov.subtitle);
    if (typeof cov.watermark === "string") setCovWatermark(cov.watermark);
    if (typeof cov.ref_filename === "string") setCovRefFile(cov.ref_filename);
  };

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError("");
    api<Row>(`/baoyu/drafts/${encodeURIComponent(String(draft.id))}/state?version=${draft.version}`)
      .then((res) => {
        if (!active) return;
        setCatalog(res.catalog || null);
        if (res.session) {
          syncFromSession(res.session);
          if (res.session.active_skill) setActiveSkill(res.session.active_skill as BaoyuSubSkill);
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
  }, [draft.id, draft.version]);

  const anyRunning = Boolean(
    session &&
      (["queued", "running"].includes(session.xhs?.status) ||
        ["queued", "running"].includes(session.infographic?.status) ||
        ["queued", "running"].includes(session.cover?.status)),
  );

  useEffect(() => {
    if (!anyRunning) return;
    let active = true;
    const timer = window.setInterval(() => {
      api<Row>(`/baoyu/drafts/${encodeURIComponent(String(draft.id))}/state?version=${draft.version}`, { cache: "no-store" })
        .then((res) => {
          if (!active || !res.session) return;
          setSession(res.session);
          const xhs = res.session.xhs || {};
          if (Array.isArray(xhs.pages)) {
            setXhsPages(xhs.pages);
            if (xhs.status === "ready") {
              const readyFiles = xhs.pages.filter((p: XhsPage) => p.status === "ready" && p.filename).map((p: XhsPage) => String(p.filename));
              setSelectedXhsFiles(readyFiles);
            }
          }
        })
        .catch(() => {});
    }, 1400);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [anyRunning, draft.id, draft.version]);

  const imageGenReady = Boolean(catalog?.image_gen?.enabled);

  // --- XHS Actions ---
  async function analyzeXhs(autoGenerateAfter = false) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await post(`/baoyu/xhs/${encodeURIComponent(String(draft.id))}/analyze`, {
        version: draft.version,
        page_count: pageCount,
        audience_hint: audienceHint.trim(),
        style_hint: styleHint.trim(),
      });
      if (res?.session) {
        syncFromSession(res.session);
        const xhs = res.session.xhs || {};
        if (autoGenerateAfter && imageGenReady) {
          const genRes = await post(`/baoyu/xhs/${encodeURIComponent(String(draft.id))}/generate`, {
            version: draft.version,
            selected_strategy: xhs.selected_strategy,
            style: xhs.style,
            layout: xhs.layout,
            elements: { background: xhsBg, decorations: xhsDecos, emphasis: xhsEmphasis },
            watermark: xhsWatermark,
            pages: xhs.pages,
          });
          if (genRes?.session) syncFromSession(genRes.session);
          setNotice("已完成内容分析并按推荐大纲与风格启动首图参考链连续生图。");
        } else {
          setNotice("已生成 analysis.md 与 A/B/C 三套大纲策略，请选定策略与风格后开始生图。");
        }
      }
    } catch (err) {
      setError(getError(err));
    } finally {
      setBusy(false);
    }
  }

  function pickStrategy(strat: XhsStrategy) {
    setSelectedStrategy(strat.id);
    setXhsStyle(strat.style);
    setXhsLayout(strat.layout);
    setXhsPages(strat.pages);
  }

  async function generateXhsImages() {
    if (!xhsPages.length) {
      setError("请先点击「内容分析与 3 套大纲策划」");
      return;
    }
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await post(`/baoyu/xhs/${encodeURIComponent(String(draft.id))}/generate`, {
        version: draft.version,
        selected_strategy: selectedStrategy,
        style: xhsStyle,
        layout: xhsLayout,
        elements: { background: xhsBg, decorations: xhsDecos, emphasis: xhsEmphasis },
        watermark: xhsWatermark.trim(),
        pages: xhsPages,
      });
      if (res?.session) syncFromSession(res.session);
    } catch (err) {
      setError(getError(err));
    } finally {
      setBusy(false);
    }
  }

  async function runPageEdit(pageNum: number) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await post(`/baoyu/xhs/${encodeURIComponent(String(draft.id))}/page-action`, {
        version: draft.version,
        action: "edit",
        page: pageNum,
        prompt_text: editPromptDraft.trim() || undefined,
        edit_instruction: editNoteDraft.trim() || undefined,
      });
      if (res?.session) {
        syncFromSession(res.session);
        setEditingPageNum(null);
        setEditNoteDraft("");
        setNotice(`已先更新第 ${pageNum} 页 Prompt 文件并按首图锚点重新生成。`);
      }
    } catch (err) {
      setError(getError(err));
    } finally {
      setBusy(false);
    }
  }

  async function runPageDelete(pageNum: number) {
    setBusy(true);
    setError("");
    try {
      const res = await post(`/baoyu/xhs/${encodeURIComponent(String(draft.id))}/page-action`, {
        version: draft.version,
        action: "delete",
        page: pageNum,
      });
      if (res?.session) {
        syncFromSession(res.session);
        setNotice(`已删除第 ${pageNum} 页并自动重排页码。`);
      }
    } catch (err) {
      setError(getError(err));
    } finally {
      setBusy(false);
    }
  }

  async function runPageAdd() {
    if (!newPageTitle.trim()) return;
    setBusy(true);
    setError("");
    try {
      const res = await post(`/baoyu/xhs/${encodeURIComponent(String(draft.id))}/page-action`, {
        version: draft.version,
        action: "add",
        position: xhsPages.length + 1,
        title: newPageTitle.trim(),
        points: newPagePoints.split("\n").map((s) => s.trim()).filter(Boolean),
        visual: newPageVisual.trim() || "与整套保持一致风格的干货卡片",
        layout: xhsLayout,
      });
      if (res?.session) {
        syncFromSession(res.session);
        setAddingPage(false);
        setNewPageTitle("");
        setNewPagePoints("");
        setNewPageVisual("");
        setNotice("已新增一页并挂载首图参考链完成生成。");
      }
    } catch (err) {
      setError(getError(err));
    } finally {
      setBusy(false);
    }
  }

  // --- Infographic Actions ---
  async function planInfographic(autoGen = false) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await post(`/baoyu/infographic/${encodeURIComponent(String(draft.id))}/plan`, { version: draft.version });
      if (res?.session) {
        syncFromSession(res.session);
        const inf = res.session.infographic || {};
        if (autoGen && imageGenReady) {
          const gRes = await post(`/baoyu/infographic/${encodeURIComponent(String(draft.id))}/generate`, {
            version: draft.version,
            layout: inf.layout,
            style: inf.style,
            aspect: infoAspect,
            watermark: infoWatermark.trim(),
          });
          if (gRes?.session) syncFromSession(gRes.session);
        } else {
          setNotice("已逐字提取原文数据到 structured-content.md 并推荐 20×17 最佳组合。");
        }
      }
    } catch (err) {
      setError(getError(err));
    } finally {
      setBusy(false);
    }
  }

  async function generateInfographic() {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await post(`/baoyu/infographic/${encodeURIComponent(String(draft.id))}/generate`, {
        version: draft.version,
        layout: infoLayout,
        style: infoStyle,
        aspect: infoAspect,
        watermark: infoWatermark.trim(),
      });
      if (res?.session) syncFromSession(res.session);
    } catch (err) {
      setError(getError(err));
    } finally {
      setBusy(false);
    }
  }

  // --- Cover 6-Dim Actions ---
  async function uploadCoverRef(file: File | null) {
    if (!file) return;
    setBusy(true);
    setError("");
    try {
      const fd = new FormData();
      fd.append("file", file);
      const res = await fetch(`/api/baoyu/cover/${encodeURIComponent(String(draft.id))}/reference?version=${draft.version}`, {
        method: "POST",
        credentials: "include",
        body: fd,
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data?.detail || "参考图上传失败");
      setCovRefFile(String(data.ref_filename || ""));
      setNotice(`已上传风格参考图 ${data.ref_filename}，生成封面时将作为视觉锚点融入。`);
    } catch (err) {
      setError(getError(err));
    } finally {
      setBusy(false);
    }
  }

  async function generateCover() {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await post(`/baoyu/cover/${encodeURIComponent(String(draft.id))}/generate`, {
        version: draft.version,
        title: covTitle.trim() || String(draft.title || ""),
        subtitle: covSubtitle.trim(),
        watermark: covWatermark.trim(),
        ref_filename: covRefFile,
        dimensions: {
          type: covType,
          palette: covPalette,
          rendering: covRendering,
          text_level: covTextLevel,
          mood: covMood,
          font: covFont,
          aspect: covAspect,
        },
      });
      if (res?.session) syncFromSession(res.session);
    } catch (err) {
      setError(getError(err));
    } finally {
      setBusy(false);
    }
  }

  async function attachImages(bucket: "xhs" | "infographic" | "cover", filenames: string[], role = "auto") {
    if (!session?.session_id || !filenames.length) return;
    setAttaching(true);
    setError("");
    setNotice("");
    try {
      const res = await run(
        async () =>
          post(`/baoyu/sessions/${encodeURIComponent(String(session.session_id))}/attach`, {
            bucket,
            filenames,
            role,
          }),
        `已关联 ${filenames.length} 张宝玉生成图片到当前图文贴稿件`,
      );
      if (res?.session) setSession(res.session);
      setNotice(`已成功关联 ${filenames.length} 张高清图片到当前图文贴稿件。`);
      onAttached();
    } catch (err) {
      setError(getError(err));
    } finally {
      setAttaching(false);
    }
  }

  const xhsStyleOpts = useMemo(
    () => (catalog?.xhs?.styles || []).map((s: Row) => ({ value: s.id, label: `${s.name} — ${s.desc}` })),
    [catalog],
  );
  const xhsLayoutOpts = useMemo(
    () => (catalog?.xhs?.layouts || []).map((l: Row) => ({ value: l.id, label: `${l.name} — ${l.desc}` })),
    [catalog],
  );
  const infoLayoutOpts = useMemo(
    () => (catalog?.infographic?.layouts || []).map((l: Row) => ({ value: l.id, label: `${l.name} — ${l.desc}` })),
    [catalog],
  );
  const infoStyleOpts = useMemo(
    () => (catalog?.infographic?.styles || []).map((s: Row) => ({ value: s.id, label: `${s.name} — ${s.desc}` })),
    [catalog],
  );

  if (loading) {
    return <CartoonLoading compact text="正在加载宝玉图文完全体（baoyu-xhs-images / infographic / cover）…" />;
  }

  const xhsSec = session?.xhs || {};
  const infSec = session?.infographic || {};
  const covSec = session?.cover || {};
  const readyXhsPages = xhsPages.filter((p) => p.status === "ready" && p.filename);

  return (
    <section className="by-full-shell" aria-label="宝玉图文工坊完全体">
      <div className="mf-full-header">
        <div>
          <strong className="mf-full-title">
            <Sparkles size={15} /> 宝玉图文工坊（完全体 · 图文贴专属）
          </strong>
          <small className="muted" style={{ display: "block", marginTop: 2 }}>
            官方三套完整 Skill：小红书组图（10 风格 × 8 布局 × 3 大纲 + 首图参考链）· 信息图（20 × 17）· 六维封面
          </small>
        </div>
        <span className={`badge ${imageGenReady ? "good" : "warn"}`}>
          {imageGenReady ? `生图模型就绪：${catalog?.image_gen?.model}` : "请先在系统设置启用「封面生图」模型"}
        </span>
      </div>

      {/* Sub-skill Switcher */}
      <div className="mf-stepper" role="tablist" aria-label="宝玉图文技能切换">
        <button type="button" role="tab" aria-selected={activeSkill === "baoyu-xhs-images"} className={activeSkill === "baoyu-xhs-images" ? "is-active" : ""} onClick={() => setActiveSkill("baoyu-xhs-images")}>
          <Layers size={13} /> 小红书/图文组图（10×8）
        </button>
        <button type="button" role="tab" aria-selected={activeSkill === "baoyu-infographic"} className={activeSkill === "baoyu-infographic" ? "is-active" : ""} onClick={() => setActiveSkill("baoyu-infographic")}>
          <LayoutGrid size={13} /> 高密度信息图（20×17）
        </button>
        <button type="button" role="tab" aria-selected={activeSkill === "baoyu-cover-image"} className={activeSkill === "baoyu-cover-image" ? "is-active" : ""} onClick={() => setActiveSkill("baoyu-cover-image")}>
          <ImageIcon size={13} /> 六维精细封面（6 维）
        </button>
      </div>

      {error && <div className="mofang-alert is-error" role="alert">{error}</div>}
      {notice && <div className="mofang-alert is-ok" role="status">{notice}</div>}

      {/* ===================== 1. baoyu-xhs-images ===================== */}
      {activeSkill === "baoyu-xhs-images" && (
        <div className="mf-step-card">
          {/* Step 1: Analyze & 3 Strategies */}
          <div className="mf-step-head" style={{ flexWrap: "wrap", gap: 8 }}>
            <strong>第一步：深度内容分析 & 生成 A / B / C 三套大纲策略</strong>
            <div className="button-row" style={{ gap: 6 }}>
              <button type="button" className="small" disabled={busy || anyRunning} onClick={() => void analyzeXhs(false)}>
                <Wand2 size={13} />
                {busy ? "分析中…" : xhsSec.analysis ? "重新分析大纲" : "分析并生成 3 套大纲"}
              </button>
              <button type="button" className="primary small" disabled={busy || anyRunning || !imageGenReady} onClick={() => void analyzeXhs(true)}>
                <Sparkles size={13} /> 一键按推荐全自动出图
              </button>
            </div>
          </div>

          <div className="by-grid-3">
            <Field label="规划组图张数（2–10 张）">
              <AdaptiveSelect
                ariaLabel="规划组图张数"
                value={String(pageCount)}
                disabled={busy || anyRunning}
                options={[2, 3, 4, 5, 6, 7, 8, 9, 10].map((n) => ({ value: String(n), label: `${n} 张${n === 5 ? "（推荐）" : ""}` }))}
                onChange={(v) => setPageCount(Number(v))}
              />
            </Field>
            <Field label="受众补充（可选）">
              <input value={audienceHint} placeholder="如：30-45岁宝妈 / 关注重疾险避坑" disabled={busy || anyRunning} onChange={(e) => setAudienceHint(e.target.value)} />
            </Field>
            <Field label="视觉偏好提示（可选）">
              <input value={styleHint} placeholder="如：干货收藏风 / 温暖手绘感" disabled={busy || anyRunning} onChange={(e) => setStyleHint(e.target.value)} />
            </Field>
          </div>

          {xhsSec.analysis && (
            <div className="by-analysis-box">
              <div className="by-analysis-tags">
                <span className="badge good">{xhsSec.analysis.content_type}</span>
                <span>受众：{xhsSec.analysis.target_audience}</span>
                <span>调性：{xhsSec.analysis.tone}</span>
                <span>
                  推荐：策略 <strong>{String(xhsSec.analysis.recommended_strategy || "b").toUpperCase()}</strong> · 风格 <code>{xhsSec.analysis.recommended_style}</code>
                </span>
              </div>
              {!!xhsSec.strategies?.length && (
                <div className="by-strategy-grid">
                  {(xhsSec.strategies as XhsStrategy[]).map((st) => (
                    <button
                      key={st.id}
                      type="button"
                      className={`mf-rec-card${selectedStrategy === st.id ? " is-active" : ""}`}
                      onClick={() => pickStrategy(st)}
                    >
                      <strong>{st.name}（{st.pages.length} 张）</strong>
                      <small>推荐风格：{st.style} · 布局：{st.layout}</small>
                      <small>{st.style_reason}</small>
                    </button>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* Step 2: 10 Styles x 8 Layouts + Elements + Watermark */}
          {!!xhsPages.length && (
            <div className="by-config-block">
              <strong>第二步：10 种视觉风格 × 8 种信息布局 + 视觉元素定制</strong>
              <div className="by-grid-2" style={{ marginTop: 8 }}>
                <Field label="视觉风格（全部 10 种官方 Preset）">
                  <AdaptiveSelect ariaLabel="宝玉视觉风格" value={xhsStyle} options={xhsStyleOpts} disabled={busy || anyRunning} onChange={setXhsStyle} />
                </Field>
                <Field label="内容页默认布局（全部 8 种官方 Layout）">
                  <AdaptiveSelect ariaLabel="宝玉信息布局" value={xhsLayout} options={xhsLayoutOpts} disabled={busy || anyRunning} onChange={setXhsLayout} />
                </Field>
              </div>
              <div className="by-grid-3">
                <Field label="背景材质微调">
                  <AdaptiveSelect
                    ariaLabel="背景材质微调"
                    value={xhsBg}
                    disabled={busy || anyRunning}
                    options={(catalog?.xhs?.elements?.background || []).map((b: Row) => ({ value: b.id, label: b.label }))}
                    onChange={setXhsBg}
                  />
                </Field>
                <Field label="强调手法微调">
                  <AdaptiveSelect
                    ariaLabel="强调手法微调"
                    value={xhsEmphasis}
                    disabled={busy || anyRunning}
                    options={(catalog?.xhs?.elements?.emphasis || []).map((e: Row) => ({ value: e.id, label: e.label }))}
                    onChange={setXhsEmphasis}
                  />
                </Field>
                <Field label="自定义水印（可选）">
                  <input value={xhsWatermark} placeholder="如：@个人IP名（留空不加水印）" disabled={busy || anyRunning} onChange={(e) => setXhsWatermark(e.target.value)} />
                </Field>
              </div>
              <div className="by-deco-row">
                <small className="muted">装饰元素（可多选）：</small>
                {(catalog?.xhs?.elements?.decorations || []).map((d: Row) => {
                  const checked = xhsDecos.includes(d.id);
                  return (
                    <label key={d.id} className={`by-deco-chip${checked ? " is-checked" : ""}`}>
                      <input
                        type="checkbox"
                        checked={checked}
                        disabled={busy || anyRunning}
                        onChange={() =>
                          setXhsDecos((prev) => (prev.includes(d.id) ? prev.filter((x) => x !== d.id) : [...prev, d.id]))
                        }
                      />
                      <span>{d.label}</span>
                    </label>
                  );
                })}
              </div>

              {/* Editable Outline Pages */}
              <details className="mf-fold-box" open={!readyXhsPages.length}>
                <summary>查看 / 编辑分镜大纲（共 {xhsPages.length} 页 · 生成前自动落盘 outline.md 与 prompts/NN-*.md）</summary>
                <div className="by-outline-list">
                  {xhsPages.map((pg, idx) => (
                    <div key={idx} className="by-outline-item">
                      <span className="mf-skel-idx">P{pg.page}</span>
                      <div className="by-outline-fields">
                        <input
                          value={pg.title}
                          disabled={busy || anyRunning}
                          onChange={(e) =>
                            setXhsPages((prev) => prev.map((it, i) => (i === idx ? { ...it, title: e.target.value } : it)))
                          }
                        />
                        <input
                          value={pg.visual}
                          placeholder="画面构图描述"
                          disabled={busy || anyRunning}
                          onChange={(e) =>
                            setXhsPages((prev) => prev.map((it, i) => (i === idx ? { ...it, visual: e.target.value } : it)))
                          }
                        />
                      </div>
                      <span className="badge">{pg.type === "cover" ? "封面" : pg.type === "ending" ? "结尾" : pg.layout}</span>
                    </div>
                  ))}
                </div>
              </details>

              <div className="mf-step-footer">
                <button
                  type="button"
                  className="primary"
                  disabled={busy || anyRunning || !imageGenReady}
                  onClick={() => void generateXhsImages()}
                >
                  <Sparkles size={14} />
                  {xhsSec.status === "running"
                    ? `首图参考链生图中（${xhsSec.progress || 0}%）…`
                    : readyXhsPages.length
                      ? "按新风格/大纲重新生成整套组图"
                      : `按首图参考链（--ref）生成 ${xhsPages.length} 张高清组图`}
                </button>
              </div>
            </div>
          )}

          {/* Live Progress */}
          {xhsSec.status === "running" && (
            <div className="job-progress-box" role="status" aria-live="polite" style={{ marginTop: 10 }}>
              <div className="job-progress-head">
                <span>{xhsSec.stage || "正在按首图参考链逐张生图…"}</span>
                <strong>{Math.round(xhsSec.progress || 0)}%</strong>
              </div>
              <progress max={100} value={Math.round(xhsSec.progress || 0)} />
            </div>
          )}
          {xhsSec.status === "failed" && xhsSec.error && (
            <div className="mofang-alert is-error" role="alert">{xhsSec.error}</div>
          )}

          {/* Step 3: Generated Gallery + Prompt-First Single-Page Edit / Add / Delete + Attach */}
          {!!readyXhsPages.length && (
            <div className="by-gallery-block">
              <div className="mf-step-head" style={{ flexWrap: "wrap", gap: 8 }}>
                <div>
                  <strong>已生成组图（{readyXhsPages.length} 张 · 已选 {selectedXhsFiles.length} 张）</strong>
                  <button type="button" className="text-button small" style={{ marginLeft: 8 }} onClick={() => setSelectedXhsFiles(readyXhsPages.map((p) => String(p.filename)))}>
                    全选
                  </button>
                  <button type="button" className="text-button small" onClick={() => setAddingPage((v) => !v)}>
                    <Plus size={12} /> 新增一页
                  </button>
                </div>
                <button
                  type="button"
                  className="primary small"
                  disabled={attaching || !selectedXhsFiles.length}
                  onClick={() => void attachImages("xhs", selectedXhsFiles)}
                >
                  <Check size={13} />
                  {attaching ? "正在关联…" : `关联所选图片到图文贴（${selectedXhsFiles.length}）`}
                </button>
              </div>

              {addingPage && (
                <div className="by-add-page-box">
                  <strong>新增单页（自动挂载首图参考链 --ref 生成并重排页码）</strong>
                  <div className="by-grid-2" style={{ marginTop: 6 }}>
                    <input value={newPageTitle} placeholder="新页面标题" onChange={(e) => setNewPageTitle(e.target.value)} />
                    <input value={newPageVisual} placeholder="画面视觉描述（可选）" onChange={(e) => setNewPageVisual(e.target.value)} />
                  </div>
                  <textarea rows={2} value={newPagePoints} placeholder="要点内容（每行一条）" onChange={(e) => setNewPagePoints(e.target.value)} />
                  <div className="button-row">
                    <button type="button" className="primary small" disabled={busy || !newPageTitle.trim()} onClick={() => void runPageAdd()}>
                      {busy ? "生成中…" : "生成并插入此页"}
                    </button>
                    <button type="button" className="small" onClick={() => setAddingPage(false)}>取消</button>
                  </div>
                </div>
              )}

              <div className="ai-thumb-grid">
                {xhsPages.map((pg) => {
                  const fname = String(pg.filename || "");
                  const picked = Boolean(fname && selectedXhsFiles.includes(fname));
                  const attached = Boolean(fname && (xhsSec.attached_filenames || []).includes(fname));
                  return (
                    <div key={`${pg.page}-${fname}`} className={`ai-thumb-card social-card-tile${picked ? " is-picked" : ""}`}>
                      {pg.preview_url ? (
                        <div
                          className="web-pick-img-wrap social-card-img-wrap"
                          role="button"
                          tabIndex={0}
                          style={{ cursor: "zoom-in" }}
                          onClick={() => setZoomImg({ src: pg.preview_url!, alt: `P${pg.page} ${pg.title}` })}
                        >
                          <img src={pg.preview_url} alt={pg.title} loading="lazy" />
                          {picked && <span className="web-pick-badge">已选</span>}
                          {attached && !picked && <span className="web-pick-badge is-attached">已关联</span>}
                        </div>
                      ) : (
                        <div className="by-img-placeholder">
                          {pg.status === "generating" ? "生图中…" : pg.status === "failed" ? "失败" : "排队中"}
                        </div>
                      )}
                      <div className="by-tile-footer">
                        <label style={{ display: "flex", alignItems: "center", gap: 6, cursor: "pointer" }}>
                          <input
                            type="checkbox"
                            checked={picked}
                            disabled={!fname || pg.status !== "ready"}
                            onChange={() =>
                              setSelectedXhsFiles((prev) => (prev.includes(fname) ? prev.filter((x) => x !== fname) : [...prev, fname]))
                            }
                          />
                          <strong title={pg.title}>P{pg.page} · {pg.title.slice(0, 14)}</strong>
                        </label>
                        <div className="button-row" style={{ gap: 4, marginTop: 4 }}>
                          <button
                            type="button"
                            className="text-button small"
                            disabled={busy || anyRunning}
                            onClick={() => {
                              setEditingPageNum(editingPageNum === pg.page ? null : pg.page);
                              setEditPromptDraft(pg.prompt_text || "");
                              setEditNoteDraft("");
                            }}
                          >
                            <FileCode2 size={12} /> 改词重画
                          </button>
                          {xhsPages.length > 1 && (
                            <button type="button" className="text-button small" disabled={busy || anyRunning} onClick={() => void runPageDelete(pg.page)}>
                              <Trash2 size={12} /> 删页
                            </button>
                          )}
                        </div>
                      </div>
                    </div>
                  );
                })}
              </div>

              {editingPageNum !== null && (
                <div className="by-add-page-box" style={{ marginTop: 10 }}>
                  <strong>单页改词重画 · 第 {editingPageNum} 页（严格先更新 prompts/NN-*.md 再按首图参考链重画）</strong>
                  <Field label="快速修改意见（可选，追加到 Prompt）">
                    <input value={editNoteDraft} placeholder="例如：把标题字号放大、右侧增加一个对比打勾图标" onChange={(e) => setEditNoteDraft(e.target.value)} />
                  </Field>
                  <Field label="完整 Prompt 文件内容（prompts/NN-*.md）">
                    <textarea rows={6} value={editPromptDraft} onChange={(e) => setEditPromptDraft(e.target.value)} />
                  </Field>
                  <div className="button-row">
                    <button type="button" className="primary small" disabled={busy} onClick={() => void runPageEdit(editingPageNum)}>
                      <RefreshCw size={12} /> {busy ? "重画中…" : "更新 Prompt 并重画此页"}
                    </button>
                    <button type="button" className="small" onClick={() => setEditingPageNum(null)}>取消</button>
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {/* ===================== 2. baoyu-infographic (20 x 17) ===================== */}
      {activeSkill === "baoyu-infographic" && (
        <div className="mf-step-card">
          <div className="mf-step-head" style={{ flexWrap: "wrap", gap: 8 }}>
            <strong>宝玉高密度信息图（20 种布局 × 17 种风格 · 逐字保留原文数据）</strong>
            <div className="button-row" style={{ gap: 6 }}>
              <button type="button" className="small" disabled={busy || anyRunning} onClick={() => void planInfographic(false)}>
                <Wand2 size={13} /> 提取原文数据 & 推荐组合
              </button>
              <button type="button" className="primary small" disabled={busy || anyRunning || !imageGenReady} onClick={() => void planInfographic(true)}>
                <Sparkles size={13} /> 一键规划并生成信息图
              </button>
            </div>
          </div>

          {!!infSec.plan?.recommendations?.length && (
            <div className="mf-rec-grid" style={{ marginBottom: 10 }}>
              {infSec.plan.recommendations.map((r: Row, i: number) => (
                <button
                  key={i}
                  type="button"
                  className={`mf-rec-card${infoLayout === r.layout && infoStyle === r.style ? " is-active" : ""}`}
                  onClick={() => {
                    setInfoLayout(String(r.layout));
                    setInfoStyle(String(r.style));
                  }}
                >
                  <strong>{r.layout} × {r.style}</strong>
                  <small>{r.reason}</small>
                </button>
              ))}
            </div>
          )}

          <div className="by-grid-2">
            <Field label="信息架构布局（全部 20 种）">
              <AdaptiveSelect ariaLabel="信息图布局" value={infoLayout} options={infoLayoutOpts} disabled={busy || anyRunning} onChange={setInfoLayout} />
            </Field>
            <Field label="视觉美术风格（全部 17 种）">
              <AdaptiveSelect ariaLabel="信息图风格" value={infoStyle} options={infoStyleOpts} disabled={busy || anyRunning} onChange={setInfoStyle} />
            </Field>
          </div>
          <div className="by-grid-2">
            <Field label="输出画幅">
              <AdaptiveSelect
                ariaLabel="信息图画幅"
                value={infoAspect}
                disabled={busy || anyRunning}
                options={(catalog?.infographic?.aspects || []).map((a: Row) => ({ value: a.id, label: a.name }))}
                onChange={setInfoAspect}
              />
            </Field>
            <Field label="水印（可选）">
              <input value={infoWatermark} placeholder="留空不加水印" disabled={busy || anyRunning} onChange={(e) => setInfoWatermark(e.target.value)} />
            </Field>
          </div>

          <div className="mf-step-footer">
            <button type="button" className="primary" disabled={busy || anyRunning || !imageGenReady} onClick={() => void generateInfographic()}>
              <Sparkles size={14} />
              {infSec.status === "running" ? "正在生成高清信息图…" : "生成高清信息图（infographic.png）"}
            </button>
          </div>

          {infSec.status === "running" && (
            <div className="job-progress-box" style={{ marginTop: 10 }}>
              <div className="job-progress-head">
                <span>{infSec.stage || "正在调用图像模型生成信息图…"}</span>
                <strong>{Math.round(infSec.progress || 20)}%</strong>
              </div>
              <progress max={100} value={Math.round(infSec.progress || 20)} />
            </div>
          )}
          {infSec.status === "failed" && infSec.error && <div className="mofang-alert is-error">{infSec.error}</div>}

          {infSec.result?.preview_url && (
            <div className="by-single-result">
              <img
                src={infSec.result.preview_url}
                alt={infSec.result.label}
                style={{ cursor: "zoom-in" }}
                onClick={() => setZoomImg({ src: infSec.result.preview_url, alt: infSec.result.label })}
              />
              <div className="button-row" style={{ marginTop: 8 }}>
                <button type="button" className="primary small" disabled={attaching} onClick={() => void attachImages("infographic", [infSec.result.filename], "image")}>
                  <Check size={13} /> 关联到图文贴配图
                </button>
                <button type="button" className="small" disabled={attaching} onClick={() => void attachImages("infographic", [infSec.result.filename], "cover")}>
                  设为首图封面
                </button>
              </div>
            </div>
          )}
        </div>
      )}

      {/* ===================== 3. baoyu-cover-image (6 Dimensions) ===================== */}
      {activeSkill === "baoyu-cover-image" && (
        <div className="mf-step-card">
          <div className="mf-step-head" style={{ flexWrap: "wrap", gap: 8 }}>
            <strong>宝玉六维封面生成器（6 构图 × 9 色板 × 6 渲染 × 4 文字 × 3 情绪 × 4 字体）</strong>
            {covSec.recommendation?.reason && <small className="muted">智能推荐：{covSec.recommendation.reason}</small>}
          </div>

          <div className="by-grid-2">
            <Field label="封面主标题（严格原样排印）">
              <input value={covTitle} disabled={busy || anyRunning} onChange={(e) => setCovTitle(e.target.value)} />
            </Field>
            <Field label="副标题（可选）">
              <input value={covSubtitle} placeholder="用于 title-subtitle / text-rich 模式" disabled={busy || anyRunning} onChange={(e) => setCovSubtitle(e.target.value)} />
            </Field>
          </div>

          <div className="by-grid-3">
            <Field label="1. 构图类型（Type · 6）">
              <AdaptiveSelect ariaLabel="封面构图类型" value={covType} disabled={busy || anyRunning} options={(catalog?.cover?.types || []).map((x: Row) => ({ value: x.id, label: x.name }))} onChange={setCovType} />
            </Field>
            <Field label="2. 配色色板（Palette · 9）">
              <AdaptiveSelect ariaLabel="封面色板" value={covPalette} disabled={busy || anyRunning} options={(catalog?.cover?.palettes || []).map((x: Row) => ({ value: x.id, label: x.name }))} onChange={setCovPalette} />
            </Field>
            <Field label="3. 渲染质感（Rendering · 6）">
              <AdaptiveSelect ariaLabel="封面渲染质感" value={covRendering} disabled={busy || anyRunning} options={(catalog?.cover?.renderings || []).map((x: Row) => ({ value: x.id, label: x.name }))} onChange={setCovRendering} />
            </Field>
            <Field label="4. 文字密度（Text · 4）">
              <AdaptiveSelect ariaLabel="封面文字密度" value={covTextLevel} disabled={busy || anyRunning} options={(catalog?.cover?.text_levels || []).map((x: Row) => ({ value: x.id, label: x.name }))} onChange={setCovTextLevel} />
            </Field>
            <Field label="5. 情绪张力（Mood · 3）">
              <AdaptiveSelect ariaLabel="封面情绪张力" value={covMood} disabled={busy || anyRunning} options={(catalog?.cover?.moods || []).map((x: Row) => ({ value: x.id, label: x.name }))} onChange={setCovMood} />
            </Field>
            <Field label="6. 字体气质（Font · 4）">
              <AdaptiveSelect ariaLabel="封面字体气质" value={covFont} disabled={busy || anyRunning} options={(catalog?.cover?.fonts || []).map((x: Row) => ({ value: x.id, label: x.name }))} onChange={setCovFont} />
            </Field>
          </div>

          <div className="by-grid-3">
            <Field label="画幅比例（6 种）">
              <AdaptiveSelect ariaLabel="封面画幅比例" value={covAspect} disabled={busy || anyRunning} options={(catalog?.cover?.aspects || []).map((x: Row) => ({ value: x.id, label: x.name }))} onChange={setCovAspect} />
            </Field>
            <Field label="水印（可选）">
              <input value={covWatermark} placeholder="留空不加水印" disabled={busy || anyRunning} onChange={(e) => setCovWatermark(e.target.value)} />
            </Field>
            <Field label="视觉参考图（--ref，可选）">
              <div className="button-row">
                <input
                  ref={refInputRef}
                  type="file"
                  accept="image/png,image/jpeg,image/webp"
                  style={{ display: "none" }}
                  onChange={(e) => {
                    const f = e.target.files?.[0] || null;
                    e.target.value = "";
                    void uploadCoverRef(f);
                  }}
                />
                <button type="button" className="small" disabled={busy || anyRunning} onClick={() => refInputRef.current?.click()}>
                  {covRefFile ? `已传：${covRefFile}` : "上传参考图"}
                </button>
                {covRefFile && (
                  <button type="button" className="text-button small" onClick={() => setCovRefFile("")}>清除</button>
                )}
              </div>
            </Field>
          </div>

          <div className="mf-step-footer">
            <button type="button" className="primary" disabled={busy || anyRunning || !imageGenReady} onClick={() => void generateCover()}>
              <Sparkles size={14} />
              {covSec.status === "running" ? "正在生成六维封面…" : "生成六维高清封面（cover.png）"}
            </button>
          </div>

          {covSec.status === "running" && (
            <div className="job-progress-box" style={{ marginTop: 10 }}>
              <div className="job-progress-head">
                <span>{covSec.stage || "正在调用图像模型生成封面…"}</span>
                <strong>{Math.round(covSec.progress || 20)}%</strong>
              </div>
              <progress max={100} value={Math.round(covSec.progress || 20)} />
            </div>
          )}
          {covSec.status === "failed" && covSec.error && <div className="mofang-alert is-error">{covSec.error}</div>}

          {covSec.result?.preview_url && (
            <div className="by-single-result">
              <img
                src={covSec.result.preview_url}
                alt={covSec.result.label}
                style={{ cursor: "zoom-in" }}
                onClick={() => setZoomImg({ src: covSec.result.preview_url, alt: covSec.result.label })}
              />
              <div className="button-row" style={{ marginTop: 8 }}>
                <button type="button" className="primary small" disabled={attaching} onClick={() => void attachImages("cover", [covSec.result.filename], "cover")}>
                  <Check size={13} /> 设为图文贴首图封面
                </button>
                <button type="button" className="small" disabled={attaching} onClick={() => void attachImages("cover", [covSec.result.filename], "image")}>
                  加入图文贴配图列表
                </button>
              </div>
            </div>
          )}
        </div>
      )}

      <ImageLightbox image={zoomImg} onClose={() => setZoomImg(null)} />
    </section>
  );
}
