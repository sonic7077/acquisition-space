import { useCallback, useEffect, useRef, useState } from "react";
import { Check, LayoutTemplate, Sparkles } from "lucide-react";
import { api, post, type Row } from "../api";
import { Field, getError } from "../components/ui";
import CartoonLoading from "../components/CartoonLoading";
import ImageLightbox from "../components/ImageLightbox";
import UnifiedMediaStudioPanel from "../components/UnifiedMediaStudioPanel";
import type { Ctx } from "../context";

type PresetStyle = { id: "editorial" | "grid"; name: string; description: string };
type PresetPalette = { id: string; name: string; style_hint: string; swatch: string[] };
type CardPreview = {
  filename: string;
  role: "cover" | "cover2" | "image";
  ratio: string;
  dimensions?: number[];
  label: string;
  preview_url: string;
};

export default function SocialCardPanel({
  draft,
  run,
  variant,
  onAttached,
}: {
  draft: Row;
  run: Ctx["run"];
  variant: "wechat" | "tietu" | "moments";
  onAttached: () => void;
}) {
  const [styles, setStyles] = useState<PresetStyle[]>([]);
  const [palettes, setPalettes] = useState<PresetPalette[]>([]);
  const [loadingInit, setLoadingInit] = useState(true);
  const [style, setStyle] = useState<"editorial" | "grid">("editorial");
  const [palette, setPalette] = useState("bone_vermilion");

  const [includePair, setIncludePair] = useState(true);
  const [infoCount, setInfoCount] = useState(2);
  const [infoRatio, setInfoRatio] = useState<"16:9" | "4:3">("16:9");
  const [pageCount, setPageCount] = useState(5);
  const [momentsSingle, setMomentsSingle] = useState(false);
  const [coverTitle, setCoverTitle] = useState(String(draft.title || draft.cover || ""));
  const [shortTitle, setShortTitle] = useState("");
  const [useExistingPhoto, setUseExistingPhoto] = useState(true);
  const [hasExistingPhoto, setHasExistingPhoto] = useState(false);

  const [job, setJob] = useState<Row | null>(null);
  const [selectedFiles, setSelectedFiles] = useState<string[]>([]);
  const [autoSelectedJobId, setAutoSelectedJobId] = useState("");
  const [zoomItem, setZoomItem] = useState<CardPreview | null>(null);
  const [busy, setBusy] = useState(false);
  const [attaching, setAttaching] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [studioMode, setStudioMode] = useState<"unified" | "classic">("unified");
  const [initialModeResolved, setInitialModeResolved] = useState(false);
  const [treeStats, setTreeStats] = useState<{ nodeCount: number; activeCount: number }>({ nodeCount: 0, activeCount: 0 });
  const userToggledModeRef = useRef(false);
  const handleTreeStatsChange = useCallback((stats: { nodeCount: number; activeCount: number }) => {
    setTreeStats((prev) =>
      prev.nodeCount === stats.nodeCount && prev.activeCount === stats.activeCount ? prev : stats,
    );
  }, []);

  useEffect(() => {
    let active = true;
    setLoadingInit(true);
    Promise.all([
      api<{ styles: PresetStyle[]; palettes: PresetPalette[] }>("/assets/cards/presets"),
      api<Row>(`/assets/cards/${draft.id}/status?version=${draft.version}`),
    ])
      .then(([presetRes, statusRes]) => {
        if (!active) return;
        setStyles(presetRes.styles || []);
        setPalettes(presetRes.palettes || []);
        setHasExistingPhoto(Boolean(statusRes.has_existing_photo));
        if (statusRes.default_cover_title) setCoverTitle(String(statusRes.default_cover_title));
        if (statusRes.default_short_title) setShortTitle(String(statusRes.default_short_title));
        const loadedJob = statusRes.job || null;
        setJob(loadedJob);
        if (loadedJob?.previews?.length) {
          setSelectedFiles(loadedJob.previews.map((p: CardPreview) => p.filename));
          setAutoSelectedJobId(loadedJob.id);
        }
        const ts = statusRes.tree_summary || {};
        const treeNodeCount = Number(ts.node_count || 0);
        const treeActiveCount = Number(ts.active_count || 0);
        const treeLatestAt = String(ts.latest_at || "");
        setTreeStats({ nodeCount: treeNodeCount, activeCount: treeActiveCount });
        if (!userToggledModeRef.current) {
          const classicActive = Boolean(loadedJob && ["queued", "running"].includes(String(loadedJob.status || "")));
          const classicHasData = Boolean(
            classicActive ||
              (Array.isArray(loadedJob?.previews) && loadedJob.previews.length > 0) ||
              loadedJob?.status === "failed",
          );
          const classicLatestAt = String(loadedJob?.updated_at || "");
          let nextMode: "unified" | "classic" = "unified";
          if (treeActiveCount > 0 && !classicActive) nextMode = "unified";
          else if (classicActive && treeActiveCount === 0) nextMode = "classic";
          else if (classicActive && treeActiveCount > 0) nextMode = classicLatestAt > treeLatestAt ? "classic" : "unified";
          else if (treeNodeCount > 0 && !classicHasData) nextMode = "unified";
          else if (classicHasData && treeNodeCount === 0) nextMode = "classic";
          else if (classicHasData && treeNodeCount > 0) nextMode = classicLatestAt > treeLatestAt ? "classic" : "unified";
          setStudioMode(nextMode);
        }
        setInitialModeResolved(true);
      })
      .catch((err) => {
        if (active) {
          setError(getError(err));
          setInitialModeResolved(true);
        }
      })
      .finally(() => {
        if (active) setLoadingInit(false);
      });
    return () => { active = false; };
  }, [draft.id, draft.version]);

  const running = Boolean(job && ["queued", "running"].includes(job.status));

  useEffect(() => {
    if (!running) return;
    let active = true;
    const timer = window.setInterval(() => {
      api<Row>(`/assets/cards/${draft.id}/status?version=${draft.version}`, { cache: "no-store" })
        .then((res) => {
          if (!active) return;
          const next = res.job || null;
          setJob(next);
          if (next?.status === "ready" && next.previews?.length && next.id !== autoSelectedJobId) {
            setSelectedFiles(next.previews.map((p: CardPreview) => p.filename));
            setAutoSelectedJobId(next.id);
          }
        })
        .catch(() => {});
    }, 900);
    return () => { active = false; window.clearInterval(timer); };
  }, [running, draft.id, draft.version, autoSelectedJobId]);

  function resolveMode(): "carousel" | "wechat_pair" | "wechat_full" | "wechat_info" | "moments_card" {
    if (variant === "wechat") {
      if (includePair && infoCount > 0) return "wechat_full";
      if (includePair) return "wechat_pair";
      return "wechat_info";
    }
    if (variant === "moments") {
      return momentsSingle ? "moments_card" : "carousel";
    }
    return "carousel";
  }

  const canGenerate = variant === "wechat" ? (includePair || infoCount > 0) : true;

  async function generate() {
    if (busy || running || attaching || !canGenerate) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const mode = resolveMode();
      const res = await post(`/assets/cards/${draft.id}/generate`, {
        version: draft.version,
        mode,
        style,
        palette,
        page_count: pageCount,
        info_count: infoCount,
        info_ratio: infoRatio,
        cover_title: coverTitle.trim(),
        short_title: shortTitle.trim(),
        use_existing_photo: useExistingPhoto,
      });
      if (res?.job) {
        setJob(res.job);
        if (res.job.status === "ready" && res.job.previews?.length) {
          setSelectedFiles(res.job.previews.map((p: CardPreview) => p.filename));
          setAutoSelectedJobId(res.job.id);
        }
      }
    } catch (err) {
      setError(getError(err));
    } finally {
      setBusy(false);
    }
  }

  function toggleFile(filename: string) {
    setSelectedFiles((prev) =>
      prev.includes(filename) ? prev.filter((f) => f !== filename) : [...prev, filename],
    );
  }

  async function attachSelected() {
    if (!job?.id || !selectedFiles.length || attaching || running) return;
    setAttaching(true);
    setError("");
    setNotice("");
    try {
      const res = await run(async () => {
        try {
          return await post(`/assets/cards/${job.id}/attach`, { filenames: selectedFiles });
        } catch (err) {
          setError(getError(err));
          throw err;
        }
      }, `已关联 ${selectedFiles.length} 张排版卡片到当前稿件`);
      if (res?.job) setJob(res.job);
      setNotice(`已成功关联 ${selectedFiles.length} 张高清排版卡片到当前稿件，可在下方调整图文顺序。`);
      onAttached();
    } finally {
      setAttaching(false);
    }
  }

  const previews: CardPreview[] = job?.previews || [];
  const attachedSet = new Set<string>(job?.attached_filenames || []);
  const pct = Math.max(0, Math.min(100, Math.round(job?.progress ?? 0)));

  const headingText =
    variant === "wechat"
      ? "公众号双比例封面对 + 正文信息卡"
      : variant === "moments"
        ? "朋友圈金句/要点排版卡片"
        : "图文贴文案一键排版组图（3:4）";

  const introText =
    variant === "wechat"
      ? "纯文字精准渲染、零生图费用、秒出高清 PNG：一次产出 2.35:1 头条主封面（1800×766）+ 1:1 短标题分享方图（1080×1080），并可按需附加正文结构化信息卡。"
      : variant === "moments"
        ? "自动提炼朋友圈文案的核心观点与清单，零费用秒出高辨识度卡片，告别纯文字刷屏；可按需切换单张要点卡或多张卡片组图。"
        : "自动将图文文案拆解为「封面卡 + 误区对比 + 关键数据 + 要点拆解 + 总结清单」，零生图费用秒出 3:4（1080×1440）高清组图，支持预览后勾选关联。";

  const unifiedTabSuffix = treeStats.activeCount > 0
    ? (treeStats.nodeCount > 0 ? ` · ${treeStats.nodeCount}版 · 生成中` : " · 生成中")
    : (treeStats.nodeCount > 0 ? ` · ${treeStats.nodeCount}版` : "");
  const classicCardParts: string[] = [];
  if (previews.length > 0) classicCardParts.push(`${previews.length}张`);
  if (running) classicCardParts.push("生成中");
  const classicTabSuffix = classicCardParts.length > 0 ? ` · ${classicCardParts.join(" · ")}` : "";

  return (
    <section className="ai-media-box" aria-label={headingText}>
      <div className="ai-media-head" style={{ flexWrap: "wrap", gap: 8 }}>
        <strong><LayoutTemplate size={15} /> {headingText}</strong>
        <div className="ums-seg-group" role="tablist" aria-label="制作模式切换">
          <button
            type="button"
            role="tab"
            aria-selected={studioMode === "unified"}
            className={`ums-seg-btn${studioMode === "unified" ? " is-active" : ""}`}
            onClick={() => {
              userToggledModeRef.current = true;
              setInitialModeResolved(true);
              setStudioMode("unified");
            }}
          >
            ⚡ 统一工作台（版本树 · 0 AI 换肤）{unifiedTabSuffix}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={studioMode === "classic"}
            className={`ums-seg-btn${studioMode === "classic" ? " is-active" : ""}`}
            onClick={() => {
              userToggledModeRef.current = true;
              setInitialModeResolved(true);
              setStudioMode("classic");
            }}
          >
            经典快捷排版{classicTabSuffix}
          </button>
        </div>
      </div>

      {!initialModeResolved ? (
        <CartoonLoading compact text="正在加载排版工作台，请稍等…" />
      ) : studioMode === "unified" ? (
        <UnifiedMediaStudioPanel
          draftId={String(draft.id)}
          version={Number(draft.version || 1)}
          modality="card"
          run={run}
          onAttached={onAttached}
          onTreeStatsChange={handleTreeStatsChange}
        />
      ) : (
        <>
          <p className="muted" style={{ margin: "2px 0 8px", fontSize: 12, lineHeight: 1.6 }}>
            {introText}
          </p>

          {loadingInit ? (
        <CartoonLoading compact text="正在加载排版模板与配色方案，请稍等…" />
      ) : (
        <div className="ai-media-controls">
          <div className="social-style-grid" role="radiogroup" aria-label="版式风格">
            {styles.map((st) => {
              const active = style === st.id;
              return (
                <button
                  key={st.id}
                  type="button"
                  role="radio"
                  aria-checked={active}
                  disabled={busy || running || attaching}
                  className={`social-style-pill${active ? " is-active" : ""}`}
                  onClick={() => setStyle(st.id)}
                >
                  <strong>{st.name}</strong>
                  <small>{st.description}</small>
                </button>
              );
            })}
          </div>

          <div className="social-palette-row" role="radiogroup" aria-label="配色方案">
            {palettes.map((pal) => {
              const active = palette === pal.id;
              return (
                <button
                  key={pal.id}
                  type="button"
                  role="radio"
                  aria-checked={active}
                  disabled={busy || running || attaching}
                  className={`social-palette-chip${active ? " is-active" : ""}`}
                  onClick={() => setPalette(pal.id)}
                >
                  <span className="social-swatch" aria-hidden="true">
                    {pal.swatch.map((hex, i) => (
                      <i key={i} style={{ background: hex }} />
                    ))}
                  </span>
                  <span>{pal.name}</span>
                </button>
              );
            })}
          </div>

          {variant === "wechat" && (
            <>
              <label className="check-row" style={{ margin: 0 }}>
                <input
                  type="checkbox"
                  checked={includePair}
                  disabled={busy || running || attaching}
                  onChange={(e) => setIncludePair(e.target.checked)}
                />
                生成 2.35:1 头条主封面 + 1:1 分享方图（双封面联动）
              </label>
              <div className="ai-media-grid">
                <Field label="正文结构化信息卡">
                  <select
                    value={infoCount}
                    disabled={busy || running || attaching}
                    onChange={(e) => setInfoCount(Number(e.target.value))}
                  >
                    <option value={0}>不生成正文信息卡</option>
                    <option value={1}>1 张正文信息卡</option>
                    <option value={2}>2 张正文信息卡（推荐）</option>
                    <option value={3}>3 张正文信息卡</option>
                  </select>
                </Field>
                <Field label="正文信息卡比例">
                  <select
                    value={infoRatio}
                    disabled={busy || running || attaching || infoCount === 0}
                    onChange={(e) => setInfoRatio(e.target.value as "16:9" | "4:3")}
                  >
                    <option value="16:9">16:9 横图（1600×900）</option>
                    <option value="4:3">4:3 横图（1200×900）</option>
                  </select>
                </Field>
              </div>
              {includePair && (
                <div className="ai-media-grid">
                  <Field label="主封面标题（2.35:1）">
                    <input
                      value={coverTitle}
                      maxLength={120}
                      disabled={busy || running || attaching}
                      placeholder="留空自动取稿件标题"
                      onChange={(e) => setCoverTitle(e.target.value)}
                    />
                  </Field>
                  <Field label="1:1 方图短标题（4–12字）">
                    <input
                      value={shortTitle}
                      maxLength={40}
                      disabled={busy || running || attaching}
                      placeholder="已自动提炼核心短标题，可直接微调"
                      onChange={(e) => setShortTitle(e.target.value)}
                    />
                  </Field>
                </div>
              )}
            </>
          )}

          {variant === "tietu" && (
            <div className="ai-media-grid">
              <Field label="卡片组图张数（3:4 竖图）">
                <select
                  value={pageCount}
                  disabled={busy || running || attaching}
                  onChange={(e) => setPageCount(Number(e.target.value))}
                >
                  {[3, 4, 5, 6, 7, 8].map((n) => (
                    <option key={n} value={n}>{n} 张组图{n === 5 ? "（推荐）" : ""}</option>
                  ))}
                </select>
              </Field>
              <Field label="首张封面标题（可选修改）">
                <input
                  value={coverTitle}
                  maxLength={120}
                  disabled={busy || running || attaching}
                  placeholder="留空自动使用稿件标题"
                  onChange={(e) => setCoverTitle(e.target.value)}
                />
              </Field>
            </div>
          )}

          {variant === "moments" && (
            <>
              <div className="ai-media-grid">
                <Field label="朋友圈卡片形式">
                  <select
                    value={momentsSingle ? "single" : "deck"}
                    disabled={busy || running || attaching}
                    onChange={(e) => {
                      const single = e.target.value === "single";
                      setMomentsSingle(single);
                      if (!single && pageCount < 3) setPageCount(5);
                    }}
                  >
                    <option value="deck">多张干货卡片组图（3:4，推荐）</option>
                    <option value="single">单张金句/要点卡（3:4）</option>
                  </select>
                </Field>
                {!momentsSingle ? (
                  <Field label="组图张数">
                    <select
                      value={pageCount}
                      disabled={busy || running || attaching}
                      onChange={(e) => setPageCount(Number(e.target.value))}
                    >
                      {[3, 4, 5, 6].map((n) => (
                        <option key={n} value={n}>{n} 张卡片{n === 5 ? "（推荐）" : ""}</option>
                      ))}
                    </select>
                  </Field>
                ) : (
                  <Field label="卡片主标题（可选修改）">
                    <input
                      value={coverTitle}
                      maxLength={120}
                      disabled={busy || running || attaching}
                      placeholder="留空自动使用稿件标题"
                      onChange={(e) => setCoverTitle(e.target.value)}
                    />
                  </Field>
                )}
              </div>
              {!momentsSingle && (
                <Field label="首张封面标题（可选修改）">
                  <input
                    value={coverTitle}
                    maxLength={120}
                    disabled={busy || running || attaching}
                    placeholder="留空自动使用稿件标题"
                    onChange={(e) => setCoverTitle(e.target.value)}
                  />
                </Field>
              )}
            </>
          )}

          <label className="check-row" style={{ margin: 0, fontSize: 12 }}>
            <input
              type="checkbox"
              checked={useExistingPhoto}
              disabled={busy || running || attaching}
              onChange={(e) => setUseExistingPhoto(e.target.checked)}
            />
            <span>
              自动嵌入已关联实拍图到封面
              {hasExistingPhoto ? (
                <small className="muted">（已检测到可用配图）</small>
              ) : (
                <small className="muted">（当前无已有配图，将采用纯文字封面）</small>
              )}
            </span>
          </label>

          <div className="ai-cover-action-bar">
            <button
              type="button"
              className="primary"
              disabled={busy || running || attaching || !canGenerate}
              onClick={generate}
            >
              <Sparkles size={14} />
              {running
                ? `正在排版渲染（${pct}%）…`
                : busy
                  ? "正在提交…"
                  : previews.length
                    ? "换配色/版式重新排版"
                    : "一键生成排版卡片"}
            </button>
          </div>
        </div>
      )}

      {error && <p className="error-text" role="alert">{error}</p>}
      {job?.status === "failed" && <p className="error-text" role="alert">{job.error || "排版失败，请稍后重试"}</p>}
      {notice && <p className="muted" role="status">{notice}</p>}

      {running && (
        <div className="job-progress-box" role="status" aria-live="polite">
          <div className="job-progress-head">
            <span>{job?.stage || "正在排版渲染高清卡片…"}</span>
            <strong>{pct}%</strong>
          </div>
          <progress max={100} value={pct} aria-label="卡片排版渲染进度" />
        </div>
      )}

      {!!previews.length && !running && (
        <div className="web-candidates-wrap">
          <div className="button-row" style={{ justifyContent: "space-between", marginBottom: 8, flexWrap: "wrap" }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <small className="muted">已生成 {previews.length} 张（已选 {selectedFiles.length} 张）</small>
              <button
                type="button"
                className="text-button"
                disabled={attaching}
                onClick={() => setSelectedFiles(previews.map((p) => p.filename))}
              >
                全选
              </button>
              <button
                type="button"
                className="text-button"
                disabled={attaching || !selectedFiles.length}
                onClick={() => setSelectedFiles([])}
              >
                清空
              </button>
            </div>
            <button
              type="button"
              className="primary"
              disabled={!selectedFiles.length || attaching}
              onClick={attachSelected}
            >
              <Check size={14} />
              {attaching ? "正在关联…" : `关联所选卡片（${selectedFiles.length}）`}
            </button>
          </div>
          <div className="ai-thumb-grid">
            {previews.map((item) => {
              const picked = selectedFiles.includes(item.filename);
              const attached = attachedSet.has(item.filename);
              const roleText =
                item.role === "cover" ? "主封面" : item.role === "cover2" ? "方图封面" : "图文卡片";
              return (
                <div
                  key={item.filename}
                  className={`ai-thumb-card social-card-tile${picked ? " is-picked" : ""}`}
                >
                  <div
                    className="web-pick-img-wrap social-card-img-wrap"
                    role="button"
                    tabIndex={0}
                    title="点击放大查看高清大图"
                    aria-label={`放大预览 ${item.label}`}
                    style={{ cursor: "zoom-in" }}
                    onClick={() => setZoomItem(item)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        setZoomItem(item);
                      }
                    }}
                  >
                    <img src={item.preview_url} alt={item.label} loading="lazy" />
                    {picked && <span className="web-pick-badge">已选</span>}
                    {attached && !picked && <span className="web-pick-badge is-attached">已关联</span>}
                  </div>
                  <label className="web-pick-meta social-card-select-row">
                    <span style={{ display: "flex", alignItems: "center", gap: 6 }}>
                      <input
                        type="checkbox"
                        checked={picked}
                        disabled={attaching}
                        onChange={() => toggleFile(item.filename)}
                      />
                      <strong title={item.label}>{item.label}</strong>
                    </span>
                    <small className="muted">
                      {roleText} · {item.ratio}
                      {item.dimensions?.length ? ` · ${item.dimensions.join("×")}` : ""}
                      {attached ? " · 已关联" : ""}
                    </small>
                  </label>
                </div>
              );
            })}
          </div>
        </div>
      )}

      <ImageLightbox
        image={
          zoomItem
            ? {
                src: zoomItem.preview_url,
                alt: zoomItem.label,
                subtitle: `${zoomItem.ratio}${zoomItem.dimensions?.length ? ` · ${zoomItem.dimensions.join("×")}` : ""}`,
              }
            : null
        }
        onClose={() => setZoomItem(null)}
      />
        </>
      )}
    </section>
  );
}
