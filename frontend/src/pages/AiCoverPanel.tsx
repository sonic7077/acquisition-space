import { useEffect, useState } from "react";
import { Check, RefreshCw, Sparkles } from "lucide-react";
import { api, post, type Row } from "../api";
import { Field, getError } from "../components/ui";
import CartoonLoading from "../components/CartoonLoading";
import ImageLightbox, { type LightboxImage } from "../components/ImageLightbox";
import type { Ctx } from "../context";

export type CoverRatio = "portrait" | "landscape" | "wechat_banner" | "square" | "wide";
export type CoverMediaType = "video" | "wechat" | "tietu" | "moments";

type RatioOption = {
  id: CoverRatio;
  label: string;
  desc: string;
};

type MediaPreset = {
  title: string;
  badge: string;
  description: string;
  options: RatioOption[];
  defaults: CoverRatio[];
  roleOptions: Array<{ value: "auto" | "cover" | "cover2" | "image"; label: string }>;
};

const MEDIA_PRESETS: Record<CoverMediaType, MediaPreset> = {
  wechat: {
    title: "根据文案生成公众号封面",
    badge: "公众号适配 · AI 封面",
    description: "按微信公众号官方展示比例生成高清封面，预览后自行勾选关联（头条 2.35∶1 自动居中安全区，兼顾次条/转发 1∶1 裁切）。",
    options: [
      { id: "wechat_banner", label: "2.35∶1 头条主封面", desc: "900×383 · 公众号头条标准横幅" },
      { id: "square", label: "1∶1 次条/分享方图", desc: "900×900 · 次条封面与微信转发方图" },
      { id: "wide", label: "16∶9 正文宽屏图", desc: "1280×720 · 适配公众号正文首图/插图" },
    ],
    defaults: ["wechat_banner", "square"],
    roleOptions: [
      { value: "auto", label: "设为头条主封面（cover）" },
      { value: "cover2", label: "设为次条/分享封面（cover2）" },
      { value: "image", label: "作为正文配图（image）" },
    ],
  },
  tietu: {
    title: "根据文案生成图文贴封面",
    badge: "图文贴适配 · AI 封面",
    description: "按小红书 / 抖音图文流黄金展示比例生成高清首图封面，预览后勾选关联即可作为封面或首图。",
    options: [
      { id: "portrait", label: "3∶4 竖版首图（推荐）", desc: "900×1200 · 小红书/抖音图文黄金比例" },
      { id: "square", label: "1∶1 方形封面", desc: "900×900 · 方形图文卡片首图" },
      { id: "landscape", label: "4∶3 横版封面", desc: "1200×900 · 横版图文信息展示" },
    ],
    defaults: ["portrait"],
    roleOptions: [
      { value: "auto", label: "设为图文首图封面（cover）" },
      { value: "image", label: "加入图文配图列表（image）" },
    ],
  },
  moments: {
    title: "根据文案生成朋友圈封面",
    badge: "朋友圈适配 · AI 封面",
    description: "按微信朋友圈单图与九宫格适配比例生成高清配图封面，预览后自行勾选关联。",
    options: [
      { id: "square", label: "1∶1 方形首图（推荐）", desc: "900×900 · 九宫格/单图不裁切" },
      { id: "portrait", label: "3∶4 竖版单图", desc: "900×1200 · 朋友圈竖幅大图展示" },
      { id: "landscape", label: "4∶3 横版单图", desc: "1200×900 · 朋友圈横幅展示" },
      { id: "wide", label: "16∶9 宽屏海报", desc: "1280×720 · 朋友圈宽幅海报图" },
    ],
    defaults: ["square"],
    roleOptions: [
      { value: "auto", label: "设为朋友圈封面图（cover）" },
      { value: "image", label: "加入朋友圈配图列表（image）" },
    ],
  },
  video: {
    title: "根据文案生成封面",
    badge: "可选 · AI 封面",
    description: "自主上传视频后，也可以按当前稿件文案生成高清备选封面，预览后由您自行勾选关联（不影响自传视频）。",
    options: [
      { id: "portrait", label: "3∶4 竖版封面", desc: "900×1200 · 抖音/小红书/视频号" },
      { id: "landscape", label: "4∶3 横版封面", desc: "1200×900 · 横屏/第二封面" },
    ],
    defaults: ["portrait", "landscape"],
    roleOptions: [
      { value: "auto", label: "设为主封面（cover）" },
      { value: "cover2", label: "设为第二封面（cover2）" },
    ],
  },
};

function inferMediaType(draft: Row, explicit?: CoverMediaType): CoverMediaType {
  if (explicit) return explicit;
  const skill = String(draft.skill || "");
  if (skill === "gzh-writer") return "wechat";
  if (skill === "tietu-writer") return "tietu";
  if (skill === "moments-writer") return "moments";
  return "video";
}

export default function AiCoverPanel({
  draft,
  mediaType,
  run,
  onAttached,
}: {
  draft: Row;
  mediaType?: CoverMediaType;
  run: Ctx["run"];
  onAttached: () => void;
}) {
  const resolvedMedia = inferMediaType(draft, mediaType);
  const preset = MEDIA_PRESETS[resolvedMedia];
  const presetOrder = preset.options.map((r) => r.id);

  const [cfg, setCfg] = useState<Row | null>(null);
  const [job, setJob] = useState<Row | null>(null);
  const [ratios, setRatios] = useState<CoverRatio[]>(preset.defaults);
  const [coverTitle, setCoverTitle] = useState(String(draft.title || draft.cover || ""));
  const [selected, setSelected] = useState<CoverRatio[]>(preset.defaults);
  const [targetRole, setTargetRole] = useState<"auto" | "cover" | "cover2" | "image">("auto");
  const [busy, setBusy] = useState(false);
  const [attaching, setAttaching] = useState(false);
  const [error, setError] = useState("");
  const [zoomCover, setZoomCover] = useState<LightboxImage | null>(null);
  const [brandVisual, setBrandVisual] = useState<Row | null>(null);

  useEffect(() => {
    let active = true;
    api<Row>("/me/brand-visual")
      .then((bv) => {
        if (active && bv?.enabled) setBrandVisual(bv);
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    setCoverTitle(String(draft.title || draft.cover || ""));
  }, [draft.id, draft.cover, draft.title]);

  useEffect(() => {
    setRatios(preset.defaults);
    setSelected(preset.defaults);
    setTargetRole("auto");
  }, [draft.id, resolvedMedia]);

  useEffect(() => {
    let active = true;
    api<Row>("/assets/media-ai/config")
      .then((res) => { if (active) setCfg(res); })
      .catch((err) => { if (active) setError(getError(err)); });
    api<Row>(`/assets/ai-covers/${draft.id}/status?version=${draft.version}`)
      .then((res) => {
        if (!active) return;
        const next = res.job || null;
        setJob(next);
        if (next?.previews?.length) {
          setSelected(next.previews.map((p: Row) => p.ratio as CoverRatio));
        }
      })
      .catch(() => {});
    return () => { active = false; };
  }, [draft.id, draft.version]);

  const running = Boolean(job && ["queued", "running"].includes(job.status));

  useEffect(() => {
    if (!running) return;
    let active = true;
    const timer = window.setInterval(() => {
      api<Row>(`/assets/ai-covers/${draft.id}/status?version=${draft.version}`, { cache: "no-store" })
        .then((res) => {
          if (!active) return;
          const next = res.job || null;
          setJob(next);
          if (next?.status === "ready" && next.previews?.length) {
            setSelected(next.previews.map((p: Row) => p.ratio as CoverRatio));
          }
        })
        .catch(() => {});
    }, 1500);
    return () => { active = false; window.clearInterval(timer); };
  }, [running, draft.id, draft.version]);

  function toggleRatio(id: CoverRatio, checked: boolean) {
    setRatios((prev) => {
      const next = checked ? [...prev, id] : prev.filter((item) => item !== id);
      return presetOrder.filter((r) => next.includes(r));
    });
  }

  function toggleSelected(id: CoverRatio, checked: boolean) {
    setSelected((prev) => {
      const next = checked ? [...prev, id] : prev.filter((item) => item !== id);
      const validIds = (job?.previews || []).map((p: Row) => p.ratio as CoverRatio);
      return Array.from(new Set([...presetOrder, ...validIds])).filter((r) => next.includes(r));
    });
  }

  async function generate() {
    if (busy || running || !ratios.length) return;
    setBusy(true);
    setError("");
    try {
      const res = await post(`/assets/ai-covers/${draft.id}/generate`, {
        version: draft.version,
        ratios,
        cover_title: coverTitle.trim(),
        media_type: resolvedMedia,
        ...(brandVisual?.primary_color
          ? {
              brand_primary_color: String(brandVisual.primary_color),
              brand_surface_mode: String(brandVisual.surface_mode || "light"),
            }
          : {}),
      }) as Row;
      if (res?.job) {
        setJob(res.job);
        if (res.job.status === "ready" && res.job.previews?.length) {
          setSelected(res.job.previews.map((p: Row) => p.ratio as CoverRatio));
        }
      }
    } catch (err) {
      setError(getError(err));
    } finally {
      setBusy(false);
    }
  }

  async function attach() {
    if (!job?.id || attaching || !selected.length) return;
    setAttaching(true);
    setError("");
    try {
      const res = await run(async () => {
        try {
          return await post(`/assets/ai-covers/${job.id}/attach`, {
            ratios: selected,
            target_role: selected.length === 1 ? targetRole : "auto",
          });
        } catch (err) {
          setError(getError(err));
          throw err;
        }
      }, `已关联 ${selected.length} 张 AI 生成封面`);
      if (res?.job) {
        setJob(res.job);
        onAttached();
      }
    } finally {
      setAttaching(false);
    }
  }

  const pct = Math.max(0, Math.min(100, Math.round(job?.progress ?? 0)));
  const previews: Row[] = job?.previews || [];
  const availableSelected = selected.filter((r) => previews.some((p) => p.ratio === r));

  const attachLabel = attaching
    ? "正在关联…"
    : availableSelected.length === 2 && resolvedMedia === "wechat"
      ? "关联所选 2 张封面（头条主封 + 分享方图）"
      : availableSelected.length === 2 && resolvedMedia === "video"
        ? "关联所选 2 张封面（主封面 + 第二封面）"
        : availableSelected.length > 1 && (resolvedMedia === "tietu" || resolvedMedia === "moments")
          ? `关联所选 ${availableSelected.length} 张图（首图封面 + 配图）`
          : `关联所选封面（${availableSelected.length}）`;

  return (
    <section className="ai-media-box" aria-label={preset.title}>
      <div className="ai-media-head">
        <strong><Sparkles size={15} /> {preset.title}</strong>
        <span className="badge good">{preset.badge}</span>
      </div>
      <p className="muted" style={{ margin: "2px 0 6px", fontSize: 12, lineHeight: 1.55 }}>
        {preset.description}
      </p>
      {!cfg && !error && <CartoonLoading compact text="正在读取封面生图配置，请稍等…" />}
      {cfg && !cfg.image_generation_enabled && (
        <p className="muted" role="status" style={{ margin: 0, fontSize: 12 }}>
          暂未启用封面生图服务，请联系管理员在「系统设置 → AI模型 → 封面生图」配置并启用后使用。
        </p>
      )}
      {cfg?.image_generation_enabled && (
        <div className="ai-media-controls">
          <div className="ai-cover-ratio-grid">
            {preset.options.map((opt) => (
              <label key={opt.id} className={`ai-cover-ratio-pill${ratios.includes(opt.id) ? " is-checked" : ""}`}>
                <input
                  type="checkbox"
                  checked={ratios.includes(opt.id)}
                  disabled={busy || running}
                  onChange={(e) => toggleRatio(opt.id, e.target.checked)}
                />
                <span>
                  <strong>{opt.label}</strong>
                  <small>{opt.desc}</small>
                </span>
              </label>
            ))}
          </div>
          <div className="ai-cover-title-row">
            <Field label="封面主标题（可选微调）">
              <input
                type="text"
                maxLength={120}
                value={coverTitle}
                disabled={busy || running}
                placeholder="默认使用当前稿件封面文案或标题"
                onChange={(e) => setCoverTitle(e.target.value)}
              />
            </Field>
            <button
              type="button"
              className={previews.length ? "" : "primary"}
              disabled={busy || running || !ratios.length}
              onClick={generate}
            >
              {previews.length ? <RefreshCw size={14} /> : <Sparkles size={14} />}
              {running ? `正在生成封面（${pct}%）…` : busy ? "正在提交…" : previews.length ? "重新生成封面" : "根据文案生成封面"}
            </button>
          </div>
        </div>
      )}
      {error && <p className="error-text" role="alert" style={{ margin: 0 }}>{error}</p>}
      {job?.status === "failed" && <p className="error-text" role="alert" style={{ margin: 0 }}>{job.error || "封面生成失败，请稍后重试"}</p>}
      {running && (
        <div className="job-progress-box" role="status" aria-live="polite">
          <div className="job-progress-head">
            <span>{job?.stage || "正在按文案生成封面…"}</span>
            <strong>{pct}%</strong>
          </div>
          <progress max={100} value={pct} aria-label="AI 封面生成进度" />
        </div>
      )}
      {!running && previews.length > 0 && (
        <div className="ai-media-previews">
          <p className="muted" style={{ margin: "4px 0 6px", fontSize: 12 }}>
            {job?.status === "attached"
              ? `已关联所选封面，仍可调整勾选重新关联或重新生成：`
              : "已生成以下备选封面，请勾选您要使用的封面："}
          </p>
          <div className="ai-thumb-grid">
            {previews.map((item: Row) => {
              const checked = availableSelected.includes(item.ratio as CoverRatio);
              return (
                <div key={item.ratio} className={`ai-thumb-card ai-cover-pick${checked ? " is-selected" : ""}`}>
                  <img
                    src={item.preview_url}
                    alt={item.label}
                    loading="lazy"
                    title="点击放大查看封面大图"
                    style={{ cursor: "zoom-in" }}
                    onClick={() =>
                      setZoomCover({
                        src: item.preview_url,
                        alt: item.label || "AI 生成封面",
                        subtitle: item.dimensions?.join("×") || "",
                      })
                    }
                  />
                  <label className="ai-cover-pick-meta" style={{ cursor: "pointer" }}>
                    <input
                      type="checkbox"
                      checked={checked}
                      disabled={attaching}
                      onChange={(e) => toggleSelected(item.ratio as CoverRatio, e.target.checked)}
                    />
                    <span>
                      <strong>{item.label}</strong>
                      <small>{item.dimensions?.join("×")}</small>
                    </span>
                  </label>
                </div>
              );
            })}
          </div>
          {availableSelected.length === 1 && (
            <Field label="关联槽位">
              <select
                value={targetRole}
                disabled={attaching}
                onChange={(e) => setTargetRole(e.target.value as "auto" | "cover" | "cover2" | "image")}
              >
                {preset.roleOptions.map((ro) => (
                  <option key={ro.value} value={ro.value}>{ro.label}</option>
                ))}
              </select>
            </Field>
          )}
          <div className="ai-cover-action-bar">
            <button
              type="button"
              className="primary"
              disabled={attaching || !availableSelected.length}
              onClick={attach}
            >
              <Check size={14} />
              {attachLabel}
            </button>
          </div>
        </div>
      )}
      <ImageLightbox image={zoomCover} onClose={() => setZoomCover(null)} />
    </section>
  );
}
