import { CheckCircle2, Clock, Columns2, Download, ExternalLink, FileText, Film, LayoutGrid, Loader2, Paperclip, Pause, Play, Plus, RefreshCw, RotateCcw, SlidersHorizontal, Volume2, X } from "lucide-react";
import { useCallback, useEffect, useId, useRef, useState, type FormEvent, type RefObject } from "react";
import { api, post, type Row } from "../api";
import AdaptiveSelect from "../components/AdaptiveSelect";
import ChanjingAudioPlayer, { preloadChanjingPreview } from "../components/ChanjingAudioPlayer";
import { Field, getError } from "../components/ui";
import CartoonLoading from "../components/CartoonLoading";
import UnifiedMediaStudioPanel from "../components/UnifiedMediaStudioPanel";
import WorkshopTemplatePickerModal from "../components/WorkshopTemplatePickerModal";
import type { Ctx } from "../context";

const ANIMATION_SCHEME_IDS = new Set(["pixel", "lanshu", "markmap", "flat"]);

type Gender = "male" | "female";
type AudioProvider = "" | "minimax" | "chanjing" | "custom_audio";
type Voice = Gender | "minimax" | "chanjing" | "chanjing_male" | "chanjing_female" | "custom_audio";
const ALL_VOICES: ReadonlySet<string> = new Set(["male", "female", "minimax", "chanjing", "chanjing_male", "chanjing_female", "custom_audio"]);
function providerForVoice(v: Voice | ""): AudioProvider {
  if (!v) return "";
  if (v === "custom_audio") return "custom_audio";
  return v === "chanjing" || v === "chanjing_male" || v === "chanjing_female" ? "chanjing" : "minimax";
}
type CloneSource = "saved" | "upload";
type DigitalPerson = "public" | "self";
type Cover = "portrait" | "landscape";
type Status = "queued" | "calibrating" | "narrating" | "presenting" | "rendering" | "covering" | "ready" | "attached" | "failed";
type CalibrationIssue = { timecode?: string; type?: string; problem?: string; fix?: string };
type CalibrationDiagnosis = {
  round?: number;
  summary?: string;
  issues?: CalibrationIssue[];
  global_adjustments?: string[];
  frame_count?: number;
  vision_used?: boolean;
  audit_mode?: string;
  vision_warning?: string;
  model?: string;
  source_video_attached?: boolean;
};
type CalibrationHistoryItem = {
  round: number;
  source_job_id?: string;
  feedback: string;
  summary?: string;
  scheme?: string;
  variant?: string;
  keep_audio?: boolean;
  keep_covers?: boolean;
  created_at?: string;
};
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
  flat_canvas_qa?: {
    smoke_ok?: boolean;
    vlm_qa_used?: boolean;
    vlm_qa_passed?: boolean;
    vlm_qa_summary?: string;
    auto_repaired?: boolean;
  };
  learning?: { references: number; reused: number; tracks: number; components?: number; disabled: boolean };
  director_brief?: { question: string; point: string; thread: string };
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
  queue_waiting_ahead?: number | null;
  queue_blocker?: {
    id: string;
    status?: string;
    progress?: number;
    detail?: string;
    mine?: boolean;
    owner_name?: string;
    title?: string;
  } | null;
  queue_can_cancel_blocker?: boolean;
  can_cancel?: boolean;
  render_detail?: string;
  render_mode?: "auto" | "cloud_only";
  render_node_name?: string;
  packaging_mode?: "classic" | "enhanced";
  active_variant?: "classic" | "enhanced";
  has_presenter_source?: boolean;
  has_contact_sheet?: boolean;
  cloud_chanjing_sec?: number;
  packaging_metrics?: {
    packaging_mode?: "classic" | "enhanced";
    rendered_on?: string;
    render_node_name?: string;
    render_elapsed_sec?: number;
    duration_sec?: number;
    keypoint_callout_enabled?: boolean;
    keypoint_callout_count?: number;
    callouts?: Array<{ id?: string; tag?: string; label?: string; start_sec: number; end_sec: number }>;
    loudnorm_enabled?: boolean;
    target_lufs?: number | null;
    input_lufs?: number | null;
    output_lufs?: number | null;
    contact_sheet_enabled?: boolean;
    qc_passed?: boolean;
    black_frame_count?: number;
    checked_frames?: number;
    transition_spliced?: boolean;
  };
  compare_variants?: Record<
    string,
    {
      mode: "classic" | "enhanced";
      has_video?: boolean;
      has_portrait?: boolean;
      has_landscape?: boolean;
      has_contact_sheet?: boolean;
      packaging_metrics?: PixelJob["packaging_metrics"];
      updated_at?: string;
    }
  >;
  render_metrics?: {
    elapsed_sec?: number;
    render_elapsed_sec?: number;
    upload_elapsed_sec?: number;
    avg_fps?: number;
    frame_count?: number;
    chunks?: number;
    gpu_accelerated?: boolean;
  };
  cancel_requested?: boolean;
  created_at?: string;
  updated_at?: string;
  version_index?: number;
  calibration_of?: string;
  calibration_round?: number;
  calibration_feedback?: string;
  calibration_diagnosis?: CalibrationDiagnosis;
  calibration_history?: CalibrationHistoryItem[];
  reuse_audio?: boolean;
  reused_covers?: boolean;
  can_calibrate?: boolean;
  can_reuse_audio?: boolean;
  can_reuse_covers?: boolean;
  markmap_style?: "clean" | "rich";
  markmap_badge_enabled?: boolean;
  markmap_badge_org?: string;
  markmap_badge_license?: string;
  use_draft_script?: boolean;
  custom_audio_name?: string;
  custom_srt_name?: string;
  markmap_qa?: {
    timeline_warnings?: number;
    preview_frame_count?: number;
    timing_source?: string;
    alignment_match_ratio?: number | null;
    alignment_warning?: string;
    vlm_qa_used?: boolean;
    vlm_qa_passed?: boolean;
    vlm_qa_summary?: string;
    auto_repaired?: boolean;
  };
  markmap_deliverables?: {
    mindmap_html?: boolean;
    mindmap_overview?: boolean;
    markmap_outline?: boolean;
    narration_srt?: boolean;
  };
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
  markmap_ready?: boolean;
  markmap_env?: {
    ready?: boolean;
    browser_channel?: string;
    sans_font?: string;
    handwriting_font?: string;
    all_tools_ready?: boolean;
  };
  custom_audio_available?: boolean;
  owner_persona?: {
    name?: string;
    role?: string;
    org?: string;
    license_no?: string;
  } | null;
  flat_ready?: boolean;
  jaycen_ready?: boolean;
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
type TreeSummary = {
  node_count: number;
  active_count: number;
  latest_at?: string | null;
};
type JobState = {
  job: PixelJob | null;
  previous?: PixelJob;
  versions?: PixelJob[];
  tree_summary?: TreeSummary;
  script_chars?: number;
  estimated_duration_sec?: number;
  pronunciation_calibration?: PronunciationCalibration;
};

function formatEtaRange(minMinutes: number, maxMinutes: number): string {
  const fmt = (v: number) => (v % 1 === 0 ? String(v) : v.toFixed(1).replace(/\.0$/, ""));
  const a = Math.max(0.5, Math.round(minMinutes * 2) / 2);
  const b = Math.max(a + 0.5, Math.round(maxMinutes * 2) / 2);
  return `${fmt(a)}–${fmt(b)} 分钟`;
}

function estimateGenerationInfo(
  schemeId: string,
  quality: "ai" | "refined",
  markmapStyle: "clean" | "rich",
  estimatedAudioSec = 0,
): { etaText: string; thinkingLabel: string; thinkingBadge: string } {
  const durScale = estimatedAudioSec > 0 ? Math.max(0.75, Math.min(2.6, estimatedAudioSec / 90)) : 1;
  if (schemeId === "framevideo") {
    return {
      etaText: formatEtaRange(2.0 * durScale, 4.5 * durScale),
      thinkingLabel: "云端数字人合成",
      thinkingBadge: "云端数字人 + 后期包装",
    };
  }
  if (schemeId === "flat") {
    if (quality === "refined") {
      return {
        etaText: formatEtaRange(3.5 * durScale, 6.5 * durScale),
        thinkingLabel: "深度高推理 (high) + 5 帧视觉质检",
        thinkingBadge: "深度思考 · 高推理",
      };
    }
    return {
      etaText: formatEtaRange(1.5 * durScale, 3.0 * durScale),
      thinkingLabel: "标准推理 (medium)",
      thinkingBadge: "标准思考 · 中等推理",
    };
  }
  if (schemeId === "lanshu") {
    if (quality === "refined") {
      return {
        etaText: formatEtaRange(2.5 * durScale, 4.5 * durScale),
        thinkingLabel: "深度高推理 (high) + 专属动效脚本",
        thinkingBadge: "深度思考 · 高推理",
      };
    }
    return {
      etaText: formatEtaRange(1.0 * durScale, 2.5 * durScale),
      thinkingLabel: "标准推理 (medium)",
      thinkingBadge: "标准思考 · 中等推理",
    };
  }
  if (schemeId === "markmap") {
    if (markmapStyle === "rich") {
      return {
        etaText: formatEtaRange(2.5 * durScale, 4.5 * durScale),
        thinkingLabel: "标准推理 (medium) + 关键帧视觉审片",
        thinkingBadge: "标准思考 + 视觉审片",
      };
    }
    return {
      etaText: formatEtaRange(2.0 * durScale, 3.5 * durScale),
      thinkingLabel: "标准推理 (medium) + 关键帧视觉审片",
      thinkingBadge: "标准思考 + 视觉审片",
    };
  }
  // pixel (Jaycen v5)
  return {
    etaText: formatEtaRange(1.5 * durScale, 3.0 * durScale),
    thinkingLabel: "标准推理 (medium) + 像素逐帧渲染",
    thinkingBadge: "标准思考 · 中等推理",
  };
}

function estimateStyleOptionSuffix(schemeId: string, estimatedAudioSec = 0): string {
  if (schemeId === "flat") {
    const ai = estimateGenerationInfo("flat", "ai", "clean", estimatedAudioSec).etaText;
    const ref = estimateGenerationInfo("flat", "refined", "clean", estimatedAudioSec).etaText;
    return `（标准 ${ai} / 精修 ${ref}）`;
  }
  if (schemeId === "lanshu") {
    const ai = estimateGenerationInfo("lanshu", "ai", "clean", estimatedAudioSec).etaText;
    return `（标准约 ${ai}）`;
  }
  const info = estimateGenerationInfo(schemeId, "ai", "clean", estimatedAudioSec);
  return `（约 ${info.etaText}）`;
}

function versionStyleTitle(ver: PixelJob, schemes: Scheme[]): string {
  const sc = schemes.find((s) => s.id === ver.scheme);
  const vr = sc?.variants.find((v) => v.id === ver.variant);
  const name = vr?.name || sc?.name || ver.variant || ver.scheme || "短视频";
  if (ver.scheme === "markmap") {
    return `${name}·${ver.markmap_style === "rich" ? "丰富批注" : "极简白板"}`;
  }
  if (ver.scheme === "flat" || ver.scheme === "lanshu") {
    return `${name}·${ver.quality === "refined" ? "深度精修" : "标准"}`;
  }
  return name;
}
type PixelConfig = {
  schemes?: Scheme[];
  enabled: boolean;
  unavailable_reasons?: string[];
  using_system_media?: boolean;
  lanshu_engine?: "hyperframes" | "builtin" | "none";
  markmap_ready?: boolean;
  markmap_env?: {
    ready?: boolean;
    browser_channel?: string;
    sans_font?: string;
    handwriting_font?: string;
    all_tools_ready?: boolean;
  };
  custom_audio_available?: boolean;
  owner_persona?: {
    name?: string;
    role?: string;
    org?: string;
    license_no?: string;
  } | null;
  flat_ready?: boolean;
  jaycen_ready?: boolean;
  llm_director_ready?: boolean;
  pixel_word_align_ready?: boolean;
  client_timeline_node?: {
    online: boolean;
    node_id: string;
    node_name: string;
    platform_key?: string;
    engines?: string[];
  } | null;
  client_timeline_status?: {
    online: boolean;
    reason?: "online" | "no_paired_node" | "nodes_offline" | "missing_capability";
    paired_count?: number;
    offline_node_names?: string[];
    node_name?: string;
    message?: string;
  } | null;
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
const fallbackSchemes: Scheme[] = [{ id: "pixel", name: "像素风", aspect: "16:9",
  supported_aspects: ["16:9"], default_aspect: "16:9",
  variants: [{ id: "arcade", name: "街机闯关", description: "角色、章节进度与道具卡" }] }];
const stage = {
  queued: "已排队",
  calibrating: "正在附带原视频审片并校准分镜",
  narrating: "正在生成配音",
  presenting: "正在生成数字人口型",
  rendering: "正在渲染视频和封面",
  covering: "正在生成高清发布封面",
} as const;
const CALIBRATION_QUICK_TAGS = [
  "画面与口播内容有偏差",
  "内容表达进度与口播不同步",
  "图表或数字展示有误",
  "镜头切换偏慢，请加快节奏",
  "核心重点不够突出",
  "文字排版拥挤或元素遮挡",
] as const;

function formatTimecodeSec(seconds: number): string {
  const s = Math.max(0, Math.floor(Number.isFinite(seconds) ? seconds : 0));
  const mm = String(Math.floor(s / 60)).padStart(2, "0");
  const ss = String(s % 60).padStart(2, "0");
  return `${mm}:${ss}`;
}

function parseTimecodeToSec(tc?: string): number | null {
  if (!tc) return null;
  const m = tc.trim().match(/^(\d{1,2})[:：](\d{2})$/);
  if (!m) return null;
  return Number(m[1]) * 60 + Number(m[2]);
}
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

function mapSchemeVariantToStudioSkillId(schemeId: string, variantId: string): string {
  if (schemeId === "flat") return "workshop-timeline-flat";
  if (schemeId === "markmap") return "workshop-timeline-markmap";
  if (schemeId === "lanshu") return `workshop-timeline-lanshu:${variantId || "editorial"}`;
  if (schemeId === "pixel") return `copy-pixel-explainer:${variantId || "arcade"}`;
  if (schemeId === "framevideo") return "copy-framevideo-compositor";
  return "copy-pixel-explainer:arcade";
}

function mapStudioTemplateToSchemeVariant(item: Row): { scheme: string; variant: string } | null {
  const rawId = String(item.id || "").trim();
  const baseRaw = String(item.base_skill_id || rawId).trim();
  const colonIdx = rawId.indexOf(":");
  const idBase = colonIdx > 0 && !rawId.startsWith("cs-") ? rawId.slice(0, colonIdx) : baseRaw;
  const idVar = colonIdx > 0 && !rawId.startsWith("cs-") ? rawId.slice(colonIdx + 1) : "";
  const sid = idBase.toLowerCase();
  if (sid === "workshop-timeline-flat" || sid === "copy-flat-vector-video") {
    return { scheme: "flat", variant: "vector" };
  }
  if (sid === "workshop-timeline-markmap" || sid === "copy-markmap-mindmap-video") {
    return { scheme: "markmap", variant: "mindmap" };
  }
  if (sid === "workshop-timeline-lanshu" || sid === "copy-lanshu-explainer") {
    return { scheme: "lanshu", variant: idVar || String(item.overlay?.variant || "editorial") };
  }
  if (sid === "copy-pixel-explainer" || sid === "pixel-explainer-video") {
    return { scheme: "pixel", variant: idVar || String(item.overlay?.variant || "arcade") };
  }
  if (sid === "copy-framevideo-compositor") {
    return { scheme: "framevideo", variant: "presenter" };
  }
  return null;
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
  const [studioView, setStudioView] = useState<"form" | "tree" | "classic">("form");
  const [initialViewResolved, setInitialViewResolved] = useState(false);
  const userSwitchedViewRef = useRef(false);
  const [treeStats, setTreeStats] = useState<{ nodeCount: number; activeCount: number }>({ nodeCount: 0, activeCount: 0 });
  const [studioTemplates, setStudioTemplates] = useState<Row[]>([]);
  const [templatePickerOpen, setTemplatePickerOpen] = useState(false);
  const [selectedTemplateId, setSelectedTemplateId] = useState("");
  const [lastCreatedNodeId, setLastCreatedNodeId] = useState("");
  const [treeReloadNonce, setTreeReloadNonce] = useState(0);
  const switchStudioView = useCallback((next: "form" | "tree" | "classic") => {
    userSwitchedViewRef.current = true;
    setInitialViewResolved(true);
    setStudioView(next);
  }, []);
  const handleTreeStatsChange = useCallback((stats: { nodeCount: number; activeCount: number }) => {
    setTreeStats((prev) =>
      prev.nodeCount === stats.nodeCount && prev.activeCount === stats.activeCount ? prev : stats,
    );
  }, []);
  const [previous, setPrevious] = useState<PixelJob>();
  const [versions, setVersions] = useState<PixelJob[]>([]);
  const [selectedVersionId, setSelectedVersionId] = useState("");
  const [compareSplitMode, setCompareSplitMode] = useState(false);
  const [compareLeftId, setCompareLeftId] = useState("");
  const [compareRightId, setCompareRightId] = useState("");
  const [scriptChars, setScriptChars] = useState(0);
  const [estimatedAudioSec, setEstimatedAudioSec] = useState(0);
  const [calibratingOpen, setCalibratingOpen] = useState(false);
  const [calibrationFeedback, setCalibrationFeedback] = useState("");
  const [calibrationKeepAudio, setCalibrationKeepAudio] = useState(true);
  const [calibrationKeepCovers, setCalibrationKeepCovers] = useState(true);
  const [calibrationFocusTimes, setCalibrationFocusTimes] = useState<number[]>([]);
  const [calibrationDuration, setCalibrationDuration] = useState(0);
  const [diagnosisExpanded, setDiagnosisExpanded] = useState(false);
  const videoRef = useRef<HTMLVideoElement>(null);
  const compareLeftRef = useRef<HTMLVideoElement>(null);
  const compareRightRef = useRef<HTMLVideoElement>(null);
  const calibrationInputRef = useRef<HTMLTextAreaElement>(null);
  const [editing, setEditing] = useState(false);
  const [schemeId, setSchemeId] = useState("pixel");
  const [variantId, setVariantId] = useState("arcade");
  const [quality, setQuality] = useState<"ai" | "refined">("ai");
  const [cloudOnlyRender, setCloudOnlyRender] = useState(false);
  const [transition, setTransition] = useState(false);
  const [transitionExecutionMode, setTransitionExecutionMode] = useState<"demo_first" | "direct_parallel_final">("demo_first");
  const [digitalPerson, setDigitalPerson] = useState<DigitalPerson>("public");
  const [demoOpen, setDemoOpen] = useState(false);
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
  const [chanjingPreviewRetryNonce, setChanjingPreviewRetryNonce] = useState(0);
  const [uploadAudioUrl, setUploadAudioUrl] = useState("");
  const [transitionGender, setTransitionGender] = useState<Gender>("male");
  const [publicAvatar, setPublicAvatar] = useState("");
  const [avatars, setAvatars] = useState<PublicAvatar[]>();
  const [avatarError, setAvatarError] = useState(false);
  const [audio, setAudio] = useState<File>();
  const [customAudioFile, setCustomAudioFile] = useState<File>();
  const [customAudioPreviewUrl, setCustomAudioPreviewUrl] = useState("");
  const [customSrtFile, setCustomSrtFile] = useState<File>();
  const [useDraftScript, setUseDraftScript] = useState(true);
  const [markmapStyle, setMarkmapStyle] = useState<"clean" | "rich">("clean");
  const [markmapBadgeEnabled, setMarkmapBadgeEnabled] = useState(false);
  const [markmapBadgeOrg, setMarkmapBadgeOrg] = useState("");
  const [markmapBadgeLicense, setMarkmapBadgeLicense] = useState("");
  const [reference, setReference] = useState("");
  const [authorized, setAuthorized] = useState(false);
  const [coverRatios, setCoverRatios] = useState<Cover[]>(allCovers);
  const [selectedCovers, setSelectedCovers] = useState<Cover[]>(allCovers);
  const autoCoverTriggered = useRef("");
  const sectionRef = useRef<HTMLElement>(null);
  const formRef = useRef<HTMLFormElement>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [clientPromptOpen, setClientPromptOpen] = useState(false);
  const [clientCheckBusy, setClientCheckBusy] = useState(false);
  const [clientCheckHint, setClientCheckHint] = useState("");
  const [dismissedFailedJobId, setDismissedFailedJobId] = useState("");
  const [loadError, setLoadError] = useState("");
  const [reload, setReload] = useState(0);
  const [runtimeSetup, setRuntimeSetup] = useState<RuntimeSetup | null>(null);
  const [runtimeInstallBusy, setRuntimeInstallBusy] = useState(false);
  const [pronCalibration, setPronCalibration] = useState<PronunciationCalibration | null>(null);
  const [packagingMode, setPackagingMode] = useState<"classic" | "enhanced">("enhanced");
  const [enableKeypointCallouts, setEnableKeypointCallouts] = useState(true);
  const [enableLoudnormLufs16, setEnableLoudnormLufs16] = useState(true);
  const [enableContactSheet9, setEnableContactSheet9] = useState(true);
  const [compareViewMode, setCompareViewMode] = useState<"" | "classic" | "enhanced">("");
  const [compareBusy, setCompareBusy] = useState(false);
  const query = "/assets/pixel?" + new URLSearchParams({ draft_id: draftId, version: String(version) });
  const progressStage = (() => {
    if (!job || !(job.status in stage)) return undefined;
    if (job.status === "queued") {
      const waiting = typeof job.queue_waiting_ahead === "number"
        ? job.queue_waiting_ahead
        : (typeof job.queue_position === "number" ? Math.max(0, job.queue_position - 1) : 0);
      const blocker = job.queue_blocker;
      const blockerText = blocker
        ? `当前渲染中的任务进度 ${Math.max(0, Math.min(100, Math.round(blocker.progress ?? 0)))}%`
        : "";
      if (waiting > 0) {
        return `排队中 · 前面还有 ${waiting} 个排队任务${blockerText ? `（${blockerText}）` : ""}`;
      }
      if (blocker) {
        return `排队第 1 位 · 等待当前渲染任务完成（对方进度 ${Math.max(0, Math.min(100, Math.round(blocker.progress ?? 0)))}%）`;
      }
      return "排队中 · 即将开始";
    }
    if (job.cancel_requested) return "正在终止任务";
    const base = stage[job.status as keyof typeof stage];
    return job.render_detail ? `${base}（${job.render_detail}）` : base;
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
  const needsDirector = !isFramevideo && !config?.llm_director_ready;
  const supportsTransition = !isFramevideo;
  const publicTransition = supportsTransition && transition && digitalPerson === "public";
  const selectedVoice: Voice | "" = voice && ALL_VOICES.has(voice) ? (voice as Voice) : "";
  const standardVoice = selectedVoice === "male" || selectedVoice === "female";
  const usingMinimax = selectedVoice === "minimax";
  const usingChanjingAudio = selectedVoice === "chanjing" || selectedVoice === "chanjing_male" || selectedVoice === "chanjing_female";
  const usingCustomAudio = audioProvider === "custom_audio" && !isFramevideo;
  const voiceChosen = Boolean(audioProvider && (usingCustomAudio ? Boolean(customAudioFile) : selectedVoice));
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
  const rawChanjingPreviewUrl =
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
    (usingCustomAudio && Boolean(customAudioFile))
    || (audioProvider === "minimax" && standardVoice && minimaxAvailable)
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
      api<Row>(`/media-studio/drafts/${encodeURIComponent(draftId)}/tree?modality=video&version=${version}`, options).catch(() => null),
    ]).then(([settings, result, treeRes]) => {
      if (controller.signal.aborted) return;
      setConfig(settings);
      if (Array.isArray(treeRes?.templates)) {
        const videoTemplates = (treeRes.templates as Row[]).filter((t) => Boolean(mapStudioTemplateToSchemeVariant(t)));
        setStudioTemplates(videoTemplates.length ? videoTemplates : (treeRes.templates as Row[]));
      }
      if (settings.chanjing_audio_voice_preview_url) {
        void preloadChanjingPreview(settings.chanjing_audio_voice_preview_url, {
          voiceId: settings.chanjing_audio_voice_id,
          voiceSource: settings.chanjing_audio_voice_source,
        }).catch(() => {
          // ignore background prefetch failure; player handles retry cleanly
        });
      }
      setRuntimeSetup(settings.runtime_setup ?? null);
      setJob(result.job);
      setPrevious(result.previous);
      const nextVersions = Array.isArray(result.versions) ? result.versions : [];
      setVersions(nextVersions);
      const loadedTreeNodes: Row[] = Array.isArray(treeRes?.nodes) ? treeRes.nodes : [];
      const activeTreeCount = loadedTreeNodes.filter((n) =>
        ["queued", "preparing", "running", "dispatched"].includes(String(n.demo_status || "").toLowerCase()),
      ).length;
      setTreeStats({
        nodeCount: Math.max(loadedTreeNodes.length, Number(result.tree_summary?.node_count || 0)),
        activeCount: Math.max(activeTreeCount, Number(result.tree_summary?.active_count || 0)),
      });
      if (!userSwitchedViewRef.current) {
        const hasNativeTree = loadedTreeNodes.some((n) => n.source_origin !== "classic") || Number(result.tree_summary?.node_count || 0) > 0;
        const hasClassic = Boolean(result.job || nextVersions.length > 0);
        const isPureCloudClassic = Boolean(
          hasClassic
          && result.job
          && (result.job.render_mode === "cloud_only" || (!result.job.render_mode && !result.job.render_node_name)),
        );
        if (hasNativeTree || (hasClassic && !isPureCloudClassic)) {
          setStudioView("tree");
        } else if (hasClassic && isPureCloudClassic) {
          setStudioView("classic");
        } else {
          setStudioView("form");
        }
      }
      setInitialViewResolved(true);
      setScriptChars(Number(result.script_chars || 0));
      setEstimatedAudioSec(Number(result.estimated_duration_sec || 0));
      if (result.job && (result.job.status === "ready" || result.job.status === "attached")) {
        setSelectedVersionId(result.job.id);
      } else if (nextVersions.length > 0) {
        const attachedVer = nextVersions.find((v) => v.status === "attached");
        setSelectedVersionId(attachedVer?.id || nextVersions[nextVersions.length - 1].id);
      }
      if (nextVersions.length >= 2) {
        setCompareLeftId((cur) => (nextVersions.some((v) => v.id === cur) ? cur : nextVersions[nextVersions.length - 2].id));
        setCompareRightId((cur) => (nextVersions.some((v) => v.id === cur) ? cur : nextVersions[nextVersions.length - 1].id));
      }
      setPronCalibration(result.pronunciation_calibration ?? null);
      const firstScheme = settings.schemes?.find(item => item.variants.some(style => style.available !== false));
      const firstVariant = firstScheme?.variants.find(item => item.available !== false);
      const nextSchemeId = result.job?.scheme ?? firstScheme?.id ?? "pixel";
      const nextVariantId = result.job?.variant ?? firstVariant?.id ?? "arcade";
      setSchemeId(nextSchemeId);
      setVariantId(nextVariantId);
      setSelectedTemplateId((prev) => prev || mapSchemeVariantToStudioSkillId(nextSchemeId, nextVariantId));
      setQuality(result.job?.quality === "refined" ? "refined" : "ai");
      setTransition(Boolean(result.job?.transition_person));
      setDigitalPerson(result.job?.framevideo_self ? "self" : result.job?.transition_person ?? "public");
      const jobVoice: Voice | "" = result.job?.voice && ALL_VOICES.has(result.job.voice) ? result.job.voice : "";
      setAudioProvider(providerForVoice(jobVoice));
      setVoice(jobVoice);
      setChanjingAuditionError("");
      setMarkmapStyle(result.job?.markmap_style === "rich" ? "rich" : "clean");
      setMarkmapBadgeEnabled(Boolean(result.job?.markmap_badge_enabled));
      setMarkmapBadgeOrg(result.job?.markmap_badge_org ?? settings.owner_persona?.org ?? "");
      setMarkmapBadgeLicense(result.job?.markmap_badge_license ?? settings.owner_persona?.license_no ?? "");
      setUseDraftScript(result.job?.use_draft_script !== false);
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
      if (!controller.signal.aborted) {
        setLoadError(getError(failure));
        setInitialViewResolved(true);
      }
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

  useEffect(() => {
    if (!customAudioFile) {
      setCustomAudioPreviewUrl("");
      return;
    }
    const url = URL.createObjectURL(customAudioFile);
    setCustomAudioPreviewUrl(url);
    return () => URL.revokeObjectURL(url);
  }, [customAudioFile]);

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
        setVersions(Array.isArray(result.versions) ? result.versions : []);
        if (result.job && (result.job.status === "ready" || result.job.status === "attached")) {
          setSelectedVersionId(result.job.id);
        }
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

  async function submitGenerate(forceCloudOnly = false) {
    if (busy || needsDirector || !config?.enabled || !canGenerateWithVoice
        || !canGenerateWithPerson || variant.available === false) return;
    const useCloudOnly = forceCloudOnly || cloudOnlyRender;
    if (useCloudOnly && active) return;
    setError("");
    setDismissedFailedJobId("");
    setBusy(true);

    // Non-cloud mode (default thick-client): submit to aligned Demo Tree endpoint & display Demo Tree
    if (!useCloudOnly && !(usingUploadedClone && audio)) {
      try {
        const styleOverlay: Record<string, unknown> = {
          variant: variant.id,
          aspect_ratio: "16:9",
        };
        if (usingCustomAudio && customAudioFile) {
          const fd = new FormData();
          fd.append("audio", customAudioFile);
          if (customSrtFile) fd.append("srt", customSrtFile);
          const upRes = await api<Row>("/media-studio/custom-audio", { method: "POST", body: fd });
          styleOverlay.voice = "custom_audio";
          styleOverlay.audio_asset_id = upRes.audio_asset_id;
          if (upRes.srt_asset_id) styleOverlay.custom_srt_asset_id = upRes.srt_asset_id;
          styleOverlay.use_draft_script = useDraftScript;
        } else if (usingChanjingAudio) {
          styleOverlay.voice = selectedVoice;
          if (selectedVoice === "chanjing" && config.chanjing_audio_voice_id) {
            styleOverlay.chanjing_voice_id = config.chanjing_audio_voice_id;
            styleOverlay.chanjing_voice_source = Number(config.chanjing_audio_voice_source || 0);
          }
        } else if (usingMinimax) {
          styleOverlay.voice = "minimax";
          if (activeSavedVoice?.voice_id) styleOverlay.minimax_voice_id = activeSavedVoice.voice_id;
          if (activeSavedVoiceId) styleOverlay.minimax_voice_record_id = activeSavedVoiceId;
        } else {
          styleOverlay.voice = selectedVoice || "female";
        }

        if (scheme.id === "markmap") {
          styleOverlay.markmap_style = markmapStyle;
          styleOverlay.markmap_badge_enabled = markmapBadgeEnabled;
          if (markmapBadgeOrg.trim()) styleOverlay.markmap_badge_org = markmapBadgeOrg.trim();
          if (markmapBadgeLicense.trim()) styleOverlay.markmap_badge_license = markmapBadgeLicense.trim();
        } else if (scheme.id === "flat" || scheme.id === "lanshu") {
          styleOverlay.quality = quality;
        } else if (isFramevideo) {
          styleOverlay.digital_person = digitalPerson;
          styleOverlay.packaging_mode = packagingMode;
          styleOverlay.enable_keypoint_callouts = packagingMode === "enhanced" && enableKeypointCallouts;
          styleOverlay.enable_loudnorm_lufs16 = packagingMode === "enhanced" && enableLoudnormLufs16;
          styleOverlay.enable_contact_sheet_9 = packagingMode === "enhanced" && enableContactSheet9;
          if (pickTransitionGender) styleOverlay.transition_gender = transitionGender;
          if (showPublicAvatars && publicAvatar) styleOverlay.public_avatar_id = publicAvatar;
          styleOverlay.cover_ratios = coverRatios;
        }

        if (supportsTransition && transition) {
          styleOverlay.transition_person = digitalPerson;
          styleOverlay.direct_transition_final = transitionExecutionMode === "direct_parallel_final";
          if (pickTransitionGender) styleOverlay.transition_gender = transitionGender;
          if (showPublicAvatars && publicAvatar) styleOverlay.public_avatar_id = publicAvatar;
          styleOverlay.packaging_mode = packagingMode;
          styleOverlay.enable_keypoint_callouts = packagingMode === "enhanced" && enableKeypointCallouts;
          styleOverlay.enable_loudnorm_lufs16 = packagingMode === "enhanced" && enableLoudnormLufs16;
          styleOverlay.enable_contact_sheet_9 = packagingMode === "enhanced" && enableContactSheet9;
          styleOverlay.cover_ratios = coverRatios;
        }

        const effectiveSkillId = selectedTemplateId || mapSchemeVariantToStudioSkillId(scheme.id, variant.id);
        const res = await post(`/media-studio/drafts/${encodeURIComponent(draftId)}/nodes`, {
          modality: "video",
          draft_version: version,
          skill_id: effectiveSkillId,
          style_overlay: styleOverlay,
          custom_instructions: "",
          force_server_fallback: false,
        });
        const createdNodeId = String(res?.node?.node_id || "");
        if (createdNodeId) setLastCreatedNodeId(createdNodeId);
        if (Array.isArray(res?.nodes)) {
          setTreeStats({
            nodeCount: res.nodes.length,
            activeCount: res.nodes.filter((n: Row) =>
              ["queued", "preparing", "running", "dispatched"].includes(String(n.demo_status || "").toLowerCase()),
            ).length,
          });
        }
        setTreeReloadNonce((n) => n + 1);
        setEditing(false);
        setCompareSplitMode(false);
        setCustomAudioFile(undefined);
        setCustomSrtFile(undefined);
        switchStudioView("tree");
        return;
      } catch (failure) {
        const msg = getError(failure);
        if (msg.includes("尚未配对本机执行端") || msg.includes("未检测到在线本机执行端") || msg.includes("当前离线或未就绪")) {
          setClientCheckHint(msg);
          setClientPromptOpen(true);
        } else {
          setError(msg);
        }
        return;
      } finally {
        setBusy(false);
      }
    }

    const payload = new FormData();
    payload.append("draft_id", draftId);
    payload.append("version", String(version));
    payload.append("scheme", scheme.id);
    payload.append("variant", variant.id);
    payload.append("aspect_ratio", "16:9");
    const supportsClientTimeline = scheme.id === "flat" || scheme.id === "markmap" || scheme.id === "lanshu" || scheme.id === "pixel" || scheme.id === "framevideo";
    if (supportsClientTimeline) {
      payload.append("render_mode", useCloudOnly ? "cloud_only" : "auto");
    }
    if (isFramevideo) {
      payload.append("packaging_mode", packagingMode);
      payload.append("enable_keypoint_callouts", packagingMode === "enhanced" && enableKeypointCallouts ? "true" : "false");
      payload.append("enable_loudnorm_lufs16", packagingMode === "enhanced" && enableLoudnormLufs16 ? "true" : "false");
      payload.append("enable_contact_sheet_9", packagingMode === "enhanced" && enableContactSheet9 ? "true" : "false");
    }
    const supportsRefinedDirector = scheme.id === "lanshu" || scheme.id === "flat";
    if (!isFramevideo) {
      payload.append("quality", supportsRefinedDirector ? quality : "ai");
    }
    if (supportsTransition && transition) payload.append("transition_person", digitalPerson);
    if (pickTransitionGender) payload.append("transition_gender", transitionGender);
    if (showPublicAvatars && publicAvatar) payload.append("public_avatar_id", publicAvatar);
    if (chooseFramevideoPerson && digitalPerson === "self") payload.append("framevideo_self", "true");
    payload.append("cover_ratios", coverRatios.length ? coverRatios.join(",") : "none");
    if (job) payload.append("replace_job_id", job.id);
    payload.append("voice", usingCustomAudio ? "custom_audio" : selectedVoice);
    if (scheme.id === "markmap") {
      payload.append("markmap_style", markmapStyle);
      payload.append("markmap_badge_enabled", markmapBadgeEnabled ? "true" : "false");
      if (markmapBadgeOrg.trim()) payload.append("markmap_badge_org", markmapBadgeOrg.trim());
      if (markmapBadgeLicense.trim()) payload.append("markmap_badge_license", markmapBadgeLicense.trim());
    }
    if (usingCustomAudio && customAudioFile) {
      payload.append("custom_audio", customAudioFile);
      if (customSrtFile) payload.append("custom_srt", customSrtFile);
      payload.append("use_draft_script", useDraftScript ? "true" : "false");
    }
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
      setCompareSplitMode(false);
      setAudio(undefined);
      setCustomAudioFile(undefined);
      setCustomSrtFile(undefined);
      setReference("");
      setAuthorized(false);
      setSelectedCovers(coverRatios);
      if (useCloudOnly) {
        switchStudioView("classic");
      } else {
        setLastCreatedNodeId(`classic:${next.id}`);
        setTreeReloadNonce((n) => n + 1);
        switchStudioView("tree");
      }
    } catch (failure) {
      const msg = getError(failure);
      if (!useCloudOnly && (msg.includes("尚未配对本机执行端") || msg.includes("未检测到在线本机执行端") || msg.includes("当前离线或未就绪"))) {
        setClientCheckHint(msg);
        setClientPromptOpen(true);
      } else {
        setError(msg);
      }
    } finally {
      setBusy(false);
    }
  }

  async function generate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || needsDirector || !config?.enabled || (cloudOnlyRender && active) || !canGenerateWithVoice
        || !canGenerateWithPerson || variant.available === false) return;
    const requiresLocalClient = ["flat", "markmap", "lanshu", "pixel"].includes(scheme.id) && !cloudOnlyRender;
    if (requiresLocalClient && !config?.client_timeline_node?.online) {
      setClientCheckBusy(true);
      setClientCheckHint("");
      try {
        const latest = await api<PixelConfig>("/assets/pixel/config");
        setConfig(latest);
        if (latest.client_timeline_node?.online) {
          setClientCheckBusy(false);
          await submitGenerate(false);
          return;
        }
      } catch {
        // Fall through to modal prompt with cached config state
      } finally {
        setClientCheckBusy(false);
      }
      setClientPromptOpen(true);
      return;
    }
    await submitGenerate(false);
  }

  async function recheckLocalClient(autoProceed = false) {
    setClientCheckBusy(true);
    setClientCheckHint("");
    try {
      const latest = await api<PixelConfig>("/assets/pixel/config");
      setConfig(latest);
      if (latest.client_timeline_node?.online) {
        setClientPromptOpen(false);
        setClientCheckHint("");
        if (autoProceed) {
          await submitGenerate(false);
        }
        return;
      }
      setClientCheckHint(
        latest.client_timeline_status?.message
          || "仍未检测到在线本机执行端，请确认客户端已启动并完成配对后再试。",
      );
    } catch {
      setClientCheckHint("刷新客户端状态失败，请稍后重试。");
    } finally {
      setClientCheckBusy(false);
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

  async function cancelJob(targetId: string, confirmText: string) {
    if (busy || !window.confirm(confirmText)) return;
    setError("");
    setBusy(true);
    try {
      const result = await post(`/assets/pixel/${targetId}/cancel`, {}) as PixelJob;
      if (job && targetId === job.id) {
        setJob(result);
      } else {
        const refreshed = await api<JobState>(query);
        setJob(refreshed.job);
        setPrevious(refreshed.previous);
        setVersions(Array.isArray(refreshed.versions) ? refreshed.versions : []);
      }
    } catch (failure) {
      setError(getError(failure));
    } finally {
      setBusy(false);
    }
  }

  function openCalibrationPanel(target: PixelJob) {
    setError("");
    setEditing(false);
    setCalibratingOpen(true);
    setCalibrationFeedback("");
    setCalibrationFocusTimes([]);
    setCalibrationKeepAudio(target.can_reuse_audio !== false && target.scheme !== "framevideo");
    setCalibrationKeepCovers(target.can_reuse_covers !== false);
    window.requestAnimationFrame(() => {
      calibrationInputRef.current?.scrollIntoView({ behavior: "smooth", block: "center" });
      calibrationInputRef.current?.focus({ preventScroll: true });
    });
  }

  function insertCurrentVideoTimestamp() {
    const t = videoRef.current?.currentTime ?? 0;
    const sec = Math.max(0, Math.round(t * 10) / 10);
    const tc = `[${formatTimecodeSec(sec)}] `;
    setCalibrationFocusTimes((prev) => {
      if (prev.some((item) => Math.abs(item - sec) < 1.5)) return prev;
      return [...prev, sec].slice(-8);
    });
    setCalibrationFeedback((prev) => {
      const trimmed = prev.trimEnd();
      return trimmed ? `${trimmed}\n${tc}` : tc;
    });
    calibrationInputRef.current?.focus();
  }

  function appendQuickCalibrationTag(tag: string) {
    setCalibrationFeedback((prev) => {
      if (prev.includes(tag)) return prev;
      const sep = prev.trim() ? (prev.endsWith("\n") || prev.endsWith(" ") ? "" : "；") : "";
      return `${prev}${sep}${tag}`;
    });
    calibrationInputRef.current?.focus();
  }

  async function submitCalibration(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const target = activePreview;
    const text = calibrationFeedback.trim();
    if (!target || busy || active) return;
    if (text.length < 2) {
      setError("请描述需要校准的偏差或调整要求（至少 2 个字）");
      return;
    }
    setError("");
    setDismissedFailedJobId("");
    setBusy(true);
    try {
      const next = await post(`/assets/pixel/${target.id}/calibrate`, {
        feedback: text,
        keep_audio: calibrationKeepAudio,
        keep_covers: calibrationKeepCovers,
        focus_times: calibrationFocusTimes,
      }) as PixelJob;
      setPrevious(target);
      setJob(next);
      setCalibratingOpen(false);
      setCalibrationFeedback("");
      setCalibrationFocusTimes([]);
      if (next.cover_ratios) {
        setSelectedCovers(allCovers.filter(item => next.cover_ratios!.includes(item)));
      }
    } catch (failure) {
      setError(getError(failure));
    } finally {
      setBusy(false);
    }
  }

  async function attach(overrideCovers?: Cover[], explicitTarget?: PixelJob) {
    const target = explicitTarget ?? activePreview ?? job;
    if (!target || target.status !== "ready" || busy) return;
    const targetCovRatios: Cover[] = target.cover_ratios !== undefined
      ? allCovers.filter(item => target.cover_ratios!.includes(item))
      : allCovers;
    const coversToAttach = overrideCovers ?? (
      explicitTarget
        ? targetCovRatios
        : selectedCovers.filter(item => generatedCovers.includes(item))
    );
    setError("");
    setBusy(true);
    try {
      const result = await run(async () => {
        try {
          return await post(`/assets/pixel/${target.id}/attach`, { covers: coversToAttach }) as PixelJob;
        } catch (failure) {
          setError(getError(failure));
          throw failure;
        }
      }, coversToAttach.length ? "已选用该版本并关联视频和封面" : "已选用该版本并关联视频");
      if (result) {
        if (!job || result.id === job.id) {
          setJob(result);
        } else if (job.status === "attached") {
          setJob({ ...job, status: "ready" });
        }
        setVersions((prev) =>
          prev.map((item) => {
            if (item.id === result.id) return { ...item, ...result };
            if (item.status === "attached") return { ...item, status: "ready" };
            return item;
          }),
        );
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
  const hasAnyCompletedVersion = previewReady || versions.length > 0;
  const selectedVersion = hasAnyCompletedVersion && selectedVersionId
    ? versions.find((item) => item.id === selectedVersionId)
    : undefined;
  const activePreview = previewReady
    ? (selectedVersion ?? job ?? undefined)
    : (!active && versions.length > 0 ? (selectedVersion ?? versions[versions.length - 1]) : undefined);
  const preview = activePreview ?? previous;
  const canOperateOnActivePreview = Boolean(activePreview && !active);
  const currentEta = estimateGenerationInfo(scheme.id, quality, markmapStyle, estimatedAudioSec);
  const flatAiEta = estimateGenerationInfo("flat", "ai", markmapStyle, estimatedAudioSec);
  const flatRefinedEta = estimateGenerationInfo("flat", "refined", markmapStyle, estimatedAudioSec);
  const lanshuAiEta = estimateGenerationInfo("lanshu", "ai", markmapStyle, estimatedAudioSec);
  const lanshuRefinedEta = estimateGenerationInfo("lanshu", "refined", markmapStyle, estimatedAudioSec);
  const markmapCleanEta = estimateGenerationInfo("markmap", "ai", "clean", estimatedAudioSec);
  const markmapRichEta = estimateGenerationInfo("markmap", "ai", "rich", estimatedAudioSec);
  const generatedCovers: Cover[] = activePreview?.cover_ratios !== undefined
    ? allCovers.filter(item => activePreview.cover_ratios!.includes(item))
    : allCovers;
  const needsAutoCover = Boolean(
    activePreview?.status === "ready" && generatedCovers.length > 0 && config?.image_cover_enabled
    && activePreview.cover_source !== "image_api" && !activePreview.cover_error,
  );
  const coverFailed = Boolean(activePreview?.status === "ready" && generatedCovers.length > 0 && activePreview.cover_error);
  const effectiveCovers = selectedCovers.filter(item => generatedCovers.includes(item));
  const attachedCovers: Cover[] = activePreview?.covers !== undefined
    ? allCovers.filter(item => activePreview.covers!.includes(item))
    : activePreview?.cover
      ? [activePreview.cover]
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

  const formVisible = Boolean(
    accessReady && config?.enabled && (
      studioView === "form"
      || (studioView === "classic" && ((!previewReady && !job?.recoverable) || editing) && !active)
    )
  );
  const failedJobMatchesSelection = Boolean(
    job?.status === "failed"
    && (!job.scheme || job.scheme === scheme.id)
    && (!job.variant || job.variant === variant.id)
  );
  const showFailedJobError = Boolean(
    studioView === "classic"
    && job?.status === "failed"
    && job.id !== dismissedFailedJobId
    && failedJobMatchesSelection
  );
  const activeErrorText = error || (showFailedJobError ? (job?.error || "生成失败，可以重新提交。") : "");
  const clearVoiceRelatedErrors = () => {
    setError("");
    setCloneAuditionError("");
    setChanjingAuditionError("");
    if (job?.status === "failed" && job.id) {
      setDismissedFailedJobId(job.id);
    }
  };

  const classicVersionCount = Math.max(
    versions.length,
    job && (job.status === "ready" || job.status === "attached") ? 1 : 0,
  );
  const unifiedTabSuffix = treeStats.activeCount > 0
    ? (treeStats.nodeCount > 0 ? ` · ${treeStats.nodeCount}版 · 生成中` : " · 生成中")
    : (treeStats.nodeCount > 0 ? ` · ${treeStats.nodeCount}版` : "");
  const classicTabParts: string[] = [];
  if (classicVersionCount > 0) classicTabParts.push(`${classicVersionCount}版`);
  if (active) classicTabParts.push("生成中");
  else if (job?.recoverable) classicTabParts.push("可恢复");
  const classicTabSuffix = classicTabParts.length > 0 ? ` · ${classicTabParts.join(" · ")}` : "";
  const hasTreeRecords = treeStats.nodeCount > 0 || studioView === "tree";
  const hasClassicRecords = Boolean(job || versions.length > 0 || studioView === "classic");
  const showTopViewSwitcher = initialViewResolved && (hasTreeRecords || hasClassicRecords);
  const activeStudioTemplate = studioTemplates.find((t) => String(t.id) === (selectedTemplateId || mapSchemeVariantToStudioSkillId(scheme.id, variant.id)));
  const selectedTemplateDisplayName = activeStudioTemplate?.name
    ? String(activeStudioTemplate.name).replace(/[（(]副本[^）)]*[）)]/g, "")
    : `${scheme.name} · ${variant.name}`;

  return <section ref={sectionRef} className="pixel-media" aria-label="根据文案生成视频">
    {showTopViewSwitcher && (
      <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "space-between", gap: 8, marginBottom: 10 }}>
        <strong style={{ fontSize: 13 }}>短视频制作</strong>
        <div className="ums-seg-group" role="tablist" aria-label="视频工作台视图切换">
          <button
            type="button"
            role="tab"
            aria-selected={studioView === "form"}
            className={`ums-seg-btn${studioView === "form" ? " is-active" : ""}`}
            onClick={() => switchStudioView("form")}
          >
            ✨ 新建版本
          </button>
          {hasTreeRecords && (
            <button
              type="button"
              role="tab"
              aria-selected={studioView === "tree"}
              className={`ums-seg-btn${studioView === "tree" ? " is-active" : ""}`}
              onClick={() => switchStudioView("tree")}
            >
              🎬 版本与正片{unifiedTabSuffix}
            </button>
          )}
          {hasClassicRecords && (
            <button
              type="button"
              role="tab"
              aria-selected={studioView === "classic"}
              className={`ums-seg-btn${studioView === "classic" ? " is-active" : ""}`}
              onClick={() => switchStudioView("classic")}
            >
              ☁️ 云端详情{classicTabSuffix}
            </button>
          )}
        </div>
      </div>
    )}
    {!initialViewResolved && !loadError ? (
      <CartoonLoading compact text="正在加载短视频工作台，请稍等…" />
    ) : studioView === "tree" ? (
      <UnifiedMediaStudioPanel
        key={`${draftId}:${version}:${treeReloadNonce}`}
        draftId={draftId}
        version={version}
        modality="video"
        run={run}
        onAttached={onAttached}
        onTreeStatsChange={handleTreeStatsChange}
        onSwitchClassic={() => switchStudioView("classic")}
        hideTopCreator
        initialSelectedNodeId={lastCreatedNodeId}
        onRequestCreateForm={() => switchStudioView("form")}
      />
    ) : (<>
    {!accessReady && !loadError && <CartoonLoading compact text="正在读取生成配置，请稍等…" />}
    {loadError && <div role="alert" className="error-text">
      <p>{loadError}</p>
      {!active && <button type="button" onClick={() => setReload(attempt => attempt + 1)}>重新读取</button>}
    </div>}
    {!formVisible && activeErrorText && <p role="alert" className="error-text">{activeErrorText}</p>}
    {studioView === "classic" && job?.recoverable && !editing && <div
      style={{
        marginBottom: 10,
        padding: "10px 12px",
        borderRadius: 10,
        border: "1px solid #bfdbfe",
        background: "#eff6ff",
      }}
    >
      <p style={{ margin: "0 0 8px" }}>数字人已生成视频（任务 {job.video_task_id}），可以继续用原素材制作成片和封面，或直接重新生成其他版本对比。</p>
      <div className="pixel-media-actions">
        <button type="button" className="primary" disabled={busy} onClick={recoverVideo}>
          {busy ? "正在恢复…" : "恢复已生成视频"}
        </button>
        {config?.enabled && (
          <button
            type="button"
            disabled={busy}
            onClick={() => {
              setError("");
              setCalibratingOpen(false);
              setEditing(true);
              switchStudioView("form");
            }}
          >
            <Plus size={14} /> 重新生成 / 生成其他风格
          </button>
        )}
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
      <div
        className="pixel-form-row"
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          flexWrap: "wrap",
          gap: 10,
          padding: "10px 12px",
          borderRadius: 10,
          border: "1px solid #e2e8f0",
          background: "#f8fafc",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          <button
            type="button"
            className="secondary"
            disabled={busy}
            onClick={() => setTemplatePickerOpen(true)}
            style={{ display: "inline-flex", alignItems: "center", gap: 6, fontWeight: 600 }}
          >
            <LayoutGrid size={14} />
            模板：{selectedTemplateDisplayName}
            <span className="muted" style={{ fontSize: 11.5, fontWeight: 400 }}>
              （共 {studioTemplates.length || totalAnimationVariants + otherSchemes.length} 款 · 点击切换）
            </span>
          </button>
          {demoUrl && (
            <button type="button" className="text-button" aria-haspopup="dialog" onClick={() => setDemoOpen(true)}>
              查看样片
            </button>
          )}
        </div>
        <span className="muted" style={{ fontSize: 12 }}>
          {cloudOnlyRender
            ? "☁️ 云端模式：直接生成成片并在云端详情页展示"
            : isFramevideo
              ? "🎬 直接生成正片：蝉镜原片持久留存 → 本机直出 1080p（不单独出低清小样 · 支持 0 蝉镜重包装）"
              : (supportsTransition && transition)
                ? (transitionExecutionMode === "direct_parallel_final"
                  ? "🚀 直接并行出正片：跳过小样，配音后「云端蝉镜」与「本机 1080p 动画」并行生成并合片"
                  : "⚡ 先出动画小样（不含数字人画面 · 0 蝉镜扣费）→ 满意后导正片再合成数字人转场")
                : "⚡ 先出极轻小样（Demo，含配音）→ 满意后再导高清正片"}
        </span>
      </div>
      <p className="muted pixel-scheme-note">
        <span className="badge" style={{ marginRight: 6 }}>画幅 16:9</span>
        <span
          className="badge"
          style={{ marginRight: 6, background: "#eef2ff", color: "#3730a3", borderColor: "#c7d2fe" }}
        >
          {currentEta.thinkingBadge}
        </span>
        <span
          className="badge"
          style={{ marginRight: 6, background: "#fef3c7", color: "#92400e", borderColor: "#fde68a" }}
        >
          预计耗时 {currentEta.etaText}
          {scriptChars > 0 ? `（按当前 ${scriptChars} 字 / 约 ${estimatedAudioSec} 秒口播估算）` : ""}
        </span>
        <span style={{ display: "block", marginTop: 4 }}>{variant.description}</span>
      </p>
      {!isFramevideo && (
        <>
          {scheme.id === "markmap" && (
            <fieldset
              className="field"
              disabled={busy}
              style={{
                padding: "10px 12px",
                borderRadius: 10,
                border: "1px solid #dbeafe",
                background: "#f8fbff",
                display: "flex",
                flexDirection: "column",
                gap: 8,
              }}
            >
              <legend style={{ fontWeight: 600, color: "#1e3a8a" }}>思维导图导演与交付设置</legend>
              <div className="media-mode-options">
                <label>
                  <input
                    type="radio"
                    name="markmap-style"
                    checked={markmapStyle === "clean"}
                    onChange={() => setMarkmapStyle("clean")}
                  />
                  极简讲课白板（推荐 · 卡内黄荧光/红波浪/克制红圈 · 预计 {markmapCleanEta.etaText}）
                </label>
                <label>
                  <input
                    type="radio"
                    name="markmap-style"
                    checked={markmapStyle === "rich"}
                    onChange={() => setMarkmapStyle("rich")}
                  />
                  丰富手绘批注（10 种混搭 · 含便签、大括号、箭头与序号 · 预计 {markmapRichEta.etaText}）
                </label>
              </div>
              <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                <label className="check-row" style={{ margin: 0 }}>
                  <input
                    type="checkbox"
                    checked={markmapBadgeEnabled}
                    onChange={(event) => setMarkmapBadgeEnabled(event.target.checked)}
                  />
                  左下角常驻经纪人资质名片（姓名头衔 / 所属机构 / 执业证号）
                </label>
              </div>
              {markmapBadgeEnabled && (
                <div className="pixel-form-row" style={{ marginTop: 2 }}>
                  <Field label="所属机构（选填，留空仅展示姓名与头衔）">
                    <input
                      type="text"
                      maxLength={28}
                      value={markmapBadgeOrg}
                      placeholder="例：明亚保险经纪有限公司湖南分公司"
                      onChange={(e) => setMarkmapBadgeOrg(e.target.value)}
                    />
                  </Field>
                  <Field label="执业证号（选填）">
                    <input
                      type="text"
                      maxLength={36}
                      value={markmapBadgeLicense}
                      placeholder="例：2605004301118006..."
                      onChange={(e) => setMarkmapBadgeLicense(e.target.value)}
                    />
                  </Field>
                </div>
              )}
            </fieldset>
          )}
          {(scheme.id === "lanshu" || scheme.id === "flat") && (
            <fieldset className="field" disabled={busy}>
              <legend>导演编排与思考模式</legend>
              <div className="media-mode-options">
                <label>
                  <input type="radio" name="video-quality" checked={quality === "ai"}
                    onChange={() => setQuality("ai")} />
                  {scheme.id === "flat"
                    ? `标准智能编排（中等思考 · 预计 ${flatAiEta.etaText} · 5 套氛围世界 + 人物表演 + 自绘实物）`
                    : `标准智能编排（中等思考 · 预计 ${lanshuAiEta.etaText} · 省时稳定，适合日常出片）`}
                </label>
                <label>
                  <input type="radio" name="video-quality" checked={quality === "refined"}
                    onChange={() => setQuality("refined")} />
                  {scheme.id === "flat"
                    ? `深度定制画布（高强度思考 · 预计 ${flatRefinedEta.etaText} · 专属 Canvas 2D + 5 帧视觉质检）`
                    : `深度定制动效（高强度思考 · 预计 ${lanshuRefinedEta.etaText} · 专属动效脚本，适合重点爆款）`}
                </label>
              </div>
              <p className="muted pixel-scheme-note" style={{ marginTop: 6, marginBottom: 0 }}>
                {scheme.id === "flat"
                  ? "说明：两种模式扣除积分相同；深度定制画布采用高推理强度先规划全片视觉隐喻，再生成专属 Canvas 2D 动画并完成 5 帧视觉抽检。"
                  : "说明：两种模式扣除积分相同；深度定制采用高推理强度额外编写专属动效脚本，耗时略长但节奏更细腻。"}
              </p>
            </fieldset>
          )}
          <div className="pixel-inline-flags">
            <span
              className="pill"
              style={{
                fontSize: 11.5,
                background: config.llm_director_ready ? "rgba(22,163,74,0.12)" : "rgba(217,119,6,0.14)",
                color: config.llm_director_ready ? "#15803d" : "#b45309",
              }}
            >
              AI 导演：{config.llm_director_ready ? "按文案编排 · 已就绪" : "请先在系统设置中启用文字模型"}
            </span>
            {supportsTransition && (
              <label className="check-row" style={{ margin: 0 }}>
                <input type="checkbox" checked={transition} disabled={busy || (!transition && !config.transition_available)}
                  onChange={event => setTransition(event.target.checked)} />使用数字人转场
              </label>
            )}
          </div>
          {supportsTransition && transition && (
            <>
              <p className="muted pixel-scheme-note">
                数字人开场出镜，随后缩入右上角圆框直到结尾。配音由统一音频服务生成，仅将生成的音频发送给数字人做口型同步，可能消耗数字人时长额度。
              </p>
              {!cloudOnlyRender && (
                <fieldset
                  className="field"
                  disabled={busy}
                  style={{
                    margin: "4px 0 8px",
                    padding: "10px 12px",
                    borderRadius: 10,
                    border: "1px solid #dbeafe",
                    background: "#f8fbff",
                  }}
                >
                  <legend style={{ fontSize: 12.5, fontWeight: 700, color: "#1e3a8a", padding: "0 6px" }}>
                    数字人转场执行方式（二选一）
                  </legend>
                  <div className="media-mode-options" style={{ gap: 8 }}>
                    <label style={{ alignItems: "flex-start" }}>
                      <input
                        type="radio"
                        name="transition-exec-mode"
                        checked={transitionExecutionMode === "demo_first"}
                        onChange={() => setTransitionExecutionMode("demo_first")}
                      />
                      <span>
                        <strong>先出动画小样（推荐 · 0 蝉镜扣费）</strong>
                        <span className="muted" style={{ display: "block", fontSize: 12, marginTop: 2 }}>
                          先用本机快速渲染「含完整配音、暂不含数字人画面」的动画小样（不扣蝉镜时长）；确认文案、配音与分镜满意后，点「导出正片」再调用蝉镜合成数字人转场并留存原片。
                        </span>
                      </span>
                    </label>
                    <label style={{ alignItems: "flex-start" }}>
                      <input
                        type="radio"
                        name="transition-exec-mode"
                        checked={transitionExecutionMode === "direct_parallel_final"}
                        onChange={() => setTransitionExecutionMode("direct_parallel_final")}
                      />
                      <span>
                        <strong>直接生成转场正片（可选 · 蝉镜与动画并行，最快出片）</strong>
                        <span className="muted" style={{ display: "block", fontSize: 12, marginTop: 2 }}>
                          跳过小样，配音完成后立即「云端蝉镜生成数字人」与「本机渲染 1080p 动画底片」并行执行，完成后本机合片直出正片并留存数字人原片（后续改动画或导其他尺寸 0 蝉镜复用）。注意：提交即消耗蝉镜时长。
                        </span>
                      </span>
                    </label>
                  </div>
                </fieldset>
              )}
            </>
          )}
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
            && (config.lanshu_engine !== "hyperframes" || config.markmap_ready === false || config.flat_ready === false || config.jaycen_ready === false || !config.pixel_word_align_ready) && (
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
            <AdaptiveSelect
              ariaLabel="数字人形象"
              value={digitalPerson}
              disabled={busy}
              options={[
                { value: "public", label: "公共数字人" },
                {
                  value: "self",
                  disabled: !config.personal_avatar,
                  label: config.personal_avatar
                    ? `本人数字人 · ${config.personal_avatar.name}`
                    : config.using_system_media
                      ? "本人数字人（请先在「个人配置 → 禅境数字人」完成认证并绑定）"
                      : "本人数字人（请先在系统设置完成认证并绑定）",
                },
              ]}
              onChange={(raw) => {
                const next = raw as DigitalPerson;
                setDigitalPerson(next);
                if (next !== "public") setPublicAvatar("");
              }}
            />
          </Field>}
          {pickTransitionGender && <Field label="公共数字人形象性别">
            <AdaptiveSelect
              ariaLabel="公共数字人形象性别"
              value={transitionGender}
              disabled={busy}
              options={[
                { value: "male", label: "男性形象" },
                { value: "female", label: "女性形象" },
              ]}
              onChange={(raw) => {
                setTransitionGender(raw as Gender);
                setPublicAvatar("");
              }}
            />
          </Field>}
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
            {!isFramevideo && (
              <label>
                <input
                  type="radio"
                  name="audio-provider"
                  value="custom_audio"
                  checked={audioProvider === "custom_audio"}
                  onChange={() => {
                    setAudioProvider("custom_audio");
                    setVoice("custom_audio");
                    setAudio(undefined);
                    setAuthorized(false);
                    clearVoiceRelatedErrors();
                  }}
                />
                自录配音（MP3 + 可选 SRT）
              </label>
            )}
          </div>
          {!audioProvider && (
            <p className="muted" style={{ margin: "6px 0 0", fontSize: 12 }}>
              请先选择使用 <strong>MiniMax 音频</strong>、<strong>禅境音频</strong>{!isFramevideo ? <> 或 <strong>自录配音（MP3/SRT）</strong></> : null}，再配置具体配音。
            </p>
          )}
        </fieldset>

        {audioProvider === "custom_audio" && !isFramevideo && (
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            <div className="pixel-form-row">
              <Field label="上传真人配音（MP3 / WAV / M4A，必填）">
                <input
                  type="file"
                  accept=".mp3,.wav,.m4a,.aac,.flac"
                  disabled={busy}
                  onChange={(event) => {
                    clearVoiceRelatedErrors();
                    setCustomAudioFile(event.target.files?.[0]);
                  }}
                />
              </Field>
              <Field label="上传配套字幕（.srt，可选）">
                <input
                  type="file"
                  accept=".srt"
                  disabled={busy}
                  onChange={(event) => {
                    clearVoiceRelatedErrors();
                    setCustomSrtFile(event.target.files?.[0]);
                  }}
                />
              </Field>
            </div>
            {customAudioPreviewUrl && (
              <div className="pixel-voice-sample">
                <span className="muted">试听已选真人配音 · {customAudioFile?.name}</span>
                <audio key={customAudioPreviewUrl} controls preload="metadata" src={customAudioPreviewUrl} />
              </div>
            )}
            <label className="check-row" style={{ margin: 0 }}>
              <input
                type="checkbox"
                checked={useDraftScript}
                disabled={busy}
                onChange={(event) => setUseDraftScript(event.target.checked)}
              />
              优先以当前审批稿件作为基准文案传入（已传 SRT 时保留原时间码并按稿件校准错字与导图数字；未传 SRT 时直接由 Whisper 对齐稿件自动生成精准字幕）
            </label>
          </div>
        )}

        {audioProvider === "minimax" && (
          <Field label="选择 MiniMax 视频音频">
            <AdaptiveSelect
              ariaLabel="选择 MiniMax 视频音频"
              testId="audio-voice-selector"
              value={minimaxSelectValue}
              disabled={busy || !minimaxAvailable}
              ariaDescribedBy={isFramevideo ? "pixel-framevideo-notice" : undefined}
              options={[
                { value: "", label: "请选择具体视频音频…" },
                { value: "male", label: "默认男声" },
                { value: "female", label: "默认女声" },
                ...(config.minimax_voice_configured
                  ? config.minimax_voices?.length
                    ? config.minimax_voices.map((item) => ({
                        value: `minimax:${item.id}`,
                        label: `我的克隆声音 · ${item.voice_name}${item.is_default ? "（默认）" : ""}`,
                      }))
                    : [
                        {
                          value: "minimax:__default__",
                          label: `我的克隆声音 · ${config.minimax_voice_name || "个人音色"}`,
                        },
                      ]
                  : []),
                { value: "minimax:upload", label: "临时上传参考音频克隆" },
              ]}
              onChange={(raw) => {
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
            />
          </Field>
        )}

        {audioProvider === "chanjing" && (
          <Field label="选择禅境视频音频">
            <AdaptiveSelect
              ariaLabel="选择禅境视频音频"
              testId="audio-voice-selector"
              value={usingChanjingAudio ? selectedVoice : ""}
              disabled={busy || !chanjingAudioAvailable}
              ariaDescribedBy={isFramevideo ? "pixel-framevideo-notice" : undefined}
              options={[
                { value: "", label: "请选择具体视频音频…" },
                config.chanjing_audio_voice_id
                  ? {
                      value: "chanjing",
                      disabled: !isFramevideo && config.chanjing_audio_voice_source === 1,
                      label: `${config.chanjing_audio_voice_bound ? "已绑定个人声音" : "默认音色"} · ${config.chanjing_audio_voice_name || config.chanjing_audio_voice_id}${
                        !isFramevideo && config.chanjing_audio_voice_source === 1
                          ? "（主站音色仅支持数字人口播，动画方案请改选公共音色或克隆 OpenAPI 音色）"
                          : ""
                      }`,
                    }
                  : { value: "chanjing", label: "禅境音频 · 自动匹配中文公共音色" },
                { value: "chanjing_male", label: "禅境公共男声" },
                { value: "chanjing_female", label: "禅境公共女声" },
              ]}
              onChange={(raw) => {
                const next = raw as Voice | "";
                clearVoiceRelatedErrors();
                if (!next) {
                  setVoice("");
                  return;
                }
                if (next === "chanjing_male" || next === "chanjing_female") {
                  const nextGender: Gender = next === "chanjing_female" ? "female" : "male";
                  if (nextGender !== avatarGender) setPublicAvatar("");
                  setTransitionGender(nextGender);
                }
                setVoice(next);
              }}
            />
          </Field>
        )}
      </div>
      {activeErrorText && (
        <p role="alert" className="error-text" data-testid="voice-panel-error" style={{ margin: "4px 0 8px" }}>
          {activeErrorText}
        </p>
      )}
      {!activeErrorText && (audioProvider === "minimax" || audioProvider === "chanjing") && config.audio_warnings?.[audioProvider] && (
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
                {!rawChanjingPreviewUrl ? (
                  <button
                    type="button"
                    disabled={busy || chanjingAuditionBusy}
                    onClick={() => void auditionChanjingVoice(selectedVoice as Voice)}
                  >
                    {chanjingAuditionBusy ? <Loader2 size={14} className="spin" /> : <Volume2 size={14} />}
                    {chanjingAuditionBusy ? "正在获取试听…" : "试听禅境音频"}
                  </button>
                ) : chanjingAuditionError ? (
                  <button
                    type="button"
                    disabled={busy || chanjingAuditionBusy}
                    onClick={() => {
                      setChanjingAuditionError("");
                      setChanjingPreviewRetryNonce((n) => n + 1);
                    }}
                  >
                    <RefreshCw size={13} /> 重新加载试听
                  </button>
                ) : null}
              </div>
              {rawChanjingPreviewUrl && (
                <ChanjingAudioPlayer
                  key={`${rawChanjingPreviewUrl}-${chanjingPreviewRetryNonce}`}
                  url={rawChanjingPreviewUrl}
                  voiceId={selectedVoice === "chanjing" ? config?.chanjing_audio_voice_id : undefined}
                  voiceSource={selectedVoice === "chanjing" ? config?.chanjing_audio_voice_source : undefined}
                  ariaLabel={`试听禅境音频：${activeChanjingPreviewName}`}
                  onReady={() => setChanjingAuditionError("")}
                  onError={(msg) => setChanjingAuditionError(msg)}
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
        <audio key={sample.url} aria-label={sample.label} controls preload="metadata" src={sample.url} />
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
      {(cloudOnlyRender || isFramevideo) && (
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
        {coverRatios.length > 0 && (
          <p className="muted pixel-scheme-note" style={{ marginTop: 6, marginBottom: 0 }}>
            封面视觉将严格按当前所选视频风格（{variant.name}）同步生成。
          </p>
        )}
      </fieldset>
      )}
      {isFramevideo && <p id="pixel-framevideo-notice" className="muted">
        {cloudOnlyRender
          ? "提交后，当前稿件将由所选音频服务合成配音并驱动数字人生成视频，可能消耗数字人时长额度。"
          : "🎬 直接生成高清正片：蝉镜云端生成高清原片并持久留存 → 本机直出 1080p 包装成片（不单独压低清小样，可能消耗数字人时长额度）；出片后可在版本树随时 0 蝉镜费用重做本机包装。"}
      </p>}
      {isFramevideo && (
        <fieldset
          style={{
            margin: "8px 0",
            padding: "10px 12px",
            borderRadius: 10,
            border: "1px solid #d1fae5",
            background: "#f8fffb",
          }}
        >
          <legend style={{ fontSize: 12.5, fontWeight: 700, color: "#065f46", padding: "0 6px" }}>
            数字人后期包装模式（厚客户端本机合成 · 0 新增工具）
          </legend>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 8 }}>
            <button
              type="button"
              disabled={busy}
              className={packagingMode === "enhanced" ? "primary" : ""}
              style={{ fontSize: 12, padding: "5px 12px" }}
              onClick={() => setPackagingMode("enhanced")}
            >
              ✨ 增强包装模式（lanshu-presenter 推荐）
            </button>
            <button
              type="button"
              disabled={busy}
              className={packagingMode === "classic" ? "primary" : ""}
              style={{ fontSize: 12, padding: "5px 12px" }}
              onClick={() => setPackagingMode("classic")}
            >
              经典模式（原版兼容）
            </button>
          </div>
          {packagingMode === "enhanced" ? (
            <div style={{ display: "flex", gap: 14, flexWrap: "wrap", fontSize: 12, color: "#14532d" }}>
              <label className="check-row" style={{ margin: 0 }}>
                <input
                  type="checkbox"
                  checked={enableKeypointCallouts}
                  disabled={busy}
                  onChange={(e) => setEnableKeypointCallouts(e.target.checked)}
                />
                同步重点提示贴片动效
              </label>
              <label className="check-row" style={{ margin: 0 }}>
                <input
                  type="checkbox"
                  checked={enableLoudnormLufs16}
                  disabled={busy}
                  onChange={(e) => setEnableLoudnormLufs16(e.target.checked)}
                />
                -16 LUFS 专业响度归一
              </label>
              <label className="check-row" style={{ margin: 0 }}>
                <input
                  type="checkbox"
                  checked={enableContactSheet9}
                  disabled={busy}
                  onChange={(e) => setEnableContactSheet9(e.target.checked)}
                />
                9 格自动质检拼图 (3×3)
              </label>
            </div>
          ) : (
            <p className="muted" style={{ margin: 0, fontSize: 12 }}>
              保持原版「顶部品牌标题 + 人物画面 + 底部字幕 + 封面」样式，仅将后期合成算力迁至厚客户端；出片后仍可零禅豆一键生成增强版做 A/B 对比。
            </p>
          )}
        </fieldset>
      )}
      {["flat", "markmap", "lanshu", "pixel", "framevideo"].includes(scheme.id) && (
        <div
          style={{
            padding: "8px 12px",
            borderRadius: 8,
            border: config.client_timeline_node?.online ? "1px solid #bbf7d0" : "1px solid #fde68a",
            background: config.client_timeline_node?.online ? "#f0fdf4" : "#fffbeb",
            fontSize: 12,
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 12,
            flexWrap: "wrap",
          }}
        >
          <span style={{ color: config.client_timeline_node?.online ? "#166534" : "#92400e", fontWeight: 500 }}>
            {config.client_timeline_node?.online
              ? `⚡ 本机执行端「${config.client_timeline_node.node_name}」在线：使用本机算力加速渲染（已关闭自动回落服务器，如需过渡请手动勾选右侧开关）`
              : config.client_timeline_status?.reason === "no_paired_node"
                ? "⚠️ 当前账号尚未配对本机执行端：已关闭自动回落服务器渲染，请先连接客户端（如需临时过渡可勾选右侧开关）"
                : `⚠️ 未检测到在线本机执行端${config.client_timeline_status?.offline_node_names?.length ? `（已绑定 ${config.client_timeline_status.offline_node_names.join("、")} 离线）` : ""}：请先启动本机执行端（如需临时过渡可勾选右侧开关）`}
          </span>
          <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
            {!config.client_timeline_node?.online && (
              <button
                type="button"
                className="text-button"
                style={{ fontSize: 12, padding: "2px 6px", color: "#b45309", fontWeight: 600 }}
                onClick={() => window.dispatchEvent(new CustomEvent("acq:open-agent-deploy"))}
              >
                去连接客户端
              </button>
            )}
            <label className="check-row" style={{ margin: 0, color: config.client_timeline_node?.online ? "#166534" : "#92400e" }}>
              <input
                type="checkbox"
                checked={cloudOnlyRender}
                disabled={busy}
                onChange={(event) => setCloudOnlyRender(event.target.checked)}
              />
              本次仅使用云端渲染（过渡）
            </label>
          </div>
        </div>
      )}
      <div className="pixel-media-actions">
        {(editing || (studioView === "form" && (treeStats.nodeCount > 0 || hasAnyCompletedVersion || active))) && (
          <button type="button" disabled={busy} onClick={() => {
            setEditing(false);
            if (studioView === "form") {
              switchStudioView(treeStats.nodeCount > 0 ? "tree" : "classic");
            }
          }}>取消</button>
        )}
        <button className="primary" type="submit"
          disabled={busy || clientCheckBusy || needsDirector || !canGenerateWithVoice || !canGenerateWithPerson || variant.available === false}>
          {busy
            ? "正在提交…"
            : clientCheckBusy
              ? "检测客户端状态…"
              : cloudOnlyRender
                ? (coverRatios.length ? "☁️ 云端生成视频和封面" : "☁️ 云端生成视频")
                : isFramevideo
                  ? (coverRatios.length ? "🎬 直接生成数字人正片和封面（留存原片）" : "🎬 直接生成数字人高清正片（留存原片）")
                  : (supportsTransition && transition)
                    ? (transitionExecutionMode === "direct_parallel_final"
                      ? "🚀 直接并行生成转场正片（蝉镜 + 动画并行）"
                      : "⚡ 先出动画小样（不含数字人 · 0 蝉镜扣费）")
                    : "⚡ 生成极轻动画小样（Demo）"}
        </button>
      </div>
    </form>}
    {clientPromptOpen && (
      <div
        role="dialog"
        aria-modal="true"
        aria-label="需要连接本机执行端"
        style={{
          position: "fixed",
          inset: 0,
          zIndex: 1200,
          background: "rgba(15, 23, 42, 0.45)",
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          padding: 16,
        }}
        onClick={() => {
          if (!clientCheckBusy) setClientPromptOpen(false);
        }}
      >
        <div
          style={{
            width: "100%",
            maxWidth: 460,
            background: "#ffffff",
            borderRadius: 12,
            padding: "20px 22px",
            boxShadow: "0 20px 45px rgba(15, 23, 42, 0.24)",
            border: "1px solid #e2e8f0",
          }}
          onClick={(e) => e.stopPropagation()}
        >
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 10 }}>
            <strong style={{ fontSize: 16, color: "#0f172a" }}>请先连接本机执行端</strong>
            <button
              type="button"
              className="text-button"
              disabled={clientCheckBusy}
              onClick={() => setClientPromptOpen(false)}
              aria-label="关闭提示"
            >
              关闭
            </button>
          </div>
          <p style={{ margin: "0 0 10px", fontSize: 13.5, lineHeight: 1.6, color: "#334155" }}>
            {config?.client_timeline_status?.reason === "no_paired_node"
              ? "当前账号尚未配对任何本机执行端。为保护线上服务器稳定，视频渲染已默认走本机客户端加速（不自动回落服务器），请先下载并配对本机执行端。"
              : config?.client_timeline_status?.reason === "missing_capability"
                ? `已配对的本机执行端（${(config.client_timeline_status.offline_node_names || []).join("、") || "本机节点"}）版本过旧或暂不支持当前视频渲染能力，请先升级客户端后重试。`
                : `已配对的本机执行端${config?.client_timeline_status?.offline_node_names?.length ? `（${config.client_timeline_status.offline_node_names.join("、")}）` : ""}当前离线或未就绪。请先在电脑上启动「获客空间执行端」，再点击下方刷新检测。`}
          </p>
          {clientCheckHint && (
            <p
              role="alert"
              style={{
                margin: "0 0 12px",
                padding: "8px 10px",
                borderRadius: 8,
                background: "#fffbeb",
                border: "1px solid #fde68a",
                color: "#92400e",
                fontSize: 12.5,
                lineHeight: 1.5,
              }}
            >
              {clientCheckHint}
            </p>
          )}
          <div style={{ display: "flex", flexWrap: "wrap", gap: 8, justifyContent: "flex-end", marginTop: 14 }}>
            <button
              type="button"
              disabled={clientCheckBusy || busy}
              onClick={() => {
                setClientPromptOpen(false);
                setCloudOnlyRender(true);
                void submitGenerate(true);
              }}
            >
              本次改用云端渲染继续
            </button>
            <button
              type="button"
              disabled={clientCheckBusy || busy}
              onClick={() => void recheckLocalClient(true)}
            >
              {clientCheckBusy ? "检测中…" : "已启动，刷新并继续"}
            </button>
            <button
              type="button"
              className="primary"
              disabled={clientCheckBusy}
              onClick={() => {
                setClientPromptOpen(false);
                window.dispatchEvent(new CustomEvent("acq:open-agent-deploy"));
              }}
            >
              {config?.client_timeline_status?.reason === "no_paired_node" ? "立即配对 / 下载客户端" : "查看客户端连接指引"}
            </button>
          </div>
        </div>
      </div>
    )}
    {demoOpen && demoUrl && <StyleDemo
      title={ANIMATION_SCHEME_IDS.has(scheme.id) ? `${variant.name} Demo` : `${scheme.name} · ${variant.name} Demo`}
      src={demoUrl}
      onClose={() => setDemoOpen(false)}
    />}
    {studioView === "classic" && job && progressStage && (() => {
      const percent = Math.max(0, Math.min(100, Math.round(job.progress ?? 0)));
      const blocker = job.status === "queued" ? job.queue_blocker : null;
      const laneHint = job.status === "queued" && typeof job.queue_position === "number"
        ? `${job.queue_lane === "cloud" ? `云端数字人通道（${job.queue_capacity ?? 5} 并发）` : "本机渲染通道（同一时间渲染 1 个任务）"} · 排队第 ${job.queue_position} 位${typeof job.queue_running === "number" && job.queue_running > 0 ? ` · ${job.queue_running} 个任务渲染中` : ""}`
        : "";
      const blockerOwner = blocker && (blocker.owner_name || blocker.title)
        ? `占用任务：${blocker.owner_name || "未知用户"}${blocker.title ? `「${blocker.title}」` : ""} · ${Math.round(blocker.progress ?? 0)}%${blocker.detail ? ` · ${blocker.detail}` : ""}`
        : "";
      return <div className="pixel-media-progress">
        <div className="pixel-media-progress-head">
          <p role="status">{progressStage}，可以关闭面板，稍后回来查看。</p>
          <strong>{percent}%</strong>
        </div>
        <progress max={100} value={percent} aria-label="视频生成进度" aria-valuetext={`${progressStage} ${percent}%`} />
        {laneHint && <p className="muted" style={{ marginTop: 6, fontSize: 12 }}>{laneHint}</p>}
        {blockerOwner && <p className="muted" style={{ marginTop: 4, fontSize: 12 }}>{blockerOwner}</p>}
        {(job.can_cancel || (blocker && job.queue_can_cancel_blocker && !blocker.mine)) && <div className="button-row" style={{ marginTop: 8, justifyContent: "flex-end" }}>
          {blocker && job.queue_can_cancel_blocker && !blocker.mine && <button type="button" className="danger" disabled={busy}
            onClick={() => void cancelJob(blocker.id, `确定终止正在占用渲染通道的任务${blocker.title ? `「${blocker.title}」` : ""}吗？对方需要重新提交生成。`)}>
            终止占用任务
          </button>}
          {job.can_cancel && !job.cancel_requested && <button type="button" disabled={busy}
            onClick={() => void cancelJob(job.id, job.status === "queued" ? "确定取消排队吗？" : "确定终止当前生成任务吗？已生成的进度不会保留。")}>
            {job.status === "queued" ? "取消排队" : "终止任务"}
          </button>}
        </div>}
      </div>;
    })()}
    {studioView === "classic" && preview && <div className="pixel-media-result">
      {!canOperateOnActivePreview && <p className="muted">
        {job?.calibration_of ? `校准参考视频（上一版 · 第 ${Math.max(1, (job.calibration_round ?? 1))} 轮校准进行中）` : "上一版预览"}
      </p>}
      {canOperateOnActivePreview && versions.length > 0 && (
        <div className="video-version-bar" role="tablist" aria-label="生成版本对比切换" style={{ justifyContent: "space-between" }}>
          <div style={{ display: "flex", alignItems: "center", flexWrap: "wrap", gap: 6, flex: 1 }}>
            <span className="video-version-label"><Film size={13} /> 已生成 {versions.length} 版（支持多风格对比选用）</span>
            <div className="video-version-pills">
              {versions.map((ver, idx) => {
                const vNo = ver.version_index ?? idx + 1;
                const isSelected = !compareSplitMode && activePreview?.id === ver.id;
                const round = ver.calibration_round ?? 0;
                const styleTag = versionStyleTitle(ver, schemes);
                return (
                  <button
                    key={ver.id}
                    type="button"
                    role="tab"
                    aria-selected={isSelected}
                    className={`video-version-pill${isSelected ? " active" : ""}`}
                    onClick={() => {
                      setCompareSplitMode(false);
                      setSelectedVersionId(ver.id);
                      setDiagnosisExpanded(false);
                      const ratios = ver.cover_ratios !== undefined
                        ? allCovers.filter((c) => ver.cover_ratios!.includes(c))
                        : allCovers;
                      setSelectedCovers(
                        ver.covers !== undefined
                          ? allCovers.filter((c) => ver.covers!.includes(c))
                          : ver.cover ? [ver.cover] : ratios,
                      );
                    }}
                  >
                    <span>{`第 ${vNo} 版 · ${styleTag}${round > 0 ? ` · 校准${round}` : ""}`}</span>
                    {ver.status === "attached" && <em className="video-version-tag">当前选用</em>}
                  </button>
                );
              })}
            </div>
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
            {versions.length >= 2 && (
              <button
                type="button"
                className={compareSplitMode ? "primary" : "secondary-button"}
                style={{ fontSize: 12, padding: "4px 10px", display: "inline-flex", alignItems: "center", gap: 4 }}
                onClick={() => {
                  const nextSplit = !compareSplitMode;
                  if (nextSplit) {
                    if (!compareLeftId || !versions.some((v) => v.id === compareLeftId)) {
                      setCompareLeftId(versions[versions.length - 2].id);
                    }
                    if (!compareRightId || !versions.some((v) => v.id === compareRightId)) {
                      setCompareRightId(versions[versions.length - 1].id);
                    }
                  }
                  setCompareSplitMode(nextSplit);
                }}
              >
                <Columns2 size={13} />
                {compareSplitMode ? "返回单屏预览" : "双屏并排对比"}
              </button>
            )}
            {config?.enabled && !editing && (
              <button
                type="button"
                className="secondary-button"
                style={{ fontSize: 12, padding: "4px 10px", display: "inline-flex", alignItems: "center", gap: 4 }}
                disabled={busy}
                onClick={() => {
                  setCalibratingOpen(false);
                  setCompareSplitMode(false);
                  setEditing(true);
                  switchStudioView("form");
                }}
              >
                <Plus size={13} /> 再生成一版对比
              </button>
            )}
          </div>
        </div>
      )}
      {canOperateOnActivePreview && compareSplitMode && versions.length >= 2 ? (() => {
        const leftVer = versions.find((v) => v.id === compareLeftId) ?? versions[versions.length - 2];
        const rightVer = versions.find((v) => v.id === compareRightId) ?? versions[versions.length - 1];
        const syncPlayBoth = () => {
          void compareLeftRef.current?.play().catch(() => {});
          void compareRightRef.current?.play().catch(() => {});
        };
        const syncPauseBoth = () => {
          compareLeftRef.current?.pause();
          compareRightRef.current?.pause();
        };
        const syncResetBoth = () => {
          if (compareLeftRef.current) compareLeftRef.current.currentTime = 0;
          if (compareRightRef.current) compareRightRef.current.currentTime = 0;
        };
        const renderCompareSlot = (
          sideLabel: string,
          ver: PixelJob,
          otherId: string,
          setId: (id: string) => void,
          refObj: RefObject<HTMLVideoElement | null>,
        ) => {
          const vNo = ver.version_index ?? (versions.indexOf(ver) + 1);
          return (
            <div style={{ display: "flex", flexDirection: "column", gap: 8, padding: 10, borderRadius: 10, border: "1px solid #e2e8f0", background: "#f8fafc" }}>
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 6, flexWrap: "wrap" }}>
                <strong style={{ fontSize: 12.5 }}>{sideLabel}</strong>
                <select
                  aria-label={`${sideLabel}选择`}
                  value={ver.id}
                  style={{ flex: 1, minWidth: 160, fontSize: 12, padding: "4px 8px" }}
                  onChange={(e) => setId(e.target.value)}
                >
                  {versions.map((item, i) => (
                    <option key={item.id} value={item.id} disabled={item.id === otherId && versions.length > 2}>
                      {`第 ${item.version_index ?? i + 1} 版 · ${versionStyleTitle(item, schemes)}${item.status === "attached" ? "（当前选用）" : ""}`}
                    </option>
                  ))}
                </select>
              </div>
              <video
                ref={refObj}
                key={`cmp-${ver.id}`}
                controls
                playsInline
                preload="metadata"
                src={`/api/assets/pixel/${ver.id}/video`}
                style={{ width: "100%", borderRadius: 8, background: "#000" }}
              />
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, fontSize: 12 }}>
                <span className="muted">
                  第 {vNo} 版 · {versionStyleTitle(ver, schemes)}
                  {typeof ver.render_metrics?.elapsed_sec === "number" ? ` · 耗时 ${ver.render_metrics.elapsed_sec}s` : ""}
                </span>
                {ver.status === "attached" ? (
                  <span className="badge good">当前已选用发布</span>
                ) : (
                  <button
                    type="button"
                    className="primary"
                    style={{ fontSize: 12, padding: "4px 10px" }}
                    disabled={busy}
                    onClick={() => void attach(undefined, ver)}
                  >
                    选用此版发布
                  </button>
                )}
              </div>
            </div>
          );
        };
        return (
          <div style={{ display: "flex", flexDirection: "column", gap: 10, marginTop: 6 }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <button type="button" className="secondary-button" style={{ fontSize: 12, padding: "4px 10px", display: "inline-flex", alignItems: "center", gap: 4 }} onClick={syncPlayBoth}>
                <Play size={13} /> 同步播放对比
              </button>
              <button type="button" className="secondary-button" style={{ fontSize: 12, padding: "4px 10px", display: "inline-flex", alignItems: "center", gap: 4 }} onClick={syncPauseBoth}>
                <Pause size={13} /> 同步暂停
              </button>
              <button type="button" className="secondary-button" style={{ fontSize: 12, padding: "4px 10px", display: "inline-flex", alignItems: "center", gap: 4 }} onClick={syncResetBoth}>
                <RotateCcw size={13} /> 同步回到开头
              </button>
              <span className="muted" style={{ fontSize: 12 }}>提示：并排播放时可按需将一侧静音，对比画面与节奏后直接点击「选用此版发布」。</span>
            </div>
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(320px, 1fr))", gap: 12 }}>
              {renderCompareSlot("左侧版本", leftVer, rightVer.id, setCompareLeftId, compareLeftRef)}
              {renderCompareSlot("右侧版本", rightVer, leftVer.id, setCompareRightId, compareRightRef)}
            </div>
          </div>
        );
      })() : (
      <>
      {preview.director_mode && (
        <p className="muted" style={{ margin: "0 0 6px", fontSize: 12 }}>
          {preview.director_mode.startsWith("rule_") ? "历史版本 · 规则分镜"
            : preview.director_mode === "ai_flat_canvas_refined" ? "AI 高推理深度画布编导"
            : preview.director_mode.endsWith("storyboard") && preview.director_mode.startsWith("ai_")
              ? "AI 分镜" : "历史版本 · 分镜来源未确认"}
          {preview.beats_source === "ai_custom_beats" ? " · 专属动效"
            : preview.beats_source === "performed_beats_fallback" ? " · 曾回退标准动效" : ""}
          {preview.render_engine ? " · " + preview.render_engine : ""}
          {preview.flat_canvas_qa?.vlm_qa_summary ? " · " + preview.flat_canvas_qa.vlm_qa_summary : ""}
        </p>
      )}
      {preview.learning && previewReady && (
        <div className="muted" style={{ marginBottom: 10, fontSize: 13 }}>
          本次参考 {preview.learning.references} 个已采用版本，复用动作或组件 {preview.learning.reused} 次，保存 {preview.learning.tracks} 条独立轨迹、{preview.learning.components ?? 0} 个多部件组件。
          {preview.learning.disabled ? "此版已退出学习。" : preview.status === "attached" ? "本人其他稿件可参考此版。" : "关联后仅供本人其他稿件参考。"}
          <button type="button" disabled={busy} onClick={async () => {
            setBusy(true);
            try {
              const result = await post(`/assets/pixel/${preview.id}/learning?enabled=${!!preview.learning?.disabled}`, {}) as PixelJob;
              setJob(old => old?.id === result.id ? { ...old, ...result } : old);
              setVersions(old => old.map(v => v.id === result.id ? { ...v, ...result } : v));
            } catch (failure) {
              setError(getError(failure));
            } finally { setBusy(false); }
          }}>{preview.learning.disabled ? "恢复此版学习" : "排除此版学习"}</button>
        </div>
      )}
      {preview.render_node_name && (
        <p className="muted" style={{ margin: "0 0 6px", fontSize: 12, color: "#166534" }}>
          ⚡ 由厚客户端「{preview.render_node_name}」本机加速渲染
          {typeof preview.render_metrics?.elapsed_sec === "number" ? ` · 端侧耗时 ${preview.render_metrics.elapsed_sec}s` : ""}
          {typeof preview.render_metrics?.avg_fps === "number" ? `（${preview.render_metrics.avg_fps} fps）` : ""}
        </p>
      )}
      <video
        ref={videoRef}
        key={`${preview.id}-${compareViewMode || "primary"}`}
        controls
        playsInline
        preload="metadata"
        aria-label="视频预览"
        src={
          compareViewMode && preview.compare_variants?.[compareViewMode]?.has_video
            ? `/api/assets/pixel/${preview.id}/compare/${compareViewMode}/video`
            : `/api/assets/pixel/${preview.id}/video`
        }
        onLoadedMetadata={(event) => {
          const el = event.currentTarget;
          if (Number.isFinite(el.duration) && el.duration > 0) {
            setCalibrationDuration(el.duration);
            if (el.paused && el.currentTime < 0.05 && el.duration > 1) {
              try { el.currentTime = 0.5; } catch { /* ignore */ }
            }
          }
        }}
      />
      {previewReady && (preview.scheme === "framevideo" || Boolean(preview.transition_person) || Boolean(preview.packaging_metrics)) && (() => {
        const activeViewKey = (compareViewMode || preview.active_variant || preview.packaging_mode || "classic") as "classic" | "enhanced";
        const cmpMap = preview.compare_variants || {};
        const shownMetrics = (compareViewMode && cmpMap[compareViewMode]?.packaging_metrics) || preview.packaging_metrics;
        const shownMode = (shownMetrics?.packaging_mode || activeViewKey) as "classic" | "enhanced";
        const altMode: "classic" | "enhanced" = shownMode === "enhanced" ? "classic" : "enhanced";
        const hasBoth = Boolean(cmpMap.classic?.has_video && cmpMap.enhanced?.has_video);
        const callouts = shownMetrics?.callouts || [];
        const sheetUrl = compareViewMode && cmpMap[compareViewMode]?.has_contact_sheet
          ? `/api/assets/pixel/${preview.id}/compare/${compareViewMode}/contact_sheet`
          : (preview.has_contact_sheet ? `/api/assets/pixel/${preview.id}/contact_sheet` : "");
        return (
          <div
            style={{
              marginTop: 10,
              padding: "10px 12px",
              borderRadius: 10,
              border: "1px solid #bbf7d0",
              background: "#f7fef9",
              display: "flex",
              flexDirection: "column",
              gap: 8,
              fontSize: 12.5,
            }}
          >
            <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
              <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 6 }}>
                <strong style={{ color: "#14532d" }}>
                  {shownMode === "enhanced" ? "✨ 数字人增强包装（lanshu-presenter）" : "🎬 数字人经典模式（原版兼容）"}
                </strong>
                {shownMetrics?.rendered_on === "thick_client" && (
                  <span className="pill" style={{ fontSize: 11.5, background: "#dcfce7", color: "#166534" }}>
                    厚客户端后期渲染{typeof shownMetrics.render_elapsed_sec === "number" ? ` ${shownMetrics.render_elapsed_sec}s` : ""}
                  </span>
                )}
                {typeof preview.cloud_chanjing_sec === "number" && (
                  <span className="pill" style={{ fontSize: 11.5, background: "#eff6ff", color: "#1d4ed8" }}>
                    云端蝉镜底片 {preview.cloud_chanjing_sec}s
                  </span>
                )}
                {shownMode === "enhanced" && (
                  <>
                    <span className="pill" style={{ fontSize: 11.5, background: "#fef3c7", color: "#92400e" }}>
                      重点贴片 {shownMetrics?.keypoint_callout_count ?? callouts.length} 处
                    </span>
                    {shownMetrics?.loudnorm_enabled && (
                      <span className="pill" style={{ fontSize: 11.5, background: "#ede9fe", color: "#5b21b6" }}>
                        响度 {shownMetrics.input_lufs != null ? `${shownMetrics.input_lufs}` : "原始"} → {shownMetrics.output_lufs != null ? `${shownMetrics.output_lufs}` : "-16.0"} LUFS
                      </span>
                    )}
                    {shownMetrics?.contact_sheet_enabled && (
                      <span className="pill" style={{ fontSize: 11.5, background: shownMetrics.qc_passed ? "#dcfce7" : "#fee2e2", color: shownMetrics.qc_passed ? "#166534" : "#991b1b" }}>
                        {shownMetrics.qc_passed ? "9 格质检通过" : `检测到 ${shownMetrics.black_frame_count ?? 1} 处异常帧`}
                      </span>
                    )}
                  </>
                )}
              </div>

              {preview.has_presenter_source && (
                <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 6 }}>
                  {hasBoth && (
                    <>
                      <button
                        type="button"
                        className={activeViewKey === "classic" ? "primary" : ""}
                        style={{ fontSize: 11.5, padding: "4px 10px" }}
                        onClick={() => setCompareViewMode("classic")}
                      >
                        看经典版
                      </button>
                      <button
                        type="button"
                        className={activeViewKey === "enhanced" ? "primary" : ""}
                        style={{ fontSize: 11.5, padding: "4px 10px" }}
                        onClick={() => setCompareViewMode("enhanced")}
                      >
                        看增强版
                      </button>
                      {compareViewMode && compareViewMode !== (preview.active_variant || preview.packaging_mode) && (
                        <button
                          type="button"
                          disabled={compareBusy}
                          style={{ fontSize: 11.5, padding: "4px 10px" }}
                          onClick={async () => {
                            setCompareBusy(true);
                            setError("");
                            try {
                              const updated = await post(`/assets/pixel/${preview.id}/select-variant`, { mode: compareViewMode }) as PixelJob;
                              setJob(old => old?.id === updated.id ? { ...old, ...updated } : old);
                              setVersions(old => old.map(v => v.id === updated.id ? { ...v, ...updated } : v));
                              setCompareViewMode("");
                            } catch (failure) {
                              setError(getError(failure));
                            } finally {
                              setCompareBusy(false);
                            }
                          }}
                        >
                          设为最终发布成片
                        </button>
                      )}
                    </>
                  )}
                  <button
                    type="button"
                    disabled={compareBusy || busy}
                    style={{ fontSize: 11.5, padding: "4px 10px" }}
                    onClick={async () => {
                      setCompareBusy(true);
                      setError("");
                      try {
                        const res = await post(`/assets/pixel/${preview.id}/repackage-compare`, {
                          packaging_mode: altMode,
                          enable_keypoint_callouts: altMode === "enhanced",
                          enable_loudnorm_lufs16: altMode === "enhanced",
                          enable_contact_sheet_9: altMode === "enhanced",
                        }) as { job?: PixelJob };
                        if (res?.job) {
                          const updated = res.job;
                          setJob(old => old?.id === updated.id ? { ...old, ...updated } : old);
                          setVersions(old => old.map(v => v.id === updated.id ? { ...v, ...updated } : v));
                        }
                        setCompareViewMode(altMode);
                      } catch (failure) {
                        setError(getError(failure));
                      } finally {
                        setCompareBusy(false);
                      }
                    }}
                  >
                    {compareBusy
                      ? "正在复用底片本机包装…"
                      : `同底片生成${altMode === "enhanced" ? "增强版" : "经典版"}对比（0 禅豆）`}
                  </button>
                </div>
              )}
            </div>

            {callouts.length > 0 && (
              <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 6 }}>
                <span className="muted" style={{ fontSize: 11.5 }}>重点贴片快跳：</span>
                {callouts.map((kp, idx) => {
                  const mm = String(Math.floor(kp.start_sec / 60)).padStart(2, "0");
                  const ss = String(Math.floor(kp.start_sec % 60)).padStart(2, "0");
                  return (
                    <button
                      key={kp.id || idx}
                      type="button"
                      style={{ fontSize: 11.5, padding: "2px 8px", borderRadius: 999 }}
                      onClick={() => {
                        if (videoRef.current) {
                          videoRef.current.currentTime = Math.max(0, kp.start_sec + 0.05);
                          void videoRef.current.play().catch(() => {});
                        }
                      }}
                    >
                      {mm}:{ss} · {kp.label}
                    </button>
                  );
                })}
              </div>
            )}

            {sheetUrl && (
              <details>
                <summary style={{ cursor: "pointer", fontSize: 12, fontWeight: 600, color: "#166534" }}>
                  展开查看 9 格自动质检拼图 (3×3 Contact Sheet)
                </summary>
                <img
                  src={sheetUrl}
                  alt="9 格自动质检拼图"
                  style={{ width: "100%", maxWidth: 680, marginTop: 8, borderRadius: 8, border: "1px solid #d1fae5" }}
                />
              </details>
            )}
          </div>
        );
      })()}
      {previewReady && activePreview?.scheme === "markmap" && (activePreview.markmap_deliverables || activePreview.markmap_qa) && (
        <div
          style={{
            marginTop: 10,
            padding: "10px 12px",
            borderRadius: 10,
            border: "1px solid #dbeafe",
            background: "#f8fbff",
            display: "flex",
            flexDirection: "column",
            gap: 8,
            fontSize: 12.5,
          }}
        >
          <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 6 }}>
            <strong style={{ color: "#1e3a8a", display: "inline-flex", alignItems: "center", gap: 4 }}>
              <CheckCircle2 size={14} color="#16a34a" /> 思维导图交付成果与质检
            </strong>
            <span className="pill" style={{ fontSize: 11.5, background: "rgba(22,163,74,0.12)", color: "#15803d" }}>
              {activePreview.markmap_qa?.timeline_warnings == null ? "暂无时间轴报告" : "时间轴警告数：" + activePreview.markmap_qa.timeline_warnings}
            </span>
            {(activePreview.markmap_qa?.preview_frame_count ?? 0) > 0 && (
              <span className="pill" style={{ fontSize: 11.5, background: "rgba(37,99,235,0.1)", color: "#1d4ed8" }}>
                已抽帧质检 {activePreview.markmap_qa!.preview_frame_count} 帧
                {activePreview.markmap_qa?.vlm_qa_used
                  ? (activePreview.markmap_qa.vlm_qa_passed
                      ? (activePreview.markmap_qa.auto_repaired ? " · 返修后审片通过" : " · 视觉审片通过")
                      : " · 视觉审片未通过")
                  : " · 仅程序检查"}
              </span>
            )}
            {activePreview.markmap_qa?.timing_source && (
              <span className="pill" style={{ fontSize: 11.5, background: "rgba(15,23,42,0.06)", color: "#334155" }}>
                {activePreview.markmap_qa.timing_source === "custom_srt_draft_refined"
                  ? "真人 SRT + 稿件校准"
                  : activePreview.markmap_qa.timing_source === "custom_srt"
                    ? "真人 SRT 时间轴"
                    : activePreview.markmap_qa.timing_source === "custom_audio_whisper_draft_aligned"
                      ? "自录音频 + Whisper 稿件对齐"
                      : activePreview.markmap_qa.timing_source === "offline_word_alignment"
                        ? `Whisper 词级对齐${typeof activePreview.markmap_qa.alignment_match_ratio === "number" ? `（${Math.round(activePreview.markmap_qa.alignment_match_ratio * 100)}%）` : ""}`
                        : "分段估算时间轴"}
              </span>
            )}
          </div>
          {activePreview.markmap_qa?.vlm_qa_summary && (
            <p className="muted" style={{ margin: 0, fontSize: 12 }}>
              审片结论：{activePreview.markmap_qa.vlm_qa_summary}
            </p>
          )}
          {activePreview.markmap_qa?.alignment_warning && (
            <p style={{ margin: 0, fontSize: 12, color: "#b45309" }}>
              对齐提示：{activePreview.markmap_qa.alignment_warning}
            </p>
          )}
          <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
            {activePreview.markmap_deliverables?.mindmap_html && (
              <>
                <a
                  href={`/api/assets/pixel/${activePreview.id}/mindmap_html`}
                  target="_blank"
                  rel="noreferrer"
                  className="secondary-button"
                  style={{ fontSize: 12, padding: "4px 10px", textDecoration: "none", display: "inline-flex", alignItems: "center", gap: 4 }}
                >
                  <ExternalLink size={13} /> 在线查看交互导图
                </a>
                <a
                  href={`/api/assets/pixel/${activePreview.id}/mindmap_html?download=1`}
                  className="secondary-button"
                  style={{ fontSize: 12, padding: "4px 10px", textDecoration: "none", display: "inline-flex", alignItems: "center", gap: 4 }}
                >
                  <Download size={13} /> 下载导图 HTML
                </a>
              </>
            )}
            {activePreview.markmap_deliverables?.mindmap_overview && (
              <>
                <a
                  href={`/api/assets/pixel/${activePreview.id}/mindmap_overview`}
                  target="_blank"
                  rel="noreferrer"
                  className="secondary-button"
                  style={{ fontSize: 12, padding: "4px 10px", textDecoration: "none", display: "inline-flex", alignItems: "center", gap: 4 }}
                >
                  <ExternalLink size={13} /> 查看全览大图
                </a>
                <a
                  href={`/api/assets/pixel/${activePreview.id}/mindmap_overview?download=1`}
                  className="secondary-button"
                  style={{ fontSize: 12, padding: "4px 10px", textDecoration: "none", display: "inline-flex", alignItems: "center", gap: 4 }}
                >
                  <Download size={13} /> 下载导图 PNG
                </a>
              </>
            )}
            {activePreview.markmap_deliverables?.narration_srt && (
              <a
                href={`/api/assets/pixel/${activePreview.id}/narration_srt?download=1`}
                className="secondary-button"
                style={{ fontSize: 12, padding: "4px 10px", textDecoration: "none", display: "inline-flex", alignItems: "center", gap: 4 }}
              >
                <FileText size={13} /> 下载字幕 SRT
              </a>
            )}
            {activePreview.markmap_deliverables?.markmap_outline && (
              <a
                href={`/api/assets/pixel/${activePreview.id}/markmap_outline?download=1`}
                className="secondary-button"
                style={{ fontSize: 12, padding: "4px 10px", textDecoration: "none", display: "inline-flex", alignItems: "center", gap: 4 }}
              >
                <FileText size={13} /> 下载大纲 MD
              </a>
            )}
          </div>
        </div>
      )}
      {previewReady && activePreview?.calibration_diagnosis?.summary && (
        <div className="video-calibration-diagnosis">
          <div className="video-calibration-diagnosis-head">
            <span className="video-calibration-badge">
              第 {activePreview.calibration_round ?? activePreview.calibration_diagnosis.round ?? 1} 轮校准记录
            </span>
            {activePreview.calibration_diagnosis.vision_used ? (
              <span className="video-calibration-meta">
                已附带原视频抽帧 {activePreview.calibration_diagnosis.frame_count ?? 0} 帧审片
                {activePreview.calibration_diagnosis.model ? `（${activePreview.calibration_diagnosis.model}）` : ""}
              </span>
            ) : (
              <span
                className="video-calibration-meta"
                style={{ background: "#fef3c7", color: "#92400e", borderColor: "#fcd34d" }}
              >
                未连通视觉审片（仅文本/规则校准）
              </span>
            )}
            {activePreview.reuse_audio && <span className="video-calibration-meta">复用原配音</span>}
            {activePreview.reused_covers && <span className="video-calibration-meta">复用原封面</span>}
            {(activePreview.calibration_diagnosis.issues?.length ?? 0) > 0 && (
              <button
                type="button"
                className="text-button"
                style={{ marginLeft: "auto", fontSize: 12 }}
                onClick={() => setDiagnosisExpanded((v) => !v)}
              >
                {diagnosisExpanded ? "收起校准明细" : `查看校准明细（${activePreview.calibration_diagnosis.issues!.length}项）`}
              </button>
            )}
          </div>
          <p className="video-calibration-diagnosis-summary">{activePreview.calibration_diagnosis.summary}</p>
          {activePreview.calibration_diagnosis.vision_warning && (
            <p className="video-calibration-diagnosis-feedback" style={{ color: "#92400e" }}>
              提示：{activePreview.calibration_diagnosis.vision_warning}
            </p>
          )}
          {activePreview.calibration_feedback && (
            <p className="video-calibration-diagnosis-feedback">本轮调整要求：{activePreview.calibration_feedback}</p>
          )}
          {diagnosisExpanded && (activePreview.calibration_diagnosis.issues?.length ?? 0) > 0 && (
            <ul className="video-calibration-issue-list">
              {activePreview.calibration_diagnosis.issues!.map((issue, idx) => {
                const jumpSec = parseTimecodeToSec(issue.timecode);
                return (
                  <li key={`${issue.timecode || "all"}-${idx}`}>
                    {jumpSec !== null ? (
                      <button
                        type="button"
                        className="video-timecode-chip"
                        title="点击跳转到该时间点核查"
                        onClick={() => {
                          if (videoRef.current) {
                            videoRef.current.currentTime = jumpSec;
                            void videoRef.current.play().catch(() => {});
                          }
                        }}
                      >
                        {issue.timecode}
                      </button>
                    ) : (
                      <span className="video-timecode-chip is-static">{issue.timecode || "全片"}</span>
                    )}
                    <span className="video-issue-type">{issue.type || "调整"}</span>
                    <span className="video-issue-text">
                      {issue.problem}{issue.fix ? ` → ${issue.fix}` : ""}
                    </span>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      )}
      {previewReady && activePreview && calibratingOpen && (
        <form className="video-calibration-panel" onSubmit={submitCalibration}>
          <div className="video-calibration-panel-head">
            <div>
              <strong>
                <SlidersHorizontal size={14} /> 视频校准（第 {(activePreview.calibration_round ?? 0) + 1} 轮）
              </strong>
              <p className="muted" style={{ margin: "2px 0 0", fontSize: 12 }}>
                预览不满意可直接循环微调，系统会自动附带当前视频关键帧与分镜进行定向修正，直到满意后再关联。
              </p>
            </div>
            <button
              type="button"
              className="icon-button"
              aria-label="收起校准面板"
              disabled={busy}
              onClick={() => setCalibratingOpen(false)}
            >
              <X size={16} />
            </button>
          </div>
          <div className="video-calibration-attachment">
            <Paperclip size={14} />
            <span>
              已自动附带当前预览视频作为校准附件
              {activePreview.version_index ? `（第 ${activePreview.version_index} 版` : "（当前版本"}
              {calibrationDuration > 0 ? ` · ${formatTimecodeSec(calibrationDuration)}` : ""}）
            </span>
          </div>
          <div className="video-calibration-tools">
            <button
              type="button"
              className="video-mark-time-btn"
              disabled={busy}
              onClick={insertCurrentVideoTimestamp}
            >
              <Clock size={13} /> + 标记当前播放时间点
            </button>
            <div className="video-calibration-chips">
              {CALIBRATION_QUICK_TAGS.map((tag) => (
                <button
                  key={tag}
                  type="button"
                  className="video-quick-chip"
                  disabled={busy}
                  onClick={() => appendQuickCalibrationTag(tag)}
                >
                  + {tag}
                </button>
              ))}
            </div>
          </div>
          <Field label="校准调整提示词（可结合时间点说明画面内容偏差、进度节奏或视觉修改要求）">
            <textarea
              ref={calibrationInputRef}
              rows={3}
              maxLength={1200}
              required
              disabled={busy}
              value={calibrationFeedback}
              onChange={(event) => setCalibrationFeedback(event.target.value)}
              placeholder="例如：[00:45] 处口播讲的是四笔收入，画面只显示了一项请改成三栏资金对比；[01:30] 之后画面停留太久，请加快舞台切换并与口播同步。"
            />
          </Field>
          <div className="video-calibration-options">
            {activePreview.scheme !== "framevideo" && (
              activePreview.can_reuse_audio !== false ? (
                <label className="check-row">
                  <input
                    type="checkbox"
                    checked={calibrationKeepAudio}
                    disabled={busy}
                    onChange={(event) => setCalibrationKeepAudio(event.target.checked)}
                  />
                  保留当前配音与字幕时间轴（跳过重新配音，仅校准分镜与画面，更快且不重复扣配音额度）
                </label>
              ) : (
                <p className="muted" style={{ margin: 0, fontSize: 12 }}>
                  该历史版本未保留原配音轨，提交校准后将附带原视频重新生成配音与校准分镜。
                </p>
              )
            )}
            {activePreview.can_reuse_covers && (
              <label className="check-row">
                <input
                  type="checkbox"
                  checked={calibrationKeepCovers}
                  disabled={busy}
                  onChange={(event) => setCalibrationKeepCovers(event.target.checked)}
                />
                保留当前已生成封面（不重复消耗生图额度）
              </label>
            )}
          </div>
          <div className="video-calibration-panel-actions">
            <button type="button" disabled={busy} onClick={() => setCalibratingOpen(false)}>取消</button>
            <button type="submit" className="primary" disabled={busy || calibrationFeedback.trim().length < 2}>
              {busy ? "正在提交校准…" : `附带当前视频 · 提交第 ${(activePreview.calibration_round ?? 0) + 1} 轮校准`}
            </button>
          </div>
        </form>
      )}
      {canOperateOnActivePreview && activePreview && <>
        {needsAutoCover ? (
          <p role="status" className="muted">正在自动生成高清封面…</p>
        ) : coverFailed ? (
          <p role="alert" className="error-text">{activePreview.cover_error}</p>
        ) : generatedCovers.length > 0 ? (
          <fieldset className="field" disabled={busy || activePreview.status === "attached"}>
            <legend>选择发布封面（可多选，也可不选）</legend>
            <div className="pixel-cover-options">
              {generatedCovers.map(option => <label key={option}>
                <img
                  src={`/api/assets/pixel/${activePreview.id}/${option}${activePreview.updated_at || activePreview.created_at ? `?v=${encodeURIComponent(activePreview.updated_at || activePreview.created_at || "")}` : ""}`}
                  alt={coverLabels[option]}
                />
                <span>
                  <input type="checkbox" aria-label={coverLabels[option]}
                    checked={(activePreview.status === "attached" ? attachedCovers : effectiveCovers).includes(option)}
                    onChange={event => setSelectedCovers(prev => toggleCover(prev, option, event.target.checked))} />
                  {coverLabels[option]}
                </span>
              </label>)}
            </div>
          </fieldset>
        ) : (
          <p className="muted">本次未生成封面，可直接关联视频。</p>
        )}
        {activePreview.status !== "ready" && (
          <p role="status" className="pixel-media-status">
            {attachedCovers.length
              ? `当前已选用此版本并关联视频和 ${attachedCovers.map(item => coverLabels[item]).join("、")}。`
              : "当前已选用此版本并关联视频（未附带封面）。"}
          </p>
        )}
        {((coverFailed && config?.image_cover_enabled) || (config?.enabled && !editing) || (activePreview.status === "ready" && !needsAutoCover)) && (
          <div className="pixel-media-actions">
            {config?.enabled && !editing &&
              <button type="button" disabled={busy} onClick={() => {
                setCalibratingOpen(false);
                setCompareSplitMode(false);
                setEditing(true);
                switchStudioView("form");
              }}>+ 生成新版本对比</button>}
            {config?.enabled && !editing && activePreview.can_calibrate !== false && !calibratingOpen && (
              <button
                type="button"
                className="video-calibrate-trigger"
                disabled={busy}
                onClick={() => openCalibrationPanel(activePreview)}
              >
                <SlidersHorizontal size={14} />
                {(activePreview.calibration_round ?? 0) > 0 ? "继续视频校准" : "视频校准"}
              </button>
            )}
            {config?.image_cover_enabled && activePreview.id === job?.id && activePreview.status === "ready" && !needsAutoCover && generatedCovers.length > 0 && (
              <button type="button" disabled={busy} onClick={generateCovers}>
                {coverFailed ? "重试生成高清封面" : "重新生成封面"}
              </button>
            )}
            {activePreview.status === "ready" && !needsAutoCover && (
              <button type="button" className="primary" disabled={busy}
                onClick={() => attach(coverFailed ? [] : undefined)}>
                {busy ? "正在选用…" : !coverFailed && effectiveCovers.length ? "选用此版并关联视频和封面" : "选用此版并关联视频"}
              </button>
            )}
          </div>
        )}
      </>}
      </>)}
    </div>}
    </>)}
    <WorkshopTemplatePickerModal
      open={templatePickerOpen}
      mode="creator"
      items={studioTemplates}
      selectedId={selectedTemplateId || mapSchemeVariantToStudioSkillId(scheme.id, variant.id)}
      initialInputFilter="text"
      customerCount={studioTemplates.filter((t) => Boolean(t.is_customer_skill)).length}
      onClose={() => setTemplatePickerOpen(false)}
      onConfirm={(item) => {
        setError("");
        const mapped = mapStudioTemplateToSchemeVariant(item);
        setSelectedTemplateId(String(item.id || ""));
        if (mapped) {
          setSchemeId(mapped.scheme);
          setVariantId(mapped.variant);
          if (mapped.scheme === "framevideo") {
            if (audioProvider === "custom_audio") {
              setAudioProvider("");
              setVoice("");
            }
            setTransition(false);
          }
        }
        setTemplatePickerOpen(false);
      }}
    />
  </section>;
}
