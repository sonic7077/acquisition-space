import { useEffect, useState } from "react";
import { Sparkles } from "lucide-react";
import { api, post, type Row } from "../api";
import { Field, getError } from "../components/ui";
import CartoonLoading from "../components/CartoonLoading";
import type { Ctx } from "../context";

export default function WechatImagePanel({
  draft,
  run,
  onGenerated,
}: {
  draft: Row;
  run: Ctx["run"];
  onGenerated: () => void;
}) {
  const [cfg, setCfg] = useState<Row | null>(null);
  const [job, setJob] = useState<Row | null>(null);
  const [includeCover, setIncludeCover] = useState(true);
  const [bodyCount, setBodyCount] = useState(2);
  const [bodyRatio, setBodyRatio] = useState<"16:9" | "4:3" | "1:1">("16:9");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notifiedJobId, setNotifiedJobId] = useState("");

  useEffect(() => {
    let active = true;
    api<Row>("/assets/media-ai/config")
      .then((res) => { if (active) setCfg(res); })
      .catch((err) => { if (active) setError(getError(err)); });
    api<Row>(`/assets/wechat-images/${draft.id}/status?version=${draft.version}`)
      .then((res) => { if (active) setJob(res.job || null); })
      .catch(() => {});
    return () => { active = false; };
  }, [draft.id, draft.version]);

  const running = Boolean(job && ["queued", "running"].includes(job.status));

  useEffect(() => {
    if (!running) return;
    let active = true;
    const timer = window.setInterval(() => {
      api<Row>(`/assets/wechat-images/${draft.id}/status?version=${draft.version}`, { cache: "no-store" })
        .then((res) => {
          if (!active) return;
          const next = res.job || null;
          setJob(next);
          if (next?.status === "completed" && next.id !== notifiedJobId) {
            setNotifiedJobId(next.id);
            onGenerated();
          }
        })
        .catch(() => {});
    }, 1500);
    return () => { active = false; window.clearInterval(timer); };
  }, [running, draft.id, draft.version, notifiedJobId, onGenerated]);

  async function submit() {
    if (busy || running || (!includeCover && bodyCount === 0)) return;
    setBusy(true);
    setError("");
    try {
      const res = await run(async () => {
        try {
          return await post(`/assets/wechat-images/${draft.id}/generate`, {
            version: draft.version,
            include_cover: includeCover,
            body_count: bodyCount,
            body_ratio: bodyRatio,
          });
        } catch (err) {
          setError(getError(err));
          throw err;
        }
      }, "已提交公众号 AI 配图任务");
      if (res?.job) {
        setJob(res.job);
        if (res.job.status === "completed") {
          setNotifiedJobId(res.job.id);
          onGenerated();
        }
      }
    } finally {
      setBusy(false);
    }
  }

  const pct = Math.max(0, Math.min(100, Math.round(job?.progress ?? 0)));

  return (
    <section className="ai-media-box" aria-label="根据文案 AI 生成公众号配图">
      <div className="ai-media-head">
        <strong><Sparkles size={15} /> 根据文案生成公众号封面与配图</strong>
        <span className="badge good">调用封面生图接口</span>
      </div>
      <p className="muted" style={{ margin: "4px 0 10px", fontSize: 12, lineHeight: 1.6 }}>
        按微信公众号官方比例自动编排：<strong>头条主封面 2.35:1（900×383，居中 1:1 构图兼容分享方图）</strong> + <strong>正文插图 16:9 / 4:3 / 1:1</strong>。
      </p>
      {!cfg && !error && <CartoonLoading compact text="正在读取封面生图配置，请稍等…" />}
      {cfg && !cfg.image_generation_enabled && (
        <p className="muted" role="status">
          暂未启用封面生图服务，请联系管理员在「系统设置 → AI模型 → 封面生图」配置并启用后使用。
        </p>
      )}
      {cfg?.image_generation_enabled && (
        <div className="ai-media-controls">
          <label className="check-row" style={{ margin: 0 }}>
            <input
              type="checkbox"
              checked={includeCover}
              disabled={busy || running}
              onChange={(e) => setIncludeCover(e.target.checked)}
            />
            生成头条主封面（2.35:1 · 900×383）
          </label>
          <div className="ai-media-grid">
            <Field label="正文配图张数">
              <select
                value={bodyCount}
                disabled={busy || running}
                onChange={(e) => setBodyCount(Number(e.target.value))}
              >
                <option value={0}>不生成正文配图</option>
                <option value={1}>1 张正文配图</option>
                <option value={2}>2 张正文配图（推荐）</option>
                <option value={3}>3 张正文配图</option>
              </select>
            </Field>
            <Field label="正文配图比例">
              <select
                value={bodyRatio}
                disabled={busy || running || bodyCount === 0}
                onChange={(e) => setBodyRatio(e.target.value as "16:9" | "4:3" | "1:1")}
              >
                <option value="16:9">16:9 横图（1280×720，推荐）</option>
                <option value="4:3">4:3 横图（1200×900，图解卡片）</option>
                <option value="1:1">1:1 方图（900×900，次条/方图）</option>
              </select>
            </Field>
          </div>
          <div className="button-row">
            <button
              type="button"
              className="primary"
              disabled={busy || running || (!includeCover && bodyCount === 0)}
              onClick={submit}
            >
              <Sparkles size={14} />
              {running ? `正在生成（${pct}%）…` : busy ? "正在提交…" : "根据文案一键生图"}
            </button>
          </div>
        </div>
      )}
      {error && <p className="error-text" role="alert">{error}</p>}
      {job?.status === "failed" && <p className="error-text" role="alert">{job.error || "生图失败，请稍后重试"}</p>}
      {running && (
        <div className="job-progress-box" role="status" aria-live="polite">
          <div className="job-progress-head">
            <span>{job?.stage || "正在生成公众号配图…"}</span>
            <strong>{pct}%</strong>
          </div>
          <progress max={100} value={pct} aria-label="公众号配图生成进度" />
        </div>
      )}
      {job?.status === "completed" && !!job.assets?.length && (
        <div className="ai-media-previews">
          <p className="muted" style={{ margin: "6px 0", fontSize: 12 }}>
            {job.stage || `已自动关联 ${job.assets.length} 张图片到当前公众号稿件：`}
          </p>
          <div className="ai-thumb-grid">
            {job.assets.map((asset: Row) => (
              <figure key={asset.id} className="ai-thumb-card">
                <img src={asset.preview_url} alt={asset.label || asset.filename} loading="lazy" />
                <figcaption>
                  <strong>{asset.type === "cover" ? "头条主封面" : "正文配图"}</strong>
                  <small>{asset.ratio} · {asset.dimensions?.join("×")}</small>
                </figcaption>
              </figure>
            ))}
          </div>
        </div>
      )}
    </section>
  );
}
