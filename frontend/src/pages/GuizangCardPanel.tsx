import { useEffect, useMemo, useState } from "react";
import {
  Check,
  Code2,
  FolderOpen,
  Globe,
  Image as ImageIcon,
  Palette,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  X,
  ZoomIn,
} from "lucide-react";
import { api, post, type Row } from "../api";
import { Field, getError } from "../components/ui";
import CartoonLoading from "../components/CartoonLoading";
import type { Ctx } from "../context";

type GuizangTheme = {
  id: string;
  name: string;
  en_name?: string;
  family: "magazine" | "swiss";
  description: string;
  paper: string;
  ink: string;
  accent: string;
  accent_on: string;
  contrast?: string;
};

type GuizangRecipe = {
  id: string;
  name: string;
  family: "magazine" | "swiss";
  media_types: string[];
  ratio: string;
  structure_type: string;
  description: string;
};

type BrandPreset = { hex: string; label: string };

type PreviewItem = {
  filename: string;
  role: "cover" | "cover2" | "image";
  ratio: string;
  dimensions?: number[];
  label: string;
  recipe?: string;
  structure_type?: string;
  media_channel?: string;
  preview_url: string;
};

export default function GuizangCardPanel({
  draft,
  run,
  mediaType,
  onAttached,
}: {
  draft: Row;
  run: Ctx["run"];
  mediaType: "wechat" | "tietu" | "moments" | "video";
  onAttached: () => void;
}) {
  const [loadingInit, setLoadingInit] = useState(true);
  const [themes, setThemes] = useState<GuizangTheme[]>([]);
  const [recipes, setRecipes] = useState<GuizangRecipe[]>([]);
  const [brandPresets, setBrandPresets] = useState<BrandPreset[]>([]);
  const [skillInstalled, setSkillInstalled] = useState(true);
  const [runtimeInfo, setRuntimeInfo] = useState<Row | null>(null);

  const [family, setFamily] = useState<"magazine" | "swiss">("magazine");
  const [themeId, setThemeId] = useState("indigo-porcelain");
  const [brandHex, setBrandHex] = useState("");
  const [brandInfo, setBrandInfo] = useState<Row | null>(null);
  const [recipeId, setRecipeId] = useState("");
  const [pageCount, setPageCount] = useState(5);
  const [infoCount, setInfoCount] = useState(2);
  const [coverTitle, setCoverTitle] = useState(String(draft.cover || draft.title || ""));
  const [shortTitle, setShortTitle] = useState("");
  const [saveToKb, setSaveToKb] = useState(true);

  // Knowledge base image library picker state
  const [showKbPicker, setShowKbPicker] = useState(false);
  const [kbImages, setKbImages] = useState<Row[]>([]);
  const [kbLoading, setKbLoading] = useState(false);
  const [kbFilter, setKbFilter] = useState("all");
  const [selectedCoverKbId, setSelectedCoverKbId] = useState("");
  const [directKbIds, setDirectKbIds] = useState<string[]>([]);
  const [attachingKb, setAttachingKb] = useState(false);
  const [webQuery, setWebQuery] = useState("");
  const [searchingWeb, setSearchingWeb] = useState(false);

  const [job, setJob] = useState<Row | null>(null);
  const [selectedFiles, setSelectedFiles] = useState<string[]>([]);
  const [autoSelectedJobId, setAutoSelectedJobId] = useState("");
  const [zoomItem, setZoomItem] = useState<PreviewItem | null>(null);
  const [busy, setBusy] = useState(false);
  const [attaching, setAttaching] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  useEffect(() => {
    let active = true;
    setLoadingInit(true);
    Promise.all([
      api<Row>("/assets/guizang-cards/meta"),
      api<Row>(`/assets/guizang-cards/${draft.id}/status?version=${draft.version}`),
    ])
      .then(([metaRes, statusRes]) => {
        if (!active) return;
        const allThemes: GuizangTheme[] = metaRes.themes || [];
        const allRecipes: GuizangRecipe[] = metaRes.recipes || [];
        setThemes(allThemes);
        setRecipes(allRecipes);
        setBrandPresets(metaRes.brand_presets || []);
        setSkillInstalled(Boolean(metaRes.installed ?? true));
        setRuntimeInfo(metaRes.runtime || null);

        const matchingRecipes = allRecipes.filter((r) => r.media_types.includes(mediaType));
        const defaultRecipe = matchingRecipes[0];
        if (defaultRecipe) {
          setRecipeId(defaultRecipe.id);
          setFamily(defaultRecipe.family);
          setThemeId(defaultRecipe.family === "swiss" ? "ikb" : "indigo-porcelain");
        }
        if (statusRes.default_cover_title) setCoverTitle(String(statusRes.default_cover_title));
        if (statusRes.default_short_title) setShortTitle(String(statusRes.default_short_title));
        const loadedJob = statusRes.job || null;
        setJob(loadedJob);
        if (loadedJob?.previews?.length) {
          setSelectedFiles(loadedJob.previews.map((p: PreviewItem) => p.filename));
          setAutoSelectedJobId(loadedJob.id);
        }
      })
      .catch((err) => {
        if (active) setError(getError(err));
      })
      .finally(() => {
        if (active) setLoadingInit(false);
      });
    return () => { active = false; };
  }, [draft.id, draft.version, mediaType]);

  function loadKbImages() {
    setKbLoading(true);
    return api<Row>("/knowledge/images", { cache: "no-store" })
      .then((res) => setKbImages(res.items || []))
      .catch(() => {})
      .finally(() => setKbLoading(false));
  }

  useEffect(() => {
    if (showKbPicker && kbImages.length === 0) {
      void loadKbImages();
    }
  }, [showKbPicker]);

  const running = Boolean(job && ["queued", "running"].includes(job.status));

  useEffect(() => {
    if (!running) return;
    let active = true;
    const timer = window.setInterval(() => {
      api<Row>(`/assets/guizang-cards/${draft.id}/status?version=${draft.version}`, { cache: "no-store" })
        .then((res) => {
          if (!active) return;
          const next = res.job || null;
          setJob(next);
          if (next?.status === "ready" && next.previews?.length && next.id !== autoSelectedJobId) {
            setSelectedFiles(next.previews.map((p: PreviewItem) => p.filename));
            setAutoSelectedJobId(next.id);
            if (showKbPicker) void loadKbImages();
          }
        })
        .catch(() => {});
    }, 900);
    return () => { active = false; window.clearInterval(timer); };
  }, [running, draft.id, draft.version, autoSelectedJobId, showKbPicker]);

  const applicableRecipes = useMemo(
    () => recipes.filter((r) => r.media_types.includes(mediaType)),
    [recipes, mediaType],
  );
  const visibleThemes = useMemo(
    () => themes.filter((t) => t.family === family),
    [themes, family],
  );
  const selectedRecipe = applicableRecipes.find((r) => r.id === recipeId) || applicableRecipes[0];
  const isSingleQuote = selectedRecipe?.id === "moments_quote_single";

  function handleFamilyChange(nextFam: "magazine" | "swiss") {
    setFamily(nextFam);
    const firstTheme = themes.find((t) => t.family === nextFam);
    if (firstTheme) setThemeId(firstTheme.id);
    const matchingRecipe = applicableRecipes.find((r) => r.family === nextFam);
    if (matchingRecipe) setRecipeId(matchingRecipe.id);
    if (brandHex) void deriveBrand(brandHex, nextFam);
  }

  function handleRecipeChange(nextId: string) {
    setRecipeId(nextId);
    const rec = applicableRecipes.find((r) => r.id === nextId);
    if (rec && rec.family !== family) {
      setFamily(rec.family);
      const firstTheme = themes.find((t) => t.family === rec.family);
      if (firstTheme) setThemeId(firstTheme.id);
      if (brandHex) void deriveBrand(brandHex, rec.family);
    }
  }

  async function deriveBrand(hex: string, fam: "magazine" | "swiss" = family) {
    setBrandHex(hex);
    if (!hex) {
      setBrandInfo(null);
      return;
    }
    try {
      const res = await post("/assets/guizang-cards/derive-brand", { brand_hex: hex, family: fam });
      setBrandInfo(res);
    } catch (err) {
      setError(getError(err));
    }
  }

  async function generate() {
    if (busy || running || attaching) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await post(`/assets/guizang-cards/${draft.id}/generate`, {
        version: draft.version,
        media_type: mediaType,
        recipe_id: selectedRecipe?.id || "",
        theme_id: themeId,
        family,
        brand_hex: brandHex || null,
        page_count: isSingleQuote ? 1 : pageCount,
        info_count: infoCount,
        cover_title: coverTitle.trim(),
        short_title: shortTitle.trim(),
        kb_image_id: selectedCoverKbId || null,
        save_to_kb: saveToKb,
      });
      if (res?.job) {
        setJob(res.job);
        if (res.job.status === "ready" && res.job.previews?.length) {
          setSelectedFiles(res.job.previews.map((p: PreviewItem) => p.filename));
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
          return await post(`/assets/guizang-cards/${job.id}/attach`, { filenames: selectedFiles });
        } catch (err) {
          setError(getError(err));
          throw err;
        }
      }, `已关联 ${selectedFiles.length} 张归藏社交卡片至当前稿件`);
      if (res?.job) setJob(res.job);
      setNotice(`已成功关联 ${selectedFiles.length} 张归藏高清卡片至当前稿件。`);
      onAttached();
    } finally {
      setAttaching(false);
    }
  }

  async function attachDirectKbImages() {
    if (!directKbIds.length || attachingKb) return;
    setAttachingKb(true);
    setError("");
    setNotice("");
    try {
      await run(
        () => post(`/assets/kb-images/${draft.id}/attach`, {
          version: draft.version,
          image_ids: directKbIds,
          target_role: mediaType === "video" ? "cover" : "auto",
        }),
        `已从知识库存储图库关联 ${directKbIds.length} 张图片至稿件`,
      );
      setDirectKbIds([]);
      setNotice(`已直接从知识库存储图库关联 ${directKbIds.length} 张图片至当前稿件。`);
      onAttached();
    } finally {
      setAttachingKb(false);
    }
  }

  async function searchDraftWebImages() {
    if (searchingWeb) return;
    setSearchingWeb(true);
    setError("");
    setNotice("");
    try {
      const res = await post(`/assets/guizang-cards/${draft.id}/search-images`, {
        query: webQuery.trim(),
        media_type: mediaType,
        limit: 6,
        save_to_kb: true,
      });
      await loadKbImages();
      const cnt = Number(res?.archived || 0);
      if (cnt > 0) {
        if (res.items?.[0]?.id && !selectedCoverKbId) {
          setSelectedCoverKbId(String(res.items[0].id));
        }
        setNotice(`已通过归藏精选版权瀑布流（StockSnap CC0 / Pexels / Unsplash）检索并归档 ${cnt} 张高匹配配图至存储图库，并默认选中第 1 张作为封面配图。`);
      } else {
        setNotice("未检索到新的清晰无水印图片，请尝试更换或简化关键词。");
      }
    } catch (err) {
      setError(getError(err));
    } finally {
      setSearchingWeb(false);
    }
  }

  const previews: PreviewItem[] = job?.previews || [];
  const attachedSet = new Set<string>(job?.attached_filenames || []);
  const pct = Math.max(0, Math.min(100, Math.round(job?.progress ?? 0)));
  const filteredKb = kbImages.filter((item) => kbFilter === "all" || item.media_channel === kbFilter);

  const heading =
    mediaType === "wechat"
      ? "归藏社交卡片 Skill · 公众号 21:9 + 1:1 双封面"
      : mediaType === "video"
        ? "归藏社交卡片 Skill · 短视频 3:4 / 4:3 封面卡"
        : mediaType === "moments"
          ? "归藏社交卡片 Skill · 朋友圈杂志/瑞士组图"
          : "归藏社交卡片 Skill · 小红书 3:4 杂志/瑞士组图";

  return (
    <section className="ai-media-box gz-skill-box" aria-label={heading}>
      <div className="ai-media-head">
        <strong><Sparkles size={15} /> {heading}</strong>
        <span className="badge good">
          {runtimeInfo?.full_ready
            ? "完全体 · Chromium WebGL + R1–R9 质检"
            : skillInstalled
              ? "10 主题 · 28 配方 · OKLCH 校色"
              : "归藏卡片"}
        </span>
      </div>
      <p className="muted" style={{ margin: "2px 0 8px", fontSize: 12, lineHeight: 1.55 }}>
        基于完全体 <code>guizang-social-card-skill</code>：直接使用官方电子杂志（WebGL 墨流 + 噪点）与瑞士国际网格 HTML 模板经 Chromium 高清渲染，自动执行 R1–R9 版面质检与 WCAG + APCA 校色，支持 Pexels / Unsplash / Flickr CC 版权安全搜图并与知识库存储图库双向联动。
      </p>

      {loadingInit ? (
        <CartoonLoading compact text="正在加载归藏社交卡片 Skill 主题与布局配方…" />
      ) : (
        <div className="ai-media-controls">
          {/* Style Family Switcher */}
          <div className="social-style-grid" role="radiogroup" aria-label="归藏视觉体系">
            <button
              type="button"
              role="radio"
              aria-checked={family === "magazine"}
              disabled={busy || running || attaching}
              className={`social-style-pill${family === "magazine" ? " is-active" : ""}`}
              onClick={() => handleFamilyChange("magazine")}
            >
              <strong>电子杂志 × E-ink（6 套）</strong>
              <small>宣纸纹理底图、社论字距与克制留白，适合专业科普与深度观点</small>
            </button>
            <button
              type="button"
              role="radio"
              aria-checked={family === "swiss"}
              disabled={busy || running || attaching}
              className={`social-style-pill${family === "swiss" ? " is-active" : ""}`}
              onClick={() => handleFamilyChange("swiss")}
            >
              <strong>瑞士国际网格（4 套）</strong>
              <small>高对比纯色强调块、严密网格线与大字标号，适合避坑对比与清单</small>
            </button>
          </div>

          {/* 10 Official Guizang Themes */}
          <div className="social-palette-row" role="radiogroup" aria-label="归藏主题色板">
            {visibleThemes.map((t) => {
              const active = !brandHex && themeId === t.id;
              return (
                <button
                  key={t.id}
                  type="button"
                  role="radio"
                  aria-checked={active}
                  disabled={busy || running || attaching}
                  className={`social-palette-chip${active ? " is-active" : ""}`}
                  title={`${t.name} · ${t.description}（${t.contrast || ""}）`}
                  onClick={() => {
                    setThemeId(t.id);
                    setBrandHex("");
                    setBrandInfo(null);
                  }}
                >
                  <span className="social-swatch" aria-hidden="true">
                    <i style={{ background: t.paper }} />
                    <i style={{ background: t.accent }} />
                    <i style={{ background: t.ink }} />
                  </span>
                  <span>{t.name}</span>
                </button>
              );
            })}
          </div>

          {/* Brand Color OKLCH + APCA Dropdown */}
          <div className="mofang-brand-row">
            <label className="mofang-brand-label" htmlFor={`gz-brand-${draft.id}`}>
              <Palette size={14} />
              <span>品牌主色</span>
            </label>
            <span
              className="mofang-brand-swatch"
              style={{ background: brandInfo?.accent || brandHex || (visibleThemes.find((t) => t.id === themeId)?.accent || "#315D93") }}
              aria-hidden="true"
            />
            <select
              id={`gz-brand-${draft.id}`}
              aria-label="归藏品牌主色"
              className="mofang-brand-select"
              disabled={busy || running || attaching}
              value={brandHex}
              onChange={(e) => void deriveBrand(e.target.value)}
            >
              {brandPresets.map((opt) => (
                <option key={opt.hex || "default"} value={opt.hex}>{opt.label}</option>
              ))}
            </select>
            {brandInfo?.contrast && <small className="muted">{brandInfo.contrast}</small>}
          </div>

          {/* Recipe & Format Options */}
          <div className="ai-media-grid">
            <Field label="归藏版式配方（按媒体自动推荐）">
              <select
                aria-label="归藏版式配方"
                value={selectedRecipe?.id || ""}
                disabled={busy || running || attaching}
                onChange={(e) => handleRecipeChange(e.target.value)}
              >
                {applicableRecipes.map((rec) => (
                  <option key={rec.id} value={rec.id}>{rec.name}</option>
                ))}
              </select>
            </Field>

            {mediaType === "wechat" ? (
              <Field label="附带正文信息卡（16:9）">
                <select
                  aria-label="附带正文信息卡"
                  value={infoCount}
                  disabled={busy || running || attaching}
                  onChange={(e) => setInfoCount(Number(e.target.value))}
                >
                  <option value={0}>仅生成 21:9 + 1:1 双封面</option>
                  <option value={1}>+ 1 张正文信息卡</option>
                  <option value={2}>+ 2 张正文信息卡（推荐）</option>
                  <option value={3}>+ 3 张正文信息卡</option>
                </select>
              </Field>
            ) : mediaType !== "video" && !isSingleQuote ? (
              <Field label="生成张数（3:4 竖图）">
                <select
                  aria-label="归藏卡片张数"
                  value={pageCount}
                  disabled={busy || running || attaching}
                  onChange={(e) => setPageCount(Number(e.target.value))}
                >
                  {[3, 4, 5, 6, 7, 8].map((n) => (
                    <option key={n} value={n}>{n} 张卡片{n === 5 ? "（推荐）" : ""}</option>
                  ))}
                </select>
              </Field>
            ) : (
              <Field label="封面主标题（可选微调）">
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

          {mediaType === "wechat" ? (
            <div className="ai-media-grid">
              <Field label="21:9 头条主标题">
                <input
                  value={coverTitle}
                  maxLength={120}
                  disabled={busy || running || attaching}
                  placeholder="留空自动取稿件标题"
                  onChange={(e) => setCoverTitle(e.target.value)}
                />
              </Field>
              <Field label="1:1 分享短标题（4–12字）">
                <input
                  value={shortTitle}
                  maxLength={40}
                  disabled={busy || running || attaching}
                  placeholder="已自动提炼短标题，可直接微调"
                  onChange={(e) => setShortTitle(e.target.value)}
                />
              </Field>
            </div>
          ) : (mediaType !== "video" && !isSingleQuote) ? (
            <Field label="首张封面标题（可选微调）">
              <input
                value={coverTitle}
                maxLength={120}
                disabled={busy || running || attaching}
                placeholder="留空自动使用稿件标题"
                onChange={(e) => setCoverTitle(e.target.value)}
              />
            </Field>
          ) : null}

          {/* Knowledge Base Image Library Picker */}
          <div className="gz-kb-picker-box">
            <div className="gz-kb-picker-head">
              <button
                type="button"
                className="text-button"
                onClick={() => setShowKbPicker((v) => !v)}
              >
                <FolderOpen size={14} />
                {showKbPicker ? "收起知识库存储图库（6-内容生产/图片）" : "从知识库「存储图库」选图配入封面或直接关联"}
              </button>
              {selectedCoverKbId && (
                <button
                  type="button"
                  className="text-button"
                  onClick={() => setSelectedCoverKbId("")}
                >
                  已选 1 张封面配图（点此清除）
                </button>
              )}
            </div>

            {showKbPicker && (
              <div className="gz-kb-picker-body">
                <div className="gz-kb-picker-bar" style={{ flexWrap: "wrap", gap: 8 }}>
                  <input
                    aria-label="实时搜图关键词"
                    style={{ flex: "1 1 180px", minWidth: 160 }}
                    placeholder="留空按文案自动搜图，或输入场景词（如：家庭保障 办公室）"
                    value={webQuery}
                    disabled={searchingWeb}
                    onChange={(e) => setWebQuery(e.target.value)}
                  />
                  <button
                    type="button"
                    disabled={searchingWeb}
                    onClick={() => void searchDraftWebImages()}
                    title="按归藏精选版权瀑布流（Pexels → Unsplash → StockSnap CC0 精选摄影 → Openverse 相关性严选）结合文案语义实时搜图并归档到知识库图库"
                  >
                    {searchingWeb ? <RefreshCw size={13} className="spin" /> : <Globe size={13} />}
                    {searchingWeb ? "智能语义搜图入库中…" : "实时搜图入库（精选无水印）"}
                  </button>
                </div>
                <div className="gz-kb-picker-bar">
                  <select aria-label="筛选图库媒体目录" value={kbFilter} onChange={(e) => setKbFilter(e.target.value)}>
                    <option value="all">全部存储图库（{kbImages.length}）</option>
                    <option value="boss">老板人设与行业实拍</option>
                    <option value="wechat">公众号</option>
                    <option value="xhs">小红书图文</option>
                    <option value="moments">朋友圈</option>
                    <option value="video">短视频封面</option>
                    <option value="cards">归藏社交卡片</option>
                  </select>
                  {directKbIds.length > 0 && (
                    <button
                      type="button"
                      className="primary"
                      disabled={attachingKb}
                      onClick={() => void attachDirectKbImages()}
                    >
                      <Check size={14} />
                      {attachingKb ? "关联中…" : `直接关联所选图库图（${directKbIds.length}）`}
                    </button>
                  )}
                </div>

                {kbLoading ? (
                  <CartoonLoading compact text="正在加载存储图库…" />
                ) : filteredKb.length ? (
                  <div className="gz-kb-mini-grid">
                    {filteredKb.slice(0, 12).map((item) => {
                      const isCover = selectedCoverKbId === item.id;
                      const isDirect = directKbIds.includes(item.id);
                      return (
                        <div key={item.id} className={`gz-kb-mini-item${isCover || isDirect ? " is-picked" : ""}`}>
                          <img src={item.file_url} alt={item.title} loading="lazy" />
                          <small title={item.title}>{item.title}</small>
                          <div className="gz-kb-mini-ops">
                            <button
                              type="button"
                              className={isCover ? "is-on" : ""}
                              onClick={() => setSelectedCoverKbId(isCover ? "" : item.id)}
                            >
                              {isCover ? "已作封面图" : "嵌入封面"}
                            </button>
                            <button
                              type="button"
                              className={isDirect ? "is-on" : ""}
                              onClick={() =>
                                setDirectKbIds((prev) =>
                                  prev.includes(item.id) ? prev.filter((x) => x !== item.id) : [...prev, item.id],
                                )
                              }
                            >
                              {isDirect ? "已选直连" : "直接选用"}
                            </button>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                ) : (
                  <p className="muted" style={{ fontSize: 12, margin: "6px 0 0" }}>
                    知识库「6-内容生产 / 图片」当前暂无匹配图片，可在知识库中点击「立即按老板说明书采集」或直接生成卡片自动归档。
                  </p>
                )}
              </div>
            )}
          </div>

          <label className="check-row" style={{ margin: 0, fontSize: 12 }}>
            <input
              type="checkbox"
              checked={saveToKb}
              disabled={busy || running || attaching}
              onChange={(e) => setSaveToKb(e.target.checked)}
            />
            <span>生成后自动按媒体名称与版式结构归档至知识库「6-内容生产 / 图片」存储图库</span>
          </label>

          <div className="ai-cover-action-bar">
            <button
              type="button"
              className="primary"
              disabled={busy || running || attaching}
              onClick={() => void generate()}
            >
              <Sparkles size={14} />
              {running || busy ? "归藏排版生成中…" : previews.length ? "换主题/配方重新生成" : "使用归藏 Skill 一键生成"}
            </button>
            {job?.html_url && (
              <a className="button-link" href={job.html_url} download>
                <Code2 size={14} />
                下载 HTML 源码
              </a>
            )}
          </div>

          {running && (
            <div className="ai-media-progress">
              <div className="job-progress-head">
                <small>{job?.stage || "正在按归藏设计系统渲染卡片…"}</small>
                <strong>{pct}%</strong>
              </div>
              <progress max={100} value={pct} aria-label="归藏卡片生成进度" />
            </div>
          )}

          {error && <p className="error-text" style={{ margin: 0 }}>{error}</p>}
          {notice && <p className="ok-text" style={{ margin: 0, fontSize: 12 }}>{notice}</p>}
          {!running && job?.status === "ready" && job.stage && !notice && (
            <p className="muted" style={{ margin: 0, fontSize: 12 }}>{job.stage}</p>
          )}

          {!running && job && (job.render_engine || job.qa) && (
            <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
              <span className={`badge ${job.render_engine === "chromium_official" ? "good" : ""}`}>
                {job.render_engine === "chromium_official" ? "Chromium WebGL 官方引擎" : "内置排版兜底引擎"}
              </span>
              {job.ai_planned && <span className="badge good">AI 语义编排</span>}
              {job.qa && (
                <span className={`badge ${job.qa.passed ? "good" : "warn"}`}>
                  <ShieldCheck size={12} style={{ verticalAlign: "-2px", marginRight: 3 }} />
                  {job.qa.passed
                    ? `R1–R9 质检通过（${job.qa.checked ?? previews.length} 张 · 0 溢出）`
                    : `R1–R9 质检提示（${job.qa.fails ?? 0} 项告警）`}
                </span>
              )}
            </div>
          )}

          {previews.length > 0 && (
            <div className="social-preview-wrap">
              <div className="social-preview-bar">
                <small className="muted">
                  已生成 {previews.length} 张（已选 {selectedFiles.length} 张）
                </small>
                <div className="button-row">
                  <button
                    type="button"
                    className="text-button"
                    onClick={() => setSelectedFiles(previews.map((p) => p.filename))}
                  >
                    全选
                  </button>
                  <button
                    type="button"
                    className="text-button"
                    onClick={() => setSelectedFiles([])}
                  >
                    清空
                  </button>
                  <button
                    type="button"
                    className="primary"
                    disabled={!selectedFiles.length || attaching || running}
                    onClick={() => void attachSelected()}
                  >
                    <Check size={14} />
                    {attaching ? "关联中…" : `关联所选卡片（${selectedFiles.length}）`}
                  </button>
                </div>
              </div>
              <div className="social-card-grid">
                {previews.map((item) => {
                  const checked = selectedFiles.includes(item.filename);
                  const alreadyAttached = attachedSet.has(item.filename);
                  return (
                    <div key={item.filename} className={`social-card-tile${checked ? " is-selected" : ""}`}>
                      <div className="social-card-thumb" onClick={() => toggleFile(item.filename)}>
                        <img src={item.preview_url} alt={item.label} loading="lazy" />
                        <button
                          type="button"
                          className="social-zoom-btn"
                          aria-label={`放大预览 ${item.label}`}
                          onClick={(e) => { e.stopPropagation(); setZoomItem(item); }}
                        >
                          <ZoomIn size={14} />
                        </button>
                        <span className={`social-check-pill${checked ? " is-on" : ""}`}>
                          {checked ? "已选" : "未选"}
                        </span>
                      </div>
                      <div className="social-card-meta">
                        <strong>{item.label}</strong>
                        <small className="muted">
                          {item.recipe ? `${item.recipe} · ` : ""}{item.ratio}
                          {alreadyAttached ? " · 已关联" : ""}
                        </small>
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          )}
        </div>
      )}

      {zoomItem && (
        <div className="social-lightbox" role="dialog" aria-modal="true" aria-label="归藏卡片大图预览" onClick={() => setZoomItem(null)}>
          <div className="social-lightbox-inner" onClick={(e) => e.stopPropagation()}>
            <div className="social-lightbox-head">
              <strong>
                <ImageIcon size={15} style={{ verticalAlign: "-2px", marginRight: 6 }} />
                {zoomItem.label}
              </strong>
              <button type="button" className="icon-button" aria-label="关闭大图预览" onClick={() => setZoomItem(null)}>
                <X size={18} />
              </button>
            </div>
            <img src={zoomItem.preview_url} alt={zoomItem.label} />
          </div>
        </div>
      )}
    </section>
  );
}
