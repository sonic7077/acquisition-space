import { X } from "lucide-react";
import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { api, post } from "../api";
import { Field, getError } from "../components/ui";
import type { Ctx } from "../context";

type Voice = "male" | "female" | "clone" | "saved";
type Cover = "portrait" | "landscape";
type Status = "queued" | "narrating" | "rendering" | "ready" | "attached" | "failed";
type PixelJob = {
  id: string;
  draft_id: string;
  version: number;
  status: Status;
  progress: number;
  error?: string;
  cover?: Cover;
  scheme?: string;
  variant?: string;
  voice?: Exclude<Voice, "saved">;
  saved_voice?: boolean;
};
type Variant = { id: string; name: string; description: string; demo_url?: string };
type Scheme = { id: string; name: string; aspect: string; variants: Variant[] };
type JobState = { job: PixelJob | null; previous?: PixelJob };
type PixelConfig = {
  schemes?: Scheme[];
  enabled: boolean;
  clone_available: boolean;
  reference_configured?: boolean;
  clone_engine?: "spark" | "qwen";
  clone_unavailable_reason?: "spark_disabled" | "clone_runtime_missing" | null;
};
const fallbackSchemes: Scheme[] = [{ id: "pixel", name: "像素风讲解", aspect: "9:16",
  variants: [{ id: "arcade", name: "街机闯关", description: "角色、章节进度与道具卡" }] }];
const stage = {
  queued: "已排队",
  narrating: "正在生成配音",
  rendering: "正在渲染视频和封面",
} as const;
const coverLabels = { portrait: "3∶4 竖版封面", landscape: "4∶3 横版封面" } as const;

function StyleDemo({ title, src, onClose }: { title: string; src: string; onClose: () => void }) {
  const titleId = useId();
  const dialog = useRef<HTMLDialogElement>(null);
  const video = useRef<HTMLVideoElement>(null);
  const [unavailable, setUnavailable] = useState(false);

  useEffect(() => {
    const player = video.current;
    if (!dialog.current?.open) dialog.current?.showModal();
    return () => player?.pause();
  }, []);

  function close() {
    const player = video.current;
    if (player) {
      player.pause();
      player.removeAttribute("src");
      player.load();
    }
    dialog.current?.close();
    onClose();
  }

  return <dialog ref={dialog} className="modal pixel-style-demo" aria-labelledby={titleId}
    onCancel={event => {
      event.stopPropagation();
      event.preventDefault();
      close();
    }}>
    <div className="card-head modal-header">
      <h2 id={titleId}>{title}</h2>
      <button className="icon-button" type="button" aria-label="关闭" onClick={close}>
        <X size={20} />
      </button>
    </div>
    <div className="modal-body">
      <video ref={video} controls playsInline preload="metadata" src={src} onError={() => setUnavailable(true)} />
      {unavailable && <p role="alert" className="error-text">Demo 暂时无法播放，请关闭后重试。</p>}
    </div>
  </dialog>;
}

export default function PixelMediaPanel({ draftId, version, run, onAttached }: {
  draftId: string;
  version: number;
  run: Ctx["run"];
  onAttached: () => void;
}) {
  const [config, setConfig] = useState<PixelConfig>();
  const [job, setJob] = useState<PixelJob | null>();
  const [previous, setPrevious] = useState<PixelJob>();
  const [editing, setEditing] = useState(false);
  const [schemeId, setSchemeId] = useState("pixel");
  const [variantId, setVariantId] = useState("arcade");
  const [demoOpen, setDemoOpen] = useState(false);
  const [prompt, setPrompt] = useState("");
  const [voice, setVoice] = useState<Voice>("male");
  const [audio, setAudio] = useState<File>();
  const [reference, setReference] = useState("");
  const [authorized, setAuthorized] = useState(false);
  const [cover, setCover] = useState<Cover>("portrait");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [loadError, setLoadError] = useState("");
  const [reload, setReload] = useState(0);
  const query = "/assets/pixel?" + new URLSearchParams({ draft_id: draftId, version: String(version) });
  const progressStage = job?.status === "queued" || job?.status === "narrating" || job?.status === "rendering"
    ? stage[job.status] : undefined;
  const engineName = config?.clone_engine === "qwen" ? "Qwen3-TTS" : "Spark-TTS";
  const canUseSaved = config?.clone_available && config.reference_configured;
  const canGenerateWithVoice = voice === "saved" ? canUseSaved
    : voice !== "clone" || (config?.clone_available && Boolean(audio) && authorized);

  const schemes = config?.schemes ?? fallbackSchemes;
  const scheme = schemes.find(item => item.id === schemeId) ?? schemes[0];
  const variant = scheme.variants.find(item => item.id === variantId) ?? scheme.variants[0];
  const demoUrl = variant.demo_url;

  useEffect(() => {
    const controller = new AbortController();
    setLoadError("");
    const options = { signal: controller.signal };
    Promise.all([
      api<PixelConfig>("/assets/pixel/config", options),
      api<JobState>(query, options),
    ]).then(([settings, result]) => {
      if (controller.signal.aborted) return;
      setConfig(settings);
      setJob(result.job);
      setPrevious(result.previous);
      setSchemeId(result.job?.scheme ?? "pixel");
      setVariantId(result.job?.variant ?? "arcade");
      setVoice(result.job?.saved_voice ? "saved" : result.job?.voice ?? "male");
      setCover(result.job?.cover ?? "portrait");
    }).catch(failure => {
      if (!controller.signal.aborted) setLoadError(getError(failure));
    });
    return () => controller.abort();
  }, [query, reload]);

  const active = Boolean(progressStage);
  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    let timer: number;
    async function poll() {
      let keepPolling = true;
      try {
        const result = await api<JobState>(query, { signal: controller.signal });
        if (controller.signal.aborted) return;
        setJob(result.job);
        setPrevious(result.previous);
        setLoadError("");
        keepPolling = !!result.job && result.job.status in stage;
      } catch {
        if (!controller.signal.aborted) setLoadError("暂时无法读取生成进度，正在重连。");
      } finally {
        if (!controller.signal.aborted && keepPolling) timer = window.setTimeout(poll, 2000);
      }
    }
    timer = window.setTimeout(poll, 2000);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [active, query]);

  async function generate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || !config?.enabled || active || !canGenerateWithVoice) return;
    setError("");
    setBusy(true);
    const payload = new FormData();
    payload.append("draft_id", draftId);
    payload.append("version", String(version));
    payload.append("scheme", scheme.id);
    payload.append("variant", variant.id);
    if (prompt.trim()) payload.append("prompt", prompt.trim());
    if (job) payload.append("replace_job_id", job.id);
    payload.append("voice", voice === "saved" ? "clone" : voice);
    if (voice === "saved") payload.append("use_saved_reference", "true");
    if (voice === "clone" && audio) {
      payload.append("reference_audio", audio);
      payload.append("authorized", "true");
      if (reference.trim()) payload.append("reference_text", reference.trim());
    }
    try {
      const next = await api<PixelJob>("/assets/pixel", { method: "POST", body: payload });
      if (job?.status === "ready" || job?.status === "attached") setPrevious(job);
      setJob(next);
      setEditing(false);
      setPrompt("");
      setAudio(undefined);
      setReference("");
      setAuthorized(false);
      setCover("portrait");
    } catch (failure) {
      setError(getError(failure));
    } finally {
      setBusy(false);
    }
  }

  async function attach() {
    if (!job || job.status !== "ready" || busy) return;
    setError("");
    setBusy(true);
    try {
      const result = await run(async () => {
        try {
          return await post(`/assets/pixel/${job.id}/attach`, { cover }) as PixelJob;
        } catch (failure) {
          setError(getError(failure));
          throw failure;
        }
      }, "已关联生成的视频和封面");
      if (result) {
        setJob(result);
        if (result.status === "attached") onAttached();
      }
    } finally {
      setBusy(false);
    }
  }

  const accessReady = config && job !== undefined;
  const previewReady = job?.status === "ready" || job?.status === "attached";
  const preview = previewReady ? job : previous;
  const cloneUnavailable = config?.clone_unavailable_reason;
  const voiceHint = !config?.clone_available
    ? cloneUnavailable === "spark_disabled" ? "系统设置中的音色克隆未启用。"
      : `运行主机尚未配置 ${engineName}，请联系管理员。`
    : voice === "saved" && !canUseSaved ? "本人录音已不可用，请重新选择配音。" : "";
  return <section className="pixel-media" aria-label="根据文案生成视频">
    <p className="muted">按当前稿件生成视频，并提供竖版和横版封面。</p>
    {!accessReady && !loadError && <p role="status">正在读取生成配置…</p>}
    {loadError && <div role="alert" className="error-text">
      <p>{loadError}</p>
      {!active && <button type="button" onClick={() => setReload(attempt => attempt + 1)}>重新读取</button>}
    </div>}
    {error && <p role="alert" className="error-text">{error}</p>}
    {job?.status === "failed" && <p role="alert" className="error-text">{job.error || "生成失败，可以重新提交。"}</p>}
    {accessReady && !config.enabled && !active && <p role="status">
      {config.reference_configured && "本人录音已保存。"}当前无法生成视频，请联系管理员检查开关和运行环境。
    </p>}
    {accessReady && config.enabled && (!previewReady || editing) && !active && <form onSubmit={generate}>
      <Field label="生成方案"><select value={scheme.id} disabled={busy} onChange={event => {
        const next = schemes.find(item => item.id === event.target.value);
        if (next) {
          setSchemeId(next.id);
          setVariantId(next.variants[0].id);
        }
      }}>
        {schemes.map(item => <option value={item.id} key={item.id}>{item.name}（{item.aspect}）</option>)}
      </select></Field>
      <div className="pixel-style-options">
        <Field label="生成风格"><select value={variant.id} disabled={busy} onChange={event => setVariantId(event.target.value)}>
          {scheme.variants.map(item => <option value={item.id} key={item.id}>
            {item.name}
          </option>)}
        </select></Field>
        {demoUrl && <button type="button" className="text-button" aria-haspopup="dialog" onClick={() => setDemoOpen(true)}>
          查看 Demo
        </button>}
      </div>
      <p className="muted">{variant.description}</p>
      <Field label="配音"><select value={voice} onChange={event => setVoice(event.target.value as Voice)} disabled={busy}
        aria-describedby={voiceHint ? "pixel-voice-status" : undefined}>
        <option value="male">默认男声</option>
        <option value="female">默认女声</option>
        {(config.reference_configured || voice === "saved") && <option value="saved" disabled={!canUseSaved}>
          {canUseSaved ? "使用已配置的本人音色" : "已配置的本人音色（暂不可用）"}
        </option>}
        <option value="clone" disabled={!config.clone_available}>克隆参考音色</option>
      </select></Field>
      <p className="muted">配音语速 1.5 倍</p>
      {config.clone_available && (voice === "saved" || voice === "clone") &&
        <p className="muted">音色克隆引擎：{engineName}</p>}
      {voiceHint && <p id="pixel-voice-status" role="status" className="muted">
        {config.reference_configured && "本人录音已保存。"}{voiceHint}
      </p>}
      {voice === "clone" && <>
        <Field label="参考音频"><input type="file" accept=".wav,.mp3,.m4a,.flac" required aria-describedby="pixel-reference-hint"
          onChange={event => setAudio(event.target.files?.[0])} disabled={busy} /></Field>
        <p id="pixel-reference-hint" className="muted">WAV、MP3、M4A 或 FLAC，建议 2–30 秒，最多 10 MB。长音频取前 30 秒。</p>
        <Field label="参考音频原文（可选）"><textarea rows={3} maxLength={500} value={reference}
          onChange={event => setReference(event.target.value)} disabled={busy} /></Field>
        <label className="check-row"><input type="checkbox" checked={authorized}
          onChange={event => setAuthorized(event.target.checked)} disabled={busy} />
          这是本人音频或已获得声音权利人授权。</label>
      </>}
      {job && <>
        <Field label="调整提示词（可选）"><textarea rows={3} maxLength={600} value={prompt}
          aria-describedby="pixel-regeneration-hint" disabled={busy} onChange={event => setPrompt(event.target.value)} /></Field>
        <p id="pixel-regeneration-hint" className="muted">支持暖色、冷色、大字幕、关闭配乐、封面文案：先查保障、重点：保障责任。</p>
      </>}
      <div className="pixel-media-actions">
        <button className="primary" type="submit" disabled={busy || !canGenerateWithVoice}>
          {busy ? "正在提交…" : job ? "提交重新生成" : "生成视频和封面"}
        </button>
        {editing && <button type="button" disabled={busy} onClick={() => {
          setEditing(false);
          setPrompt("");
        }}>取消</button>}
      </div>
    </form>}
    {demoOpen && demoUrl && <StyleDemo title={`${scheme.name} · ${variant.name} Demo`} src={demoUrl}
      onClose={() => setDemoOpen(false)} />}
    {job && progressStage && (() => {
      const percent = Math.max(0, Math.min(100, Math.round(job.progress ?? 0)));
      return <div className="pixel-media-progress">
        <div className="pixel-media-progress-head">
          <p role="status">{progressStage}，可以关闭面板，稍后回来查看。</p>
          <strong>{percent}%</strong>
        </div>
        <progress max={100} value={percent} aria-label="视频生成进度" aria-valuetext={`${progressStage} ${percent}%`} />
      </div>;
    })()}
    {preview && <div className="pixel-media-result">
      {!previewReady && <p className="muted">上一版预览</p>}
      <video key={preview.id} controls playsInline preload="metadata" aria-label="视频预览" src={`/api/assets/pixel/${preview.id}/video`} />
      {previewReady && job && <>
        <fieldset className="field" disabled={busy || job.status === "attached"}>
          <legend>选择发布封面</legend>
          <div className="pixel-cover-options">
            {(["portrait", "landscape"] as const).map(option => <label key={option}>
              <img src={`/api/assets/pixel/${job.id}/${option}`} alt={coverLabels[option]} />
              <span>
                <input type="radio" name="pixel-cover" aria-label={coverLabels[option]} checked={(job.cover ?? cover) === option}
                  onChange={() => setCover(option)} />
                {coverLabels[option]}
              </span>
            </label>)}
          </div>
        </fieldset>
        <div className="pixel-media-actions">
          {job.status === "ready" ? <button type="button" className="primary" disabled={busy} onClick={attach}>
            {busy ? "正在关联…" : "关联视频和所选封面"}
          </button> : <p role="status">已关联视频和 {coverLabels[job.cover ?? cover]}。</p>}
          {config?.enabled && !editing &&
            <button type="button" disabled={busy} onClick={() => setEditing(true)}>重新生成</button>}
        </div>
      </>}
    </div>}
  </section>;
}
