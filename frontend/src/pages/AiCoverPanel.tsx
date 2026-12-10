import { useEffect, useState } from "react";
import { Check, RefreshCw, Sparkles } from "lucide-react";
import { api, post, type Row } from "../api";
import { Field, getError } from "../components/ui";
import CartoonLoading from "../components/CartoonLoading";
import type { Ctx } from "../context";

type CoverRatio = "portrait" | "landscape";

const ALL_RATIOS: { id: CoverRatio; label: string; desc: string }[] = [
  { id: "portrait", label: "3∶4 竖版封面", desc: "900×1200 · 抖音/小红书/视频号" },
  { id: "landscape", label: "4∶3 横版封面", desc: "1200×900 · 横屏/第二封面" },
];

export default function AiCoverPanel({
  draft,
  run,
  onAttached,
}: {
  draft: Row;
  run: Ctx["run"];
  onAttached: () => void;
}) {
  const [cfg, setCfg] = useState<Row | null>(null);
  const [job, setJob] = useState<Row | null>(null);
  const [ratios, setRatios] = useState<CoverRatio[]>(["portrait", "landscape"]);
  const [coverTitle, setCoverTitle] = useState(String(draft.cover || draft.title || ""));
  const [selected, setSelected] = useState<CoverRatio[]>(["portrait", "landscape"]);
  const [targetRole, setTargetRole] = useState<"auto" | "cover" | "cover2">("auto");
  const [busy, setBusy] = useState(false);
  const [attaching, setAttaching] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    setCoverTitle(String(draft.cover || draft.title || ""));
  }, [draft.id, draft.cover, draft.title]);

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
      return ALL_RATIOS.map((r) => r.id).filter((r) => next.includes(r));
    });
  }

  function toggleSelected(id: CoverRatio, checked: boolean) {
    setSelected((prev) => {
      const next = checked ? [...prev, id] : prev.filter((item) => item !== id);
      return ALL_RATIOS.map((r) => r.id).filter((r) => next.includes(r));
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

  return (
    <section className="ai-media-box" aria-label="根据文案生成封面">
      <div className="ai-media-head">
        <strong><Sparkles size={15} /> 根据文案生成封面</strong>
        <span className="badge good">可选 · AI 封面</span>
      </div>
      <p className="muted" style={{ margin: "2px 0 6px", fontSize: 12, lineHeight: 1.55 }}>
        自主上传视频后，也可以按当前稿件文案生成高清备选封面，预览后由您自行勾选关联（不影响自传视频）。
      </p>
      {!cfg && !error && <CartoonLoading compact text="正在读取封面生图配置，请稍等…" />}
      {cfg && !cfg.image_generation_enabled && (
        <p className="muted" role="status" style={{ margin: 0, fontSize: 12 }}>
          暂未启用封面生图服务，请联系管理员在「系统设置 → 封面生图」配置并启用后使用。
        </p>
      )}
      {cfg?.image_generation_enabled && (
        <div className="ai-media-controls">
          <div className="ai-cover-ratio-grid">
            {ALL_RATIOS.map((opt) => (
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
          <div className="ai-cover-action-bar">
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
                <label key={item.ratio} className={`ai-thumb-card ai-cover-pick${checked ? " is-selected" : ""}`}>
                  <img src={item.preview_url} alt={item.label} loading="lazy" />
                  <span className="ai-cover-pick-meta">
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
                  </span>
                </label>
              );
            })}
          </div>
          {availableSelected.length === 1 && (
            <Field label="关联槽位">
              <select
                value={targetRole}
                disabled={attaching}
                onChange={(e) => setTargetRole(e.target.value as "auto" | "cover" | "cover2")}
              >
                <option value="auto">设为主封面（cover）</option>
                <option value="cover2">设为第二封面（cover2）</option>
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
              {attaching
                ? "正在关联…"
                : availableSelected.length === 2
                  ? "关联所选 2 张封面（主封面 + 第二封面）"
                  : `关联所选封面（${availableSelected.length}）`}
            </button>
          </div>
        </div>
      )}
    </section>
  );
}
