import { Loader2, Volume2, X } from "lucide-react";
import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { api, post, type Row } from "../api";
import { Field, getError } from "../components/ui";
import CartoonLoading from "../components/CartoonLoading";
import UnifiedMediaStudioPanel from "../components/UnifiedMediaStudioPanel";
import type { Ctx } from "../context";

const ANIMATION_SCHEME_IDS = new Set(["pixel", "lanshu"]);

type Gender = "male" | "female";
type AudioProvider = "" | "minimax" | "chanjing";
type Voice = Gender | "minimax" | "chanjing" | "chanjing_male" | "chanjing_female";
const ALL_VOICES: ReadonlySet<string> = new Set(["male", "female", "minimax", "chanjing", "chanjing_male", "chanjing_female"]);
function providerForVoice(v: Voice | ""): AudioProvider {
  if (!v) return "";
  return v === "chanjing" || v === "chanjing_male" || v === "chanjing_female" ? "chanjing" : "minimax";
}
type CloneSource = "saved" | "upload";
type DigitalPerson = "public" | "self";
type Cover = "portrait" | "landscape";
type Status = "queued" | "narrating" | "presenting" | "rendering" | "covering" | "ready" | "attached" | "failed";
type PublicAvatar = { id: string; name: string; gender: Gender; thumbnail: string };
type PersonalVoiceOption = { id: string; voice_id: string; voice_name: string; is_default: boolean };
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
  aspect_ratio?: "16:9" | "9:16";
  quality?: "ai" | "refined";
  director_mode?: string;
  render_engine?: string;
  beats_source?: string;
  word_timing?: string;
  voice?: Voice;
  prompt?: string;
  saved_voice?: boolean;
  transition_person?: DigitalPerson;
  transition_gender?: Gender;
  public_avatar_id?: string;
  cover_source?: "image_api" | "none";
  cover_error?: string;
  framevideo_self?: boolean;
  personal_voice_name?: string;
  minimax_voice_name?: string;
  minimax_voice_record_id?: string;
  chanjing_voice_name?: string;
  recoverable?: boolean;
  video_task_id?: string;
  queue_position?: number | null;
  queue_ahead?: number | null;
  queue_total?: number | null;
  queue_lane?: "cloud" | "local";
  queue_running?: number | null;
  queue_capacity?: number | null;
};
type Variant = { id: string; name: string; description: string; available?: boolean; demo_url?: string; aspect?: string };
type Scheme = {
  id: string;
  name: string;
  aspect: string;
  supported_aspects?: ("16:9" | "9:16")[];
  default_aspect?: "16:9" | "9:16";
  variants: Variant[];
};
type RuntimeSetup = {
  state: "ready" | "installing" | "failed" | "idle";
  stage: string;
  progress: number;
  error?: string | null;
  lanshu_engine?: "hyperframes" | "builtin" | "none";
  word_align?: boolean;
  full_ready?: boolean;
  log_tail?: string[];
};
type PronunciationCalibration = {
  enabled?: boolean;
  hit_count?: number;
  glossary?: { term: string; reading: string; minimax_rule?: string; tip: string }[];
  minimax_tone_rules?: string[];
};
type JobState = { job: PixelJob | null; previous?: PixelJob; pronunciation_calibration?: PronunciationCalibration };
type PixelConfig = {
  schemes?: Scheme[];
  enabled: boolean;
  unavailable_reasons?: string[];
  using_system_media?: boolean;
  lanshu_engine?: "hyperframes" | "builtin" | "none";
  llm_director_ready?: boolean;
  pixel_word_align_ready?: boolean;
  runtime_setup?: RuntimeSetup;
  transition_available?: boolean;
  image_cover_enabled?: boolean;
  narration_speed?: number;
  personal_avatar?: { name: string } | null;
  personal_voice?: { id: string; name: string; preview_url?: string } | null;
  minimax_available?: boolean;
  chanjing_audio_available?: boolean;
  chanjing_audio_voice_bound?: boolean;
  chanjing_audio_voice_id?: string;
  chanjing_audio_voice_name?: string;
  chanjing_audio_voice_source?: number;
  chanjing_audio_voice_preview_url?: string;
  chanjing_audio_voice_tts_supported?: boolean;
  minimax_voice_configured?: boolean;
  minimax_voice_name?: string;
  minimax_voice_record_id?: string;
  minimax_voices?: PersonalVoiceOption[];
  minimax_model?: string;
  audio_warnings?: { minimax?: string; chanjing?: string };
  clone_available: boolean;
  reference_configured?: boolean;
  clone_engine?: "spark" | "qwen";
  clone_unavailable_reason?: "spark_disabled" | "clone_runtime_missing" | null;
};
const fallbackSchemes: Scheme[] = [{ id: "pixel", name: "像素风讲解", aspect: "9:16 / 16:9",
  supported_aspects: ["9:16", "16:9"], default_aspect: "9:16",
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

export default function PixelMediaPanel({ draftId, version, run, onAttached, onOpenVoiceSettings, onOpenChanjingSettings }: {
  draftId: string;
  version: number;
  draft?: Row;
  run: Ctx["run"];
  onAttached: () => void;
  onOpenVoiceSettings?: () => void;
  onOpenChanjingSettings?: () => void;
}) {
  const [config, setConfig] = useState<PixelConfig>();
  const [job, setJob] = useState<PixelJob | null>();
  const [videoStudioMode, setVideoStudioMode] = useState<"unified" | "classic">("unified");
  const [previous, setPrevious] = useState<PixelJob>();
  const [editing, setEditing] = useState(false);
  const [schemeId, setSchemeId] = useState("pixel");
  const [variantId, setVariantId] = useState("arcade");
  const [aspectRatio, setAspectRatio] = useState<"16:9" | "9:16">("9:16");
  const [quality, setQuality] = useState<"ai" | "refined">("ai");
  const [transition, setTransition] = useState(false);
  const [digitalPerson, setDigitalPerson] = useState<DigitalPerson>("public");
  const [demoOpen, setDemoOpen] = useState(false);
  const [prompt, setPrompt] = useState("");
  const [audioProvider, setAudioProvider] = useState<AudioProvider>("");
  const [voice, setVoice] = useState<Voice | "">("");
  const [cloneSource, setCloneSource] = useState<CloneSource>("saved");
  const [selectedVoiceRecordId, setSelectedVoiceRecordId] = useState("");
  const [cloneAuditionBusy, setCloneAuditionBusy] = useState(false);
  const [cloneAuditionError, setCloneAuditionError] = useState("");
  const [cloneAuditionCache, setCloneAuditionCache] = useState<Record<string, string>>({});
  const cloneAuditionCacheRef = useRef<Record<string, string>>({});
  const [chanjingAuditionBusy, setChanjingAuditionBusy] = useState(false);
  const [chanjingAuditionError, setChanjingAuditionError] = useState("");
  const [chanjingAuditionCache, setChanjingAuditionCache] = useState<Record<string, { url: string; name: string }>>({});
  const [uploadAudioUrl, setUploadAudioUrl] = useState("");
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
  const sectionRef = useRef<HTMLElement>(null);
  const formRef = useRef<HTMLFormElement>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [dismissedFailedJobId, setDismissedFailedJobId] = useState("");
  const [loadError, setLoadError] = useState("");
  const [reload, setReload] = useState(0);
  const [runtimeSetup, setRuntimeSetup] = useState<RuntimeSetup | null>(null);
  const [runtimeInstallBusy, setRuntimeInstallBusy] = useState(false);
  const [pronCalibration, setPronCalibration] = useState<PronunciationCalibration | null>(null);
  const query = "/assets/pixel?" + new URLSearchParams({ draft_id: draftId, version: String(version) });
  const progressStage = (() => {
    if (!job || !(job.status in stage)) return undefined;
    if (job.status === "queued") {
      const ahead = typeof job.queue_ahead === "number" ? job.queue_ahead : null;
      const pos = typeof job.queue_position === "number" ? job.queue_position : null;
      if (ahead !== null && ahead > 0) {
        return `排队中 · 前方还有 ${ahead} 个任务`;
      }
      if (pos !== null && pos > 1) {
        return `排队中 · 前方还有 ${pos - 1} 个任务`;
      }
      return "排队中 · 即将开始";
    }
    return stage[job.status as keyof typeof stage];
  })();

  const schemes = config?.schemes ?? fallbackSchemes;
  const animationSchemes = schemes.filter(item => ANIMATION_SCHEME_IDS.has(item.id));
  const otherSchemes = schemes.filter(item => !ANIMATION_SCHEME_IDS.has(item.id));
  const scheme = schemes.find(item => item.id === schemeId) ?? schemes[0];
  const isAnimationGroup = ANIMATION_SCHEME_IDS.has(scheme.id) && animationSchemes.length > 0;
  const selectedPlanKey = isAnimationGroup ? "animation" : scheme.id;
  const totalAnimationVariants = animationSchemes.reduce((sum, item) => sum + item.variants.length, 0);
  const activeVariants = scheme.variants;
  const variant = activeVariants.find(item => item.id === variantId) ?? activeVariants[0];
  const demoUrl = variant.available === false ? undefined : variant.demo_url;
  const isFramevideo = scheme.id === "framevideo";
  const supportsTransition = !isFramevideo;
  const publicTransition = supportsTransition && transition && digitalPerson === "public";
  const selectedVoice: Voice | "" = voice && ALL_VOICES.has(voice) ? (voice as Voice) : "";
  const standardVoice = selectedVoice === "male" || selectedVoice === "female";
  const usingMinimax = selectedVoice === "minimax";
  const usingChanjingAudio = selectedVoice === "chanjing" || selectedVoice === "chanjing_male" || selectedVoice === "chanjing_female";
  const voiceChosen = Boolean(audioProvider && selectedVoice);
  const fixedGenderVoice: Gender | null =
    selectedVoice === "male" || selectedVoice === "chanjing_male"
      ? "male"
      : selectedVoice === "female" || selectedVoice === "chanjing_female"
        ? "female"
        : null;
  const hasSavedSource = Boolean(config?.minimax_voice_configured);
  const effectiveCloneSource: CloneSource = hasSavedSource ? cloneSource : "upload";
  const usingSavedVoice = usingMinimax && effectiveCloneSource === "saved";
  const usingUploadedClone = usingMinimax && effectiveCloneSource === "upload";
  const activeSavedVoice = (config?.minimax_voices ?? []).find((v) => v.id === selectedVoiceRecordId) ?? config?.minimax_voices?.[0];
  const activeSavedVoiceId = activeSavedVoice?.id || config?.minimax_voice_record_id || "";
  const activeSavedVoiceName = activeSavedVoice?.voice_name || config?.minimax_voice_name || "个人克隆声音";
  const cachedClonePreviewUrl = activeSavedVoiceId ? (cloneAuditionCache[activeSavedVoiceId] || "") : "";
  const sample = (audioProvider === "minimax" && standardVoice) ? voiceSamples[selectedVoice] : undefined;
  const activeChanjingPreviewUrl =
    audioProvider === "chanjing" && usingChanjingAudio
      ? (chanjingAuditionCache[selectedVoice]?.url
          || (selectedVoice === "chanjing" ? (config?.chanjing_audio_voice_preview_url || "") : ""))
      : "";
  const activeChanjingPreviewName =
    chanjingAuditionCache[selectedVoice]?.name
    || (selectedVoice === "chanjing" ? (config?.chanjing_audio_voice_name || "已绑定声音") : selectedVoice === "chanjing_male" ? "禅境公共男声" : "禅境公共女声");
  const minimaxSelectValue =
    audioProvider !== "minimax" || !selectedVoice
      ? ""
      : selectedVoice === "minimax"
        ? (effectiveCloneSource === "upload" ? "minimax:upload" : `minimax:${activeSavedVoiceId || "__default__"}`)
        : selectedVoice;
  const chooseFramevideoPerson = isFramevideo && variant.id !== "agent";
  const showsPerson = chooseFramevideoPerson || (supportsTransition && transition);
  const framevideoPublic = isFramevideo && (!chooseFramevideoPerson || digitalPerson === "public");
  const showPublicAvatars = publicTransition || framevideoPublic;
  const pickTransitionGender = showPublicAvatars && !fixedGenderVoice;
  const avatarGender = fixedGenderVoice ?? transitionGender;
  const visibleAvatars = avatars ? dedupeAvatars(avatars, avatarGender) : undefined;
  const minimaxAvailable = Boolean(config?.minimax_available ?? true);
  const chanjingAudioAvailable = Boolean(config?.chanjing_audio_available);
  const chanjingMainSiteBlocked =
    selectedVoice === "chanjing"
    && !isFramevideo
    && Boolean(config?.chanjing_audio_voice_id && config?.chanjing_audio_voice_source === 1);
  const canGenerateWithVoice = voiceChosen && (
    (audioProvider === "minimax" && standardVoice && minimaxAvailable)
    || (audioProvider === "chanjing" && usingChanjingAudio && chanjingAudioAvailable && !chanjingMainSiteBlocked)
    || (audioProvider === "minimax" && usingMinimax && Boolean(config?.minimax_available && (usingSavedVoice ? config?.minimax_voice_configured : Boolean(audio) && authorized)))
  );
  const canGenerateWithPerson = (!supportsTransition || !transition || config?.transition_available)
    && (!showsPerson || digitalPerson === "public" || config?.personal_avatar);

  useEffect(() => {
    const controller = new AbortController();
    setLoadError("");
    setError("");
    setDismissedFailedJobId("");
    const options = { signal: controller.signal };
    Promise.all([
      api<PixelConfig>("/assets/pixel/config", options),
      api<JobState>(query, options),
    ]).then(([settings, result]) => {
      if (controller.signal.aborted) return;
      setConfig(settings);
      setRuntimeSetup(settings.runtime_setup ?? null);
      setJob(result.job);
      setPrevious(result.previous);
      setPronCalibration(result.pronunciation_calibration ?? null);
      const firstScheme = settings.schemes?.find(item => item.variants.some(style => style.available !== false));
      const firstVariant = firstScheme?.variants.find(item => item.available !== false);
      const nextSchemeId = result.job?.scheme ?? firstScheme?.id ?? "pixel";
      const nextSchemeObj = settings.schemes?.find(item => item.id === nextSchemeId) ?? firstScheme;
      setSchemeId(nextSchemeId);
      setVariantId(result.job?.variant ?? firstVariant?.id ?? "arcade");
      setAspectRatio(result.job?.aspect_ratio ?? nextSchemeObj?.default_aspect ?? (nextSchemeId === "lanshu" ? "16:9" : "9:16"));
      setQuality(result.job?.quality === "refined" ? "refined" : "ai");
      setTransition(Boolean(result.job?.transition_person));
      setDigitalPerson(result.job?.framevideo_self ? "self" : result.job?.transition_person ?? "public");
      const jobVoice: Voice | "" = result.job?.voice && ALL_VOICES.has(result.job.voice) ? result.job.voice : "";
      setAudioProvider(providerForVoice(jobVoice));
      setVoice(jobVoice);
      setChanjingAuditionError("");
      setPrompt(result.job?.prompt ?? "");
      setCloneSource(
        result.job?.voice === "minimax"
          ? (result.job.saved_voice && settings.minimax_voice_configured ? "saved" : "upload")
          : (settings.minimax_voice_configured ? "saved" : "upload"),
      );
      const myVoices = Array.isArray(settings.minimax_voices) ? settings.minimax_voices : [];
      const jobRecordId = result.job?.minimax_voice_record_id;
      const matchedJobVoice = jobRecordId ? myVoices.find((v) => v.id === jobRecordId) : undefined;
      setSelectedVoiceRecordId(
        matchedJobVoice?.id
          || settings.minimax_voice_record_id
          || myVoices[0]?.id
          || "",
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
    if (runtimeSetup?.state !== "installing") return;
    let cancelled = false;
    const timer = window.setInterval(() => {
      api<RuntimeSetup>("/assets/pixel/runtime-status")
        .then((next) => {
          if (cancelled) return;
          setRuntimeSetup(next);
          if (next.state === "ready" || next.full_ready) {
            setReload((c) => c + 1);
          }
        })
        .catch(() => {
          // ignore transient polling error
        });
    }, 3000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [runtimeSetup?.state]);

  async function triggerRuntimeInstall() {
    if (runtimeInstallBusy) return;
    setRuntimeInstallBusy(true);
    setError("");
    try {
      const next = (await post("/assets/pixel/runtime-install", {})) as RuntimeSetup;
      setRuntimeSetup(next);
      if (next.state === "ready" || next.full_ready) {
        setReload((c) => c + 1);
      }
    } catch (failure) {
      setError(getError(failure));
    } finally {
      setRuntimeInstallBusy(false);
    }
  }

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

  useEffect(() => {
    cloneAuditionCacheRef.current = cloneAuditionCache;
  }, [cloneAuditionCache]);

  useEffect(() => {
    return () => {
      for (const url of Object.values(cloneAuditionCacheRef.current)) {
        if (url) URL.revokeObjectURL(url);
      }
    };
  }, []);

  useEffect(() => {
    if (!audio) {
      setUploadAudioUrl("");
      return;
    }
    const url = URL.createObjectURL(audio);
    setUploadAudioUrl(url);
    return () => URL.revokeObjectURL(url);
  }, [audio]);

  async function auditionSavedCloneVoice() {
    if (!activeSavedVoiceId || cloneAuditionBusy) return;
    setCloneAuditionBusy(true);
    setCloneAuditionError("");
    try {
      const resp = await fetch(`/api/my/voice-clone/${encodeURIComponent(activeSavedVoiceId)}/preview`, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      if (!resp.ok) {
        let msg = `试听生成失败（HTTP ${resp.status}）`;
        try {
          const errJson = await resp.json();
          if (errJson?.detail) msg = String(errJson.detail);
        } catch {
          // ignore
        }
        throw new Error(msg);
      }
      const blob = await resp.blob();
      const url = URL.createObjectURL(blob);
      setCloneAuditionCache((prev) => {
        if (prev[activeSavedVoiceId]) URL.revokeObjectURL(prev[activeSavedVoiceId]);
        return { ...prev, [activeSavedVoiceId]: url };
      });
    } catch (failure) {
      setCloneAuditionError(getError(failure));
    } finally {
      setCloneAuditionBusy(false);
    }
  }

  async function auditionChanjingVoice(targetVoice: Voice) {
    if (chanjingAuditionBusy) return;
    setChanjingAuditionBusy(true);
    setChanjingAuditionError("");
    try {
      const res = (await post("/assets/pixel/chanjing-audition", { voice: targetVoice })) as {
        preview_url?: string;
        voice_name?: string;
      };
      if (!res?.preview_url) throw new Error("当前禅境音色暂无可试听样例");
      setChanjingAuditionCache((prev) => ({
        ...prev,
        [targetVoice]: { url: res.preview_url!, name: res.voice_name || "禅境音色" },
      }));
    } catch (failure) {
      setChanjingAuditionError(getError(failure));
    } finally {
      setChanjingAuditionBusy(false);
    }
  }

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
    setDismissedFailedJobId("");
    setBusy(true);
    const payload = new FormData();
    payload.append("draft_id", draftId);
    payload.append("version", String(version));
    payload.append("scheme", scheme.id);
    payload.append("variant", variant.id);
    if (!isFramevideo) {
      payload.append("aspect_ratio", scheme.id === "pixel" ? aspectRatio : "16:9");
      payload.append("quality", quality);
    }
    if (supportsTransition && transition) payload.append("transition_person", digitalPerson);
    if (pickTransitionGender) payload.append("transition_gender", transitionGender);
    if (showPublicAvatars && publicAvatar) payload.append("public_avatar_id", publicAvatar);
    if (chooseFramevideoPerson && digitalPerson === "self") payload.append("framevideo_self", "true");
    payload.append("cover_ratios", coverRatios.length ? coverRatios.join(",") : "none");
    if (prompt.trim()) payload.append("prompt", prompt.trim());
    if (job) payload.append("replace_job_id", job.id);
    payload.append("voice", selectedVoice);
    if (usingSavedVoice) {
      payload.append("use_saved_reference", "true");
      if (selectedVoiceRecordId) payload.append("voice_record_id", selectedVoiceRecordId);
    }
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
    setDismissedFailedJobId("");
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

  // When clicking「重新生成」at the bottom of the drawer, smoothly scroll the drawer back up
  // to the configuration form at the top so the user can immediately adjust options.
  useEffect(() => {
    if (!editing) return;
    const raf = window.requestAnimationFrame(() => {
      const scroller = sectionRef.current?.closest(".modal-body");
      if (scroller) {
        scroller.scrollTo({ top: 0, behavior: "smooth" });
      }
      formRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
      const firstControl = formRef.current?.querySelector<HTMLElement>("select, input, textarea");
      firstControl?.focus({ preventScroll: true });
    });
    return () => window.cancelAnimationFrame(raf);
  }, [editing]);

  // Also scroll to the progress area when regeneration starts running
  useEffect(() => {
    if (!active) return;
    const raf = window.requestAnimationFrame(() => {
      const scroller = sectionRef.current?.closest(".modal-body");
      if (scroller) {
        scroller.scrollTo({ top: 0, behavior: "smooth" });
      }
    });
    return () => window.cancelAnimationFrame(raf);
  }, [active]);

  const formVisible = Boolean(accessReady && config?.enabled && (!previewReady || editing) && !active && !job?.recoverable);
  const showFailedJobError = Boolean(job?.status === "failed" && job.id !== dismissedFailedJobId);
  const activeErrorText = error || (showFailedJobError ? (job?.error || "生成失败，可以重新提交。") : "");
  const clearVoiceRelatedErrors = () => {
    setError("");
    setCloneAuditionError("");
    setChanjingAuditionError("");
    if (job?.status === "failed" && job.id) {
      setDismissedFailedJobId(job.id);
    }
  };

  const effectiveVideoMode = active || job?.recoverable ? "classic" : videoStudioMode;

  return <section ref={sectionRef} className="pixel-media" aria-label="根据文案生成视频">
    <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "space-between", gap: 8, marginBottom: 10 }}>
      <strong style={{ fontSize: 13 }}>短视频制作模式</strong>
      <div className="ums-seg-group" role="tablist" aria-label="视频制作模式切换">
        <button
          type="button"
          role="tab"
          aria-selected={effectiveVideoMode === "unified"}
          className={`ums-seg-btn${effectiveVideoMode === "unified" ? " is-active" : ""}`}
          onClick={() => setVideoStudioMode("unified")}
        >
          ⚡ 统一工作台（版本树 · 0 AI 换肤 · 多端正片）
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={effectiveVideoMode === "classic"}
          className={`ums-seg-btn${effectiveVideoMode === "classic" ? " is-active" : ""}`}
          onClick={() => setVideoStudioMode("classic")}
        >
          经典配音 / 数字人视频
        </button>
      </div>
    </div>
    {effectiveVideoMode === "unified" ? (
      <UnifiedMediaStudioPanel
        draftId={draftId}
        version={version}
        modality="video"
        run={run}
        onAttached={onAttached}
      />
    ) : (<>
    {!accessReady && !loadError && <CartoonLoading compact text="正在读取生成配置，请稍等…" />}
    {loadError && <div role="alert" className="error-text">
      <p>{loadError}</p>
      {!active && <button type="button" onClick={() => setReload(attempt => attempt + 1)}>重新读取</button>}
    </div>}
    {!formVisible && activeErrorText && <p role="alert" className="error-text">{activeErrorText}</p>}
    {job?.recoverable && <div>
      <p>数字人已生成视频（任务 {job.video_task_id}），可以继续用原素材制作成片和封面。</p>
      <div className="pixel-media-actions">
        <button type="button" className="primary" disabled={busy} onClick={recoverVideo}>
          {busy ? "正在恢复…" : "恢复已生成视频"}
        </button>
      </div>
    </div>}
    {accessReady && (pronCalibration?.hit_count ?? 0) > 0 && (
      <details
        style={{
          padding: "8px 12px",
          borderRadius: 8,
          border: "1px solid #bfdbfe",
          background: "#eff6ff",
          fontSize: 12,
          marginBottom: 8,
        }}
      >
        <summary style={{ cursor: "pointer", fontWeight: 600, color: "#1d4ed8" }}>
          配音多音字自动纠音已启用（命中 {pronCalibration!.hit_count} 处：
          {(pronCalibration!.glossary || []).slice(0, 3).map((g) => `${g.term} ${g.reading}`).join("、")}
          {(pronCalibration!.hit_count ?? 0) > 3 ? "…" : ""}）
        </summary>
        <ul style={{ margin: "6px 0 0", paddingLeft: 16, color: "#1e3a8a", lineHeight: 1.6 }}>
          {(pronCalibration!.glossary || []).map((g, idx) => (
            <li key={idx}>
              <strong>{g.term}</strong> → <code>{g.reading}</code>（{g.tip}）
            </li>
          ))}
        </ul>
      </details>
    )}
    {accessReady && !config.enabled && !active && !job?.recoverable && <div role="status">
      <p>当前无法生成视频，请联系管理员检查「音频配置」或在「数字人」测试开通禅境音频。</p>
      {!!config.unavailable_reasons?.length && (
        <ul className="muted" style={{ margin: "6px 0 0 18px", fontSize: 12, padding: 0 }}>
          {config.unavailable_reasons.map((reason, idx) => <li key={idx}>{reason}</li>)}
        </ul>
      )}
    </div>}
    {formVisible && config && <form ref={formRef} className="pixel-media-form" onSubmit={generate}>
      <div className="pixel-form-row">
        <Field label="生成方案"><select value={selectedPlanKey} disabled={busy} onChange={event => {
          const val = event.target.value;
          if (val === "animation") {
            if (ANIMATION_SCHEME_IDS.has(scheme.id)) return;
            const next = animationSchemes.find(item => item.variants.some(style => style.available !== false)) ?? animationSchemes[0];
            if (next) {
              const nextVariant = next.variants.find(item => item.available !== false) ?? next.variants[0];
              setSchemeId(next.id);
              setVariantId(nextVariant.id);
              setAspectRatio(next.default_aspect ?? (next.id === "lanshu" ? "16:9" : "9:16"));
            }
            return;
          }
          const next = schemes.find(item => item.id === val);
          if (next) {
            const nextVariant = next.variants.find(item => item.available !== false) ?? next.variants[0];
            setSchemeId(next.id);
            setVariantId(nextVariant.id);
            setAspectRatio(next.default_aspect ?? (next.id === "lanshu" ? "16:9" : "9:16"));
            if (next.id === "framevideo" && nextVariant.id === "agent") {
              setDigitalPerson("public");
            }
          }
        }}>
          {animationSchemes.length > 0 && (
            <option
              value="animation"
              disabled={animationSchemes.every(item => item.variants.every(style => style.available === false))}
            >
              动画方案
            </option>
          )}
          {otherSchemes.map(item => <option value={item.id} key={item.id} disabled={item.variants.every(style => style.available === false)}>
            {item.name}
          </option>)}
        </select></Field>
        {isAnimationGroup ? (
          totalAnimationVariants > 1 ? (
            <div className="pixel-style-options">
              <Field label="生成风格"><select value={`${scheme.id}:${variant.id}`} disabled={busy} onChange={event => {
                const raw = event.target.value;
                const sep = raw.indexOf(":");
                if (sep < 0) return;
                const nextSchemeId = raw.slice(0, sep);
                const nextVariantId = raw.slice(sep + 1);
                const nextSchemeObj = animationSchemes.find(item => item.id === nextSchemeId);
                if (nextSchemeId !== scheme.id) {
                  setSchemeId(nextSchemeId);
                  setAspectRatio(nextSchemeObj?.default_aspect ?? (nextSchemeId === "lanshu" ? "16:9" : "9:16"));
                }
                setVariantId(nextVariantId);
              }}>
                {animationSchemes.length > 1 ? animationSchemes.map(group => (
                  <optgroup key={group.id} label={group.name}>
                    {group.variants.map(item => (
                      <option key={`${group.id}:${item.id}`} value={`${group.id}:${item.id}`} disabled={item.available === false}>
                        {item.name}{item.available === false ? "（暂不可用）" : ""}
                      </option>
                    ))}
                  </optgroup>
                )) : animationSchemes[0].variants.map(item => (
                  <option key={`${animationSchemes[0].id}:${item.id}`} value={`${animationSchemes[0].id}:${item.id}`} disabled={item.available === false}>
                    {item.name}{item.available === false ? "（暂不可用）" : ""}
                  </option>
                ))}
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
          ) : null
        ) : activeVariants.length > 1 ? (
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
      </div>
      {(variant.description || scheme.id !== "pixel") && (
        <p className="muted pixel-scheme-note">
          {scheme.id !== "pixel" && <span className="badge" style={{ marginRight: 6 }}>画幅 {variant.aspect ?? scheme.aspect}</span>}
          {variant.description}
        </p>
      )}
      {scheme.id === "pixel" && (
        <fieldset className="field" disabled={busy}>
          <legend>成片画幅</legend>
          <div className="media-mode-options">
            <label>
              <input type="radio" name="pixel-aspect" checked={aspectRatio === "9:16"}
                onChange={() => setAspectRatio("9:16")} />
              9∶16 竖屏（720×1280 · 推荐）
            </label>
            <label>
              <input type="radio" name="pixel-aspect" checked={aspectRatio === "16:9"}
                onChange={() => setAspectRatio("16:9")} />
              16∶9 横屏（1920×1080）
            </label>
          </div>
        </fieldset>
      )}
      {!isFramevideo && (
        <>
          <fieldset className="field" disabled={busy}>
            <legend>导演编排模式</legend>
            <div className="media-mode-options">
              <label>
                <input type="radio" name="video-quality" checked={quality === "ai"}
                  onChange={() => setQuality("ai")} />
                AI 智能分镜（推荐 · 自动编排图表/节奏）
              </label>
              <label>
                <input type="radio" name="video-quality" checked={quality === "refined"}
                  onChange={() => setQuality("refined")} />
                官方精制模式（深度编排{scheme.id === "lanshu" ? " + 逐集脚本" : ""}）
              </label>
            </div>
          </fieldset>
          <div className="pixel-inline-flags">
            <span
              className="pill"
              style={{
                fontSize: 11.5,
                background: config.llm_director_ready ? "rgba(22,163,74,0.12)" : "rgba(217,119,6,0.14)",
                color: config.llm_director_ready ? "#15803d" : "#b45309",
              }}
            >
              AI 导演：{config.llm_director_ready ? "已就绪" : "未配置模型（走增强规则）"}
            </span>
            {supportsTransition && (
              <label className="check-row" style={{ margin: 0 }}>
                <input type="checkbox" checked={transition} disabled={busy || (!transition && !config.transition_available)}
                  onChange={event => setTransition(event.target.checked)} />使用数字人转场
              </label>
            )}
          </div>
          {supportsTransition && transition && <p className="muted pixel-scheme-note">数字人开场出镜，随后缩入右上角圆框直到结尾。配音由统一音频服务生成，仅将生成的音频发送给数字人做口型同步，可能消耗数字人时长额度。</p>}
          {supportsTransition && !config.transition_available && <p className="muted pixel-scheme-note">请管理员启用数字人后使用转场。</p>}
          {runtimeSetup?.state === "installing" && (
            <div style={{ marginBottom: 8, padding: "8px 10px", borderRadius: 8, background: "rgba(37,99,235,0.06)", border: "1px solid rgba(37,99,235,0.18)" }}>
              <div style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12, color: "#1d4ed8", fontWeight: 500 }}>
                <Loader2 size={14} className="spin" />
                <span>正在同步补齐线上完全体（{runtimeSetup.progress}%）：{runtimeSetup.stage}</span>
              </div>
              <div style={{ marginTop: 6, height: 4, borderRadius: 99, background: "rgba(37,99,235,0.15)", overflow: "hidden" }}>
                <div style={{ width: `${Math.max(4, Math.min(100, runtimeSetup.progress))}%`, height: "100%", background: "#2563eb", transition: "width 0.3s ease" }} />
              </div>
            </div>
          )}
          {!config.using_system_media
            && runtimeSetup?.state !== "installing"
            && (config.lanshu_engine !== "hyperframes" || !config.pixel_word_align_ready) && (
            <div style={{ marginBottom: 8, padding: "8px 10px", borderRadius: 8, background: "rgba(217,119,6,0.08)", border: "1px solid rgba(217,119,6,0.22)", display: "flex", flexDirection: "column", gap: 6 }}>
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
                <span style={{ fontSize: 12, color: "#92400e" }}>
                  当前服务器尚未补齐全部完全体组件，点击后将在后台自动安装并与本地保持一致。
                </span>
                <button
                  type="button"
                  className="secondary-button"
                  style={{ fontSize: 12, padding: "4px 10px" }}
                  disabled={runtimeInstallBusy}
                  onClick={triggerRuntimeInstall}
                >
                  {runtimeInstallBusy ? "启动中..." : "一键补齐线上完全体"}
                </button>
              </div>
              {runtimeSetup?.state === "failed" && runtimeSetup.error && (
                <p className="error-text" style={{ margin: 0, fontSize: 11 }}>
                  上次补齐失败：{runtimeSetup.error}
                </p>
              )}
            </div>
          )}
        </>
      )}
      {isFramevideo && supportsTransition && <>
        <label className="check-row" style={{ margin: "0 0 8px" }}>
          <input type="checkbox" checked={transition} disabled={busy || (!transition && !config.transition_available)}
            onChange={event => setTransition(event.target.checked)} />使用数字人转场
        </label>
        {transition && <p className="muted pixel-scheme-note">数字人开场出镜，随后缩入右上角圆框直到结尾。配音由统一音频服务生成，仅将生成的音频发送给数字人做口型同步，可能消耗数字人时长额度。</p>}
        {!config.transition_available && <p className="muted pixel-scheme-note">请管理员启用数字人后使用转场。</p>}
      </>}
      {(showsPerson || pickTransitionGender) && (
        <div className="pixel-form-row">
          {showsPerson && <Field label="数字人形象">
            <select value={digitalPerson} disabled={busy}
              onChange={event => {
                const next = event.target.value as DigitalPerson;
                setDigitalPerson(next);
                if (next !== "public") setPublicAvatar("");
              }}>
              <option value="public">公共数字人</option>
              <option value="self" disabled={!config.personal_avatar}>
                {config.personal_avatar
                  ? `本人数字人 · ${config.personal_avatar.name}`
                  : config.using_system_media
                    ? "本人数字人（请先在「个人配置 → 禅境数字人」完成认证并绑定）"
                    : "本人数字人（请先在系统设置完成认证并绑定）"}
              </option>
            </select>
          </Field>}
          {pickTransitionGender && <Field label="公共数字人形象性别"><select value={transitionGender} disabled={busy}
            onChange={event => { setTransitionGender(event.target.value as Gender); setPublicAvatar(""); }}>
            <option value="male">男性形象</option>
            <option value="female">女性形象</option>
          </select></Field>}
        </div>
      )}
      <div className="pixel-audio-grid">
        <fieldset className="field" disabled={busy} data-testid="audio-provider-selector">
          <legend>配音服务（音频引擎）</legend>
          <div className="media-mode-options">
            <label>
              <input
                type="radio"
                name="audio-provider"
                value="minimax"
                checked={audioProvider === "minimax"}
                disabled={!minimaxAvailable}
                onChange={() => {
                  setAudioProvider("minimax");
                  setVoice("");
                  setAudio(undefined);
                  setAuthorized(false);
                  clearVoiceRelatedErrors();
                }}
              />
              MiniMax 音频{!minimaxAvailable ? "（未开通）" : ""}
            </label>
            <label>
              <input
                type="radio"
                name="audio-provider"
                value="chanjing"
                checked={audioProvider === "chanjing"}
                disabled={!chanjingAudioAvailable}
                onChange={() => {
                  setAudioProvider("chanjing");
                  setVoice("");
                  setAudio(undefined);
                  setAuthorized(false);
                  clearVoiceRelatedErrors();
                }}
              />
              禅境音频{!chanjingAudioAvailable ? "（未开通）" : ""}
            </label>
          </div>
          {!audioProvider && (
            <p className="muted" style={{ margin: "6px 0 0", fontSize: 12 }}>
              请先选择使用 <strong>MiniMax 音频</strong> 或 <strong>禅境音频</strong>，再选择具体视频配音。
            </p>
          )}
        </fieldset>

        {audioProvider === "minimax" && (
          <Field label="选择 MiniMax 视频音频">
            <select
              data-testid="audio-voice-selector"
              value={minimaxSelectValue}
              disabled={busy || !minimaxAvailable}
              aria-describedby={isFramevideo ? "pixel-framevideo-notice" : undefined}
              onChange={event => {
                const raw = event.target.value;
                clearVoiceRelatedErrors();
                setAudio(undefined);
                setAuthorized(false);
                if (!raw) {
                  setVoice("");
                  return;
                }
                if (raw === "male" || raw === "female") {
                  if (raw !== avatarGender) setPublicAvatar("");
                  setTransitionGender(raw);
                  setVoice(raw);
                  return;
                }
                if (raw === "minimax:upload") {
                  setVoice("minimax");
                  setCloneSource("upload");
                  return;
                }
                if (raw.startsWith("minimax:")) {
                  const recId = raw.slice("minimax:".length);
                  setVoice("minimax");
                  setCloneSource("saved");
                  if (recId && recId !== "__default__") setSelectedVoiceRecordId(recId);
                }
              }}
            >
              <option value="">请选择具体视频音频…</option>
              <option value="male">默认男声</option>
              <option value="female">默认女声</option>
              {config.minimax_voice_configured && (config.minimax_voices?.length ? (
                config.minimax_voices.map((item) => (
                  <option key={item.id} value={`minimax:${item.id}`}>
                    我的克隆声音 · {item.voice_name}{item.is_default ? "（默认）" : ""}
                  </option>
                ))
              ) : (
                <option value="minimax:__default__">
                  我的克隆声音 · {config.minimax_voice_name || "个人音色"}
                </option>
              ))}
              <option value="minimax:upload">临时上传参考音频克隆</option>
            </select>
          </Field>
        )}

        {audioProvider === "chanjing" && (
          <Field label="选择禅境视频音频">
            <select
              data-testid="audio-voice-selector"
              value={usingChanjingAudio ? selectedVoice : ""}
              disabled={busy || !chanjingAudioAvailable}
              aria-describedby={isFramevideo ? "pixel-framevideo-notice" : undefined}
              onChange={event => {
                const raw = event.target.value as Voice | "";
                clearVoiceRelatedErrors();
                if (!raw) {
                  setVoice("");
                  return;
                }
                if (raw === "chanjing_male" || raw === "chanjing_female") {
                  const nextGender: Gender = raw === "chanjing_female" ? "female" : "male";
                  if (nextGender !== avatarGender) setPublicAvatar("");
                  setTransitionGender(nextGender);
                }
                setVoice(raw);
              }}
            >
              <option value="">请选择具体视频音频…</option>
              {config.chanjing_audio_voice_id ? (
                <option
                  value="chanjing"
                  disabled={!isFramevideo && config.chanjing_audio_voice_source === 1}
                >
                  {config.chanjing_audio_voice_bound ? "已绑定个人声音" : "默认音色"} · {config.chanjing_audio_voice_name || config.chanjing_audio_voice_id}
                  {!isFramevideo && config.chanjing_audio_voice_source === 1
                    ? "（主站音色仅支持数字人口播，动画方案请改选公共音色或克隆 OpenAPI 音色）"
                    : ""}
                </option>
              ) : (
                <option value="chanjing">禅境音频 · 自动匹配中文公共音色</option>
              )}
              <option value="chanjing_male">禅境公共男声</option>
              <option value="chanjing_female">禅境公共女声</option>
            </select>
          </Field>
        )}
      </div>
      {activeErrorText && (
        <p role="alert" className="error-text" data-testid="voice-panel-error" style={{ margin: "4px 0 8px" }}>
          {activeErrorText}
        </p>
      )}
      {!activeErrorText && audioProvider && config.audio_warnings?.[audioProvider] && (
        <div
          role="status"
          data-testid="voice-preflight-warning"
          style={{
            margin: "4px 0 8px",
            padding: "8px 12px",
            borderRadius: 8,
            border: "1px solid #f59e0b",
            background: "#fffbeb",
            color: "#92400e",
            fontSize: 12,
            lineHeight: 1.5,
          }}
        >
          <strong>配音前置提醒：</strong>该配音服务最近一次调用返回「{config.audio_warnings[audioProvider]}」。为避免排队渲染失败，建议先确认账户余额/配置，或切换另一项可用配音服务。
        </div>
      )}

      {audioProvider === "chanjing" && usingChanjingAudio && chanjingAudioAvailable && (
        selectedVoice === "chanjing" && !isFramevideo && config.chanjing_audio_voice_id && config.chanjing_audio_voice_source === 1 ? (
          <p role="alert" className="error-text" style={{ fontSize: 12.5 }}>
            当前绑定的「{config.chanjing_audio_voice_name || config.chanjing_audio_voice_id}」为蝉镜主站个人音色（source=1），蝉镜开放平台独立语音合成不支持主站音色，仅可用于「数字人」方案。动画方案请改选「禅境公共男声 / 女声」
            {onOpenChanjingSettings && (
              <>
                ，或{" "}
                <button type="button" className="text-button" onClick={onOpenChanjingSettings}>
                  {config.using_system_media ? "前往「个人配置 → 禅境数字人」克隆 OpenAPI 定制音色" : "前往「系统设置 → 数字人」克隆 OpenAPI 定制音色"}
                </button>
              </>
            )}
            。
          </p>
        ) : (
          <>
            <p className="muted">
              音频模式：禅境音频
              {selectedVoice === "chanjing" && config.chanjing_audio_voice_name
                ? `（${config.chanjing_audio_voice_bound ? "已绑定个人声音：" : ""}${config.chanjing_audio_voice_name}）`
                : ""}
              {isFramevideo
                ? (selectedVoice === "chanjing" && config.chanjing_audio_voice_source === 1
                  ? " · 由蝉镜数字人直出接口直接调用主站个人音色合成口播视频"
                  : " · 先由禅境音频合成配音，再驱动数字人口型同步")
                : " · 由禅境开放平台合成清晰口播配音"}
              {onOpenChanjingSettings && (
                <>
                  {" · "}
                  <button type="button" className="text-button" onClick={onOpenChanjingSettings}>
                    {config.using_system_media ? "前往「个人配置 → 禅境数字人」绑定/切换声音" : "前往「系统设置 → 数字人」调整默认音色"}
                  </button>
                </>
              )}
            </p>
            <div className="pixel-voice-sample" data-testid="audio-audition-section">
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap", width: "100%" }}>
                <span className="muted">试听禅境音频 · {activeChanjingPreviewName}</span>
                {!activeChanjingPreviewUrl && (
                  <button
                    type="button"
                    disabled={busy || chanjingAuditionBusy}
                    onClick={() => void auditionChanjingVoice(selectedVoice as Voice)}
                  >
                    {chanjingAuditionBusy ? <Loader2 size={14} className="spin" /> : <Volume2 size={14} />}
                    {chanjingAuditionBusy ? "正在获取试听…" : "试听禅境音频"}
                  </button>
                )}
              </div>
              {activeChanjingPreviewUrl && (
                <audio
                  key={activeChanjingPreviewUrl}
                  aria-label={`试听禅境音频：${activeChanjingPreviewName}`}
                  controls
                  preload="none"
                  src={activeChanjingPreviewUrl}
                />
              )}
              {chanjingAuditionError && (
                <p role="alert" className="error-text" style={{ margin: 0 }}>{chanjingAuditionError}</p>
              )}
            </div>
          </>
        )
      )}
      {sample && <div className="pixel-voice-sample" data-testid="audio-audition-section">
        <span className="muted">{sample.label}</span>
        <audio key={sample.url} aria-label={sample.label} controls preload="none" src={sample.url} />
      </div>}
      {showPublicAvatars && <fieldset className="field" disabled={busy}>
        <legend>选择公共数字人形象</legend>
        <label className="check-row"><input type="radio" name="public-avatar" checked={!publicAvatar}
          onChange={() => setPublicAvatar("")} />按性别自动匹配</label>
        {avatarError && <p className="muted">暂时无法加载形象预览，可以使用自动匹配。</p>}
        {!avatarError && !avatars && <CartoonLoading compact text="正在加载公共形象，请稍等…" />}
        {visibleAvatars && <div className="pixel-avatar-options">
          {visibleAvatars.map(person => <label key={person.id}>
            <img src={person.thumbnail} alt="" loading="lazy" referrerPolicy="no-referrer" />
            <span><input type="radio" name="public-avatar" checked={publicAvatar === person.id}
              onChange={() => setPublicAvatar(person.id)} />{person.name}</span>
          </label>)}
        </div>}
      </fieldset>}
      {audioProvider === "minimax" && usingMinimax && config.minimax_available && <>
        <p className="muted">
          音频模式：MiniMax 声音克隆（仅本人声音可用，与其他成员数据隔离）
          {isFramevideo ? " · 先由音频服务合成配音，再由数字人完成口型同步" : ""}
        </p>
        {usingSavedVoice && config.minimax_voice_configured && (
          <div className="pixel-voice-sample" data-testid="audio-audition-section">
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap", width: "100%" }}>
              <span className="muted">试听克隆声音 · {activeSavedVoiceName}</span>
              <button
                type="button"
                className={cachedClonePreviewUrl ? "text-button" : ""}
                disabled={busy || cloneAuditionBusy || !activeSavedVoiceId}
                onClick={() => void auditionSavedCloneVoice()}
              >
                {cloneAuditionBusy ? <Loader2 size={14} className="spin" /> : <Volume2 size={14} />}
                {cloneAuditionBusy
                  ? "正在生成试听…"
                  : cachedClonePreviewUrl
                    ? "重新生成试听"
                    : "试听克隆声音"}
              </button>
            </div>
            {cachedClonePreviewUrl && (
              <audio
                key={cachedClonePreviewUrl}
                aria-label={`试听克隆声音：${activeSavedVoiceName}`}
                controls
                autoPlay
                preload="auto"
                src={cachedClonePreviewUrl}
              />
            )}
            {cloneAuditionError && (
              <p role="alert" className="error-text" style={{ margin: 0 }}>{cloneAuditionError}</p>
            )}
          </div>
        )}
        {!config.minimax_voice_configured && onOpenVoiceSettings && (
          <p className="muted">
            你尚未保存个人专属克隆声音，可直接临时上传，或{" "}
            <button type="button" className="text-button" onClick={onOpenVoiceSettings}>
              {config.using_system_media ? "前往「个人配置 → 声音克隆」保存我的声音" : "前往「系统设置 → 音频配置」保存声音"}
            </button>
            （配置后可反复复用，仅本人可见）。
          </p>
        )}
        {usingUploadedClone && <>
          <Field label="参考音频"><input type="file" accept=".mp3,.m4a,.wav" required aria-describedby="minimax-reference-hint"
            onChange={event => { clearVoiceRelatedErrors(); setAudio(event.target.files?.[0]); }} disabled={busy} /></Field>
          {uploadAudioUrl && (
            <div className="pixel-voice-sample" data-testid="audio-audition-section">
              <span className="muted">试听已选参考音频</span>
              <audio key={uploadAudioUrl} aria-label="试听已选参考音频" controls preload="metadata" src={uploadAudioUrl} />
            </div>
          )}
          <p id="minimax-reference-hint" className="muted">
            MP3、M4A 或 WAV，建议 10 秒–5 分钟清晰人声，最多 20 MB。也可在{config.using_system_media ? "「个人配置 → 声音克隆」" : "「系统设置 → 音频配置」"}保存个人专属音色以便复用。
          </p>
          <label className="check-row"><input type="checkbox" checked={authorized}
            onChange={event => setAuthorized(event.target.checked)} disabled={busy} />
            这是本人音频或已获得声音权利人授权，同意上传用于音频合成配音。</label>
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
      {isFramevideo && <p id="pixel-framevideo-notice" className="muted">
        提交后，当前稿件将由所选音频服务合成配音并驱动数字人生成视频，可能消耗数字人时长额度。
      </p>}
      {(!isFramevideo || job) && <>
        <Field label={isFramevideo ? "调整提示词（可选）" : "导演与画面要求（可选）"}><textarea rows={2} maxLength={600} value={prompt}
          placeholder={isFramevideo
            ? "例：暖色、大字幕、封面文案：先查保障"
            : "例：第二段用柱状图对比保费，节奏紧凑，重点突出等待期和免赔额，不要配乐"}
          aria-describedby="pixel-regeneration-hint" disabled={busy} onChange={event => setPrompt(event.target.value)} /></Field>
        <p id="pixel-regeneration-hint" className="muted">
          {isFramevideo ? "支持暖色、冷色和大字幕。可输入「封面文案：先查保障」修改封面文字。"
            : "可直接描述镜头、图表、对比、重点词、节奏或配色要求，也支持「关闭配乐、暖色、冷色、大字幕、封面文案：…」。"}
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
    {demoOpen && demoUrl && <StyleDemo
      title={ANIMATION_SCHEME_IDS.has(scheme.id) ? `${variant.name} Demo` : `${scheme.name} · ${variant.name} Demo`}
      src={demoUrl}
      onClose={() => setDemoOpen(false)}
    />}
    {job && progressStage && (() => {
      const percent = Math.max(0, Math.min(100, Math.round(job.progress ?? 0)));
      const laneHint = job.status === "queued" && typeof job.queue_position === "number"
        ? `${job.queue_lane === "cloud" ? `云端数字人通道（${job.queue_capacity ?? 5} 并发）` : "本机渲染通道"} · 当前排第 ${job.queue_position} 位${typeof job.queue_running === "number" && job.queue_running > 0 ? `（${job.queue_running} 个任务执行中）` : ""}`
        : "";
      return <div className="pixel-media-progress">
        <div className="pixel-media-progress-head">
          <p role="status">{progressStage}，可以关闭面板，稍后回来查看。</p>
          <strong>{percent}%</strong>
        </div>
        <progress max={100} value={percent} aria-label="视频生成进度" aria-valuetext={`${progressStage} ${percent}%`} />
        {laneHint && <p className="muted" style={{ marginTop: 6, fontSize: 12 }}>{laneHint}</p>}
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
              <button type="button" disabled={busy} onClick={() => {
                setPrompt(job.prompt ?? "");
                setEditing(true);
              }}>重新生成</button>}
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
    </>)}
  </section>;
}
