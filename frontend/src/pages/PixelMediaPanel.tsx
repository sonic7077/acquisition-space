import { X } from "lucide-react";
import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { api, post } from "../api";
import { Field, getError } from "../components/ui";
import type { Ctx } from "../context";

type Gender = "male" | "female";
type Voice = Gender | "clone" | "saved";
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
  cover?: Cover;
  scheme?: string;
  variant?: string;
  voice?: Exclude<Voice, "saved">;
  saved_voice?: boolean;
  transition_person?: DigitalPerson;
  transition_gender?: Gender;
  public_avatar_id?: string;
  cover_source?: "image_api";
  cover_error?: string;
  framevideo_self?: boolean;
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
const coverLabels = { portrait: "3∶4 竖版封面", landscape: "4∶3 横版封面" } as const;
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
  const [transitionGender, setTransitionGender] = useState<Gender>("male");
  const [publicAvatar, setPublicAvatar] = useState("");
  const [avatars, setAvatars] = useState<PublicAvatar[]>();
  const [avatarError, setAvatarError] = useState(false);
  const [audio, setAudio] = useState<File>();
  const [reference, setReference] = useState("");
  const [authorized, setAuthorized] = useState(false);
  const [presenterImage, setPresenterImage] = useState<File>();
  const [presenterAuthorized, setPresenterAuthorized] = useState(false);
  const [presenterImageError, setPresenterImageError] = useState("");
  const [cover, setCover] = useState<Cover>("portrait");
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
  const variant = scheme.variants.find(item => item.id === variantId) ?? scheme.variants[0];
  const demoUrl = variant.available === false ? undefined : variant.demo_url;
  const isFramevideo = scheme.id === "framevideo";
  const isPresenter = scheme.id === "lanshu" && variant.id === "presenter";
  const supportsTransition = !isPresenter && !isFramevideo;
  const publicTransition = supportsTransition && transition && digitalPerson === "public";
  const selectedVoice = isFramevideo && voice !== "female" ? "male" : voice;
  const standardVoice = selectedVoice === "male" || selectedVoice === "female";
  const sample = !isFramevideo && standardVoice ? voiceSamples[selectedVoice] : undefined;
  const pickTransitionGender = publicTransition && !standardVoice;
  const avatarGender = standardVoice ? selectedVoice : transitionGender;
  const visibleAvatars = avatars?.filter(person => person.gender === avatarGender);
  const canGenerateWithVoice = selectedVoice === "saved" ? canUseSaved
    : selectedVoice !== "clone" || (config?.clone_available && Boolean(audio) && authorized);
  const chooseFramevideoPerson = isFramevideo && variant.id === "presenter";
  const showsPerson = chooseFramevideoPerson || (supportsTransition && transition);
  const canGenerateWithPerson = (!supportsTransition || !transition || config?.transition_available)
    && (!showsPerson || digitalPerson === "public" || config?.personal_avatar);
  const canGenerateWithPresenter = !isPresenter || Boolean(presenterImage && presenterAuthorized);
  const presenterVariant = schemes.find(item => item.id === "lanshu")?.variants.find(item => item.id === "presenter");

  function resetPresenterInput() {
    setPresenterImage(undefined);
    setPresenterAuthorized(false);
    setPresenterImageError("");
  }

  useEffect(() => {
    const controller = new AbortController();
    setLoadError("");
    resetPresenterInput();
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
      setVoice(result.job?.saved_voice ? "saved" : result.job?.voice ?? "male");
      setTransitionGender(result.job?.transition_gender ?? (result.job?.voice === "female" ? "female" : "male"));
      setPublicAvatar(result.job?.public_avatar_id ?? "");
      setCover(result.job?.cover ?? "portrait");
    }).catch(failure => {
      if (!controller.signal.aborted) setLoadError(getError(failure));
    });
    return () => controller.abort();
  }, [query, reload]);

  useEffect(() => {
    if (!publicTransition) return;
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
  }, [publicTransition]);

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
        || !canGenerateWithPresenter || !canGenerateWithPerson || variant.available === false) return;
    setError("");
    setBusy(true);
    const payload = new FormData();
    payload.append("draft_id", draftId);
    payload.append("version", String(version));
    payload.append("scheme", scheme.id);
    payload.append("variant", variant.id);
    if (supportsTransition && transition) payload.append("transition_person", digitalPerson);
    if (pickTransitionGender) payload.append("transition_gender", transitionGender);
    if (publicTransition && publicAvatar) payload.append("public_avatar_id", publicAvatar);
    if (chooseFramevideoPerson && digitalPerson === "self") payload.append("framevideo_self", "true");
    if (prompt.trim()) payload.append("prompt", prompt.trim());
    if (job) payload.append("replace_job_id", job.id);
    payload.append("voice", selectedVoice === "saved" ? "clone" : selectedVoice);
    if (isPresenter && presenterImage) {
      payload.append("presenter_image", presenterImage);
      payload.append("presenter_authorized", "true");
    }
    if (selectedVoice === "saved") payload.append("use_saved_reference", "true");
    if (selectedVoice === "clone" && audio) {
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
      resetPresenterInput();
      setCover("portrait");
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
  const needsCover = job?.status === "ready" && (job.cover_error || (config?.image_cover_enabled && job.cover_source !== "image_api"));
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
    {job?.recoverable && <div className="pixel-media-actions">
      <p>蝉镜已生成视频（任务 {job.video_task_id}），可以继续用原素材制作成片和封面。</p>
      <button type="button" className="primary" disabled={busy} onClick={recoverVideo}>
        {busy ? "正在恢复…" : "恢复已生成视频"}
      </button>
    </div>}
    {accessReady && !config.enabled && !active && !job?.recoverable && <div role="status">
      <p>{config.reference_configured && "本人录音已保存。"}当前无法生成视频，请联系管理员检查开关和运行环境。</p>
      {presenterVariant?.available === false && <p className="muted">数字人口播：{presenterVariant.description}</p>}
    </div>}
    {accessReady && config.enabled && (!previewReady || editing) && !active && !job?.recoverable && <form onSubmit={generate}>
      <Field label="生成方案"><select value={scheme.id} disabled={busy} onChange={event => {
        const next = schemes.find(item => item.id === event.target.value);
        if (next) {
          setSchemeId(next.id);
          setVariantId((next.variants.find(item => item.available !== false) ?? next.variants[0]).id);
          resetPresenterInput();
          if (next.id === "framevideo") {
            if (voice === "clone" || voice === "saved") setVoice("male");
            setAudio(undefined);
            setReference("");
            setAuthorized(false);
          }
        }
      }}>
        {schemes.map(item => <option value={item.id} key={item.id} disabled={item.variants.every(style => style.available === false)}>
          {item.name}
        </option>)}
      </select></Field>
      <div className="pixel-style-options">
        <Field label="生成风格"><select value={variant.id} disabled={busy} onChange={event => {
          setVariantId(event.target.value);
          resetPresenterInput();
        }}>
          {scheme.variants.map(item => <option value={item.id} key={item.id} disabled={item.available === false}>
            {item.name}{item.available === false ? "（暂不可用）" : ""}
          </option>)}
        </select></Field>
        {demoUrl && <button type="button" className="text-button" aria-haspopup="dialog" onClick={() => setDemoOpen(true)}>
          查看 Demo
        </button>}
      </div>
      <p className="muted">成片画幅：{variant.aspect ?? scheme.aspect}</p>
      <p className="muted">{variant.description}</p>
      {scheme.id === "lanshu" && !isPresenter && presenterVariant?.available === false &&
        <p className="muted">数字人口播：{presenterVariant.description}</p>}
      {isPresenter && variant.available !== false && <>
        <Field label="数字人照片"><input type="file" accept=".png,.jpg,.jpeg,image/png,image/jpeg" required
          aria-describedby="pixel-presenter-image-hint" disabled={busy} onChange={event => {
            resetPresenterInput();
            const input = event.currentTarget;
            const file = input.files?.[0];
            if (!file) return;
            if (!/\.(?:png|jpe?g)$/i.test(file.name) || (file.type && !["image/png", "image/jpeg"].includes(file.type))) {
              setPresenterImageError("数字人照片仅支持 PNG、JPG 格式。");
              input.value = "";
            } else if (!file.size || file.size > 8 * 1024 * 1024) {
              setPresenterImageError("数字人照片必须大于 0 且不超过 8 MB。");
              input.value = "";
            } else setPresenterImage(file);
          }} /></Field>
        <p className="muted" id="pixel-presenter-image-hint">
          上传一张清晰、无遮挡的成年人单人正脸照。支持 PNG、JPG，最多 8 MB。只在运行获客空间的主机处理。
          口播沿用当前稿件和所选配音，实际配音时长最多 60 秒。
        </p>
        {presenterImageError && <p role="alert" className="error-text">{presenterImageError}</p>}
        <label className="check-row"><input type="checkbox" checked={presenterAuthorized} required
          disabled={busy || !presenterImage} onChange={event => setPresenterAuthorized(event.target.checked)} />
          确认照片中的人物已成年，且我有权使用其肖像。</label>
      </>}
      {supportsTransition && <>
        <label className="check-row">
          <input type="checkbox" checked={transition} disabled={busy || (!transition && !config.transition_available)}
            onChange={event => setTransition(event.target.checked)} />使用数字人转场
        </label>
        {transition && <p className="muted">数字人开场出镜，随后缩入右上角圆框直到结尾。配音由系统在本机生成，仅将生成的音频发送给蝉镜做口型同步，可能消耗蝉豆。</p>}
        {!config.transition_available && <p className="muted">请管理员启用蝉镜数字人直连后使用转场。</p>}
      </>}
      {showsPerson && <Field label="数字人形象">
        <select value={digitalPerson} disabled={busy}
          onChange={event => setDigitalPerson(event.target.value as DigitalPerson)}>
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
        }
        setVoice(next);
      }} disabled={busy}
        aria-describedby={isFramevideo ? "pixel-framevideo-notice" : voiceHint ? "pixel-voice-status" : undefined}>
        <option value="male">{isFramevideo ? "蝉镜公共男声" : publicTransition ? "本地默认男声" : "默认男声"}</option>
        <option value="female">{isFramevideo ? "蝉镜公共女声" : publicTransition ? "本地默认女声" : "默认女声"}</option>
        {!isFramevideo && <>
          <option value="saved" disabled={!canUseSaved}>
            {canUseSaved ? "使用本人声音（已保存）" : config.reference_configured
              ? "已配置的本人音色（暂不可用）" : "使用本人声音（请先在系统设置保存录音）"}
          </option>
          <option value="clone" disabled={!config.clone_available}>克隆参考音色</option>
        </>}
      </select></Field>
      {sample && <div className="pixel-voice-sample">
        <span className="muted">{sample.label}</span>
        <audio key={sample.url} aria-label={sample.label} controls preload="none" src={sample.url} />
      </div>}
      {pickTransitionGender && <Field label="公共数字人形象性别"><select value={transitionGender} disabled={busy}
        onChange={event => { setTransitionGender(event.target.value as Gender); setPublicAvatar(""); }}>
        <option value="male">男性形象</option>
        <option value="female">女性形象</option>
      </select></Field>}
      {publicTransition && <fieldset className="field" disabled={busy}>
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
      <p className="muted">配音语速 {config.narration_speed ?? 1.2} 倍</p>
      {isFramevideo ? <p id="pixel-framevideo-notice" className="muted">
        提交后，当前稿件正文将发送给蝉镜，生成可能消耗蝉豆。
      </p> : <>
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
      </>}
      {job && <>
        <Field label="调整提示词（可选）"><textarea rows={3} maxLength={600} value={prompt}
          aria-describedby="pixel-regeneration-hint" disabled={busy} onChange={event => setPrompt(event.target.value)} /></Field>
        <p id="pixel-regeneration-hint" className="muted">
          {isFramevideo ? "支持暖色、冷色和大字幕。可输入「封面文案：先查保障」修改封面文字。"
            : "支持暖色、冷色、大字幕、关闭配乐、封面文案：先查保障、重点：保障责任。"}
        </p>
      </>}
      <div className="pixel-media-actions">
        <button className="primary" type="submit"
          disabled={busy || !canGenerateWithVoice || !canGenerateWithPresenter || !canGenerateWithPerson || variant.available === false}>
          {busy ? "正在提交…" : job ? "提交重新生成" : "生成视频和封面"}
        </button>
        {editing && <button type="button" disabled={busy} onClick={() => {
          setEditing(false);
          setPrompt("");
          resetPresenterInput();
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
        {needsCover ? <div>
          {job.cover_error && <p role="status">{job.cover_error}</p>}
          {config?.image_cover_enabled && <button type="button" disabled={busy} onClick={generateCovers}>
            {job.cover_error ? "重试生成高清封面" : "生成高清封面"}
          </button>}
        </div> : <fieldset className="field" disabled={busy || job.status === "attached"}>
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
        </fieldset>}
        <div className="pixel-media-actions">
          {job.status === "ready" ? !needsCover && <button type="button" className="primary" disabled={busy} onClick={attach}>
            {busy ? "正在关联…" : "关联视频和所选封面"}
          </button> : <p role="status">已关联视频和 {coverLabels[job.cover ?? cover]}。</p>}
          {config?.enabled && !editing &&
            <button type="button" disabled={busy} onClick={() => setEditing(true)}>重新生成</button>}
        </div>
      </>}
    </div>}
  </section>;
}
