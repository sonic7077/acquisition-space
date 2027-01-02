import { useCallback, useEffect, useMemo, useRef, useState, type ChangeEvent } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Clock,
  ImagePlus,
  LayoutGrid,
  Loader2,
  MessageSquarePlus,
  Palette,
  RefreshCw,
  Send,
  Sparkles,
  Star,
  Wand2,
  Zap,
} from "lucide-react";
import { api, del, post, type Row } from "../api";
import type { Ctx } from "../context";
import ImageLightbox from "./ImageLightbox";
import WorkshopTemplatePickerModal from "./WorkshopTemplatePickerModal";
import { getError } from "./ui";
import "./UnifiedMediaStudioPanel.css";

interface TreeNode extends Row {
  node_id: string;
  parent_node_id: string;
  version_label: string;
  modality: "video" | "card";
  skill_id: string;
  effective_skill_id?: string;
  skill_name: string;
  template_label?: string;
  voice_label?: string;
  timeline_scheme?: string;
  created_at?: string;
  channel_type: "initial" | "visual_restyle" | "semantic_refine";
  ai_invoked: boolean;
  tts_reused: boolean;
  execution_mode: "local_agent" | "server_fallback";
  agent_node_id?: string;
  agent_node_name?: string;
  agent_local_port?: number;
  feedback_text?: string;
  change_summary?: string;
  style_overlay: Row;
  palette?: Row;
  demo_status: string;
  demo_stage?: string;
  demo_stage_label?: string;
  demo_error?: string;
  demo_percent?: number;
  demo_elapsed_ms?: number;
  demo_outputs: Row[];
  final_exports: Row[];
  saved_template_id?: string;
  source_origin?: "unified" | "classic";
  classic_job_id?: string;
  classic_status?: string;
  classic_recoverable?: boolean;
  classic_attached?: boolean;
  classic_cover_ratios?: string[];
  classic_scheme?: string;
  classic_variant?: string;
  classic_render_mode?: string;
  classic_has_presenter_source?: boolean;
  classic_packaging_mode?: string;
  classic_enhance_options?: Row;
  classic_accent_color?: string;
  classic_has_transition?: boolean;
  transition_source_cached?: boolean;
}

function isClassicProjectedNode(node: TreeNode | null | undefined): boolean {
  return Boolean(node && (node.source_origin === "classic" || String(node.node_id || "").startsWith("classic:")));
}

function getElapsedSecondsFromIso(isoRaw: unknown): number {
  if (!isoRaw) return 0;
  const ts = Date.parse(String(isoRaw));
  if (!Number.isFinite(ts)) return 0;
  return Math.max(0, Math.floor((Date.now() - ts) / 1000));
}

function formatDurationZh(sec: number): string {
  if (sec < 60) return `${sec}秒`;
  const mins = Math.floor(sec / 60);
  if (mins < 60) return `${mins}分${sec % 60}秒`;
  const hrs = Math.floor(mins / 60);
  return `${hrs}小时${mins % 60}分`;
}

type LocalBrokenInfo = {
  kind: "ticket" | "deleted" | "offline" | "unknown";
  detail?: string;
};

const TIMELINE_VIDEO_SKILL_HINTS = [
  "workshop-timeline-flat",
  "workshop-timeline-markmap",
  "workshop-timeline-lanshu",
  "copy-flat-vector-video",
  "copy-markmap-mindmap-video",
  "copy-lanshu-explainer",
  "copy-pixel-explainer",
];

const LANSHU_VARIANTS: Array<{ id: string; label: string }> = [
  { id: "editorial", label: "留白" },
  { id: "signal", label: "信号" },
  { id: "notebook", label: "手帐" },
  { id: "paper", label: "立体书" },
  { id: "comic", label: "波普漫画" },
  { id: "drafting", label: "图纸与注脚" },
  { id: "chalkboard", label: "黑板报" },
  { id: "reasoning", label: "推演" },
  { id: "casefile", label: "案卷" },
  { id: "sitcom", label: "小剧场" },
];

const PIXEL_VARIANTS: Array<{ id: string; label: string }> = [
  { id: "arcade", label: "街机闯关" },
  { id: "console", label: "科技终端" },
  { id: "quest", label: "冒险图鉴" },
];

function splitTemplateId(rawId: string): { baseId: string; variant: string } {
  const s = String(rawId || "").trim();
  const idx = s.indexOf(":");
  if (idx > 0 && !s.startsWith("cs-")) {
    return { baseId: s.slice(0, idx), variant: s.slice(idx + 1) };
  }
  return { baseId: s, variant: "" };
}

function inferSelectedEngine(skillId: string): "flat" | "markmap" | "lanshu" | "pixel" | "framevideo" | "" {
  const { baseId } = splitTemplateId(skillId);
  const sid = baseId.toLowerCase();
  if (sid === "workshop-timeline-flat" || sid === "copy-flat-vector-video") return "flat";
  if (sid === "workshop-timeline-markmap" || sid === "copy-markmap-mindmap-video") return "markmap";
  if (sid === "workshop-timeline-lanshu" || sid === "copy-lanshu-explainer") return "lanshu";
  if (sid === "copy-pixel-explainer" || sid === "pixel-explainer-video") return "pixel";
  if (sid === "copy-framevideo-compositor") return "framevideo";
  return "";
}

function isTimelineVideoNode(node: TreeNode | null): boolean {
  if (!node || node.modality !== "video") return false;
  const scheme = String(node.timeline_scheme || "").trim().toLowerCase();
  if (scheme === "flat" || scheme === "markmap" || scheme === "lanshu" || scheme === "pixel") return true;
  const { baseId } = splitTemplateId(String(node.effective_skill_id || node.skill_id || ""));
  const sid = baseId.toLowerCase();
  return TIMELINE_VIDEO_SKILL_HINTS.includes(sid) || sid.includes("timeline-");
}

interface TreeFlatRow {
  node: TreeNode;
  depth: number;
}

function buildTreeOrder(nodes: TreeNode[]): TreeFlatRow[] {
  const byParent = new Map<string, TreeNode[]>();
  const idSet = new Set(nodes.map((n) => n.node_id));
  for (const n of nodes) {
    const pid = n.parent_node_id && idSet.has(n.parent_node_id) ? n.parent_node_id : "";
    const arr = byParent.get(pid) || [];
    arr.push(n);
    byParent.set(pid, arr);
  }
  const out: TreeFlatRow[] = [];
  const visit = (pid: string, depth: number) => {
    for (const child of byParent.get(pid) || []) {
      out.push({ node: child, depth });
      visit(child.node_id, Math.min(depth + 1, 3));
    }
  };
  visit("", 0);
  return out;
}

function resolveOutputSrc(output: Row, fallbackPort = 18899, localTicket = ""): string {
  if (output.preview_url) return String(output.preview_url);
  if (output.storage_mode === "local_path" && output.local_asset_id) {
    if (!localTicket) return "";
    const port = Number(output.local_port || fallbackPort || 18899);
    return `http://localhost:${port}/local/workshop/preview/${encodeURIComponent(String(output.local_asset_id))}?ticket=${encodeURIComponent(localTicket)}`;
  }
  return "";
}

function defaultScheduleDateTime(): string {
  const d = new Date(Date.now() + 15 * 60 * 1000);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function formatVideoTimestampSec(sec: number): string {
  const safe = Number.isFinite(sec) && sec > 0 ? sec : 0;
  const rounded = Math.round(safe * 10) / 10;
  return Math.abs(rounded - Math.round(rounded)) < 0.05 ? String(Math.round(rounded)) : rounded.toFixed(1);
}

function formatShortClock(iso?: string): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function resolveTreeNodeHeadline(node: TreeNode): { title: string; subtitle: string } {
  const ov = (node.style_overlay || {}) as Row;
  const cleanSkill = String(node.skill_name || "").replace(/[（(]副本[^）)]*[）)]/g, "").trim();
  const variant = String(ov.variant || "").trim().toLowerCase();
  const lanMap: Record<string, string> = Object.fromEntries(LANSHU_VARIANTS.map((x) => [x.id, x.label]));
  const pxMap: Record<string, string> = Object.fromEntries(PIXEL_VARIANTS.map((x) => [x.id, x.label]));

  let tplLabel = String(node.template_label || "").trim();
  if (!tplLabel) {
    const eng = inferSelectedEngine(String(node.effective_skill_id || node.skill_id || ""));
    if (eng === "pixel") tplLabel = `像素风 · ${pxMap[variant] || "街机闯关"}`;
    else if (eng === "lanshu") tplLabel = `信息图 · ${lanMap[variant] || "留白"}`;
    else if (eng === "markmap") tplLabel = "思维导图";
    else if (eng === "flat") tplLabel = "平涂矢量";
    else if (eng === "framevideo") tplLabel = ov.packaging_mode === "classic" ? "数字人口播 · 经典" : "数字人口播 · 增强";
    else tplLabel = cleanSkill || (node.modality === "video" ? "短视频模板" : "图文卡片");
  }

  const rawSummary = String(node.change_summary || "").trim();
  const isGenericSummary =
    !rawSummary ||
    rawSummary === "首次生成极轻小样" ||
    rawSummary === "极轻小样" ||
    rawSummary.startsWith("首次生成（");

  if (node.channel_type === "visual_restyle" || node.channel_type === "semantic_refine") {
    return {
      title: rawSummary || (node.channel_type === "visual_restyle" ? "⚡ 0 AI 视觉换肤" : "✨ AI 语义微调"),
      subtitle: tplLabel,
    };
  }

  const voiceRaw = String(ov.voice || "").trim().toLowerCase();
  const voiceTag =
    String(node.voice_label || "").trim() ||
    (node.modality === "video"
      ? voiceRaw === "custom_audio"
        ? "自录配音"
        : voiceRaw.startsWith("chanjing")
          ? "蝉镜音频"
          : inferSelectedEngine(String(node.effective_skill_id || node.skill_id || ""))
            ? "MiniMax"
            : "0 AI 合片"
      : "");
  const aspectTag = String(ov.aspect_ratio || (node.modality === "video" ? "16:9" : "3:4"));
  const subParts = [voiceTag, aspectTag].filter(Boolean);
  const customNote = !isGenericSummary && !rawSummary.startsWith(tplLabel) ? rawSummary : "";
  return {
    title: tplLabel,
    subtitle: customNote || subParts.join(" · "),
  };
}

export default function UnifiedMediaStudioPanel({
  draftId,
  version,
  modality,
  run,
  onAttached,
  onTreeStatsChange,
  onSwitchClassic,
  hideTopCreator = false,
  initialSelectedNodeId = "",
  onRequestCreateForm,
}: {
  draftId: string;
  version: number;
  modality: "video" | "card";
  run: Ctx["run"];
  onAttached: () => void;
  onTreeStatsChange?: (stats: { nodeCount: number; activeCount: number }) => void;
  onSwitchClassic?: () => void;
  hideTopCreator?: boolean;
  initialSelectedNodeId?: string;
  onRequestCreateForm?: () => void;
}) {
  const [loading, setLoading] = useState(true);
  const [treeData, setTreeData] = useState<Row | null>(null);
  const [nodes, setNodes] = useState<TreeNode[]>([]);
  const [selectedNodeId, setSelectedNodeId] = useState(initialSelectedNodeId);
  const [previewTab, setPreviewTab] = useState<string>("demo");

  useEffect(() => {
    if (initialSelectedNodeId) {
      setSelectedNodeId(initialSelectedNodeId);
      setPreviewTab("demo");
    }
  }, [initialSelectedNodeId]);

  useEffect(() => {
    if (loading || !onTreeStatsChange) return;
    const activeCount = nodes.filter((n) => {
      const ds = String(n.demo_status || "").toLowerCase();
      if (["queued", "preparing", "running", "dispatched"].includes(ds)) return true;
      const exps = Array.isArray(n.final_exports) ? n.final_exports : [];
      return exps.some((ex: Row) =>
        ["queued", "preparing", "running", "dispatched"].includes(String(ex?.status || "").toLowerCase()),
      );
    }).length;
    onTreeStatsChange({ nodeCount: nodes.length, activeCount });
  }, [loading, nodes, onTreeStatsChange]);

  const [selectedSkillId, setSelectedSkillId] = useState("");
  const [pickerOpen, setPickerOpen] = useState(false);
  const [initInstruction, setInitInstruction] = useState("");
  const [refineText, setRefineText] = useState("");
  const [customColor, setCustomColor] = useState("#226448");
  // Engine-specific video controls (1-to-1 parity with legacy PixelMediaPanel & SocialCardPanel)
  const [markmapStyle, setMarkmapStyle] = useState<"clean" | "rich">("clean");
  const [markmapBadgeEnabled, setMarkmapBadgeEnabled] = useState<boolean>(true);
  const [markmapBadgeOrg, setMarkmapBadgeOrg] = useState<string>("");
  const [markmapBadgeLicense, setMarkmapBadgeLicense] = useState<string>("");
  const [customOutlineMd, setCustomOutlineMd] = useState<string>("");
  const [engineQuality, setEngineQuality] = useState<"ai" | "refined">("ai");
  const [lanshuVariant, setLanshuVariant] = useState<string>("editorial");
  const [pixelVariant, setPixelVariant] = useState<string>("arcade");

  // Legacy-parity audio / digital human / cover / director controls
  const [mediaConfig, setMediaConfig] = useState<Row | null>(null);
  const [audioProvider, setAudioProvider] = useState<"minimax" | "chanjing" | "custom_audio">("minimax");
  const [voiceChoice, setVoiceChoice] = useState<string>("minimax");
  const [minimaxVoiceId, setMinimaxVoiceId] = useState<string>("");
  const [minimaxVoiceRecordId, setMinimaxVoiceRecordId] = useState<string>("");
  const [reuseAudio, setReuseAudio] = useState<boolean>(false);
  const [customAudioFile, setCustomAudioFile] = useState<File | null>(null);
  const [customSrtFile, setCustomSrtFile] = useState<File | null>(null);
  const [useDraftScript, setUseDraftScript] = useState<boolean>(true);
  const [useTransition, setUseTransition] = useState<boolean>(false);
  const [digitalPerson, setDigitalPerson] = useState<"public" | "self">("public");
  const [transitionGender, setTransitionGender] = useState<"male" | "female">("male");
  const [packagingMode, setPackagingMode] = useState<"enhanced" | "classic">("enhanced");
  const [repkgMode, setRepkgMode] = useState<"enhanced" | "classic">("enhanced");
  const [repkgCallouts, setRepkgCallouts] = useState<boolean>(true);
  const [repkgLoudnorm, setRepkgLoudnorm] = useState<boolean>(true);
  const [repkgContactSheet, setRepkgContactSheet] = useState<boolean>(true);
  const [repkgAccent, setRepkgAccent] = useState<string>("#226448");
  const [coverPortrait, setCoverPortrait] = useState<boolean>(true);
  const [coverLandscape, setCoverLandscape] = useState<boolean>(true);
  const [directorPrompt, setDirectorPrompt] = useState<string>("");
  const [showAdvancedParams, setShowAdvancedParams] = useState<boolean>(false);

  // Legacy-parity social card controls
  const [cardCount, setCardCount] = useState<number>(5);
  const [cardCoverTitle, setCardCoverTitle] = useState<string>("");
  const [cardShortTitle, setCardShortTitle] = useState<string>("");
  const [momentsSingle, setMomentsSingle] = useState<boolean>(false);
  const [targetAspect, setTargetAspect] = useState<string>(modality === "video" ? "16:9" : "3:4");

  useEffect(() => {
    if (modality !== "video") return;
    let active = true;
    api<Row>("/assets/pixel/config")
      .then((cfg) => {
        if (!active || !cfg) return;
        setMediaConfig(cfg);
        const voices = Array.isArray(cfg.minimax_voices) ? cfg.minimax_voices : [];
        const defVoice = voices.find((v: Row) => v.is_default) || voices[0];
        if (defVoice?.voice_id) setMinimaxVoiceId(String(defVoice.voice_id));
        if (defVoice?.id) setMinimaxVoiceRecordId(String(defVoice.id));
        if (cfg.owner_persona?.org) setMarkmapBadgeOrg((prev) => prev || String(cfg.owner_persona.org));
        if (cfg.owner_persona?.license_no) setMarkmapBadgeLicense((prev) => prev || String(cfg.owner_persona.license_no));
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, [modality]);

  // Multi-size export selection
  const [checkedPresets, setCheckedPresets] = useState<string[]>([]);
  const [showCustomSize, setShowCustomSize] = useState(false);
  const [customWidth, setCustomWidth] = useState(modality === "video" ? 1080 : 1080);
  const [customHeight, setCustomHeight] = useState(modality === "video" ? 1920 : 1440);
  const [customFps, setCustomFps] = useState(30);

  // Delivery & inline schedule / pre-publish (default: draft box, opt-in auto-publish)
  const [deliverExportId, setDeliverExportId] = useState("");
  const [publishOpen, setPublishOpen] = useState(false);
  const [scheduleAccounts, setScheduleAccounts] = useState<Row[]>([]);
  const [selectedAccountId, setSelectedAccountId] = useState("");
  const [publishMode, setPublishMode] = useState<"now" | "scheduled">("scheduled");
  const [autoPublishChecked, setAutoPublishChecked] = useState(false);
  const [plannedAt, setPlannedAt] = useState(defaultScheduleDateTime);
  const [quickPrePublishPresetId, setQuickPrePublishPresetId] = useState("");

  // Star as personal template
  const [starOpen, setStarOpen] = useState(false);
  const [starName, setStarName] = useState("");

  // Async states
  const [busyAction, setBusyAction] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [lightbox, setLightbox] = useState<{ src: string; alt: string } | null>(null);
  const [brokenLocalUrls, setBrokenLocalUrls] = useState<Record<string, LocalBrokenInfo>>({});
  const [localTicket, setLocalTicket] = useState("");
  const [localTicketLoading, setLocalTicketLoading] = useState(false);
  const [localTicketError, setLocalTicketError] = useState("");
  const ticketRetryMapRef = useRef<Record<string, number>>({});
  const styleRefInputRef = useRef<HTMLInputElement>(null);
  const videoPlayerRef = useRef<HTMLVideoElement | null>(null);
  const refineTextareaRef = useRef<HTMLTextAreaElement | null>(null);
  const [videoPaused, setVideoPaused] = useState(true);
  const [videoCurrentTime, setVideoCurrentTime] = useState(0);

  const timestampCommentCount = useMemo(() => {
    const matches = refineText.match(/\d+(?:\.\d+)?\s*秒附近修改意见\s*[:：]/g);
    return matches ? matches.length : 0;
  }, [refineText]);

  useEffect(() => {
    setVideoPaused(true);
    setVideoCurrentTime(0);
  }, [selectedNodeId, previewTab]);

  function handleInsertVideoTimestampComment() {
    if (!videoPaused) return;
    const rawSec = videoPlayerRef.current ? videoPlayerRef.current.currentTime : videoCurrentTime;
    const secLabel = formatVideoTimestampSec(rawSec);
    const prefix = `${secLabel}秒附近修改意见: `;
    setRefineText((prev) => {
      const cleaned = prev.replace(/[ \t]+$/, "");
      return cleaned ? `${cleaned}\n${prefix}` : prefix;
    });
    window.requestAnimationFrame(() => {
      const el = refineTextareaRef.current;
      if (!el) return;
      el.focus();
      const pos = el.value.length;
      el.setSelectionRange(pos, pos);
      el.scrollIntoView({ behavior: "smooth", block: "nearest" });
    });
  }

  const hasLocalPathOutputs = useMemo(
    () =>
      nodes.some(
        (n) =>
          (n.demo_outputs || []).some((o: Row) => o.storage_mode === "local_path" && Boolean(o.local_asset_id)) ||
          (n.final_exports || []).some((e: Row) =>
            (e.outputs || []).some((o: Row) => o.storage_mode === "local_path" && Boolean(o.local_asset_id)),
          ),
      ),
    [nodes],
  );

  const preferredTicketNodeId = useMemo(() => {
    if (treeData?.active_agent?.id) return String(treeData.active_agent.id);
    const cur = nodes.find((n) => n.node_id === selectedNodeId) || nodes[nodes.length - 1];
    if (cur?.agent_node_id) return String(cur.agent_node_id);
    const withNode = nodes.find((n) => Boolean(n.agent_node_id));
    return withNode?.agent_node_id ? String(withNode.agent_node_id) : "";
  }, [treeData?.active_agent?.id, nodes, selectedNodeId]);

  const requestLocalTicket = useCallback(
    async (explicitNodeId?: string): Promise<string> => {
      setLocalTicketLoading(true);
      setLocalTicketError("");
      const nid = explicitNodeId !== undefined ? explicitNodeId : preferredTicketNodeId;
      try {
        let res: Row | null = null;
        if (nid) {
          try {
            res = await post("/ops/my-agent/local-ticket", { node_id: nid });
          } catch {
            res = await post("/ops/my-agent/local-ticket", {});
          }
        } else {
          res = await post("/ops/my-agent/local-ticket", {});
        }
        const tk = String(res?.ticket || "").trim();
        if (tk) {
          setLocalTicket(tk);
          setLocalTicketError("");
          setBrokenLocalUrls((prev) => {
            const next: Record<string, LocalBrokenInfo> = {};
            for (const [k, v] of Object.entries(prev)) {
              if (v.kind === "deleted") next[k] = v;
            }
            return next;
          });
          return tk;
        }
        setLocalTicketError("未能获取本机预览凭证");
        return "";
      } catch (err) {
        setLocalTicketError(getError(err));
        return "";
      } finally {
        setLocalTicketLoading(false);
      }
    },
    [preferredTicketNodeId],
  );

  const shouldHoldLocalTicket = Boolean(treeData?.active_agent?.workshop_ready || hasLocalPathOutputs);

  useEffect(() => {
    if (!shouldHoldLocalTicket) return;
    void requestLocalTicket();
    // Refresh before 120s server TTL expires so long previews never hit 403
    const timer = window.setInterval(() => {
      void requestLocalTicket();
    }, 90000);
    return () => window.clearInterval(timer);
  }, [shouldHoldLocalTicket, requestLocalTicket]);

  const handleLocalMediaError = useCallback(
    async (out: Row, fallbackPort: number | undefined, failedSrc: string) => {
      if (out.storage_mode !== "local_path" || !out.local_asset_id) {
        setBrokenLocalUrls((prev) => ({ ...prev, [failedSrc]: { kind: "unknown" } }));
        return;
      }
      const assetId = String(out.local_asset_id);
      const port = Number(out.local_port || fallbackPort || 18899);
      const probeUrl = `http://127.0.0.1:${port}/local/workshop/preview/${encodeURIComponent(assetId)}?probe=1${
        localTicket ? `&ticket=${encodeURIComponent(localTicket)}` : ""
      }`;
      try {
        const resp = await fetch(probeUrl, { cache: "no-store" });
        const data = await resp.json().catch(() => ({}));
        if (resp.status === 403 || data?.reason === "ticket_expired") {
          const retries = ticketRetryMapRef.current[assetId] || 0;
          if (retries < 2) {
            ticketRetryMapRef.current[assetId] = retries + 1;
            const refreshed = await requestLocalTicket();
            if (refreshed) return;
          }
          setBrokenLocalUrls((prev) => ({
            ...prev,
            [failedSrc]: { kind: "ticket", detail: String(data?.detail || "本机预览票据无效或已过期") },
          }));
          return;
        }
        if (resp.status === 404 || data?.reason === "file_deleted") {
          setBrokenLocalUrls((prev) => ({
            ...prev,
            [failedSrc]: { kind: "deleted", detail: String(data?.detail || "本机文件已移动或删除") },
          }));
          return;
        }
        if (resp.ok && data?.exists) {
          // File exists; likely transient load glitch — clear error on next retry
          setBrokenLocalUrls((prev) => ({
            ...prev,
            [failedSrc]: { kind: "unknown", detail: "本机视频加载中断，请点击重试" },
          }));
          return;
        }
        setBrokenLocalUrls((prev) => ({
          ...prev,
          [failedSrc]: { kind: "unknown", detail: String(data?.detail || `HTTP ${resp.status}`) },
        }));
      } catch {
        const agentOnlineOnServer = Boolean(
          treeData?.active_agent?.online || treeData?.active_agent?.workshop_ready,
        );
        const isHttpsPage =
          typeof window !== "undefined" && window.location.protocol === "https:";
        setBrokenLocalUrls((prev) => ({
          ...prev,
          [failedSrc]: agentOnlineOnServer && isHttpsPage
            ? {
                kind: "offline",
                detail: `本机执行端在线，但当前浏览器拦截了本地预览请求（HTTPS 访问 http://127.0.0.1:${port} 被限制）。请在地址栏站点设置中允许「不安全内容 / 本地网络」后刷新重试`,
              }
            : { kind: "offline", detail: `无法连接本机执行端（127.0.0.1:${port}），请确认客户端已启动` },
        }));
      }
    },
    [localTicket, requestLocalTicket, treeData?.active_agent?.online, treeData?.active_agent?.workshop_ready],
  );

  const handleDeleteNode = useCallback(
    async (nodeId: string) => {
      if (!nodeId || busyAction) return;
      setBusyAction("deleting");
      setError("");
      try {
        const res = await api<Row>(`/media-studio/nodes/${encodeURIComponent(nodeId)}`, {
          method: "DELETE",
        });
        const nextList: TreeNode[] = Array.isArray(res?.nodes)
          ? res.nodes
          : nodes.filter((n) => n.node_id !== nodeId);
        setNodes(nextList);
        const preferred =
          [...nextList].reverse().find((n) => n.demo_status === "succeeded") ||
          nextList[nextList.length - 1] ||
          null;
        setSelectedNodeId(preferred ? preferred.node_id : "");
        setNotice("已移除该历史失败记录");
      } catch (err) {
        setError(getError(err));
      } finally {
        setBusyAction("");
      }
    },
    [busyAction, nodes],
  );

  const loadTree = useCallback(
    async (silent = false) => {
      if (!silent) setLoading(true);
      try {
        const res = await api<Row>(
          `/media-studio/drafts/${encodeURIComponent(draftId)}/tree?modality=${modality}&version=${version}`,
          { cache: "no-store" },
        );
        setTreeData(res);
        const list: TreeNode[] = Array.isArray(res.nodes) ? res.nodes : [];
        setNodes(list);
        if (!selectedNodeId && list.length > 0) {
          // Prefer latest active or succeeded node instead of landing on an old historical failure
          const preferred =
            [...list]
              .reverse()
              .find((n) => ["preparing", "queued", "running"].includes(String(n.demo_status || ""))) ||
            [...list].reverse().find((n) => n.demo_status === "succeeded") ||
            list[list.length - 1];
          setSelectedNodeId(preferred.node_id);
        }
        if (res.brand_visual?.primary_color && !silent) {
          setCustomColor(String(res.brand_visual.primary_color));
        }
        if (res.default_preset_id && !silent) {
          setCheckedPresets((prev) => (prev.length > 0 ? prev : [String(res.default_preset_id)]));
        }
      } catch (err) {
        if (!silent) setError(getError(err));
      } finally {
        if (!silent) setLoading(false);
      }
    },
    [draftId, modality, version, selectedNodeId],
  );

  useEffect(() => {
    setSelectedNodeId("");
    setPreviewTab("demo");
    setCheckedPresets([]);
    setNotice("");
    setError("");
    void loadTree(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [draftId, version, modality]);

  const hasActiveAsync = useMemo(
    () =>
      nodes.some(
        (n) =>
          ["preparing", "queued", "running", "paused_preempted"].includes(String(n.demo_status || "")) ||
          (n.final_exports || []).some((e: Row) =>
            ["preparing", "queued", "running", "paused_preempted"].includes(String(e.status || "")),
          ),
      ),
    [nodes],
  );

  useEffect(() => {
    if (!hasActiveAsync) return;
    const timer = window.setInterval(() => {
      void loadTree(true);
    }, 1500);
    return () => window.clearInterval(timer);
  }, [hasActiveAsync, loadTree]);

  const flatTree = useMemo(() => buildTreeOrder(nodes), [nodes]);
  const selectedNode = useMemo(
    () => nodes.find((n) => n.node_id === selectedNodeId) || nodes[nodes.length - 1] || null,
    [nodes, selectedNodeId],
  );

  const allExports: Row[] = useMemo(() => (selectedNode?.final_exports || []) as Row[], [selectedNode]);
  const succeededExports = useMemo(
    () => allExports.filter((e: Row) => e.status === "succeeded"),
    [allExports],
  );
  const configurableExports = useMemo(
    () => allExports.filter((e: Row) => !["failed", "cancelled", "expired"].includes(String(e.status || ""))),
    [allExports],
  );

  useEffect(() => {
    if (selectedNode?.style_overlay?.brand_primary_color) {
      setCustomColor(String(selectedNode.style_overlay.brand_primary_color));
    }
    if (selectedNode && isClassicProjectedNode(selectedNode)) {
      const m = selectedNode.classic_packaging_mode === "classic" ? "classic" : "enhanced";
      setRepkgMode(m);
      const eo = (selectedNode.classic_enhance_options || {}) as Row;
      setRepkgCallouts(eo.keypoint_callouts !== false);
      setRepkgLoudnorm(eo.loudnorm_lufs16 !== false);
      setRepkgContactSheet(eo.contact_sheet_9 !== false);
      setRepkgAccent(String(selectedNode.classic_accent_color || "#226448"));
    }
    if (configurableExports.length > 0) {
      const stillExists = configurableExports.some((e: Row) => e.export_id === deliverExportId);
      if (!stillExists) setDeliverExportId(String(configurableExports[0].export_id));
    } else {
      setDeliverExportId("");
    }
    if (previewTab.startsWith("export:")) {
      const tabExists = allExports.some((e: Row) => `export:${e.export_id}` === previewTab);
      if (!tabExists) setPreviewTab("demo");
    } else if (
      selectedNode &&
      !isClassicProjectedNode(selectedNode) &&
      Boolean(selectedNode.style_overlay?.direct_transition_final) &&
      (selectedNode.demo_outputs || []).length === 0 &&
      allExports.length > 0
    ) {
      setPreviewTab(`export:${allExports[0].export_id}`);
    }
  }, [selectedNode, allExports, configurableExports, deliverExportId, previewTab]);

  useEffect(() => {
    if (!publishOpen) return;
    api<Row[]>("/ops/schedule-accounts")
      .then((rows) => setScheduleAccounts(Array.isArray(rows) ? rows : []))
      .catch(() => setScheduleAccounts([]));
  }, [publishOpen]);

  const activeDeliverExport = useMemo(
    () => configurableExports.find((e: Row) => e.export_id === deliverExportId) || configurableExports[0] || null,
    [configurableExports, deliverExportId],
  );

  const lockedPlatform = String(
    activeDeliverExport?.platform || treeData?.draft?.recommended_platform || (modality === "video" ? "抖音" : "小红书"),
  );

  const filteredAccounts = useMemo(
    () => scheduleAccounts.filter((a) => String(a.platform || "") === lockedPlatform),
    [scheduleAccounts, lockedPlatform],
  );

  useEffect(() => {
    if (filteredAccounts.length > 0 && !filteredAccounts.some((a) => String(a.id) === selectedAccountId)) {
      setSelectedAccountId(String(filteredAccounts[0].id));
    } else if (filteredAccounts.length === 0) {
      setSelectedAccountId("");
    }
  }, [filteredAccounts, selectedAccountId]);

  const templates: Row[] = Array.isArray(treeData?.templates) ? treeData.templates : [];
  const presets: Row[] = Array.isArray(treeData?.presets) ? treeData.presets : [];
  const colorPresets: Row[] = Array.isArray(treeData?.color_presets) ? treeData.color_presets : [];
  const layoutArchetypes: Row[] = Array.isArray(treeData?.layout_archetypes) ? treeData.layout_archetypes : [];
  const activeAgent: Row | null = treeData?.active_agent || null;
  const selectedTemplate = templates.find((t) => String(t.id) === selectedSkillId) || templates[0] || null;

  async function handleCreateRoot() {
    if (busyAction) return;
    setBusyAction("create_root");
    setError("");
    setNotice("");
    try {
      const engineKind = modality === "video" ? inferSelectedEngine(selectedSkillId) : "";
      const { variant: tplVariant } = splitTemplateId(selectedSkillId);
      const engineOverlay: Record<string, unknown> = {};

      if (modality === "video" && engineKind) {
        const isFramevideo = engineKind === "framevideo";
        if (isFramevideo && audioProvider === "custom_audio") {
          throw new Error("数字人口播暂不支持自录配音，请改选 MiniMax 音频或禅镜音频");
        }
        if (
          !isFramevideo &&
          audioProvider === "chanjing" &&
          voiceChoice === "chanjing" &&
          Number(mediaConfig?.chanjing_audio_voice_source || 0) === 1
        ) {
          throw new Error("蝉镜主站个人音色（source=1）仅支持数字人口播，动画方案请改选公共音色或 OpenAPI 定制音色");
        }

        // Upload custom audio + optional SRT first if custom_audio is selected
        if (audioProvider === "custom_audio") {
          if (!customAudioFile) {
            throw new Error("请先选择要上传的自录配音文件（MP3 / WAV / M4A）");
          }
          const fd = new FormData();
          fd.append("audio", customAudioFile);
          if (customSrtFile) fd.append("srt", customSrtFile);
          const upRes = await api<Row>("/media-studio/custom-audio", { method: "POST", body: fd });
          engineOverlay.voice = "custom_audio";
          engineOverlay.audio_asset_id = upRes.audio_asset_id;
          if (upRes.srt_asset_id) engineOverlay.custom_srt_asset_id = upRes.srt_asset_id;
          engineOverlay.use_draft_script = useDraftScript;
        } else if (audioProvider === "chanjing") {
          engineOverlay.voice = voiceChoice.startsWith("chanjing") ? voiceChoice : "chanjing_female";
          if (engineOverlay.voice === "chanjing" && mediaConfig?.chanjing_audio_voice_id) {
            engineOverlay.chanjing_voice_id = String(mediaConfig.chanjing_audio_voice_id);
            engineOverlay.chanjing_voice_source = Number(mediaConfig.chanjing_audio_voice_source || 0);
          }
        } else {
          engineOverlay.voice = voiceChoice === "male" || voiceChoice === "female" ? voiceChoice : "minimax";
          if (engineOverlay.voice === "minimax") {
            if (minimaxVoiceId) engineOverlay.minimax_voice_id = minimaxVoiceId;
            if (minimaxVoiceRecordId) engineOverlay.minimax_voice_record_id = minimaxVoiceRecordId;
          }
        }

        if (reuseAudio && nodes.length > 0 && !isFramevideo && !useTransition) {
          engineOverlay.reuse_audio = true;
        }
        if (isFramevideo || useTransition) {
          const coverRatios: string[] = [];
          if (coverPortrait) coverRatios.push("portrait");
          if (coverLandscape) coverRatios.push("landscape");
          engineOverlay.cover_ratios = coverRatios;
        }
        const effPrompt = (directorPrompt.trim() || initInstruction.trim()).slice(0, 500);
        if (effPrompt) engineOverlay.prompt = effPrompt;

        if (engineKind === "markmap") {
          engineOverlay.markmap_style = markmapStyle;
          engineOverlay.markmap_badge_enabled = markmapBadgeEnabled;
          if (markmapBadgeOrg.trim()) engineOverlay.markmap_badge_org = markmapBadgeOrg.trim();
          if (markmapBadgeLicense.trim()) engineOverlay.markmap_badge_license = markmapBadgeLicense.trim();
          if (customOutlineMd.trim()) engineOverlay.custom_outline_md = customOutlineMd.trim();
        } else if (engineKind === "flat") {
          engineOverlay.quality = engineQuality;
        } else if (engineKind === "lanshu") {
          engineOverlay.variant = tplVariant || lanshuVariant;
          engineOverlay.quality = engineQuality;
        } else if (engineKind === "pixel") {
          engineOverlay.variant = tplVariant || pixelVariant;
          engineOverlay.aspect_ratio = "16:9";
        } else if (engineKind === "framevideo") {
          engineOverlay.variant = "presenter";
          engineOverlay.digital_person = digitalPerson;
          engineOverlay.transition_gender = transitionGender;
          engineOverlay.packaging_mode = packagingMode;
        }

        if (!isFramevideo && useTransition) {
          engineOverlay.transition_person = digitalPerson;
          engineOverlay.transition_gender = transitionGender;
        }
        engineOverlay.aspect_ratio = "16:9";
      } else if (modality === "video") {
        engineOverlay.aspect_ratio = targetAspect === "16:9" ? "16:9" : "9:16";
      } else if (modality === "card") {
        engineOverlay.card_count = cardCount;
        engineOverlay.aspect_ratio = targetAspect;
        if (targetAspect === "1:1") engineOverlay.deck_format = "square_1x1";
        else if (targetAspect === "2.35:1") engineOverlay.deck_format = "wechat_cover_pair";
        else engineOverlay.deck_format = "xhs_3x4";
        if (cardCoverTitle.trim()) engineOverlay.cover_title = cardCoverTitle.trim();
        if (cardShortTitle.trim()) engineOverlay.short_title = cardShortTitle.trim();
        if (tplVariant === "moments_card") engineOverlay.moments_single = momentsSingle;
      }

      const res = await post(`/media-studio/drafts/${encodeURIComponent(draftId)}/nodes`, {
        modality,
        draft_version: version,
        skill_id: selectedSkillId || undefined,
        style_overlay: engineOverlay,
        custom_instructions: (initInstruction.trim() || directorPrompt.trim()),
      });
      if (Array.isArray(res?.nodes)) setNodes(res.nodes);
      if (res?.node?.node_id) {
        setSelectedNodeId(String(res.node.node_id));
        setPreviewTab("demo");
      }
      setInitInstruction("");
      setNotice(
        res?.node?.source_origin === "classic"
          ? `已提交经典数字人 / 转场渲染任务（${res.node.version_label}），正在队列中执行，完成后将在版本树自动展示…`
          : res?.node?.demo_status === "preparing"
            ? `已提交云端异步准备分镜与配音（${res.node.version_label}），准备完毕后自动派发渲染…`
            : res?.node?.execution_mode === "local_agent"
              ? `已派发本机节点【${res.node.agent_node_name || "本机端"}】极速生成小样 ${res.node.version_label}…`
              : `已生成极轻小样 ${res?.node?.version_label || "v0"}（耗时 ${res?.node?.demo_elapsed_ms || 0}ms），可 0 AI 秒换肤或导出高清正片。`,
      );
    } catch (err) {
      setError(getError(err));
    } finally {
      setBusyAction("");
    }
  }

  async function handleZeroAiRestyle(patch: Record<string, unknown>, label?: string) {
    if (!selectedNode || busyAction) return;
    setBusyAction("restyle");
    setError("");
    setNotice("");
    try {
      const res = await post(`/media-studio/nodes/${encodeURIComponent(selectedNode.node_id)}/restyle`, {
        ...patch,
        change_summary: label,
      });
      if (Array.isArray(res?.nodes)) setNodes(res.nodes);
      if (res?.node?.node_id) {
        setSelectedNodeId(String(res.node.node_id));
        setPreviewTab("demo");
      }
      setNotice(`⚡ 0 AI 热重渲完成 → 新分支 ${res?.node?.version_label}（0 Token · 0 配音重跑）`);
    } catch (err) {
      setError(getError(err));
    } finally {
      setBusyAction("");
    }
  }

  async function handleStyleRefUpload(e: ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file || !selectedNode || busyAction) return;
    setBusyAction("style_ref");
    setError("");
    try {
      const fd = new FormData();
      fd.append("file", file);
      const prof = await api<Row>("/media-studio/style-reference", { method: "POST", body: fd });
      await handleZeroAiRestyle(
        {
          style_reference_id: prof.id,
          brand_primary_color: prof.primary_color,
          brand_surface_mode: prof.tone_mode,
        },
        `参考图吸色 ${prof.primary_color || ""}`,
      );
    } catch (err) {
      setError(getError(err));
    } finally {
      setBusyAction("");
    }
  }

  async function handleRefine() {
    if (!selectedNode || !refineText.trim() || busyAction) return;
    setBusyAction("refine");
    setError("");
    setNotice("");
    try {
      const res = await post(`/media-studio/nodes/${encodeURIComponent(selectedNode.node_id)}/refine`, {
        feedback_text: refineText.trim(),
      });
      if (Array.isArray(res?.nodes)) setNodes(res.nodes);
      if (res?.node?.node_id) {
        setSelectedNodeId(String(res.node.node_id));
        setPreviewTab("demo");
      }
      setRefineText("");
      setNotice(
        res?.node?.demo_status === "preparing"
          ? `已提交云端异步准备新分支 ${res.node.version_label}，准备完毕后自动派发渲染…`
          : res?.node?.ai_invoked
            ? `✨ 已按语义意见生成新分支 ${res.node.version_label}`
            : `⚡ 识别为纯视觉偏好，已自动走 0 AI 通道生成 ${res?.node?.version_label}（0 Token）`,
      );
    } catch (err) {
      setError(getError(err));
    } finally {
      setBusyAction("");
    }
  }

  async function handleExportFinals() {
    if (!selectedNode || busyAction) return;
    const donePresetIds = new Set(succeededExports.map((e: Row) => String(e.preset_id)));
    const pendingPresets = checkedPresets.filter((pid) => !donePresetIds.has(pid));
    if (pendingPresets.length === 0 && !showCustomSize) {
      setError("请勾选至少 1 个尚未生成的高清规格，或开启自定义尺寸");
      return;
    }
    setBusyAction("export");
    setError("");
    setNotice("");
    try {
      const res = await post(`/media-studio/nodes/${encodeURIComponent(selectedNode.node_id)}/export-finals`, {
        preset_ids: pendingPresets,
        custom_spec: showCustomSize
          ? {
              width: Number(customWidth) || 1080,
              height: Number(customHeight) || (modality === "video" ? 1920 : 1440),
              fps: modality === "video" ? Number(customFps) || 30 : undefined,
            }
          : undefined,
      });
      if (Array.isArray(res?.nodes)) setNodes(res.nodes);
      const firstCreated = (res?.exports || [])[0];
      if (firstCreated) {
        setPreviewTab(`export:${firstCreated.export_id}`);
        setDeliverExportId(String(firstCreated.export_id));
      }
      setNotice(`⚡ 0 AI 正式成品导出已提交（共 ${(res?.exports || []).length} 项，可在结果区查看任务进度并提前配置发布）`);
    } catch (err) {
      setError(getError(err));
    } finally {
      setBusyAction("");
    }
  }

  async function handleCancelDemo(targetNode: TreeNode | null = selectedNode) {
    if (!targetNode || busyAction) return;
    if (!window.confirm(`确定取消任务「${targetNode.version_label}」吗？取消后可随时按原参数重新发起。`)) return;
    setBusyAction("cancel_demo");
    setError("");
    setNotice("");
    try {
      const res = await post(`/media-studio/nodes/${encodeURIComponent(targetNode.node_id)}/cancel-demo`, {});
      if (Array.isArray(res?.nodes)) setNodes(res.nodes);
      setNotice(`⏹ 已取消任务 ${targetNode.version_label}（如已派发本机执行端已同步下发终止信号）`);
    } catch (err) {
      setError(getError(err));
    } finally {
      setBusyAction("");
    }
  }

  async function handleRetryDemo(
    targetOrIgnore: TreeNode | boolean | null = false,
    opts?: { ignoreCache?: boolean; forceCloud?: boolean; forceNew?: boolean; forceCancelRunning?: boolean },
  ) {
    const targetNode =
      targetOrIgnore && typeof targetOrIgnore === "object" ? (targetOrIgnore as TreeNode) : selectedNode;
    if (!targetNode || busyAction) return;
    const ignoreCache = typeof targetOrIgnore === "boolean" ? targetOrIgnore : Boolean(opts?.ignoreCache);
    const forceCloud = Boolean(opts?.forceCloud);
    const forceNew = Boolean(opts?.forceNew);
    const forceCancelRunning = Boolean(opts?.forceCancelRunning);
    if (
      forceCancelRunning &&
      !window.confirm(`确定强制终止当前任务「${targetNode.version_label}」并按原参数立即重跑吗？`)
    ) {
      return;
    }
    const isClassic = isClassicProjectedNode(targetNode);
    setBusyAction("retry_demo");
    setError("");
    setNotice("");
    try {
      const res = await post(`/media-studio/nodes/${encodeURIComponent(targetNode.node_id)}/retry-demo`, {
        ignore_cache: ignoreCache,
        force_cloud: forceCloud,
        force_new: forceNew || forceCancelRunning,
        force_cancel_running: forceCancelRunning,
      });
      if (Array.isArray(res?.nodes)) setNodes(res.nodes);
      if (res?.node?.node_id) {
        setSelectedNodeId(String(res.node.node_id));
        setPreviewTab("demo");
      }
      if (forceCancelRunning) {
        setNotice(`🔄 已强制终止并按原参数重新发起 ${targetNode.version_label}`);
      } else if (isClassic) {
        setNotice(
          targetNode.classic_recoverable && !forceNew && !forceCloud
            ? "⚡ 已发起数字人视频恢复（0 蝉豆复用已生成底片）"
            : forceCloud
              ? "☁️ 已按原参数改用云端重新提交经典视频任务"
              : "🔄 已按原参数重新提交经典视频任务",
        );
      } else {
        setNotice(
          forceNew || !targetNode.demo_job_id
            ? "🔄 已按原参数重新发起小样生成"
            : ignoreCache
              ? "已发起小样强制从头重做"
              : "⚡ 已发起小样断点续跑（复用已完成阶段）",
        );
      }
    } catch (err) {
      setError(getError(err));
    } finally {
      setBusyAction("");
    }
  }

  async function handleAttachClassicNode(node: TreeNode) {
    if (!node || busyAction) return;
    setBusyAction("deliver");
    setError("");
    setNotice("");
    try {
      await run(async () => {
        const res = await post(`/media-studio/nodes/${encodeURIComponent(node.node_id)}/attach-classic`, {
          covers: Array.isArray(node.classic_cover_ratios) ? node.classic_cover_ratios : undefined,
        });
        if (Array.isArray(res?.nodes)) setNodes(res.nodes);
        onAttached();
      }, "已选用该经典成片并关联到待发布任务");
      setNotice("✓ 已选用该经典成片并关联到待发布任务，可直接点击顶部「发送到发布任务」");
    } catch (err) {
      setError(getError(err));
    } finally {
      setBusyAction("");
    }
  }

  async function handleDeriveFromClassic(node: TreeNode) {
    if (!node || busyAction) return;
    setBusyAction("refine");
    setError("");
    setNotice("");
    try {
      const res = await post(`/media-studio/nodes/${encodeURIComponent(node.node_id)}/derive-from-classic`, {
        feedback_text: refineText.trim(),
      });
      if (Array.isArray(res?.nodes)) setNodes(res.nodes);
      if (res?.node?.node_id) {
        setSelectedNodeId(String(res.node.node_id));
        setPreviewTab("demo");
      }
      setRefineText("");
      setNotice(`✨ 已基于经典版本 ${node.version_label} 在版本树创建新分支，支持后续换肤与多端正片导出`);
    } catch (err) {
      setError(getError(err));
    } finally {
      setBusyAction("");
    }
  }

  async function handleCancelExport(nodeId: string, exportId: string) {
    if (!nodeId || !exportId || busyAction) return;
    if (!window.confirm("确定取消当前正片导出任务吗？已留存的数字人原片仍会保留，后续可 0 蝉镜费用重试。")) return;
    setBusyAction("cancel_export");
    setError("");
    setNotice("");
    try {
      const res = await post(
        `/media-studio/nodes/${encodeURIComponent(nodeId)}/exports/${encodeURIComponent(exportId)}/cancel`,
        {},
      );
      if (Array.isArray(res?.nodes)) setNodes(res.nodes);
      setNotice("⏹ 已取消该正式成品导出任务");
    } catch (err) {
      setError(getError(err));
    } finally {
      setBusyAction("");
    }
  }

  async function handleRetryExport(exportId: string, ignoreCache = false, forceCancelRunning = false) {
    if (!selectedNode || busyAction) return;
    if (forceCancelRunning && !window.confirm("确定强制终止当前正片导出并立即重新发起吗？")) return;
    setBusyAction("retry_export");
    setError("");
    setNotice("");
    try {
      const res = await post(
        `/media-studio/nodes/${encodeURIComponent(selectedNode.node_id)}/exports/${encodeURIComponent(exportId)}/retry`,
        { ignore_cache: ignoreCache, force_cancel_running: forceCancelRunning },
      );
      if (Array.isArray(res?.nodes)) setNodes(res.nodes);
      const restored = Number(res?.restored_publishes || 0);
      setNotice(
        forceCancelRunning
          ? "🔄 已强制终止并重新发起正式成品导出"
          : restored > 0
            ? `⚡ 已发起正片断点续跑，并自动恢复 ${restored} 项预配发布等待状态`
            : ignoreCache
              ? "已发起正式成品强制重做"
              : "⚡ 已发起正式成品断点续跑（复用母版与已完成分片）",
      );
    } catch (err) {
      setError(getError(err));
    } finally {
      setBusyAction("");
    }
  }

  async function handlePrePublish(targetExport?: Row | null, shortcutPresetId?: string) {
    if (!selectedNode || busyAction) return;
    const exp = targetExport || activeDeliverExport;
    const isShortcut = !exp && Boolean(shortcutPresetId);
    if (!exp && !isShortcut) return;
    const effPlatform = String(
      exp?.platform ||
        (presets.find((pr) => String(pr.id) === shortcutPresetId)?.platform_label) ||
        lockedPlatform,
    );
    if (!selectedAccountId && effPlatform !== "朋友圈") {
      setError(`当前尚未绑定「${effPlatform}」渠道账号，请先在「运营账号」授权`);
      return;
    }
    const effMode = effPlatform === "公众号" ? "draft" : autoPublishChecked ? "publish" : "draft";
    const effPlanned = publishMode === "now" ? null : new Date(plannedAt).toISOString();
    setBusyAction("deliver_schedule");
    setError("");
    setNotice("");
    try {
      await run(async () => {
        if (isShortcut && shortcutPresetId) {
          const res = await post(`/media-studio/nodes/${encodeURIComponent(selectedNode.node_id)}/export-and-prepublish`, {
            preset_id: shortcutPresetId,
            platform: effPlatform,
            account_id: selectedAccountId || null,
            planned_at: effPlanned,
            mode: effMode,
          });
          if (Array.isArray(res?.nodes)) setNodes(res.nodes);
          if (res?.export?.export_id) {
            setPreviewTab(`export:${res.export.export_id}`);
            setDeliverExportId(String(res.export.export_id));
          }
        } else if (exp) {
          const res = await post(
            `/media-studio/nodes/${encodeURIComponent(selectedNode.node_id)}/exports/${encodeURIComponent(String(exp.export_id))}/pre-publish`,
            {
              platform: effPlatform,
              account_id: selectedAccountId || null,
              planned_at: effPlanned,
              mode: effMode,
            },
          );
          if (Array.isArray(res?.nodes)) setNodes(res.nodes);
        }
        await loadTree(true);
        onAttached();
      }, effMode === "draft" ? `已预配「${effPlatform}」草稿箱发布计划` : `已预配「${effPlatform}」自动发布计划`);
      setPublishOpen(false);
      setNotice(
        effMode === "draft"
          ? `✅ 已绑定正式成品并配置「${effPlatform}」发布计划（默认推送草稿箱，成片质检通过后自动执行）`
          : `✅ 已绑定正式成品并配置「${effPlatform}」自动发布计划（成片质检通过后按计划自动发布）`,
      );
    } catch (err) {
      setError(getError(err));
    } finally {
      setBusyAction("");
    }
  }

  async function handleCancelPrePublish(exportId: string, targetId: string) {
    if (!selectedNode || busyAction) return;
    setBusyAction("cancel_prepub");
    setError("");
    try {
      const res = await del(
        `/media-studio/nodes/${encodeURIComponent(selectedNode.node_id)}/exports/${encodeURIComponent(exportId)}/pre-publish/${encodeURIComponent(targetId)}`,
      );
      if (Array.isArray(res?.nodes)) setNodes(res.nodes);
      setNotice("已取消该预配置发布计划");
    } catch (err) {
      setError(getError(err));
    } finally {
      setBusyAction("");
    }
  }

  async function handleDeliver(alsoSchedule: boolean) {
    if (!selectedNode || !activeDeliverExport || busyAction) return;
    if (alsoSchedule) {
      // Unified publish engine: handles BOTH in-progress (WAITING_MEDIA) and succeeded exports cleanly
      await handlePrePublish(activeDeliverExport);
      return;
    }
    if (activeDeliverExport.status !== "succeeded") {
      setError("仅已完成渲染的正式成品可直接关联资产，渲染中任务请使用「预配置发布」");
      return;
    }
    setBusyAction("deliver");
    setError("");
    setNotice("");
    try {
      await run(async () => {
        await post(
          `/media-studio/nodes/${encodeURIComponent(selectedNode.node_id)}/exports/${encodeURIComponent(String(activeDeliverExport.export_id))}/deliver`,
          {},
        );
        await loadTree(true);
        onAttached();
      }, "已将高清正片关联到当前待发布任务");
      setNotice(`✅ 已将 ${activeDeliverExport.preset_label} 关联到当前待发布任务。`);
    } catch (err) {
      setError(getError(err));
    } finally {
      setBusyAction("");
    }
  }

  async function handleRepackagePresenter(targetNode: TreeNode) {
    if (!targetNode || busyAction) return;
    setBusyAction("repackage");
    setError("");
    setNotice("");
    try {
      const res = await post(`/media-studio/nodes/${encodeURIComponent(targetNode.node_id)}/repackage-presenter`, {
        packaging_mode: repkgMode,
        enable_keypoint_callouts: repkgMode === "enhanced" && repkgCallouts,
        enable_loudnorm_lufs16: repkgMode === "enhanced" && repkgLoudnorm,
        enable_contact_sheet_9: repkgMode === "enhanced" && repkgContactSheet,
        accent_color: repkgAccent,
      });
      if (Array.isArray(res?.nodes)) setNodes(res.nodes);
      setPreviewTab("demo");
      setNotice("✅ 已复用留存的数字人原片完成本机重新包装（0 蝉镜费用）");
    } catch (err) {
      setError(getError(err));
    } finally {
      setBusyAction("");
    }
  }

  async function handleSaveTemplate() {
    if (!selectedNode || !starName.trim() || busyAction) return;
    setBusyAction("star");
    setError("");
    try {
      await post(`/media-studio/nodes/${encodeURIComponent(selectedNode.node_id)}/save-template`, {
        name: starName.trim(),
        pin_demo: true,
      });
      setStarOpen(false);
      setStarName("");
      await loadTree(true);
      setNotice("⭐ 已收藏为个人常用模板，可在「个人配置 → 品牌视觉与常用模板」与模板选择器中复用。");
    } catch (err) {
      setError(getError(err));
    } finally {
      setBusyAction("");
    }
  }

  // Active preview object (Demo OR ANY formal export — succeeded, in-progress, paused, or failed)
  const activePreviewExport = previewTab.startsWith("export:")
    ? allExports.find((e: Row) => `export:${e.export_id}` === previewTab) || null
    : null;
  const activeOutputs: Row[] = activePreviewExport
    ? activePreviewExport.outputs || []
    : selectedNode?.demo_outputs || [];

  const donePresetMap = useMemo(() => {
    const m = new Map<string, Row>();
    for (const e of succeededExports) m.set(String(e.preset_id), e);
    return m;
  }, [succeededExports]);

  const pendingExportCount =
    checkedPresets.filter((pid) => !donePresetMap.has(pid)).length + (showCustomSize ? 1 : 0);

  if (loading && !treeData) {
    return (
      <div className="ums-init-box" style={{ textAlign: "center", padding: 24 }}>
        <Loader2 size={18} className="spin" style={{ margin: "0 auto" }} />
        <span className="muted" style={{ fontSize: 12 }}>正在加载统一媒体制作工作台与个人品牌视觉…</span>
      </div>
    );
  }

  const curColor = String(selectedNode?.style_overlay?.brand_primary_color || customColor || "#226448");
  const curSurface = String(selectedNode?.style_overlay?.brand_surface_mode || treeData?.brand_visual?.surface_mode || "light");
  const curLayout = String(selectedNode?.style_overlay?.layout_archetype || treeData?.brand_visual?.layout_archetype || "editorial_framed");
  const curFontScale = Number(selectedNode?.style_overlay?.font_scale || 1.0);
  const curSafeArea = String(selectedNode?.style_overlay?.safe_area || "none");
  const selectedIsClassic = isClassicProjectedNode(selectedNode);
  const supportsBrandRestyle = !selectedIsClassic && !isTimelineVideoNode(selectedNode);

  return (
    <div className="ums-root">
      {/* Top Bar */}
      <div className="ums-topbar">
        <div className="ums-topbar-left">
          {!hideTopCreator && (
            <button type="button" className="secondary" onClick={() => setPickerOpen(true)}>
              <LayoutGrid size={14} />
              模板：{selectedTemplate?.name ? String(selectedTemplate.name).replace(/[（(]副本[^）)]*[）)]/g, "") : modality === "video" ? "标准短视频模板" : "标准图文卡片模板"}
              <span className="muted" style={{ fontSize: 11 }}>（共 {templates.length} 款）</span>
            </button>
          )}
          <span className={`ums-pill ${activeAgent?.workshop_ready ? "is-local" : "is-fallback"}`}>
            <Zap size={12} />
            {activeAgent?.workshop_ready
              ? `本机极速算力 · ${activeAgent.name}`
              : "本机端离线 · 请先启动本机执行端"}
          </span>
        </div>
        <div className="ums-topbar-right">
          {treeData?.brand_visual?.enabled && (
            <span className="ums-pill" title="已自动继承个人配置默认品牌主色">
              <span className="ums-brand-dot" style={{ background: String(treeData.brand_visual.primary_color) }} />
              默认品牌色 {treeData.brand_visual.primary_color}
            </span>
          )}
          {hideTopCreator && onRequestCreateForm ? (
            <button type="button" className="primary" disabled={Boolean(busyAction)} onClick={onRequestCreateForm}>
              <Sparkles size={13} /> + 新建版本 / 换模板
            </button>
          ) : (
            nodes.length > 0 && (
              <button type="button" className="secondary" disabled={Boolean(busyAction)} onClick={handleCreateRoot}>
                <Sparkles size={13} /> 新建根小样
              </button>
            )
          )}
        </div>
      </div>

      {/* Legacy-Parity Parameter Panel (hidden when hosted inside unified PixelMediaPanel form flow) */}
      {!hideTopCreator && (() => {
        const engineKind = modality === "video" ? inferSelectedEngine(selectedSkillId) : "";
        const { variant: tplVariant } = splitTemplateId(selectedSkillId);
        const isFramevideo = engineKind === "framevideo";
        const needsAudio = modality === "video" && Boolean(engineKind);
        const minimaxVoices: Row[] = Array.isArray(mediaConfig?.minimax_voices) ? mediaConfig.minimax_voices : [];
        const cjHasPersonal = Boolean(mediaConfig?.chanjing_audio_voice_id);
        const cjIsMainSite = Number(mediaConfig?.chanjing_audio_voice_source || 0) === 1;
        const hasPersonalAvatar = Boolean(mediaConfig?.personal_avatar);

        if (modality === "video" && !engineKind) {
          return (
            <div
              style={{
                display: "flex",
                alignItems: "center",
                gap: 12,
                flexWrap: "wrap",
                padding: "8px 14px",
                borderRadius: 10,
                background: "#f8fafc",
                border: "1px solid #e2e8f0",
                fontSize: 12,
              }}
            >
              <label style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                <span className="muted" style={{ fontWeight: 600 }}>目标画幅 / 渠道</span>
                <select
                  value={targetAspect === "16:9" ? "16:9" : "9:16"}
                  onChange={(e) => setTargetAspect(e.target.value)}
                  style={{ fontSize: 12, padding: "2px 8px" }}
                >
                  <option value="9:16">9:16 竖屏（抖音 / 视频号 / 小红书）</option>
                  <option value="16:9">16:9 横屏（视频号横版 / B站 / 知识讲解）</option>
                </select>
              </label>
              <span className="muted">小样将按选定画幅排版，定稿后导出正片仍支持 0 AI 多端复用。</span>
            </div>
          );
        }

        return (
          <div
            style={{
              display: "grid",
              gap: 10,
              padding: "10px 14px",
              borderRadius: 10,
              background: "#f8fafc",
              border: "1px solid #e2e8f0",
              fontSize: 12,
            }}
          >
            {/* Row 1: Engine style / quality / packaging / card layout */}
            <div style={{ display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
              {engineKind === "pixel" && <span className="badge">画幅 16:9</span>}
              {engineKind === "lanshu" && (
                <>
                  <label style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                    <span className="muted">导演编排模式</span>
                    <select
                      value={engineQuality}
                      onChange={(e) => setEngineQuality(e.target.value === "refined" ? "refined" : "ai")}
                      style={{ fontSize: 12, padding: "2px 8px" }}
                    >
                      <option value="ai">标准信息图分镜（快速）</option>
                      <option value="refined">精修专属动效（高推理）</option>
                    </select>
                  </label>
                  <span className="badge">画幅 16:9</span>
                </>
              )}
              {engineKind === "flat" && (
                <>
                  <label style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                    <span className="muted">导演编排模式</span>
                    <select
                      value={engineQuality}
                      onChange={(e) => setEngineQuality(e.target.value === "refined" ? "refined" : "ai")}
                      style={{ fontSize: 12, padding: "2px 8px" }}
                    >
                      <option value="ai">标准 AI 分镜（快速）</option>
                      <option value="refined">深度定制画布（Canvas 2D 精修）</option>
                    </select>
                  </label>
                  <span className="badge">画幅 16:9</span>
                </>
              )}
              {engineKind === "markmap" && (
                <>
                  <label style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                    <span className="muted">导图风格</span>
                    <select
                      value={markmapStyle}
                      onChange={(e) => setMarkmapStyle(e.target.value === "rich" ? "rich" : "clean")}
                      style={{ fontSize: 12, padding: "2px 8px" }}
                    >
                      <option value="clean">极简讲课白板（推荐）</option>
                      <option value="rich">丰富手绘标注</option>
                    </select>
                  </label>
                  <label style={{ display: "inline-flex", alignItems: "center", gap: 6, cursor: "pointer" }}>
                    <input
                      type="checkbox"
                      checked={markmapBadgeEnabled}
                      onChange={(e) => setMarkmapBadgeEnabled(e.target.checked)}
                    />
                    <span>左下角三行专业名牌</span>
                  </label>
                  {markmapBadgeEnabled && (
                    <>
                      <input
                        type="text"
                        value={markmapBadgeOrg}
                        onChange={(e) => setMarkmapBadgeOrg(e.target.value)}
                        placeholder="所属机构（选填）"
                        style={{ fontSize: 12, padding: "2px 8px", width: 130 }}
                      />
                      <input
                        type="text"
                        value={markmapBadgeLicense}
                        onChange={(e) => setMarkmapBadgeLicense(e.target.value)}
                        placeholder="执业证号（选填）"
                        style={{ fontSize: 12, padding: "2px 8px", width: 130 }}
                      />
                    </>
                  )}
                </>
              )}
              {isFramevideo && (
                <>
                  <label style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                    <span className="muted">数字人包装模式</span>
                    <select
                      value={packagingMode}
                      onChange={(e) => setPackagingMode(e.target.value === "classic" ? "classic" : "enhanced")}
                      style={{ fontSize: 12, padding: "2px 8px" }}
                    >
                      <option value="enhanced">✨ 增强包装模式（厚客户端二次精修 · 额外 0 蝉豆）</option>
                      <option value="classic">🎬 经典模式（原版兼容）</option>
                    </select>
                  </label>
                  <label style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                    <span className="muted">数字人形象</span>
                    <select
                      value={digitalPerson}
                      onChange={(e) => setDigitalPerson(e.target.value === "self" ? "self" : "public")}
                      style={{ fontSize: 12, padding: "2px 8px" }}
                    >
                      <option value="public">公共数字人</option>
                      <option value="self" disabled={!hasPersonalAvatar}>
                        {hasPersonalAvatar ? `本人数字人 · ${mediaConfig?.personal_avatar?.name || "已绑定"}` : "本人数字人（需先在个人配置绑定）"}
                      </option>
                    </select>
                  </label>
                  {digitalPerson === "public" && (
                    <select
                      value={transitionGender}
                      onChange={(e) => setTransitionGender(e.target.value === "female" ? "female" : "male")}
                      style={{ fontSize: 12, padding: "2px 8px" }}
                    >
                      <option value="male">公共男形象</option>
                      <option value="female">公共女形象</option>
                    </select>
                  )}
                </>
              )}

              {modality === "card" && (
                <>
                  <label style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                    <span className="muted">目标画幅</span>
                    <select
                      value={targetAspect}
                      onChange={(e) => setTargetAspect(e.target.value)}
                      style={{ fontSize: 12, padding: "2px 8px" }}
                    >
                      <option value="3:4">3:4 竖图（小红书推荐）</option>
                      <option value="1:1">1:1 方图（朋友圈推荐）</option>
                      <option value="2.35:1">2.35:1 横图（公众号主封面）</option>
                    </select>
                  </label>
                  <label style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                    <span className="muted">组图张数</span>
                    <select
                      value={cardCount}
                      disabled={tplVariant === "moments_card" && momentsSingle}
                      onChange={(e) => setCardCount(Number(e.target.value) || 5)}
                      style={{ fontSize: 12, padding: "2px 8px" }}
                    >
                      {[2, 3, 4, 5, 6, 8].map((n) => (
                        <option key={n} value={n}>{n} 张</option>
                      ))}
                    </select>
                  </label>
                  {tplVariant === "moments_card" && (
                    <label style={{ display: "inline-flex", alignItems: "center", gap: 6, cursor: "pointer" }}>
                      <input type="checkbox" checked={momentsSingle} onChange={(e) => setMomentsSingle(e.target.checked)} />
                      <span>朋友圈单张金句卡</span>
                    </label>
                  )}
                  <input
                    type="text"
                    value={cardCoverTitle}
                    onChange={(e) => setCardCoverTitle(e.target.value)}
                    placeholder={tplVariant === "wechat_full" ? "主封面标题（2.35:1，可选）" : "首张封面标题（可选）"}
                    style={{ fontSize: 12, padding: "2px 8px", width: 190 }}
                  />
                  {tplVariant === "wechat_full" && (
                    <input
                      type="text"
                      value={cardShortTitle}
                      onChange={(e) => setCardShortTitle(e.target.value)}
                      placeholder="1:1 方图短标题（4–12字）"
                      style={{ fontSize: 12, padding: "2px 8px", width: 165 }}
                    />
                  )}
                </>
              )}

              {needsAudio && (
                <button
                  type="button"
                  className="text-button"
                  style={{ marginLeft: "auto", fontSize: 12 }}
                  onClick={() => setShowAdvancedParams((v) => !v)}
                >
                  {showAdvancedParams
                    ? "收起高级参数 ▲"
                    : isFramevideo
                      ? "展开封面 / 导演要求 ▼"
                      : "展开数字人转场 / 导演要求 ▼"}
                </button>
              )}
            </div>

            {/* Row 2: Audio Service Selector (1-to-1 parity with PixelMediaPanel) */}
            {needsAudio && (
              <div style={{ display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap", paddingTop: 6, borderTop: "1px dashed #e2e8f0" }}>
                <span className="muted" style={{ fontWeight: 600 }}>配音服务：</span>
                <label style={{ display: "inline-flex", alignItems: "center", gap: 4, cursor: "pointer" }}>
                  <input
                    type="radio"
                    name={`ums-audio-${draftId}`}
                    checked={audioProvider === "minimax"}
                    onChange={() => {
                      setAudioProvider("minimax");
                      setVoiceChoice("minimax");
                    }}
                  />
                  <span>MiniMax 音频</span>
                </label>
                <label style={{ display: "inline-flex", alignItems: "center", gap: 4, cursor: "pointer" }}>
                  <input
                    type="radio"
                    name={`ums-audio-${draftId}`}
                    checked={audioProvider === "chanjing"}
                    onChange={() => {
                      setAudioProvider("chanjing");
                      setVoiceChoice(cjHasPersonal && (isFramevideo || !cjIsMainSite) ? "chanjing" : "chanjing_female");
                    }}
                  />
                  <span>禅境音频</span>
                </label>
                {!isFramevideo && (
                  <label style={{ display: "inline-flex", alignItems: "center", gap: 4, cursor: "pointer" }}>
                    <input
                      type="radio"
                      name={`ums-audio-${draftId}`}
                      checked={audioProvider === "custom_audio"}
                      onChange={() => {
                        setAudioProvider("custom_audio");
                        setVoiceChoice("custom_audio");
                      }}
                    />
                    <span>自录配音（MP3 + 可选 SRT）</span>
                  </label>
                )}

                {audioProvider === "minimax" && (
                  <select
                    value={voiceChoice === "male" || voiceChoice === "female" ? voiceChoice : `minimax:${minimaxVoiceId}`}
                    onChange={(e) => {
                      const val = e.target.value;
                      if (val === "male" || val === "female") {
                        setVoiceChoice(val);
                      } else {
                        const nextVid = val.replace(/^minimax:/, "");
                        setVoiceChoice("minimax");
                        setMinimaxVoiceId(nextVid);
                        const matched = minimaxVoices.find((mv: Row) => String(mv.voice_id) === nextVid);
                        setMinimaxVoiceRecordId(matched?.id ? String(matched.id) : "");
                      }
                    }}
                    style={{ fontSize: 12, padding: "2px 8px" }}
                  >
                    {minimaxVoices.map((mv: Row) => (
                      <option key={String(mv.voice_id)} value={`minimax:${mv.voice_id}`}>
                        个人音色 · {String(mv.voice_name || mv.voice_id)}
                      </option>
                    ))}
                    <option value="minimax:">默认推荐音色</option>
                    <option value="female">系统女声</option>
                    <option value="male">系统男声</option>
                  </select>
                )}

                {audioProvider === "chanjing" && (
                  <>
                    <select
                      value={voiceChoice}
                      onChange={(e) => setVoiceChoice(e.target.value)}
                      style={{ fontSize: 12, padding: "2px 8px" }}
                    >
                      {cjHasPersonal && (
                        <option value="chanjing" disabled={!isFramevideo && cjIsMainSite}>
                          个人音色 · {String(mediaConfig?.chanjing_audio_voice_name || mediaConfig?.chanjing_audio_voice_id)}
                          {!isFramevideo && cjIsMainSite ? "（主站音色仅支持数字人）" : ""}
                        </option>
                      )}
                      <option value="chanjing_female">禅境公共女声</option>
                      <option value="chanjing_male">禅境公共男声</option>
                    </select>
                    {!isFramevideo && cjHasPersonal && cjIsMainSite && (
                      <span style={{ color: "#b45309", fontSize: 11 }}>
                        主站音色(source=1)仅支持数字人口播，动画已自动切换为公共音色
                      </span>
                    )}
                  </>
                )}

                {audioProvider === "custom_audio" && !isFramevideo && (
                  <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <label style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                      <span>录音(必填):</span>
                      <input
                        type="file"
                        accept=".mp3,.wav,.m4a,.aac,.flac"
                        onChange={(e) => setCustomAudioFile(e.target.files?.[0] || null)}
                        style={{ fontSize: 11, maxWidth: 180 }}
                      />
                    </label>
                    <label style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                      <span>字幕.srt(可选):</span>
                      <input
                        type="file"
                        accept=".srt"
                        onChange={(e) => setCustomSrtFile(e.target.files?.[0] || null)}
                        style={{ fontSize: 11, maxWidth: 160 }}
                      />
                    </label>
                    <label style={{ display: "inline-flex", alignItems: "center", gap: 4, cursor: "pointer" }}>
                      <input type="checkbox" checked={useDraftScript} onChange={(e) => setUseDraftScript(e.target.checked)} />
                      <span>以审批稿件为准</span>
                    </label>
                  </div>
                )}

                {nodes.length > 0 && !isFramevideo && !useTransition && audioProvider !== "custom_audio" && (
                  <label style={{ display: "inline-flex", alignItems: "center", gap: 4, cursor: "pointer", marginLeft: "auto" }}>
                    <input type="checkbox" checked={reuseAudio} onChange={(e) => setReuseAudio(e.target.checked)} />
                    <span>复用上次有效配音（0 配音耗时）</span>
                  </label>
                )}
              </div>
            )}

            {/* Row 3: Collapsible Advanced Legacy Controls (only genuinely wired options) */}
            {needsAudio && showAdvancedParams && (
              <div style={{ display: "grid", gap: 8, paddingTop: 8, borderTop: "1px dashed #e2e8f0" }}>
                <div style={{ display: "flex", alignItems: "center", gap: 14, flexWrap: "wrap" }}>
                  {(isFramevideo || useTransition) && (
                    <>
                      <span className="muted" style={{ fontWeight: 600 }}>封面比例：</span>
                      <label style={{ display: "inline-flex", alignItems: "center", gap: 4, cursor: "pointer" }}>
                        <input type="checkbox" checked={coverPortrait} onChange={(e) => setCoverPortrait(e.target.checked)} />
                        <span>3:4 竖版封面</span>
                      </label>
                      <label style={{ display: "inline-flex", alignItems: "center", gap: 4, cursor: "pointer" }}>
                        <input type="checkbox" checked={coverLandscape} onChange={(e) => setCoverLandscape(e.target.checked)} />
                        <span>4:3 横版封面</span>
                      </label>
                    </>
                  )}
                  {!isFramevideo && (
                    <>
                      <label style={{ display: "inline-flex", alignItems: "center", gap: 4, cursor: "pointer" }}>
                        <input type="checkbox" checked={useTransition} onChange={(e) => setUseTransition(e.target.checked)} />
                        <span>使用数字人转场</span>
                      </label>
                      {useTransition && (
                        <>
                          <select
                            value={digitalPerson}
                            onChange={(e) => setDigitalPerson(e.target.value === "self" ? "self" : "public")}
                            style={{ fontSize: 12, padding: "2px 8px" }}
                          >
                            <option value="public">公共数字人</option>
                            <option value="self" disabled={!hasPersonalAvatar}>本人数字人</option>
                          </select>
                          {digitalPerson === "public" && (
                            <select
                              value={transitionGender}
                              onChange={(e) => setTransitionGender(e.target.value === "female" ? "female" : "male")}
                              style={{ fontSize: 12, padding: "2px 8px" }}
                            >
                              <option value="male">男形象</option>
                              <option value="female">女形象</option>
                            </select>
                          )}
                        </>
                      )}
                    </>
                  )}
                </div>
                <input
                  type="text"
                  value={directorPrompt}
                  onChange={(e) => setDirectorPrompt(e.target.value)}
                  placeholder="导演与画面要求（可选）：如「关闭配乐、暖色调、大字幕、重点突出保证续保、第2段用柱状图」"
                  style={{ fontSize: 12, padding: "5px 10px" }}
                />
                {engineKind === "markmap" && (
                  <textarea
                    rows={3}
                    value={customOutlineMd}
                    onChange={(e) => setCustomOutlineMd(e.target.value)}
                    placeholder="可选：自定义思维导图 Markdown 大纲（留空由 AI 导演自动提炼）"
                    style={{ fontSize: 12, padding: "6px 10px", fontFamily: "ui-monospace, monospace" }}
                  />
                )}
              </div>
            )}
          </div>
        );
      })()}

      {error && <p role="alert" className="error-text" style={{ margin: 0 }}>{error}</p>}
      {notice && <p className="ums-pill is-zero-ai" style={{ justifyContent: "flex-start", borderRadius: 8 }}>{notice}</p>}

      {/* Empty State: Initial Demo Creation */}
      {nodes.length === 0 ? (
        hideTopCreator && onRequestCreateForm ? (
          <div className="ums-init-box" style={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 12 }}>
            <div style={{ display: "grid", gap: 4 }}>
              <strong style={{ fontSize: 14 }}>当前稿件尚未生成 Demo 版本树记录</strong>
              <span className="muted" style={{ fontSize: 12 }}>
                点击右侧前往「配置并新建」，选择 17 款模板与配音即可生成极轻小样或数字人视频。
              </span>
            </div>
            <button type="button" className="primary" onClick={onRequestCreateForm}>
              <Sparkles size={14} /> 前往配置并生成
            </button>
          </div>
        ) : (
        <div className="ums-init-box">
          <div style={{ display: "grid", gap: 4 }}>
            <strong style={{ fontSize: 14 }}>
              先秒出极轻小样（v0）确认视觉，再 0 AI 一键导出多平台高清正片
            </strong>
            <span className="muted" style={{ fontSize: 12 }}>
              后续换主色调、切深浅底、换版式、调字号及导出多尺寸正片均走 <strong>⚡ 0 AI 热重渲通道（0 Token · 0 配音重跑）</strong>。
            </span>
          </div>
          <div className="ums-init-row">
            <input
              type="text"
              value={initInstruction}
              onChange={(e) => setInitInstruction(e.target.value)}
              placeholder="可选：首次生成补充要求（如：重点突出避坑数字、偏深色商务风，留空则按默认模板直出）"
            />
            <button type="button" className="primary" disabled={Boolean(busyAction)} onClick={handleCreateRoot}>
              {busyAction === "create_root" ? <Loader2 size={14} className="spin" /> : <Sparkles size={14} />}
              生成极轻小样 (v0)
            </button>
          </div>
        </div>
        )
      ) : (
        <div className="ums-workspace">
          {/* Left Column: Demo Version Tree */}
          <div className="ums-tree-col" role="region" aria-label="小样版本树">
            <div className="ums-tree-head">
              <span>小样版本树 ({nodes.length})</span>
              <button
                type="button"
                className="secondary"
                style={{ padding: "3px 8px", fontSize: 11 }}
                disabled={!selectedNode || Boolean(busyAction)}
                onClick={() => {
                  setStarName(
                    `${selectedNode?.skill_name?.replace(/[（(]副本[^）)]*[）)]/g, "") || "我的模板"} · ${selectedNode?.version_label || "v0"}`,
                  );
                  setStarOpen((v) => !v);
                }}
              >
                <Star size={12} /> 收藏模板
              </button>
            </div>

            {starOpen && selectedNode && (
              <div className="ums-star-box">
                <input
                  type="text"
                  value={starName}
                  onChange={(e) => setStarName(e.target.value)}
                  placeholder="给常用模板起个名字…"
                />
                <div style={{ display: "flex", gap: 6 }}>
                  <button
                    type="button"
                    className="primary"
                    style={{ flex: 1, fontSize: 11, padding: "4px 8px" }}
                    disabled={!starName.trim() || Boolean(busyAction)}
                    onClick={handleSaveTemplate}
                  >
                    确认收藏
                  </button>
                  <button type="button" className="secondary" style={{ fontSize: 11, padding: "4px 8px" }} onClick={() => setStarOpen(false)}>
                    取消
                  </button>
                </div>
              </div>
            )}

            <div className="ums-tree-list">
              {flatTree.map(({ node, depth }) => {
                const isSelected = selectedNode?.node_id === node.node_id;
                const isClassic = isClassicProjectedNode(node);
                const firstOut = (node.demo_outputs || [])[0];
                const thumbSrc = firstOut ? resolveOutputSrc(firstOut, node.agent_local_port, localTicket) : "";
                const readyFinals = (node.final_exports || []).filter((e: Row) => e.status === "succeeded").length;
                const runningExport = (node.final_exports || []).find((e: Row) =>
                  ["preparing", "queued", "running"].includes(String(e.status || "")),
                );
                const isFailed = node.demo_status === "failed";
                const isCancelled = node.demo_status === "cancelled";
                const isSucceeded = node.demo_status === "succeeded";
                const isRunningDemo = ["preparing", "queued", "running"].includes(String(node.demo_status || ""));
                const staleSec = isRunningDemo ? getElapsedSecondsFromIso(node.updated_at || node.created_at) : 0;
                const isSuspectedStuck = isRunningDemo && staleSec >= 600;
                const { title: nodeHeadline, subtitle: nodeSub } = resolveTreeNodeHeadline(node);
                const clockStr = formatShortClock(node.created_at);
                const elapsedLabel = isSucceeded
                  ? runningExport
                    ? `导出正片中 (${runningExport.percent || 10}%)`
                    : node.prepare_elapsed_ms
                      ? `云端 ${((Number(node.prepare_elapsed_ms) || 0) / 1000).toFixed(1)}s · 本机 ${((node.demo_elapsed_ms || 0) / 1000).toFixed(1)}s`
                      : Number(node.demo_elapsed_ms || 0) > 0
                        ? `${node.agent_node_name ? "本机" : "耗时"} ${((node.demo_elapsed_ms || 0) / 1000).toFixed(1)}s`
                        : "已完成"
                  : isCancelled
                    ? "已手动取消"
                    : isFailed
                      ? node.classic_recoverable
                        ? "可恢复底片"
                        : "生成失败"
                      : node.demo_status === "preparing"
                        ? `${node.demo_stage_label || "云端准备中"} (${node.demo_percent || 5}%)`
                        : `${node.demo_stage_label || "渲染中"} (${node.demo_percent || 10}%)…`;
                return (
                  <div
                    key={node.node_id}
                    role="button"
                    tabIndex={0}
                    className={`ums-tree-node${isSelected ? " is-selected" : ""}${isFailed || isCancelled ? " is-failed" : ""}`}
                    style={{ marginLeft: depth * 12 }}
                    title={(isFailed || isCancelled) && node.demo_error ? `状态说明：${node.demo_error}` : nodeHeadline}
                    onClick={() => {
                      setSelectedNodeId(node.node_id);
                      setPreviewTab("demo");
                    }}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        setSelectedNodeId(node.node_id);
                        setPreviewTab("demo");
                      }
                    }}
                  >
                    <div className="ums-tree-node-top">
                      <div style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                        <span className="ums-ver-tag">{node.version_label}</span>
                        <span
                          className={`ums-status-dot ${
                            isSucceeded && !runningExport
                              ? "is-ok"
                              : isFailed || isCancelled
                                ? "is-fail"
                                : "is-run"
                          }`}
                          style={
                            isSuspectedStuck
                              ? { background: "#fef3c7", color: "#b45309" }
                              : isCancelled
                                ? { background: "#f1f5f9", color: "#64748b" }
                                : undefined
                          }
                        >
                          {isSucceeded
                            ? (runningExport ? "导出中" : "成功")
                            : isCancelled
                              ? "已取消"
                              : isFailed
                                ? "失败"
                                : isSuspectedStuck
                                  ? "疑似卡住"
                                  : "进行中"}
                        </span>
                      </div>
                      <span
                        className={`ums-channel-badge ${
                          isClassic
                            ? "is-classic"
                            : node.channel_type === "visual_restyle"
                              ? "is-zero"
                              : node.channel_type === "semantic_refine"
                                ? "is-ai"
                                : "is-init"
                        }`}
                      >
                        {isClassic
                          ? "经典模式"
                          : node.channel_type === "visual_restyle"
                            ? "⚡ 换肤"
                            : node.channel_type === "semantic_refine"
                              ? "✨ 改稿"
                              : "根版本"}
                      </span>
                    </div>
                    <div className="ums-tree-thumb-row">
                      {isSucceeded && thumbSrc && firstOut?.modality === "video" ? (
                        <div className="ums-tree-thumb-wrap is-video">
                          <video
                            className="ums-tree-thumb is-video"
                            src={thumbSrc.includes("#") ? thumbSrc : `${thumbSrc}#t=0.5`}
                            muted
                            playsInline
                            preload="metadata"
                          />
                          <span className="ums-tree-play-dot">▶</span>
                        </div>
                      ) : isSucceeded && thumbSrc ? (
                        <img className="ums-tree-thumb" src={thumbSrc} alt={node.version_label} />
                      ) : isFailed || isCancelled ? (
                        <div className={`ums-tree-thumb is-failed${modality === "video" ? " is-video" : ""}`}>
                          <AlertTriangle size={15} />
                        </div>
                      ) : (
                        <div className={`ums-tree-thumb is-running${modality === "video" ? " is-video" : ""}`}>
                          <Loader2 size={13} className="spin" />
                          <span>{node.demo_percent || 10}%</span>
                        </div>
                      )}
                      <div className="ums-tree-info">
                        <span className="ums-tree-title">{nodeHeadline}</span>
                        {(isFailed || isCancelled) && node.demo_error ? (
                          <span className="ums-tree-err">{String(node.demo_error)}</span>
                        ) : (
                          nodeSub && <span className="ums-tree-sub">{nodeSub}</span>
                        )}
                      </div>
                    </div>
                    <div className="ums-tree-meta">
                      <span>{clockStr ? `${clockStr} · ${elapsedLabel}` : elapsedLabel}</span>
                      {isClassic && node.classic_attached && (
                        <span style={{ color: "#15803d", fontWeight: 700 }}>已关联</span>
                      )}
                      {readyFinals > 0 && <span style={{ color: "#15803d", fontWeight: 700 }}>已出 {readyFinals} 正片</span>}
                      {node.saved_template_id && <span style={{ color: "#b45309" }}>★ 已收藏</span>}
                    </div>
                    {(isRunningDemo || Boolean(runningExport) || isFailed || isCancelled) && (
                      <div
                        style={{
                          display: "flex",
                          alignItems: "center",
                          justifyContent: "flex-end",
                          gap: 10,
                          marginTop: 6,
                          paddingTop: 5,
                          borderTop: "1px solid #eef2f7",
                          fontSize: 11.5,
                        }}
                      >
                        {isRunningDemo ? (
                          <>
                            <button
                              type="button"
                              className="text-button"
                              style={{ fontSize: 11.5, color: "#dc2626", padding: 0 }}
                              disabled={Boolean(busyAction)}
                              onClick={(e) => {
                                e.stopPropagation();
                                setSelectedNodeId(node.node_id);
                                void handleCancelDemo(node);
                              }}
                            >
                              取消
                            </button>
                            <button
                              type="button"
                              className="text-button"
                              style={{ fontSize: 11.5, color: "#2563eb", padding: 0, fontWeight: 600 }}
                              disabled={Boolean(busyAction)}
                              onClick={(e) => {
                                e.stopPropagation();
                                setSelectedNodeId(node.node_id);
                                void handleRetryDemo(node, { forceCancelRunning: true });
                              }}
                            >
                              强制重试
                            </button>
                          </>
                        ) : runningExport ? (
                          <button
                            type="button"
                            className="text-button"
                            style={{ fontSize: 11.5, color: "#dc2626", padding: 0 }}
                            disabled={Boolean(busyAction)}
                            onClick={(e) => {
                              e.stopPropagation();
                              setSelectedNodeId(node.node_id);
                              void handleCancelExport(node.node_id, String(runningExport.export_id));
                            }}
                          >
                            取消导出
                          </button>
                        ) : (
                          <>
                            <button
                              type="button"
                              className="text-button"
                              style={{ fontSize: 11.5, color: "#2563eb", padding: 0, fontWeight: 600 }}
                              disabled={Boolean(busyAction)}
                              title={node.classic_recoverable ? "0 蝉豆复用已生成数字人底片恢复后期包装" : "按原参数直接重试该记录"}
                              onClick={(e) => {
                                e.stopPropagation();
                                setSelectedNodeId(node.node_id);
                                void handleRetryDemo(node);
                              }}
                            >
                              {node.classic_recoverable ? "恢复" : "重试"}
                            </button>
                            <button
                              type="button"
                              className="text-button"
                              style={{ fontSize: 11.5, color: "#64748b", padding: 0 }}
                              disabled={Boolean(busyAction)}
                              onClick={(e) => {
                                e.stopPropagation();
                                void handleDeleteNode(node.node_id);
                              }}
                            >
                              移除
                            </button>
                          </>
                        )}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          </div>

          {/* Right Column: 3-Step Flow */}
          {selectedNode && (
            <div className="ums-main-col">
              {/* Step 1: Preview + Dual-Channel Restyle & Semantic Refine */}
              <section className="ums-card">
                <div className="ums-step-head">
                  <span className="ums-step-title">
                    <span className="ums-step-num">1</span>
                    {supportsBrandRestyle
                      ? `预览确认 & 双通道微调（当前选中 ${selectedNode.version_label}）`
                      : `预览确认 & 时间点微调（当前选中 ${selectedNode.version_label}）`}
                  </span>
                  <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                    {!selectedIsClassic &&
                      ["public", "self"].includes(String(selectedNode.style_overlay?.transition_person || "").toLowerCase()) && (
                        <span
                          className="ums-pill is-zero-ai"
                          style={{
                            background: selectedNode.transition_source_cached ? "#dcfce7" : "#fef3c7",
                            color: selectedNode.transition_source_cached ? "#166534" : "#92400e",
                          }}
                        >
                          {selectedNode.transition_source_cached
                            ? "🎭 含数字人转场 · 原片已留存（0 蝉镜费用复用）"
                            : selectedNode.style_overlay?.direct_transition_final
                              ? "🚀 含数字人转场 · 跳过小样直出正片（蝉镜 + 动画并行）"
                              : "🎭 含数字人转场 · 小样不含数字人（0 蝉镜扣费 · 导正片再合成）"}
                        </span>
                      )}
                    <span className={`ums-pill ${selectedNode.ai_invoked ? "is-ai" : "is-zero-ai"}`}>
                      {selectedNode.ai_invoked ? "✨ 本节点已按需调 AI" : "⚡ 本节点 0 AI 消耗"}
                    </span>
                  </div>
                </div>

                {/* Unified Result Object Switcher Tabs (Demo + ALL Created Formal Exports: running/queued/failed/succeeded) */}
                <div className="ums-preview-tabs">
                  {!(
                    !selectedIsClassic &&
                    Boolean(selectedNode.style_overlay?.direct_transition_final) &&
                    (selectedNode.demo_outputs || []).length === 0 &&
                    allExports.length > 0
                  ) && (
                    <button
                      type="button"
                      className={`ums-preview-tab${previewTab === "demo" ? " is-active" : ""}`}
                      onClick={() => setPreviewTab("demo")}
                    >
                      {selectedIsClassic
                        ? `高清正片 (${selectedNode.version_label})`
                        : ["public", "self"].includes(String(selectedNode.style_overlay?.transition_person || "").toLowerCase())
                          ? `动画小样 · 暂不含数字人 (${selectedNode.version_label})`
                          : `快速预览小样 (${selectedNode.version_label})`}
                    </button>
                  )}
                  {allExports.map((exp: Row) => {
                    const est = String(exp.status || "queued");
                    const isOk = est === "succeeded";
                    const isFail = est === "failed" || est === "cancelled" || est === "expired";
                    const preList: Row[] = Array.isArray(exp.pre_publish_targets) ? exp.pre_publish_targets : [];
                    const activePre = preList.filter((x) => x.status !== "CANCELLED");
                    const hasBlocked = activePre.some((x) => x.status === "BLOCKED_MEDIA_FAILED");
                    return (
                      <button
                        key={String(exp.export_id)}
                        type="button"
                        className={`ums-preview-tab${previewTab === `export:${exp.export_id}` ? " is-active" : ""}`}
                        onClick={() => {
                          setPreviewTab(`export:${exp.export_id}`);
                          if (!isFail) setDeliverExportId(String(exp.export_id));
                        }}
                      >
                        {isOk ? (
                          <CheckCircle2 size={13} color="#16a34a" />
                        ) : isFail ? (
                          <AlertTriangle size={13} color="#dc2626" />
                        ) : (
                          <Loader2 size={13} className="spin" color="#2563eb" />
                        )}
                        正片 · {exp.preset_label}
                        {!isOk && !isFail && (
                          <span style={{ fontSize: 10.5, color: "#2563eb", marginLeft: 3 }}>
                            {est === "paused_preempted" ? "已礼让" : `${exp.percent || 10}%`}
                          </span>
                        )}
                        {activePre.length > 0 && (
                          <span
                            style={{
                              fontSize: 10,
                              padding: "0 5px",
                              borderRadius: 999,
                              marginLeft: 4,
                              background: hasBlocked ? "#fee2e2" : "#dcfce7",
                              color: hasBlocked ? "#b91c1c" : "#15803d",
                            }}
                          >
                            {hasBlocked ? "发布阻塞" : `已配发布(${activePre.length})`}
                          </span>
                        )}
                      </button>
                    );
                  })}
                </div>

                {/* Step 1 Body: In video mode, split preview & timestamp comments side-by-side on wide screens */}
                <div className={modality === "video" ? "ums-step1-body is-video-split" : "ums-step1-body"}>
                {/* Preview / Task Detail Stage */}
                <div className="ums-preview-stage">
                  {activePreviewExport && activePreviewExport.status !== "succeeded" ? (
                    <div
                      style={{
                        display: "grid",
                        gap: 10,
                        padding: "14px 16px",
                        borderRadius: 10,
                        border:
                          activePreviewExport.status === "failed" || activePreviewExport.status === "expired"
                            ? "1px solid #fecaca"
                            : "1px solid #bfdbfe",
                        background:
                          activePreviewExport.status === "failed" || activePreviewExport.status === "expired"
                            ? "#fef2f2"
                            : "#f8fbff",
                        fontSize: 12.5,
                      }}
                    >
                      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
                        <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                          {activePreviewExport.status === "failed" || activePreviewExport.status === "expired" ? (
                            <AlertTriangle size={16} color="#dc2626" />
                          ) : (
                            <Loader2 size={16} className="spin" color="#2563eb" />
                          )}
                          <strong>
                            高清正片任务 · {activePreviewExport.preset_label}（{activePreviewExport.platform}）
                          </strong>
                        </div>
                        <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                          <span
                            style={{
                              fontSize: 11,
                              padding: "1px 7px",
                              borderRadius: 999,
                              background: activePreviewExport.queue_lane === "fast" ? "#ecfdf5" : "#fff7ed",
                              color: activePreviewExport.queue_lane === "fast" ? "#047857" : "#c2410c",
                              fontWeight: 600,
                            }}
                          >
                            {activePreviewExport.queue_lane === "fast" ? "快队列" : "慢队列"}
                          </span>
                          {typeof activePreviewExport.estimated_render_sec === "number" && (
                            <span className="muted" style={{ fontSize: 11 }}>
                              预估 {Math.max(1, Math.round(activePreviewExport.estimated_render_sec / 60 * 10) / 10)} 分钟
                            </span>
                          )}
                        </div>
                      </div>

                      {activePreviewExport.status === "failed" ||
                      activePreviewExport.status === "cancelled" ||
                      activePreviewExport.status === "expired" ? (
                        <>
                          <p role="alert" style={{ margin: 0, color: "#991b1b" }}>
                            {activePreviewExport.error_message || "正式成品渲染中断，可通过断点续跑复用已完成的阶段产物。"}
                          </p>
                          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                            <button
                              type="button"
                              className="primary"
                              style={{ fontSize: 12, padding: "4px 10px" }}
                              disabled={Boolean(busyAction)}
                              onClick={() => void handleRetryExport(String(activePreviewExport.export_id), false)}
                            >
                              <RefreshCw size={13} /> 断点续跑（复用已完成阶段）
                            </button>
                            <button
                              type="button"
                              className="secondary"
                              style={{ fontSize: 12, padding: "4px 10px" }}
                              disabled={Boolean(busyAction)}
                              onClick={() => void handleRetryExport(String(activePreviewExport.export_id), true)}
                            >
                              忽略缓存从头重做
                            </button>
                          </div>
                        </>
                      ) : (
                        <>
                          <div style={{ display: "grid", gap: 4 }}>
                            <div style={{ display: "flex", justifyContent: "space-between", fontSize: 12, color: "#334155" }}>
                              <span>{activePreviewExport.detail || "正在本机异步渲染，可先在下方直接配置发布计划…"}</span>
                              <strong>{activePreviewExport.percent || 10}%</strong>
                            </div>
                            <progress value={Number(activePreviewExport.percent || 10)} max={100} style={{ width: "100%", height: 6 }} />
                          </div>
                          {activePreviewExport.deadline_at_risk && (
                            <div style={{ fontSize: 11.5, color: "#b91c1c", fontWeight: 600 }}>
                              ⚠ 预计完工时间接近或晚于发布前 20 分钟缓冲红线，系统已自动提升优先级
                            </div>
                          )}
                          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 8, paddingTop: 4, borderTop: "1px solid #dbeafe" }}>
                            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                              <button
                                type="button"
                                className="primary"
                                style={{ fontSize: 12, padding: "4px 10px" }}
                                disabled={Boolean(busyAction)}
                                onClick={() => void handleRetryExport(String(activePreviewExport.export_id), false, true)}
                              >
                                <RefreshCw size={12} /> 强制重试导出
                              </button>
                              <button
                                type="button"
                                className="secondary"
                                style={{ fontSize: 12, padding: "4px 10px", color: "#dc2626", borderColor: "#fecaca" }}
                                disabled={Boolean(busyAction)}
                                onClick={() => void handleCancelExport(selectedNode.node_id, String(activePreviewExport.export_id))}
                              >
                                取消导出
                              </button>
                            </div>
                            <button
                              type="button"
                              className="secondary"
                              style={{ fontSize: 12, padding: "4px 10px" }}
                              onClick={() => {
                                setDeliverExportId(String(activePreviewExport.export_id));
                                setPublishOpen(true);
                              }}
                            >
                              <Send size={12} /> 立即预配置发布
                            </button>
                          </div>
                        </>
                      )}
                    </div>
                  ) : !activePreviewExport &&
                    (selectedNode.demo_status === "preparing" ||
                    selectedNode.demo_status === "queued" ||
                    selectedNode.demo_status === "running") ? (() => {
                    const runElapsedSec = getElapsedSecondsFromIso(selectedNode.created_at);
                    const staleElapsedSec = getElapsedSecondsFromIso(selectedNode.updated_at || selectedNode.created_at);
                    const suspectedStuck = staleElapsedSec >= 600;
                    const pct = Number(selectedNode.demo_percent || (selectedNode.demo_status === "preparing" ? 5 : 15));
                    const stageMsg = selectedIsClassic
                      ? `${selectedNode.demo_stage_label || "正在生成经典视频"}`
                      : selectedNode.demo_status === "preparing"
                        ? `${selectedNode.demo_stage_label || "正在云端准备配音、分镜与舞台资源"}`
                        : `${selectedNode.demo_stage_label || "正在本机渲染小样"}`;
                    return (
                      <div
                        style={{
                          display: "grid",
                          gap: 10,
                          padding: "14px 16px",
                          borderRadius: 10,
                          border: suspectedStuck ? "1px solid #fcd34d" : "1px solid #bfdbfe",
                          background: suspectedStuck ? "#fffbeb" : "#f8fbff",
                          fontSize: 12.5,
                        }}
                      >
                        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                          <div style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 600, color: "#0f172a" }}>
                            <Loader2 size={16} className="spin" color={suspectedStuck ? "#d97706" : "#2563eb"} />
                            <span>{stageMsg}</span>
                          </div>
                          <strong>{pct}%</strong>
                        </div>
                        <progress value={pct} max={100} style={{ width: "100%", height: 6 }} />
                        <div style={{ display: "flex", justifyContent: "space-between", fontSize: 11.5, color: "#64748b", flexWrap: "wrap", gap: 6 }}>
                          <span>
                            开始时间：{formatShortClock(selectedNode.created_at) || "刚刚"}
                            {runElapsedSec > 0 ? ` · 已耗时 ${formatDurationZh(runElapsedSec)}` : ""}
                          </span>
                          <span>当前节点：{selectedNode.version_label}</span>
                        </div>
                        {suspectedStuck && (
                          <div
                            style={{
                              padding: "8px 10px",
                              borderRadius: 8,
                              border: "1px solid #fde68a",
                              background: "#fef3c7",
                              color: "#92400e",
                              fontSize: 12,
                              lineHeight: 1.5,
                            }}
                          >
                            ⚠️ 该任务已超过 {formatDurationZh(staleElapsedSec)} 未更新进度（疑似因服务重启或网络中断卡住），可直接点击下方「强制重试」或「取消任务」。
                          </div>
                        )}
                        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", paddingTop: 6, borderTop: "1px solid #e2e8f0" }}>
                          <button
                            type="button"
                            className="primary"
                            style={{ fontSize: 12, padding: "5px 12px" }}
                            disabled={Boolean(busyAction)}
                            onClick={() => void handleRetryDemo(selectedNode, { forceCancelRunning: true })}
                          >
                            <RefreshCw size={12} /> 强制重试（终止并按原参数重跑）
                          </button>
                          <button
                            type="button"
                            className="secondary"
                            style={{ fontSize: 12, padding: "5px 12px", color: "#dc2626", borderColor: "#fecaca" }}
                            disabled={Boolean(busyAction)}
                            onClick={() => void handleCancelDemo(selectedNode)}
                          >
                            取消任务
                          </button>
                        </div>
                      </div>
                    );
                  })() : (selectedNode.demo_status === "failed" || selectedNode.demo_status === "cancelled") && activeOutputs.length === 0 ? (
                    <div
                      role="alert"
                      style={{
                        display: "grid",
                        gap: 8,
                        padding: "12px 14px",
                        borderRadius: 10,
                        border: "1px solid #fecaca",
                        background: "#fef2f2",
                        color: "#991b1b",
                        fontSize: 12.5,
                        lineHeight: 1.5,
                      }}
                    >
                      <strong style={{ fontSize: 13 }}>
                        {selectedNode.demo_status === "cancelled"
                          ? "任务已手动取消"
                          : selectedIsClassic
                            ? selectedNode.classic_recoverable
                              ? "数字人底片已生成，后期包装未完成（可 0 蝉豆恢复）"
                              : "经典模式视频生成未完成"
                            : "本次小样生成未完成"}
                      </strong>
                      <span>
                        {String(selectedNode.demo_error || "").includes("Object reference chain is too long")
                          ? "旧版执行端浏览器渲染脚本返回值异常导致中断（升级执行端或重新生成即可恢复）。"
                          : selectedNode.demo_error
                            ? String(selectedNode.demo_error)
                            : "渲染过程中发生异常，可直接点击下方按钮重试。"}
                      </span>
                      <div style={{ display: "flex", gap: 8, flexWrap: "wrap", paddingTop: 2 }}>
                        {selectedIsClassic ? (
                          <>
                            {selectedNode.classic_recoverable ? (
                              <>
                                <button
                                  type="button"
                                  className="primary"
                                  style={{ fontSize: 12, padding: "4px 10px" }}
                                  disabled={Boolean(busyAction)}
                                  onClick={() => void handleRetryDemo(selectedNode, { forceNew: false })}
                                >
                                  <RefreshCw size={12} /> 恢复已生成视频（0 蝉豆复用底片）
                                </button>
                                <button
                                  type="button"
                                  className="secondary"
                                  style={{ fontSize: 12, padding: "4px 10px" }}
                                  disabled={Boolean(busyAction)}
                                  onClick={() => void handleRetryDemo(selectedNode, { forceNew: true })}
                                >
                                  按原参数重新生成
                                </button>
                              </>
                            ) : (
                              <>
                                <button
                                  type="button"
                                  className="primary"
                                  style={{ fontSize: 12, padding: "4px 10px" }}
                                  disabled={Boolean(busyAction)}
                                  onClick={() => void handleRetryDemo(selectedNode, { forceCloud: false })}
                                >
                                  <RefreshCw size={12} /> 按原参数重试
                                </button>
                                {/客户端|离线|配对|节点/.test(String(selectedNode.demo_error || "")) && (
                                  <button
                                    type="button"
                                    className="secondary"
                                    style={{ fontSize: 12, padding: "4px 10px" }}
                                    disabled={Boolean(busyAction)}
                                    onClick={() => void handleRetryDemo(selectedNode, { forceCloud: true })}
                                  >
                                    改用云端重试
                                  </button>
                                )}
                              </>
                            )}
                          </>
                        ) : (
                          <>
                            {selectedNode.demo_job_id ? (
                              <>
                                <button
                                  type="button"
                                  className="primary"
                                  style={{ fontSize: 12, padding: "4px 10px" }}
                                  disabled={Boolean(busyAction)}
                                  onClick={() => void handleRetryDemo(selectedNode, { ignoreCache: false })}
                                >
                                  <RefreshCw size={12} /> 断点续跑（复用已完成阶段）
                                </button>
                                <button
                                  type="button"
                                  className="secondary"
                                  style={{ fontSize: 12, padding: "4px 10px" }}
                                  disabled={Boolean(busyAction)}
                                  onClick={() => void handleRetryDemo(selectedNode, { forceNew: true })}
                                >
                                  按原参数从头重试
                                </button>
                              </>
                            ) : (
                              <button
                                type="button"
                                className="primary"
                                style={{ fontSize: 12, padding: "4px 10px" }}
                                disabled={Boolean(busyAction)}
                                onClick={() => void handleRetryDemo(selectedNode, { forceNew: true })}
                              >
                                <RefreshCw size={12} /> 按原参数重试本节点
                              </button>
                            )}
                          </>
                        )}
                        <button
                          type="button"
                          className="secondary"
                          style={{ fontSize: 12, padding: "4px 10px" }}
                          disabled={Boolean(busyAction)}
                          onClick={() => void handleDeleteNode(selectedNode.node_id)}
                        >
                          移除该失败记录
                        </button>
                      </div>
                    </div>
                  ) : activeOutputs.length === 0 ? (
                    <p className="muted" style={{ margin: 0, fontSize: 12 }}>暂无可展示产物，请重新生成。</p>
                  ) : modality === "video" ? (
                    <div className="ums-video-stage">
                      {activeOutputs.map((out, i) => {
                        const isLocalAsset = out.storage_mode === "local_path" && Boolean(out.local_asset_id);
                        const src = resolveOutputSrc(out, selectedNode.agent_local_port, localTicket);
                        if (isLocalAsset && !src) {
                          return localTicketError && !localTicketLoading ? (
                            <div key={i} className="ums-local-error-box">
                              <span>本机预览凭证获取失败：{localTicketError}</span>
                              <button
                                type="button"
                                className="secondary"
                                style={{ fontSize: 11, padding: "2px 8px", minHeight: 26 }}
                                onClick={() => void requestLocalTicket()}
                              >
                                刷新凭证重试
                              </button>
                            </div>
                          ) : (
                            <div key={i} style={{ display: "flex", alignItems: "center", gap: 8, padding: 12, fontSize: 12 }}>
                              <Loader2 size={15} className="spin" />
                              正在获取本机播放凭证…
                            </div>
                          );
                        }
                        const broken = brokenLocalUrls[src];
                        if (broken) {
                          if (broken.kind === "deleted") {
                            return (
                              <div key={i} className="ums-local-error-box">
                                <span>本机文件已移动或删除（{out.filename}），可重新 0 AI 导出</span>
                              </div>
                            );
                          }
                          return (
                            <div key={i} className="ums-local-error-box">
                              <span>
                                {broken.kind === "ticket"
                                  ? "本机预览凭证已失效或未鉴权，请刷新凭证重试"
                                  : broken.kind === "offline"
                                    ? broken.detail || "无法连接本机执行端，请确认客户端已启动"
                                    : broken.detail || `本机预览加载失败（${out.filename}）`}
                              </span>
                              <button
                                type="button"
                                className="secondary"
                                style={{ fontSize: 11, padding: "2px 8px", minHeight: 26 }}
                                onClick={() => {
                                  if (out.local_asset_id) delete ticketRetryMapRef.current[String(out.local_asset_id)];
                                  setBrokenLocalUrls((prev) => {
                                    const next = { ...prev };
                                    delete next[src];
                                    return next;
                                  });
                                  void requestLocalTicket();
                                }}
                              >
                                刷新重试
                              </button>
                            </div>
                          );
                        }
                        if (out.modality === "video") {
                          return (
                            <div key={i} className="ums-video-player-wrap">
                              <video
                                ref={videoPlayerRef}
                                key={src}
                                className="ums-video-player"
                                controls
                                playsInline
                                preload="metadata"
                                src={src}
                                onPlay={() => setVideoPaused(false)}
                                onPause={(e) => {
                                  setVideoPaused(true);
                                  setVideoCurrentTime(e.currentTarget.currentTime || 0);
                                }}
                                onTimeUpdate={(e) => setVideoCurrentTime(e.currentTarget.currentTime || 0)}
                                onSeeked={(e) => setVideoCurrentTime(e.currentTarget.currentTime || 0)}
                                onEnded={(e) => {
                                  setVideoPaused(true);
                                  setVideoCurrentTime(e.currentTarget.currentTime || 0);
                                }}
                                onError={() => void handleLocalMediaError(out, selectedNode.agent_local_port, src)}
                              />
                              <div className="ums-video-comment-bar">
                                <span className="ums-video-time-pill">
                                  <Clock size={13} />
                                  当前位置：{formatVideoTimestampSec(videoCurrentTime)} 秒
                                  <em className={videoPaused ? "is-paused" : "is-playing"}>
                                    {videoPaused ? "已暂停" : "播放中"}
                                  </em>
                                </span>
                                <button
                                  type="button"
                                  className="secondary ums-ts-insert-btn"
                                  disabled={!videoPaused || Boolean(busyAction)}
                                  title={
                                    videoPaused
                                      ? "将当前暂停时间点加入下方修改说明，可多次添加多条意见"
                                      : "请先暂停视频，再点击加入当前时间点修改说明"
                                  }
                                  onClick={handleInsertVideoTimestampComment}
                                >
                                  <MessageSquarePlus size={14} />
                                  加入修改说明
                                </button>
                              </div>
                            </div>
                          );
                        }
                        return (
                          <div
                            key={i}
                            className="ums-card-thumb"
                            style={{ width: 156 }}
                            onClick={() => setLightbox({ src, alt: String(out.label || out.filename) })}
                          >
                            <img
                              src={src}
                              alt={String(out.label || out.filename)}
                              onError={() => void handleLocalMediaError(out, selectedNode.agent_local_port, src)}
                            />
                            <span>{out.label || out.filename}</span>
                          </div>
                        );
                      })}
                    </div>
                  ) : (
                    <div className="ums-cards-grid">
                      {activeOutputs.map((out, i) => {
                        const isLocalAsset = out.storage_mode === "local_path" && Boolean(out.local_asset_id);
                        const src = resolveOutputSrc(out, selectedNode.agent_local_port, localTicket);
                        if (isLocalAsset && !src) {
                          return (
                            <div key={i} className="ums-card-thumb" style={{ cursor: "default", padding: 12 }}>
                              <span className="muted">{localTicketError ? "凭证获取失败" : "正在获取凭证…"}</span>
                            </div>
                          );
                        }
                        return (
                          <div
                            key={i}
                            className="ums-card-thumb"
                            onClick={() => setLightbox({ src, alt: String(out.label || `第 ${i + 1} 页`) })}
                          >
                            <img
                              src={src}
                              alt={String(out.label || `第 ${i + 1} 页`)}
                              onError={() => void handleLocalMediaError(out, selectedNode.agent_local_port, src)}
                            />
                            <span>
                              {out.label || `第 ${i + 1} 页`}
                              {out.width && out.height ? ` · ${out.width}×${out.height}` : ""}
                            </span>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>

                {/* Video mode: side-by-side timestamp comment & refine panel */}
                {modality === "video" && (
                  <div className="ums-refine-box is-video-side">
                    <div className="ums-refine-hint-row">
                      <span className="ums-refine-side-title">视频优化评论 / 时间点微调</span>
                      {timestampCommentCount > 0 && (
                        <span className="ums-ts-count-badge">已含 {timestampCommentCount} 条时间点意见</span>
                      )}
                    </div>
                    <p className="ums-refine-side-desc">
                      播放左侧小样并在需要调整处暂停，点击「加入修改说明」即可插入时间戳，支持换行添加多条意见。
                    </p>
                    <textarea
                      ref={refineTextareaRef}
                      className="ums-refine-textarea"
                      rows={6}
                      value={refineText}
                      onChange={(e) => setRefineText(e.target.value)}
                      onKeyDown={(e) => {
                        if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
                          e.preventDefault();
                          void handleRefine();
                        }
                      }}
                      placeholder="输入修改意见，或暂停左侧视频后点击「加入修改说明」插入如“12.5秒附近修改意见: ”（支持多条换行，Ctrl/Cmd + Enter 提交）"
                    />
                    <div className="ums-refine-side-foot">
                      <span className="muted" style={{ fontSize: 11 }}>Ctrl / Cmd + Enter 快速提交</span>
                      <button
                        type="button"
                        className="secondary ums-refine-submit-btn"
                        disabled={!refineText.trim() || Boolean(busyAction)}
                        onClick={handleRefine}
                      >
                        {busyAction === "refine" ? <Loader2 size={14} className="spin" /> : <Wand2 size={14} />}
                        生成新分支
                      </button>
                    </div>
                  </div>
                )}
                </div>

                {/* ⚡ 0 AI Instant Visual Restyle Strip (hidden for timeline engines flat/markmap/lanshu) */}
                {supportsBrandRestyle && (
                <div className="ums-restyle-bar">
                  <div className="ums-restyle-row" style={{ justifyContent: "space-between" }}>
                    <strong style={{ fontSize: 12, color: "#065f46", display: "inline-flex", alignItems: "center", gap: 5 }}>
                      <Palette size={14} /> ⚡ 0 AI 秒换肤条（改色 / 深浅底 / 版式 / 字号均 0 Token、不重跑配音）
                    </strong>
                    <button
                      type="button"
                      className="secondary"
                      style={{ fontSize: 11, padding: "3px 8px" }}
                      disabled={Boolean(busyAction)}
                      onClick={() => styleRefInputRef.current?.click()}
                    >
                      <ImagePlus size={12} /> 吸取参考图配色
                    </button>
                    <input
                      ref={styleRefInputRef}
                      type="file"
                      accept="image/png,image/jpeg,image/webp"
                      style={{ display: "none" }}
                      onChange={handleStyleRefUpload}
                    />
                  </div>

                  <div className="ums-restyle-row">
                    <div className="ums-swatch-list" aria-label="主色调预设">
                      {colorPresets.map((cp: Row) => {
                        const hex = String(cp.primary_color || cp.primary || cp.hex || "#226448");
                        const active = curColor.toLowerCase() === hex.toLowerCase();
                        return (
                          <button
                            key={String(cp.id || hex)}
                            type="button"
                            className={`ums-swatch-btn${active ? " is-active" : ""}`}
                            style={{ background: hex }}
                            title={`${cp.name || hex}（0 AI 立即换肤）`}
                            disabled={Boolean(busyAction)}
                            onClick={() => handleZeroAiRestyle({ brand_primary_color: hex }, `换主色 ${cp.name || hex}`)}
                          />
                        );
                      })}
                      <label style={{ display: "inline-flex", alignItems: "center", gap: 4, fontSize: 11, color: "#334155" }}>
                        自定义
                        <input
                          type="color"
                          value={curColor}
                          disabled={Boolean(busyAction)}
                          onChange={(e) => setCustomColor(e.target.value)}
                          onBlur={(e) => handleZeroAiRestyle({ brand_primary_color: e.target.value }, `自定义色 ${e.target.value}`)}
                          style={{ width: 24, height: 24, padding: 0, border: "none", background: "transparent", cursor: "pointer" }}
                        />
                      </label>
                    </div>

                    <div className="ums-seg-group" role="group" aria-label="深浅底倾向">
                      {[
                        { id: "light", label: "浅色底" },
                        { id: "dark", label: "深色底" },
                        { id: "auto", label: "自动" },
                      ].map((m) => (
                        <button
                          key={m.id}
                          type="button"
                          className={`ums-seg-btn${curSurface === m.id ? " is-active" : ""}`}
                          disabled={Boolean(busyAction)}
                          onClick={() => handleZeroAiRestyle({ brand_surface_mode: m.id }, m.label)}
                        >
                          {m.label}
                        </button>
                      ))}
                    </div>

                    {modality === "card" ? (
                      <div className="ums-seg-group" role="group" aria-label="卡片版式">
                        {layoutArchetypes.slice(0, 2).map((la: Row) => (
                          <button
                            key={String(la.id)}
                            type="button"
                            className={`ums-seg-btn${curLayout === String(la.id) ? " is-active" : ""}`}
                            disabled={Boolean(busyAction)}
                            onClick={() => handleZeroAiRestyle({ layout_archetype: la.id }, String(la.label))}
                          >
                            {String(la.label).slice(0, 6)}
                          </button>
                        ))}
                      </div>
                    ) : (
                      <div className="ums-seg-group" role="group" aria-label="字幕安全区">
                        {[
                          { id: "none", label: "标准" },
                          { id: "douyin", label: "抖音安全区" },
                          { id: "xiaohongshu", label: "小红书安全区" },
                        ].map((sa) => (
                          <button
                            key={sa.id}
                            type="button"
                            className={`ums-seg-btn${curSafeArea === sa.id ? " is-active" : ""}`}
                            disabled={Boolean(busyAction)}
                            onClick={() => handleZeroAiRestyle({ safe_area: sa.id }, sa.label)}
                          >
                            {sa.label}
                          </button>
                        ))}
                      </div>
                    )}

                    <div className="ums-seg-group" role="group" aria-label="字号大小">
                      {[
                        { val: 0.9, label: "小字" },
                        { val: 1.0, label: "标准" },
                        { val: 1.15, label: "大字" },
                      ].map((fs) => (
                        <button
                          key={fs.val}
                          type="button"
                          className={`ums-seg-btn${Math.abs(curFontScale - fs.val) < 0.05 ? " is-active" : ""}`}
                          disabled={Boolean(busyAction)}
                          onClick={() => handleZeroAiRestyle({ font_scale: fs.val }, `字号 ${fs.label}`)}
                        >
                          {fs.label}
                        </button>
                      ))}
                    </div>
                  </div>
                </div>
                )}

                {/* ✨ Dual-channel Natural Language Refine Input (card mode stacked below restyle bar) */}
                {modality !== "video" && (
                <div className="ums-refine-box">
                  <div className="ums-refine-row">
                    <textarea
                      ref={refineTextareaRef}
                      className="ums-refine-textarea"
                      rows={2}
                      value={refineText}
                      onChange={(e) => setRefineText(e.target.value)}
                      onKeyDown={(e) => {
                        if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
                          e.preventDefault();
                          void handleRefine();
                        }
                      }}
                      placeholder="基于当前分支继续微调（改色/字号自动走 0 AI；改文案/缩成3页/更犀利按需调 AI，Ctrl/Cmd + Enter 提交）"
                    />
                    <button
                      type="button"
                      className="secondary ums-refine-submit-btn"
                      disabled={!refineText.trim() || Boolean(busyAction)}
                      onClick={handleRefine}
                    >
                      {busyAction === "refine" ? <Loader2 size={14} className="spin" /> : <Wand2 size={14} />}
                      生成新分支
                    </button>
                  </div>
                </div>
                )}
              </section>

              {/* Step 2 & 3: Classic node delivery/branching OR Native 0-AI Multi-Size Export & Pre-Publish */}
              {selectedIsClassic ? (
                <section className="ums-card">
                  <div className="ums-step-head">
                    <span className="ums-step-title">
                      <span className="ums-step-num">2</span>
                      经典模式成片交付 & 转入版本树迭代
                    </span>
                    <span className="ums-pill is-zero-ai">经典模式记录</span>
                  </div>
                  <p className="muted" style={{ margin: "0 0 10px", fontSize: 12.5, lineHeight: 1.55 }}>
                    {selectedNode.classic_has_presenter_source
                      ? "该数字人成片已持久化保留高清原片（presenter-source.mp4）：可直接关联到待发布任务，或在下方 0 蝉镜费用重新调整包装样式并在本机重新压制。"
                      : "该版本由「经典配音 / 数字人视频」模式生成，支持在此直接选用并关联到待发布任务；若需要 0 AI 换肤或多端尺寸一键导出，可一键转入版本树创建可编辑分支。"}
                  </p>
                  {selectedNode.classic_has_presenter_source && selectedNode.demo_status === "succeeded" && (
                    <div
                      style={{
                        marginBottom: 12,
                        padding: "10px 12px",
                        borderRadius: 10,
                        border: "1px solid #bbf7d0",
                        background: "#f0fdf4",
                        display: "grid",
                        gap: 8,
                      }}
                    >
                      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
                        <strong style={{ fontSize: 12.5, color: "#166534" }}>
                          ⚡ 0 蝉镜费用本机重新包装（复用已保留的高清原片）
                        </strong>
                        <div style={{ display: "flex", gap: 6 }}>
                          <button
                            type="button"
                            className={repkgMode === "enhanced" ? "primary" : "secondary"}
                            style={{ fontSize: 11.5, padding: "3px 10px" }}
                            disabled={Boolean(busyAction)}
                            onClick={() => setRepkgMode("enhanced")}
                          >
                            增强包装
                          </button>
                          <button
                            type="button"
                            className={repkgMode === "classic" ? "primary" : "secondary"}
                            style={{ fontSize: 11.5, padding: "3px 10px" }}
                            disabled={Boolean(busyAction)}
                            onClick={() => setRepkgMode("classic")}
                          >
                            经典包装
                          </button>
                        </div>
                      </div>
                      <div style={{ display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap", fontSize: 12, color: "#14532d" }}>
                        {repkgMode === "enhanced" && (
                          <>
                            <label className="check-row" style={{ margin: 0 }}>
                              <input
                                type="checkbox"
                                checked={repkgCallouts}
                                disabled={Boolean(busyAction)}
                                onChange={(e) => setRepkgCallouts(e.target.checked)}
                              />
                              重点提示贴片
                            </label>
                            <label className="check-row" style={{ margin: 0 }}>
                              <input
                                type="checkbox"
                                checked={repkgLoudnorm}
                                disabled={Boolean(busyAction)}
                                onChange={(e) => setRepkgLoudnorm(e.target.checked)}
                              />
                              -16 LUFS 响度
                            </label>
                            <label className="check-row" style={{ margin: 0 }}>
                              <input
                                type="checkbox"
                                checked={repkgContactSheet}
                                disabled={Boolean(busyAction)}
                                onChange={(e) => setRepkgContactSheet(e.target.checked)}
                              />
                              9 宫格质检图
                            </label>
                          </>
                        )}
                        <label style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                          主题色
                          <input
                            type="color"
                            value={repkgAccent}
                            disabled={Boolean(busyAction)}
                            onChange={(e) => setRepkgAccent(e.target.value)}
                            style={{ width: 24, height: 22, padding: 0, border: "none", background: "transparent", cursor: "pointer" }}
                          />
                        </label>
                        <button
                          type="button"
                          className="primary"
                          style={{ fontSize: 12, padding: "4px 12px", marginLeft: "auto" }}
                          disabled={Boolean(busyAction)}
                          onClick={() => void handleRepackagePresenter(selectedNode)}
                        >
                          {busyAction === "repackage" ? <Loader2 size={13} className="spin" /> : <Zap size={13} />}
                          {busyAction === "repackage" ? "本机重新包装中…" : "复用原片重包装（0 蝉镜费用）"}
                        </button>
                      </div>
                    </div>
                  )}
                  <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 8 }}>
                    {selectedNode.demo_status === "succeeded" && (
                      selectedNode.classic_attached ? (
                        <span className="ums-done-badge" style={{ padding: "5px 10px", fontSize: 12 }}>
                          <CheckCircle2 size={13} /> 已关联为当前待发布成片
                        </span>
                      ) : (
                        <button
                          type="button"
                          className="primary"
                          disabled={Boolean(busyAction)}
                          onClick={() => void handleAttachClassicNode(selectedNode)}
                        >
                          {busyAction === "deliver" ? <Loader2 size={14} className="spin" /> : <CheckCircle2 size={14} />}
                          选用并关联到待发布任务
                        </button>
                      )
                    )}
                    <button
                      type="button"
                      className="secondary"
                      disabled={Boolean(busyAction)}
                      onClick={() => void handleDeriveFromClassic(selectedNode)}
                    >
                      {busyAction === "refine" ? <Loader2 size={14} className="spin" /> : <Sparkles size={14} />}
                      转入版本树继续改版 / 多端导出
                    </button>
                    {onSwitchClassic && (
                      <button
                        type="button"
                        className="text-button"
                        style={{ fontSize: 12 }}
                        onClick={onSwitchClassic}
                      >
                        前往经典页（双屏对比 / A/B 包装对比）
                      </button>
                    )}
                  </div>
                </section>
              ) : (
              <>
              {/* Step 2: 0-AI Multi-Size Formal Export */}
              <section className="ums-card">
                <div className="ums-step-head">
                  <span className="ums-step-title">
                    <span className="ums-step-num">2</span>
                    满意后 → 0 AI 多端一键导出高清正片
                  </span>
                  <button
                    type="button"
                    className="secondary"
                    style={{ fontSize: 11, padding: "3px 8px" }}
                    onClick={() => setShowCustomSize((v) => !v)}
                  >
                    {showCustomSize ? "收起自定义尺寸" : "+ 自定义尺寸"}
                  </button>
                </div>

                <div className="ums-preset-grid">
                  {presets.map((pr: Row) => {
                    const pid = String(pr.id);
                    const doneExp = donePresetMap.get(pid);
                    const checked = checkedPresets.includes(pid);
                    if (doneExp) {
                      return (
                        <div
                          key={pid}
                          className="ums-preset-item is-done"
                          onClick={() => {
                            setPreviewTab(`export:${doneExp.export_id}`);
                            setDeliverExportId(String(doneExp.export_id));
                          }}
                        >
                          <div className="ums-preset-label">
                            <strong>{pr.name}</strong>
                            <small>{pr.width}×{pr.height}</small>
                          </div>
                          <span className="ums-done-badge">
                            <CheckCircle2 size={11} /> 已生成 · 查看
                          </span>
                        </div>
                      );
                    }
                    return (
                      <label key={pid} className={`ums-preset-item${checked ? " is-checked" : ""}`}>
                        <div style={{ display: "flex", gap: 8, alignItems: "flex-start" }}>
                          <input
                            type="checkbox"
                            checked={checked}
                            onChange={(e) => {
                              setCheckedPresets((prev) =>
                                e.target.checked ? [...prev, pid] : prev.filter((x) => x !== pid),
                              );
                            }}
                          />
                          <div className="ums-preset-label">
                            <strong>{pr.name}</strong>
                            <small>{pr.width}×{pr.height}{pr.fps ? ` @ ${pr.fps}fps` : ""}</small>
                          </div>
                        </div>
                      </label>
                    );
                  })}
                </div>

                {showCustomSize && (
                  <div className="ums-custom-size-row">
                    <span>自定义高清规格：</span>
                    <label>
                      宽 <input type="number" min={320} max={3840} value={customWidth} onChange={(e) => setCustomWidth(Number(e.target.value))} />
                    </label>
                    <label>
                      高 <input type="number" min={180} max={3840} value={customHeight} onChange={(e) => setCustomHeight(Number(e.target.value))} />
                    </label>
                    {modality === "video" && (
                      <label>
                        帧率 <input type="number" min={12} max={60} value={customFps} onChange={(e) => setCustomFps(Number(e.target.value))} />
                      </label>
                    )}
                  </div>
                )}

                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
                  {["public", "self"].includes(String(selectedNode.style_overlay?.transition_person || "").toLowerCase()) ? (
                    <span className="muted" style={{ fontSize: 12 }}>
                      {selectedNode.transition_source_cached
                        ? "✅ 本稿件数字人转场原片已留存，本次导出将直接 0 蝉镜费用复用并由本机合片。"
                        : "🎭 导出正片时将并行调云端蝉镜生成数字人转场并持久留存（后续导出其他尺寸或改版均 0 蝉镜费用复用）。"}
                    </span>
                  ) : <span />}
                  <button
                    type="button"
                    className="primary"
                    disabled={pendingExportCount === 0 || Boolean(busyAction) || selectedNode.demo_status === "preparing"}
                    title={selectedNode.demo_status === "preparing" ? "小样仍在云端准备中，请准备完成后再导出正片" : undefined}
                    onClick={handleExportFinals}
                  >
                    {busyAction === "export" ? <Loader2 size={14} className="spin" /> : <Zap size={14} />}
                    {["public", "self"].includes(String(selectedNode.style_overlay?.transition_person || "").toLowerCase())
                      ? (selectedNode.transition_source_cached
                        ? `⚡ 0 蝉镜复用原片 · 导出已选 ${pendingExportCount} 项转场正片`
                        : `🎭 合成数字人转场并导出 ${pendingExportCount} 项正片`)
                      : `⚡ 0 AI 导出已选 ${pendingExportCount} 项高清正式成品`}
                  </button>
                </div>
              </section>

              {/* Step 3: Unified Delivery & Pre-Publish (Guardrail: Demo CANNOT be published directly!) */}
              <section className="ums-card">
                <div className="ums-deliver-bar">
                  <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 8 }}>
                    <span className="ums-step-title">
                      <span className="ums-step-num">3</span>
                      交付与预配置发布
                    </span>
                    {configurableExports.length > 0 ? (
                      <select
                        value={deliverExportId}
                        onChange={(e) => setDeliverExportId(e.target.value)}
                        style={{ minWidth: 230 }}
                      >
                        {configurableExports.map((exp: Row) => (
                          <option key={String(exp.export_id)} value={String(exp.export_id)}>
                            {exp.preset_label}（{exp.platform} · {exp.status === "succeeded" ? "已就绪" : `生成中 ${exp.percent || 10}%`}）
                          </option>
                        ))}
                      </select>
                    ) : (
                      <span className="muted" style={{ fontSize: 12 }}>
                        小样不可直接发布；可点击右侧「生成正片并配置发布」一键提交正式成品并预配发布
                      </span>
                    )}
                  </div>

                  <div className="ums-deliver-actions">
                    {activeDeliverExport ? (
                      <>
                        <button
                          type="button"
                          className="secondary"
                          disabled={activeDeliverExport.status !== "succeeded" || Boolean(busyAction)}
                          title={activeDeliverExport.status !== "succeeded" ? "成片渲染完成后可直接关联资产" : undefined}
                          onClick={() => handleDeliver(false)}
                        >
                          仅关联到待发布任务
                        </button>
                        <button
                          type="button"
                          className="primary"
                          disabled={Boolean(busyAction)}
                          onClick={() => setPublishOpen((v) => !v)}
                        >
                          <Send size={13} />
                          {activeDeliverExport.status === "succeeded" ? "关联并安排发布" : "预配置发布（边生成边排期）"}
                          {publishOpen ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
                        </button>
                      </>
                    ) : (
                      <button
                        type="button"
                        className="primary"
                        disabled={Boolean(busyAction) || selectedNode.demo_status === "preparing" || presets.length === 0}
                        onClick={() => {
                          if (!quickPrePublishPresetId && presets[0]) {
                            setQuickPrePublishPresetId(String(presets[0].id));
                          }
                          setPublishOpen((v) => !v);
                        }}
                      >
                        <Send size={13} />
                        生成正片并配置发布
                        {publishOpen ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
                      </button>
                    )}
                  </div>
                </div>

                {/* Bound Pre-Publish Records Summary */}
                {activeDeliverExport && Array.isArray(activeDeliverExport.pre_publish_targets) && activeDeliverExport.pre_publish_targets.length > 0 && (
                  <div style={{ display: "grid", gap: 6, marginTop: 8 }}>
                    {(activeDeliverExport.pre_publish_targets as Row[]).map((pp: Row) => (
                      <div
                        key={String(pp.target_id)}
                        style={{
                          display: "flex",
                          alignItems: "center",
                          justifyContent: "space-between",
                          gap: 8,
                          padding: "6px 10px",
                          borderRadius: 8,
                          background: pp.status === "BLOCKED_MEDIA_FAILED" ? "#fef2f2" : "#f8fafc",
                          border: pp.status === "BLOCKED_MEDIA_FAILED" ? "1px solid #fecaca" : "1px solid #e2e8f0",
                          fontSize: 12,
                        }}
                      >
                        <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                          <strong>{pp.platform}</strong>
                          <span>{pp.account_name || "默认账号"}</span>
                          <span className="badge">
                            {pp.mode === "publish" ? "自动发布" : "推送草稿箱"}
                          </span>
                          <span className={`badge ${pp.status === "QUEUED" ? "good" : pp.status === "BLOCKED_MEDIA_FAILED" ? "bad" : "warn"}`}>
                            {pp.status === "WAITING_MEDIA"
                              ? "等待成片就绪"
                              : pp.status === "QUEUED"
                                ? "已进入正式发布队列"
                                : pp.status === "BLOCKED_MEDIA_FAILED"
                                  ? "成片异常已阻塞"
                                  : pp.status === "MISSED"
                                    ? "超期未发"
                                    : String(pp.status)}
                          </span>
                          {pp.blocked_reason && <small style={{ color: "#b91c1c" }}>{String(pp.blocked_reason)}</small>}
                        </div>
                        {(pp.status === "WAITING_MEDIA" || pp.status === "BLOCKED_MEDIA_FAILED") && (
                          <button
                            type="button"
                            className="text-button danger"
                            style={{ fontSize: 11.5 }}
                            disabled={Boolean(busyAction)}
                            onClick={() => void handleCancelPrePublish(String(activeDeliverExport.export_id), String(pp.target_id))}
                          >
                            取消预配
                          </button>
                        )}
                      </div>
                    ))}
                  </div>
                )}

                {publishOpen && (activeDeliverExport || presets.length > 0) && (
                  <div className="ums-publish-drawer">
                    <div className="ums-publish-grid">
                      {!activeDeliverExport && (
                        <label style={{ display: "grid", gap: 4, fontSize: 12 }}>
                          <span>自动创建正式成品规格</span>
                          <select
                            value={quickPrePublishPresetId || String(presets[0]?.id || "")}
                            onChange={(e) => setQuickPrePublishPresetId(e.target.value)}
                          >
                            {presets.map((pr: Row) => (
                              <option key={String(pr.id)} value={String(pr.id)}>
                                {pr.name}（{pr.width}×{pr.height}）
                              </option>
                            ))}
                          </select>
                        </label>
                      )}
                      <label style={{ display: "grid", gap: 4, fontSize: 12 }}>
                        <span>自动锁定发布渠道</span>
                        <input type="text" value={`${lockedPlatform}（按所选成品规格锁定）`} readOnly />
                      </label>
                      <label style={{ display: "grid", gap: 4, fontSize: 12 }}>
                        <span>选择「{lockedPlatform}」发布账号</span>
                        <select
                          value={selectedAccountId}
                          onChange={(e) => setSelectedAccountId(e.target.value)}
                          disabled={filteredAccounts.length === 0}
                        >
                          {filteredAccounts.length === 0 ? (
                            <option value="">
                              {lockedPlatform === "朋友圈" ? "朋友圈人工发布任务" : `暂无已授权的${lockedPlatform}账号`}
                            </option>
                          ) : (
                            filteredAccounts.map((a) => (
                              <option key={String(a.id)} value={String(a.id)}>
                                {a.nickname || a.account_name || a.id}
                              </option>
                            ))
                          )}
                        </select>
                      </label>
                      <label style={{ display: "grid", gap: 4, fontSize: 12 }}>
                        <span>发布时间（影响渲染防迟到调度优先级）</span>
                        <div style={{ display: "flex", gap: 6 }}>
                          <select value={publishMode} onChange={(e) => setPublishMode(e.target.value as "now" | "scheduled")} style={{ width: 92 }}>
                            <option value="scheduled">定时</option>
                            <option value="now">就绪即发</option>
                          </select>
                          {publishMode === "scheduled" && (
                            <input type="datetime-local" value={plannedAt} onChange={(e) => setPlannedAt(e.target.value)} style={{ flex: 1 }} />
                          )}
                        </div>
                      </label>
                    </div>
                    <label
                      style={{
                        display: "inline-flex",
                        alignItems: "center",
                        gap: 6,
                        fontSize: 12,
                        color: "#334155",
                        marginTop: 6,
                      }}
                    >
                      <input
                        type="checkbox"
                        checked={lockedPlatform === "公众号" ? false : autoPublishChecked}
                        disabled={lockedPlatform === "公众号"}
                        onChange={(e) => setAutoPublishChecked(e.target.checked)}
                      />
                      <span>
                        {lockedPlatform === "公众号"
                          ? "公众号固定推送草稿箱（并自动托管上传服务端资产）"
                          : "成片自动质检通过后自动按计划发布（不勾选则默认安全推送至平台草稿箱）"}
                      </span>
                    </label>
                    <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, marginTop: 8 }}>
                      <button type="button" className="secondary" onClick={() => setPublishOpen(false)}>
                        取消
                      </button>
                      <button
                        type="button"
                        className="primary"
                        disabled={Boolean(busyAction)}
                        onClick={() =>
                          void handlePrePublish(
                            activeDeliverExport,
                            !activeDeliverExport ? (quickPrePublishPresetId || String(presets[0]?.id || "")) : undefined,
                          )
                        }
                      >
                        {busyAction === "deliver_schedule" ? <Loader2 size={14} className="spin" /> : <Send size={13} />}
                        {activeDeliverExport
                          ? autoPublishChecked && lockedPlatform !== "公众号"
                            ? `确认预配「${lockedPlatform}」自动发布`
                            : `确认预配推送「${lockedPlatform}」草稿箱`
                          : `生成正片并配置「${lockedPlatform}」${autoPublishChecked && lockedPlatform !== "公众号" ? "自动发布" : "草稿箱"}`}
                      </button>
                    </div>
                  </div>
                )}
              </section>
              </>
              )}
            </div>
          )}
        </div>
      )}

      {/* Unified Visual Template Picker Modal (shared with Skill Studio!) */}
      <WorkshopTemplatePickerModal
        open={pickerOpen}
        mode="creator"
        items={templates}
        selectedId={selectedSkillId || String(selectedTemplate?.id || "")}
        initialInputFilter="text"
        customerCount={templates.filter((t) => Boolean(t.is_customer_skill)).length}
        onClose={() => setPickerOpen(false)}
        onConfirm={(item) => {
          const nextId = String(item.id);
          setSelectedSkillId(nextId);
          const { variant } = splitTemplateId(nextId);
          const eng = inferSelectedEngine(nextId);
          if (eng === "pixel" && variant) setPixelVariant(variant);
          if (eng === "lanshu" && variant) setLanshuVariant(variant);
          if (modality === "video") {
            setTargetAspect(eng ? "16:9" : "9:16");
          } else if (variant === "moments_card") {
            setTargetAspect("1:1");
          } else if (variant === "wechat_full") {
            setTargetAspect("2.35:1");
          } else {
            setTargetAspect("3:4");
          }
          if (eng === "framevideo" && audioProvider === "custom_audio") {
            setAudioProvider("minimax");
            setVoiceChoice("minimax");
          }
          setPickerOpen(false);
        }}
      />

      <ImageLightbox image={lightbox} onClose={() => setLightbox(null)} />
    </div>
  );
}
