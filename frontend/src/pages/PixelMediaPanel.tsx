import { X } from "lucide-react";
import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { api, post } from "../api";
import { Field, getError } from "../components/ui";
import type { Ctx } from "../context";

type Gender = "male" | "female";
type Voice = Gender | "clone" | "minimax" | "chanjing_self";
type CloneSource = "saved" | "upload";
type DigitalPerson = "public" | "self";
type Cover = "portrait" | "landscape";
type Status = "queued" | "narrating" | "presenting" | "rendering" | "covering" | "ready" | "attached" | "failed";
type PublicAvatar = { id: string; name: string; gender: Gender; thumbnail: string };
type PixelJob = {
  id: string;
  draft_id: string;
  version: number;
  status: Status;
  progress: number;
  error?: string;
  cover?: Cover | null;
  covers?: Cover[];
  cover_ratios?: Cover[];
  scheme?: string;
  variant?: string;
  voice?: Voice;
  saved_voice?: boolean;
  transition_person?: DigitalPerson;
  transition_gender?: Gender;
  public_avatar_id?: string;
  cover_source?: "image_api" | "none";
  cover_error?: string;
  framevideo_self?: boolean;
  personal_voice_name?: string;
  recoverable?: boolean;
  video_task_id?: string;
};
type Variant = { id: string; name: string; description: string; available?: boolean; demo_url?: string; aspect?: string };
type Scheme = { id: string; name: string; aspect: string; variants: Variant[] };
type JobState = { job: PixelJob | null; previous?: PixelJob };
type PixelConfig = {
  schemes?: Scheme[];
  enabled: boolean;
  transition_available?: boolean;
  image_cover_enabled?: boolean;
  narration_speed?: number;
  personal_avatar?: { name: string } | null;
  personal_voice?: { id: string; name: string; preview_url?: string } | null;
  minimax_available?: boolean;
  minimax_voice_configured?: boolean;
  minimax_voice_name?: string;
  minimax_model?: string;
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
  presenting: "正在生成数字人口型",
  rendering: "正在渲染视频和封面",
  covering: "正在生成高清发布封面",
} as const;
const allCovers: Cover[] = ["portrait", "landscape"];
const coverLabels = { portrait: "3∶4 竖版封面", landscape: "4∶3 横版封面" } as const;

function dedupeAvatars(items: PublicAvatar[], gender: Gender): PublicAvatar[] {
  const result: PublicAvatar[] = [];
  const seenIds = new Set<string>();
  const byBase = new Map<string, number>();
  for (const item of items) {
    if (item.gender !== gender || seenIds.has(item.id)) continue;
    seenIds.add(item.id);
    const cleaned = item.name.replace(/[\u200b-\u200d\ufeff]/g, "").replace(/\s+/g, " ").trim();
    const base = (cleaned.split(/[-—–_（(\s]/)[0] || cleaned).trim().toLowerCase();
    const normalized = { ...item, name: cleaned };
    const existingIndex = byBase.get(base);
    if (existingIndex !== undefined) {
      if (cleaned.toLowerCase() === base && result[existingIndex].name.toLowerCase() !== base) {
        result[existingIndex] = normalized;
      }
      continue;
    }
    byBase.set(base, result.length);
    result.push(normalized);
  }
  return result;
}

function toggleCover(list: Cover[], kind: Cover, checked: boolean): Cover[] {
  const next = checked ? [...list, kind] : list.filter(item => item !== kind);
  return allCovers.filter(item => next.includes(item));
}
const voiceSamples = {
  male: { label: "试听默认男声", url: new URL("../assets/voice-samples/male.mp3", import.meta.url).href },
  female: { label: "试听默认女声", url: new URL("../assets/voice-samples/female.mp3", import.meta.url).href },
};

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
  const [transition, setTransition] = useState(false);
  const [digitalPerson, setDigitalPerson] = useState<DigitalPerson>("public");
  const [demoOpen, setDemoOpen] = useState(false);
  const [prompt, setPrompt] = useState("");
  const [voice, setVoice] = useState<Voice>("male");
  const [cloneSource, setCloneSource] = useState<CloneSource>("saved");
  const [transitionGender, setTransitionGender] = useState<Gender>("male");
  const [publicAvatar, setPublicAvatar] = useState("");
  const [avatars, setAvatars] = useState<PublicAvatar[]>();
  const [avatarError, setAvatarError] = useState(false);
  const [audio, setAudio] = useState<File>();
  const [reference, setReference] = useState("");
  const [authorized, setAuthorized] = useState(false);
  const [coverRatios, setCoverRatios] = useState<Cover[]>(allCovers);
  const [selectedCovers, setSelectedCovers] = useState<Cover[]>(allCovers);
  const autoCoverTriggered = useRef("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [loadError, setLoadError] = useState("");
  const [reload, setReload] = useState(0);
  const query = "/assets/pixel?" + new URLSearchParams({ draft_id: draftId, version: String(version) });
  const progressStage = job && job.status in stage ? stage[job.status as keyof typeof stage] : undefined;
  const engineName = config?.clone_engine === "qwen" ? "Qwen3-TTS" : "Spark-TTS";
  const canUseSaved = config?.clone_available && config.reference_configured;

  const schemes = config?.schemes ?? fallbackSchemes;
  const scheme = schemes.find(item => item.id === schemeId) ?? schemes[0];
  const activeVariants = scheme.variants;
  const variant = activeVariants.find(item => item.id === variantId) ?? activeVariants[0];
  const demoUrl = variant.available === false ? undefined : variant.demo_url;
  const isFramevideo = scheme.id === "framevideo";
  const supportsTransition = !isFramevideo;
  const publicTransition = supportsTransition && transition && digitalPerson === "public";
  const selectedVoice: Voice = isFramevideo
    ? (voice === "female" || voice === "chanjing_self" || voice === "minimax" ? voice : "male")
    : (voice === "chanjing_self" ? "male" : voice);
  const standardVoice = selectedVoice === "male" || selectedVoice === "female";
  const usingLocalClone = !isFramevideo && selectedVoice === "clone";
  const usingMinimax = selectedVoice === "minimax";
  const usingChanjingSelf = isFramevideo && selectedVoice === "chanjing_self";
  const hasSavedSource = usingMinimax ? Boolean(config?.minimax_voice_configured) : Boolean(config?.reference_configured);
  const effectiveCloneSource: CloneSource = hasSavedSource ? cloneSource : "upload";
  const usingSavedVoice = (usingLocalClone || usingMinimax) && effectiveCloneSource === "saved";
  const usingUploadedClone = (usingLocalClone || usingMinimax) && effectiveCloneSource === "upload";
  const sample = !isFramevideo && standardVoice ? voiceSamples[selectedVoice] : undefined;
  const chooseFramevideoPerson = isFramevideo && variant.id !== "agent";
  const showsPerson = chooseFramevideoPerson || (supportsTransition && transition);
  const framevideoPublic = isFramevideo && (!chooseFramevideoPerson || digitalPerson === "public");
  const showPublicAvatars = publicTransition || framevideoPublic;
  const pickTransitionGender = showPublicAvatars && !standardVoice;
  const avatarGender = standardVoice ? selectedVoice : transitionGender;
  const visibleAvatars = avatars ? dedupeAvatars(avatars, avatarGender) : undefined;
  const canGenerateWithVoice = standardVoice
    || (usingChanjingSelf && Boolean(config?.personal_voice))
    || (usingLocalClone && Boolean(config?.clone_available && (usingSavedVoice ? canUseSaved : Boolean(audio) && authorized)))
    || (usingMinimax && Boolean(config?.minimax_available && (usingSavedVoice ? config?.minimax_voice_configured : Boolean(audio) && authorized)));
  const canGenerateWithPerson = (!supportsTransition || !transition || config?.transition_available)
    && (!showsPerson || digitalPerson === "public" || config?.personal_avatar);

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
      const firstScheme = settings.schemes?.find(item => item.variants.some(style => style.available !== false));
      const firstVariant = firstScheme?.variants.find(item => item.available !== false);
      setSchemeId(result.job?.scheme ?? firstScheme?.id ?? "pixel");
      setVariantId(result.job?.variant ?? firstVariant?.id ?? "arcade");
      setTransition(Boolean(result.job?.transition_person));
      setDigitalPerson(result.job?.framevideo_self ? "self" : result.job?.transition_person ?? "public");
      setVoice(result.job?.voice ?? "male");
      setCloneSource(
        result.job?.voice === "clone" || result.job?.voice === "minimax"
          ? (result.job.saved_voice ? "saved" : "upload")
          : ((settings.reference_configured || settings.minimax_voice_configured) ? "saved" : "upload"),
      );
      setTransitionGender(result.job?.transition_gender ?? (result.job?.voice === "female" ? "female" : "male"));
      setPublicAvatar(result.job?.public_avatar_id ?? "");
      const ratios = result.job?.cover_ratios !== undefined
        ? allCovers.filter(item => result.job!.cover_ratios!.includes(item))
        : allCovers;
      setCoverRatios(ratios);
      setSelectedCovers(
        result.job?.covers !== undefined
          ? allCovers.filter(item => result.job!.covers!.includes(item))
          : result.job?.cover
            ? [result.job.cover]
            : ratios,
      );
    }).catch(failure => {
      if (!controller.signal.aborted) setLoadError(getError(failure));
    });
    return () => controller.abort();
  }, [query, reload]);

  useEffect(() => {
    if (!showPublicAvatars) return;
    const controller = new AbortController();
    api<PublicAvatar[]>("/assets/pixel/public-avatars", { signal: controller.signal })
      .then(items => {
        if (!controller.signal.aborted) {
          setAvatars(items);
          setAvatarError(false);
        }
      }).catch(() => {
        if (!controller.signal.aborted) setAvatarError(true);
      });
    return () => controller.abort();
  }, [showPublicAvatars]);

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
    if (busy || !config?.enabled || active || !canGenerateWithVoice
        || !canGenerateWithPerson || variant.available === false) return;
    setError("");
    setBusy(true);
    const payload = new FormData();
    payload.append("draft_id", draftId);
    payload.append("version", String(version));
    payload.append("scheme", scheme.id);
    payload.append("variant", variant.id);
    if (supportsTransition && transition) payload.append("transition_person", digitalPerson);
    if (pickTransitionGender) payload.append("transition_gender", transitionGender);
    if (showPublicAvatars && publicAvatar) payload.append("public_avatar_id", publicAvatar);
    if (chooseFramevideoPerson && digitalPerson === "self") payload.append("framevideo_self", "true");
    payload.append("cover_ratios", coverRatios.length ? coverRatios.join(",") : "none");
    if (prompt.trim()) payload.append("prompt", prompt.trim());
    if (job) payload.append("replace_job_id", job.id);
    payload.append("voice", selectedVoice);
    if (usingSavedVoice) payload.append("use_saved_reference", "true");
    if (usingUploadedClone && audio) {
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
      setSelectedCovers(coverRatios);
    } catch (failure) {
      setError(getError(failure));
    } finally {
      setBusy(false);
    }
  }

  async function recoverVideo() {
    if (job?.status !== "failed" || !job.recoverable || busy) return;
    setError("");
    setBusy(true);
    try {
      setJob(await post(`/assets/pixel/${job.id}/recover`, {}) as PixelJob);
    } catch (failure) {
      setError(getError(failure));
    } finally {
      setBusy(false);
    }
  }

  async function attach(overrideCovers?: Cover[]) {
    if (!job || job.status !== "ready" || busy) return;
    const coversToAttach = overrideCovers ?? selectedCovers.filter(item => generatedCovers.includes(item));
    setError("");
    setBusy(true);
    try {
      const result = await run(async () => {
        try {
          return await post(`/assets/pixel/${job.id}/attach`, { covers: coversToAttach }) as PixelJob;
        } catch (failure) {
          setError(getError(failure));
          throw failure;
        }
      }, coversToAttach.length ? "已关联生成的视频和封面" : "已关联生成的视频");
      if (result) {
        setJob(result);
        if (result.status === "attached") onAttached();
      }
    } finally {
      setBusy(false);
    }
  }

  async function generateCovers() {
    if (job?.status !== "ready" || busy) return;
    setBusy(true);
    setError("");
    try {
      const next = await post(`/assets/pixel/${job.id}/covers`, {}) as PixelJob;
      setPrevious(job);
      setJob(next);
    } catch (failure) {
      setError(getError(failure));
    } finally {
      setBusy(false);
    }
  }

  const accessReady = config && job !== undefined;
  const previewReady = job?.status === "ready" || job?.status === "attached";
  const preview = previewReady ? job : previous;
  const generatedCovers: Cover[] = job?.cover_ratios !== undefined
    ? allCovers.filter(item => job.cover_ratios!.includes(item))
    : allCovers;
  const needsAutoCover = Boolean(
    job?.status === "ready" && generatedCovers.length > 0 && config?.image_cover_enabled
    && job.cover_source !== "image_api" && !job.cover_error,
  );
  const coverFailed = Boolean(job?.status === "ready" && generatedCovers.length > 0 && job.cover_error);
  const effectiveCovers = selectedCovers.filter(item => generatedCovers.includes(item));
  const attachedCovers: Cover[] = job?.covers !== undefined
    ? allCovers.filter(item => job.covers!.includes(item))
    : job?.cover
      ? [job.cover]
      : [];

  useEffect(() => {
    if (!needsAutoCover || !job || busy || autoCoverTriggered.current === job.id) return;
    autoCoverTriggered.current = job.id;
    void generateCovers();
  }, [needsAutoCover, job?.id, busy]);
  const cloneUnavailable = config?.clone_unavailable_reason;
  const voiceHint = !config?.clone_available
    ? cloneUnavailable === "spark_disabled" ? "系统设置中的音色克隆未启用。"
      : `运行主机尚未配置 ${engineName}，请联系管理员。`
    : usingSavedVoice && !canUseSaved ? "本人录音已不可用，请重新选择配音。" : "";
  return <section className="pixel-media" aria-label="根据文案生成视频">
    <p className="muted">按当前稿件自动生成视频，并按需同时生成所选比例的封面。</p>
    {!accessReady && !loadError && <p role="status">正在读取生成配置…</p>}
    {loadError && <div role="alert" className="error-text">
      <p>{loadError}</p>
      {!active && <button type="button" onClick={() => setReload(attempt => attempt + 1)}>重新读取</button>}
    </div>}
    {error && <p role="alert" className="error-text">{error}</p>}
    {job?.status === "failed" && <p role="alert" className="error-text">{job.error || "生成失败，可以重新提交。"}</p>}
    {job?.recoverable && <div>
      <p>蝉镜已生成视频（任务 {job.video_task_id}），可以继续用原素材制作成片和封面。</p>
      <div className="pixel-media-actions">
        <button type="button" className="primary" disabled={busy} onClick={recoverVideo}>
          {busy ? "正在恢复…" : "恢复已生成视频"}
        </button>
      </div>
    </div>}
    {accessReady && !config.enabled && !active && !job?.recoverable && <div role="status">
      <p>{config.reference_configured && "本人录音已保存。"}当前无法生成视频，请联系管理员检查开关和运行环境。</p>
    </div>}
    {accessReady && config.enabled && (!previewReady || editing) && !active && !job?.recoverable && <form onSubmit={generate}>
      <Field label="生成方案"><select value={scheme.id} disabled={busy} onChange={event => {
        const next = schemes.find(item => item.id === event.target.value);
        if (next) {
          const nextVariant = next.variants.find(item => item.available !== false) ?? next.variants[0];
          setSchemeId(next.id);
          setVariantId(nextVariant.id);
          if (next.id === "framevideo") {
            if (voice === "clone") {
              setVoice("male");
              setTransitionGender("male");
              setPublicAvatar("");
              setAudio(undefined);
              setReference("");
              setAuthorized(false);
            }
            if (nextVariant.id === "agent") setDigitalPerson("public");
          } else if (voice === "chanjing_self") {
            setVoice("male");
          }
        }
      }}>
        {schemes.map(item => <option value={item.id} key={item.id} disabled={item.variants.every(style => style.available === false)}>
          {item.name}
        </option>)}
      </select></Field>
      {activeVariants.length > 1 ? (
        <div className="pixel-style-options">
          <Field label="生成风格"><select value={variant.id} disabled={busy} onChange={event => {
            const nextVariant = event.target.value;
            setVariantId(nextVariant);
            if (scheme.id === "framevideo" && nextVariant === "agent") setDigitalPerson("public");
          }}>
            {activeVariants.map(item => <option value={item.id} key={item.id} disabled={item.available === false}>
              {item.name}{item.available === false ? "（暂不可用）" : ""}
            </option>)}
          </select></Field>
          {demoUrl && <button type="button" className="text-button" aria-haspopup="dialog" onClick={() => setDemoOpen(true)}>
            查看 Demo
          </button>}
        </div>
      ) : demoUrl ? (
        <div className="pixel-style-options">
          <button type="button" className="text-button" aria-haspopup="dialog" onClick={() => setDemoOpen(true)}>
            查看 Demo
          </button>
        </div>
      ) : null}
      <p className="muted">成片画幅：{variant.aspect ?? scheme.aspect}</p>
      <p className="muted">{variant.description}</p>
      {supportsTransition && <>
        <label className="check-row">
          <input type="checkbox" checked={transition} disabled={busy || (!transition && !config.transition_available)}
            onChange={event => setTransition(event.target.checked)} />使用数字人转场
        </label>
        {transition && <p className="muted">数字人开场出镜，随后缩入右上角圆框直到结尾。配音由系统在本机生成，仅将生成的音频发送给蝉镜做口型同步，可能消耗蝉豆。</p>}
        {!config.transition_available && <p className="muted">请管理员启用蝉镜数字人后使用转场。</p>}
      </>}
      {showsPerson && <Field label="数字人形象">
        <select value={digitalPerson} disabled={busy}
          onChange={event => {
            const next = event.target.value as DigitalPerson;
            setDigitalPerson(next);
            if (next !== "public") setPublicAvatar("");
          }}>
          <option value="public">蝉镜公共数字人</option>
          <option value="self" disabled={!config.personal_avatar}>
            {config.personal_avatar ? `本人数字人 · ${config.personal_avatar.name}` : "本人数字人（请先在系统设置完成蝉镜认证并绑定）"}
          </option>
        </select>
      </Field>}
      <Field label="配音"><select value={selectedVoice} onChange={event => {
        const next = event.target.value as Voice;
        if (next === "male" || next === "female") {
          if (next !== avatarGender) setPublicAvatar("");
          setTransitionGender(next);
        } else if (next === "minimax") {
          setCloneSource(config.minimax_voice_configured ? "saved" : "upload");
        } else if (next === "clone") {
          setCloneSource(config.reference_configured ? "saved" : "upload");
        }
        setVoice(next);
        setAudio(undefined);
        setAuthorized(false);
      }} disabled={busy}
        aria-describedby={isFramevideo ? "pixel-framevideo-notice" : voiceHint ? "pixel-voice-status" : undefined}>
        <option value="male">{isFramevideo ? "蝉镜公共男声" : publicTransition ? "本地默认男声" : "默认男声"}</option>
        <option value="female">{isFramevideo ? "蝉镜公共女声" : publicTransition ? "本地默认女声" : "默认女声"}</option>
        {isFramevideo && (
          <option value="chanjing_self" disabled={!config.personal_voice}>
            {config.personal_voice
              ? `蝉镜本人声音 · ${config.personal_voice.name}`
              : "蝉镜本人声音（请先在系统设置绑定）"}
          </option>
        )}
        {!isFramevideo && (
          <option value="clone" disabled={!config.clone_available}>
            {config.clone_available
              ? (config.reference_configured ? "音色克隆（本地 · 已保存本人声音）" : "音色克隆（本地 · 本人/参考音频）")
              : (config.reference_configured ? "音色克隆（本地 · 已保存本人声音，暂不可用）" : "音色克隆（本地 · 暂不可用）")}
          </option>
        )}
        <option value="minimax" disabled={!config.minimax_available}>
          {config.minimax_available
            ? (config.minimax_voice_configured
              ? `MiniMax 声音克隆 · ${config.minimax_voice_name || "默认音色"}`
              : "MiniMax 声音克隆（上传参考音频）")
            : "MiniMax 声音克隆（请在系统设置配置并启用）"}
        </option>
      </select></Field>
      {sample && <div className="pixel-voice-sample">
        <span className="muted">{sample.label}</span>
        <audio key={sample.url} aria-label={sample.label} controls preload="none" src={sample.url} />
      </div>}
      {usingChanjingSelf && config.personal_voice?.preview_url && <div className="pixel-voice-sample">
        <span className="muted">试听蝉镜本人声音：{config.personal_voice.name}</span>
        <audio key={config.personal_voice.id} aria-label="试听蝉镜本人声音" controls preload="none" src={config.personal_voice.preview_url} />
      </div>}
      {pickTransitionGender && <Field label="公共数字人形象性别"><select value={transitionGender} disabled={busy}
        onChange={event => { setTransitionGender(event.target.value as Gender); setPublicAvatar(""); }}>
        <option value="male">男性形象</option>
        <option value="female">女性形象</option>
      </select></Field>}
      {showPublicAvatars && <fieldset className="field" disabled={busy}>
        <legend>选择公共数字人形象</legend>
        <label className="check-row"><input type="radio" name="public-avatar" checked={!publicAvatar}
          onChange={() => setPublicAvatar("")} />按性别自动匹配</label>
        {avatarError && <p className="muted">暂时无法加载形象预览，可以使用自动匹配。</p>}
        {!avatarError && !avatars && <p className="muted">正在加载公共形象…</p>}
        {visibleAvatars && <div className="pixel-avatar-options">
          {visibleAvatars.map(person => <label key={person.id}>
            <img src={person.thumbnail} alt="" loading="lazy" referrerPolicy="no-referrer" />
            <span><input type="radio" name="public-avatar" checked={publicAvatar === person.id}
              onChange={() => setPublicAvatar(person.id)} />{person.name}</span>
          </label>)}
        </div>}
      </fieldset>}
      {!isFramevideo && <>
        {config.clone_available && usingLocalClone &&
          <p className="muted">音色克隆引擎：{engineName}</p>}
        {voiceHint && <p id="pixel-voice-status" role="status" className="muted">
          {config.reference_configured && "本人录音已保存。"}{voiceHint}
        </p>}
        {usingLocalClone && config.clone_available && config.reference_configured && (
          <fieldset className="field" disabled={busy}>
            <legend>克隆音源</legend>
            <div className="media-mode-options">
              <label>
                <input type="radio" name="clone-source" checked={effectiveCloneSource === "saved"}
                  onChange={() => setCloneSource("saved")} />
                使用已保存的本人声音
              </label>
              <label>
                <input type="radio" name="clone-source" checked={effectiveCloneSource === "upload"}
                  onChange={() => setCloneSource("upload")} />
                临时上传参考音频
              </label>
            </div>
          </fieldset>
        )}
        {usingLocalClone && usingSavedVoice && config.clone_available && (
          <p className="muted">将直接使用系统设置中已保存的本人声音，无需重复上传。</p>
        )}
        {usingLocalClone && usingUploadedClone && config.clone_available && <>
          <Field label="参考音频"><input type="file" accept=".wav,.mp3,.m4a,.flac" required aria-describedby="pixel-reference-hint"
            onChange={event => setAudio(event.target.files?.[0])} disabled={busy} /></Field>
          <p id="pixel-reference-hint" className="muted">
            WAV、MP3、M4A 或 FLAC，建议 2–30 秒，最多 10 MB。长音频取前 30 秒。
            {!config.reference_configured && "管理员也可在「系统设置 → 像素视频」保存本人声音以便每次复用。"}
          </p>
          <Field label="参考音频原文（可选）"><textarea rows={3} maxLength={500} value={reference}
            onChange={event => setReference(event.target.value)} disabled={busy} /></Field>
          <label className="check-row"><input type="checkbox" checked={authorized}
            onChange={event => setAuthorized(event.target.checked)} disabled={busy} />
            这是本人音频或已获得声音权利人授权。</label>
        </>}
      </>}
      {usingMinimax && config.minimax_available && <>
        <p className="muted">
          音色克隆引擎：MiniMax（{config.minimax_model || "speech-2.8-hd"}）
          {isFramevideo ? " · 先由 MiniMax 合成配音，再由蝉镜数字人完成口型同步" : ""}
        </p>
        {config.minimax_voice_configured && (
          <fieldset className="field" disabled={busy}>
            <legend>MiniMax 音源</legend>
            <div className="media-mode-options">
              <label>
                <input type="radio" name="minimax-source" checked={effectiveCloneSource === "saved"}
                  onChange={() => setCloneSource("saved")} />
                使用默认音色（{config.minimax_voice_name || "已配置"}）
              </label>
              <label>
                <input type="radio" name="minimax-source" checked={effectiveCloneSource === "upload"}
                  onChange={() => setCloneSource("upload")} />
                临时上传参考音频
              </label>
            </div>
          </fieldset>
        )}
        {usingSavedVoice && config.minimax_voice_configured && (
          <p className="muted">将直接使用系统设置中已绑定的 MiniMax 音色合成配音。</p>
        )}
        {usingUploadedClone && <>
          <Field label="MiniMax 参考音频"><input type="file" accept=".mp3,.m4a,.wav" required aria-describedby="minimax-reference-hint"
            onChange={event => setAudio(event.target.files?.[0])} disabled={busy} /></Field>
          <p id="minimax-reference-hint" className="muted">
            MP3、M4A 或 WAV，建议 10 秒–5 分钟清晰人声，最多 20 MB。管理员也可在「系统设置 → MiniMax 声音克隆」保存默认音色。
          </p>
          <label className="check-row"><input type="checkbox" checked={authorized}
            onChange={event => setAuthorized(event.target.checked)} disabled={busy} />
            这是本人音频或已获得声音权利人授权，同意上传至 MiniMax 合成配音。</label>
        </>}
      </>}
      <fieldset className="field" disabled={busy}>
        <legend>封面比例（可多选，不选则不生成封面）</legend>
        <div className="media-mode-options">
          {allCovers.map(option => (
            <label key={option}>
              <input type="checkbox" checked={coverRatios.includes(option)}
                onChange={event => setCoverRatios(prev => toggleCover(prev, option, event.target.checked))} />
              {coverLabels[option]}
            </label>
          ))}
        </div>
      </fieldset>
      <p className="muted">配音语速 {config.narration_speed ?? 1.2} 倍</p>
      {isFramevideo && <p id="pixel-framevideo-notice" className="muted">
        提交后，当前稿件正文将发送给蝉镜，生成可能消耗蝉豆。
      </p>}
      {job && <>
        <Field label="调整提示词（可选）"><textarea rows={3} maxLength={600} value={prompt}
          aria-describedby="pixel-regeneration-hint" disabled={busy} onChange={event => setPrompt(event.target.value)} /></Field>
        <p id="pixel-regeneration-hint" className="muted">
          {isFramevideo ? "支持暖色、冷色和大字幕。可输入「封面文案：先查保障」修改封面文字。"
            : "支持暖色、冷色、大字幕、关闭配乐、封面文案：先查保障、重点：保障责任。"}
        </p>
      </>}
      <div className="pixel-media-actions">
        {editing && <button type="button" disabled={busy} onClick={() => {
          setEditing(false);
          setPrompt("");
        }}>取消</button>}
        <button className="primary" type="submit"
          disabled={busy || !canGenerateWithVoice || !canGenerateWithPerson || variant.available === false}>
          {busy ? "正在提交…" : job ? "提交重新生成" : coverRatios.length ? "生成视频和封面" : "生成视频"}
        </button>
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
        {needsAutoCover ? (
          <p role="status" className="muted">正在自动生成高清封面…</p>
        ) : coverFailed ? (
          <p role="alert" className="error-text">{job.cover_error}</p>
        ) : generatedCovers.length > 0 ? (
          <fieldset className="field" disabled={busy || job.status === "attached"}>
            <legend>选择发布封面（可多选，也可不选）</legend>
            <div className="pixel-cover-options">
              {generatedCovers.map(option => <label key={option}>
                <img src={`/api/assets/pixel/${job.id}/${option}`} alt={coverLabels[option]} />
                <span>
                  <input type="checkbox" aria-label={coverLabels[option]}
                    checked={(job.status === "attached" ? attachedCovers : effectiveCovers).includes(option)}
                    onChange={event => setSelectedCovers(prev => toggleCover(prev, option, event.target.checked))} />
                  {coverLabels[option]}
                </span>
              </label>)}
            </div>
          </fieldset>
        ) : (
          <p className="muted">本次未生成封面，可直接关联视频。</p>
        )}
        {job.status !== "ready" && (
          <p role="status" className="pixel-media-status">
            {attachedCovers.length
              ? `已关联视频和 ${attachedCovers.map(item => coverLabels[item]).join("、")}。`
              : "已关联视频（未附带封面）。"}
          </p>
        )}
        {((coverFailed && config?.image_cover_enabled) || (config?.enabled && !editing) || (job.status === "ready" && !needsAutoCover)) && (
          <div className="pixel-media-actions">
            {config?.enabled && !editing &&
              <button type="button" disabled={busy} onClick={() => setEditing(true)}>重新生成</button>}
            {coverFailed && config?.image_cover_enabled && <button type="button" disabled={busy} onClick={generateCovers}>
              重试生成高清封面
            </button>}
            {job.status === "ready" && !needsAutoCover && (
              <button type="button" className="primary" disabled={busy}
                onClick={() => attach(coverFailed ? [] : undefined)}>
                {busy ? "正在关联…" : !coverFailed && effectiveCovers.length ? "关联视频和所选封面" : "仅关联视频"}
              </button>
            )}
          </div>
        )}
      </>}
    </div>}
  </section>;
}
