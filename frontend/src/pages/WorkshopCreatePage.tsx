import { useCallback, useEffect, useMemo, useState } from "react";
import {
  BookmarkPlus,
  CalendarClock,
  CheckCircle2,
  Clock,
  Eye,
  FileText,
  Film,
  Image as ImageIcon,
  Layers,
  LayoutGrid,
  Loader2,
  Lock,
  Maximize2,
  Palette,
  RefreshCw,
  Send,
  Upload,
  Wand2,
  X,
} from "lucide-react";
import { api, del, issueLocalAgentTicket, post, type LocalAgentTicket, type Row } from "../api";
import WorkshopTemplatePickerModal from "../components/WorkshopTemplatePickerModal";
import type { Ctx } from "../context";
import "./WorkshopCreate.css";

type ContentInputType = "text" | "image" | "video";

const CHANNEL_LABELS: Record<string, string> = {
  xiaohongshu: "小红书",
  douyin: "抖音",
  channels: "视频号",
  wechat_channels: "视频号",
  wechat_mp: "公众号",
  moments: "朋友圈",
  universal: "全平台",
};

const PRESET_TO_PLATFORM: Record<string, string> = {
  xhs_cards_3x4: "xiaohongshu",
  xhs_video_1080p: "xiaohongshu",
  douyin_portrait_1080p: "douyin",
  wechat_mp_cover: "wechat_mp",
  channels_portrait_1080p: "wechat_channels",
  channels_landscape_1080p: "wechat_channels",
  moments_square_1x1: "moments",
};

const DEFAULT_PUBLISH_PLATFORMS: Row[] = [
  { id: "xiaohongshu", label: "小红书", modalities: ["image", "video", "text"] },
  { id: "douyin", label: "抖音", modalities: ["video", "image"] },
  { id: "wechat_mp", label: "微信公众号", modalities: ["image", "text"] },
  { id: "wechat_channels", label: "微信视频号", modalities: ["video", "image"] },
  { id: "moments", label: "朋友圈", modalities: ["image", "text", "video"] },
];

function inferPublishContentType(job: Row | null): { id: "video" | "image_text" | "article"; label: string; modality: "video" | "image" | "text" } {
  const outs: Row[] = Array.isArray(job?.outputs) ? job.outputs : [];
  if (outs.some((o) => o.modality === "video") || job?.primary_modality === "video") {
    return { id: "video", label: "视频", modality: "video" };
  }
  if (outs.some((o) => o.modality === "image") || job?.primary_modality === "image") {
    return { id: "image_text", label: "图文", modality: "image" };
  }
  return { id: "article", label: "纯文本 / 文章", modality: "text" };
}

function inferLockedPlatform(job: Row | null): string | null {
  if (!job) return null;
  const preset = String(job.platform_preset || job.render_spec?.platform_preset || "");
  return PRESET_TO_PLATFORM[preset] || null;
}

function isFormalFinalJob(job: Row | null): boolean {
  if (!job) return false;
  if (job.execution_mode === "cloud_only") return true;
  return job.render_tier === "final";
}

function cleanTemplateName(raw: unknown): string {
  return String(raw || "")
    .replace(/[（(]副本[^）)]*[）)]/g, "")
    .replace(/\s*[·•]\s*(本机\s*FFmpeg|本机无头渲染|本机执行|试跑验收样片|视觉解析\s*\+\s*本机高保真渲染)/g, "")
    .trim();
}

function defaultTomorrowTime(): string {
  const d = new Date(Date.now() + 24 * 3600 * 1000);
  d.setHours(9, 30, 0, 0);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function isTicketUsable(tk?: LocalAgentTicket | null): boolean {
  if (!tk || !tk.ticket) return false;
  if (!tk.expires_at) return true;
  const expMs = Date.parse(tk.expires_at);
  if (Number.isNaN(expMs)) return true;
  return expMs - Date.now() > 45_000;
}

function outputPreviewUrl(
  out: Row,
  tickets: Record<string, LocalAgentTicket>,
  fallbackNodeId: string,
  cacheBust?: number,
): string {
  if (out.asset_url) return String(out.asset_url);
  const nid = String(out.node_id || fallbackNodeId || "");
  const tk = tickets[nid];
  if (tk && out.local_asset_id) {
    const port = Number(tk.local_port || out.local_port || 18899);
    const v = cacheBust ? `&_v=${cacheBust}` : "";
    return `http://127.0.0.1:${port}/local/workshop/preview/${encodeURIComponent(String(out.local_asset_id))}?ticket=${encodeURIComponent(tk.ticket)}${v}`;
  }
  return "";
}

function matchesInputType(tpl: Row, inputFilter: string): boolean {
  if (inputFilter === "all") return true;
  const mods = (tpl.tags?.input_modalities || []).map((m: string) => String(m || "").toLowerCase());
  if (mods.length === 0) return inputFilter === "text";
  if (inputFilter === "video") {
    return mods.some((m: string) => m.includes("video") || m.includes("audio"));
  }
  if (inputFilter === "image") {
    return mods.some((m: string) => m.includes("image") || m.includes("photo"));
  }
  return mods.some((m: string) => m.includes("text") || m.includes("copy") || m.includes("script"));
}

function matchesOutputType(tpl: Row, outputFilter: string): boolean {
  if (outputFilter === "all") return true;
  const mods = (tpl.tags?.output_modalities || []).map((m: string) => String(m || "").toLowerCase());
  if (outputFilter === "text") {
    return mods.some((m: string) => m.includes("text") || m.includes("copy") || m.includes("script") || m.includes("transcript"));
  }
  if (outputFilter === "image") {
    return mods.some((m: string) => m.includes("image") || m.includes("card") || m.includes("cover") || m.includes("poster"));
  }
  if (outputFilter === "video") {
    return mods.some((m: string) => m.includes("video"));
  }
  return true;
}

function primaryOutputLabel(tpl: Row): string {
  const mods = (tpl.tags?.output_modalities || []).map((m: string) => String(m || "").toLowerCase());
  if (mods.some((m: string) => m.includes("video"))) return "视频";
  if (mods.some((m: string) => m.includes("image") || m.includes("card") || m.includes("cover"))) return "图片";
  return "文字";
}

function inputLabels(tpl: Row): string[] {
  const mods = (tpl.tags?.input_modalities || []).map((m: string) => String(m || "").toLowerCase());
  const out = new Set<string>();
  for (const m of mods) {
    if (m.includes("text") || m.includes("copy")) out.add("文字");
    else if (m.includes("image")) out.add("图片");
    else if (m.includes("video")) out.add("视频");
    else if (m.includes("audio")) out.add("音频");
  }
  return out.size > 0 ? Array.from(out) : ["文字"];
}

function defaultPresetsForTemplate(tpl: Row | null, allPresets: Row[]): string[] {
  if (!tpl) return [];
  const outKind = primaryOutputLabel(tpl);
  const matched = allPresets.filter((p) => (outKind === "视频" ? p.modality === "video" : p.modality === "image"));
  return matched.slice(0, 2).map((p) => String(p.id));
}

function getDemoCover(tpl: Row | null): { kind: "image" | "text"; url?: string; isVideo?: boolean; title?: string; text?: string } {
  const demo = tpl?.default_demo;
  const outs: Row[] = Array.isArray(demo?.outputs) ? demo.outputs : [];
  const vid = outs.find((o) => o.modality === "video" && o.asset_url);
  const img = outs.find((o) => o.modality === "image" && o.asset_url);
  const isVideo = Boolean(vid) || Boolean(tpl && primaryOutputLabel(tpl) === "视频");
  const dedicatedCover = String(demo?.cover?.asset_url || "").trim();
  if (dedicatedCover) return { kind: "image", url: dedicatedCover, isVideo, title: String(demo?.title || "") };
  const posterUrl = String(vid?.poster_url || vid?.thumb_url || "").trim();
  if (posterUrl) return { kind: "image", url: posterUrl, isVideo: true, title: String(vid?.title || demo?.title || "") };
  if (img) return { kind: "image", url: String(img.asset_url), isVideo, title: String(img.title || demo?.title || "") };
  const txt = outs.find((o) => o.text);
  return {
    kind: "text",
    isVideo,
    title: String(demo?.title || cleanTemplateName(tpl?.name)),
    text: String(txt?.text || tpl?.description || "精选内容创作模板"),
  };
}

export default function WorkshopCreatePage({ me, notify }: Ctx) {
  const [loading, setLoading] = useState(true);
  const [overview, setOverview] = useState<Row | null>(null);
  const [drafts, setDrafts] = useState<Row[]>([]);
  const [mediaPool, setMediaPool] = useState<Row[]>([]);
  const [queueData, setQueueData] = useState<Row | null>(null);
  const [queueOpen, setQueueOpen] = useState(true);
  const [showAllDone, setShowAllDone] = useState(false);
  const [publishTargets, setPublishTargets] = useState<{ platforms: Row[]; accounts: Row[] }>({
    platforms: [],
    accounts: [],
  });
  const [scheduledList, setScheduledList] = useState<Row[]>([]);

  // Step 1: Content Input Type + Content + Selected Template + Style
  const [contentType, setContentType] = useState<ContentInputType>("text");
  const [title, setTitle] = useState("");
  const [sourceText, setSourceText] = useState("");
  const [selectedMediaRefId, setSelectedMediaRefId] = useState("");
  const [selectedTemplateId, setSelectedTemplateId] = useState("workshop-social-card-local");
  const [primaryColor, setPrimaryColor] = useState("#22509E");
  const [toneMode, setToneMode] = useState<"auto" | "light" | "dark">("light");
  const [styleRef, setStyleRef] = useState<Row | null>(null);
  const [uploadingRef, setUploadingRef] = useState(false);
  const [upfrontIdea, setUpfrontIdea] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [actionError, setActionError] = useState("");

  // Template Selector Modal State (uses shared WorkshopTemplatePickerModal)
  const [pickerOpen, setPickerOpen] = useState(false);
  const [inspectTemplateId, setInspectTemplateId] = useState<string>("workshop-social-card-local");

  // Fullscreen Image Lightbox
  const [lightbox, setLightbox] = useState<{ url: string; title: string } | null>(null);

  // Step 2: Active Job Preview & Refine & Save Template
  const [activeJobId, setActiveJobId] = useState("");
  const [activeJob, setActiveJob] = useState<Row | null>(null);
  const [restoredFromJobId, setRestoredFromJobId] = useState("");
  const [previewTickets, setPreviewTickets] = useState<Record<string, LocalAgentTicket>>({});
  const [refineText, setRefineText] = useState("");
  const [refining, setRefining] = useState(false);
  const [savingTpl, setSavingTpl] = useState(false);
  const [tplName, setTplName] = useState("");
  const [showSaveTpl, setShowSaveTpl] = useState(false);

  // Step 3: Multi-platform Final Generation + In-Page Final Viewer
  const [selectedPresets, setSelectedPresets] = useState<string[]>([]);
  const [exportingMulti, setExportingMulti] = useState(false);
  const [showCustomExport, setShowCustomExport] = useState(false);
  const [customWidth, setCustomWidth] = useState("1080");
  const [customHeight, setCustomHeight] = useState("1440");
  const [customQuality, setCustomQuality] = useState<"fast" | "standard" | "high">("standard");
  const [selectedFinalJobId, setSelectedFinalJobId] = useState("");
  const [selectedFinalJobDetail, setSelectedFinalJobDetail] = useState<Row | null>(null);
  const [viewingJobId, setViewingJobId] = useState("");
  const [viewingJobDetail, setViewingJobDetail] = useState<Row | null>(null);
  const [highlightedPresetId, setHighlightedPresetId] = useState("");
  const [localMediaErrors, setLocalMediaErrors] = useState<Record<string, "file_deleted" | "agent_unreachable">>({});
  const [retriedTicketKeys, setRetriedTicketKeys] = useState<Record<string, number>>({});
  const [viewNonce, setViewNonce] = useState(1);

  // Step 4: Scheduled Publish (strictly bound to selected in-page formal final!)
  const [pubPlatform, setPubPlatform] = useState("xiaohongshu");
  const [pubAccountId, setPubAccountId] = useState("");
  const [pubTime, setPubTime] = useState(defaultTomorrowTime);
  const [pubTitle, setPubTitle] = useState("");
  const [pubCaption, setPubCaption] = useState("");
  const [scheduling, setScheduling] = useState(false);

  const loadAll = useCallback(async () => {
    try {
      const [ov, inp, q, pt, sp] = await Promise.all([
        api<Row>("/admin/local-workshop/overview"),
        api<Row>("/admin/local-workshop/inputs"),
        api<Row>("/admin/local-workshop/queue"),
        api<Row>("/admin/local-workshop/publish-targets"),
        api<Row>("/admin/local-workshop/scheduled-publishes"),
      ]);
      setOverview(ov);
      setDrafts(Array.isArray(inp?.texts) ? inp.texts : []);
      setMediaPool(Array.isArray(inp?.media) ? inp.media : []);
      setQueueData(q);
      setPublishTargets({
        platforms: Array.isArray(pt?.platforms) ? pt.platforms : [],
        accounts: Array.isArray(pt?.accounts) ? pt.accounts : [],
      });
      setScheduledList(Array.isArray(sp?.items) ? sp.items : []);
      if (!activeJobId && Array.isArray(q?.recent_done) && q.recent_done.length > 0) {
        const firstDone = q.recent_done.find((j: Row) => j.status === "succeeded");
        if (firstDone?.job_id) setActiveJobId(String(firstDone.job_id));
      }
    } catch (err) {
      notify(err instanceof Error ? err.message : "加载创作工作台失败");
    } finally {
      setLoading(false);
    }
  }, [activeJobId, notify]);

  const refreshQueue = useCallback(async () => {
    try {
      const q = await api<Row>("/admin/local-workshop/queue");
      setQueueData(q);
      if (activeJobId) {
        const j = await api<Row>(`/admin/local-workshop/jobs/${encodeURIComponent(activeJobId)}`);
        setActiveJob(j);
      }
    } catch {
      /* ignore transient poll */
    }
  }, [activeJobId]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const activeCount = Number(queueData?.summary?.active_total || 0);
  useEffect(() => {
    const ms = activeCount > 0 ? 1800 : 6000;
    const timer = window.setInterval(() => void refreshQueue(), ms);
    return () => window.clearInterval(timer);
  }, [activeCount, refreshQueue]);

  const restoreInputsFromJob = useCallback(
    (j: Row) => {
      if (!j || !j.job_id) return;
      const snap: Row = j.input_snapshot || {};
      const opts: Row = snap.options || {};
      const ovStyle: Row = j.applied_overlay?.style_overrides || {};

      // 1. Restore title & source text
      const nextTitle = String(snap.title || j.title || "");
      const nextText = String(snap.source_text || "");
      const nextMediaRef = String(snap.media_ref_id || "");
      setTitle(nextTitle);
      setSourceText(nextText);
      setSelectedMediaRefId(nextMediaRef);

      // 2. Restore content input modality (video / image / text)
      const localPath = String(snap.local_file_path || "").toLowerCase();
      if (nextMediaRef || localPath) {
        const matchedMedia = mediaPool.find((m) => String(m.ref_id) === nextMediaRef);
        const isImg =
          matchedMedia?.modality === "image" ||
          /\.(png|jpg|jpeg|webp)$/.test(localPath);
        setContentType(isImg ? "image" : "video");
      } else if (opts.style_ref_id && !nextText) {
        setContentType("image");
      } else {
        setContentType("text");
      }

      // 3. Restore originally chosen template (so user can immediately see it or switch to another template!)
      if (j.skill_id) {
        setSelectedTemplateId(String(j.skill_id));
      }

      // 4. Restore brand color, tone, upfront idea & style reference
      const pColor = String(opts.primary_color || ovStyle.primary_color || "");
      if (pColor) setPrimaryColor(pColor);
      const tMode = String(opts.tone_mode || ovStyle.tone_mode || "");
      if (tMode === "light" || tMode === "dark" || tMode === "auto") {
        setToneMode(tMode);
      }
      setUpfrontIdea(String(snap.initial_feedback || ""));
      if (opts.style_ref_id) {
        setStyleRef({ ref_id: String(opts.style_ref_id), primary_color: pColor || primaryColor, tone_mode: tMode || toneMode });
      } else {
        setStyleRef(null);
      }

      setRestoredFromJobId(String(j.job_id));
    },
    [mediaPool, primaryColor, toneMode],
  );

  const handleSelectQueueJob = useCallback(
    async (j: Row) => {
      const jid = String(j.job_id || "");
      if (!jid) return;
      setActiveJobId(jid);
      setViewingJobId(jid);
      setHighlightedPresetId(String(j.platform_preset || j.render_spec?.platform_preset || ""));
      setSelectedFinalJobId(isFormalFinalJob(j) ? jid : "");
      try {
        const fullJob = await api<Row>(`/admin/local-workshop/jobs/${encodeURIComponent(jid)}`);
        setActiveJob(fullJob);
        setViewingJobDetail(fullJob);
        restoreInputsFromJob(fullJob);
      } catch {
        /* ignore transient error */
      }
    },
    [restoreInputsFromJob],
  );

  useEffect(() => {
    if (!activeJobId) return;
    api<Row>(`/admin/local-workshop/jobs/${encodeURIComponent(activeJobId)}`)
      .then((j) => {
        setActiveJob(j);
        // Auto-restore inputs on initial page open when form is still completely empty
        if (!restoredFromJobId && !title && !sourceText && !selectedMediaRefId) {
          restoreInputsFromJob(j);
        }
      })
      .catch(() => {});
  }, [activeJobId, restoredFromJobId, title, sourceText, selectedMediaRefId, restoreInputsFromJob]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        if (lightbox) setLightbox(null);
        else if (pickerOpen) setPickerOpen(false);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [lightbox, pickerOpen]);

  const allTemplates: Row[] = useMemo(() => {
    const base = Array.isArray(overview?.skills) ? overview.skills : [];
    const mine = Array.isArray(overview?.customer_skills) ? overview.customer_skills : [];
    return [...mine, ...base];
  }, [overview]);

  const selectedTemplate: Row | null = useMemo(
    () => allTemplates.find((t) => t.id === selectedTemplateId) || allTemplates[0] || null,
    [allTemplates, selectedTemplateId],
  );

  const primaryNodeId = useMemo(() => {
    const nodes: Row[] = Array.isArray(overview?.nodes) ? overview.nodes : [];
    const ready = nodes.find((n) => n.reachable && n.workshop_ready) || nodes.find((n) => n.reachable) || nodes[0];
    return String(ready?.id || "");
  }, [overview]);

  const refreshNodeTicket = useCallback(async (nodeId: string): Promise<LocalAgentTicket | null> => {
    if (!nodeId) return null;
    try {
      const tk = await issueLocalAgentTicket(nodeId);
      setPreviewTickets((prev) => ({ ...prev, [nodeId]: tk }));
      return tk;
    } catch {
      return null;
    }
  }, []);

  // Issue & proactively auto-renew local preview ticket before its 3-minute TTL expires!
  useEffect(() => {
    const targetNid = String(viewingJobDetail?.node_id || activeJob?.node_id || primaryNodeId || "");
    if (!targetNid) return;
    if (!isTicketUsable(previewTickets[targetNid])) {
      void refreshNodeTicket(targetNid);
    }
    const timer = window.setInterval(() => {
      setPreviewTickets((cur) => {
        if (!isTicketUsable(cur[targetNid])) {
          void refreshNodeTicket(targetNid);
        }
        return cur;
      });
    }, 30_000);
    return () => window.clearInterval(timer);
  }, [viewingJobDetail?.node_id, activeJob?.node_id, primaryNodeId, previewTickets, refreshNodeTicket]);

  // Reset per-file local error badges & bump cache-bust nonce whenever viewingJob changes
  // so deleted local files are NEVER served from browser memory cache!
  useEffect(() => {
    setLocalMediaErrors({});
    setRetriedTicketKeys({});
    setViewNonce((n) => n + 1);
  }, [viewingJobId, activeJobId]);

  const handleLocalMediaError = useCallback(
    async (errKey: string, out: Row, nodeId: string) => {
      if (!out.local_asset_id || out.asset_url) return;
      const nid = String(out.node_id || nodeId || "");
      const curTk = previewTickets[nid];
      const probeUrl = curTk
        ? `http://127.0.0.1:${Number(curTk.local_port || out.local_port || 18899)}/local/workshop/preview/${encodeURIComponent(String(out.local_asset_id))}?ticket=${encodeURIComponent(curTk.ticket)}&probe=1`
        : "";
      try {
        if (probeUrl) {
          const resp = await fetch(probeUrl, { method: "GET" });
          if (resp.status === 403 && (retriedTicketKeys[errKey] || 0) < 1) {
            setRetriedTicketKeys((prev) => ({ ...prev, [errKey]: (prev[errKey] || 0) + 1 }));
            const fresh = await refreshNodeTicket(nid);
            if (fresh) {
              setLocalMediaErrors((prev) => {
                const next = { ...prev };
                delete next[errKey];
                return next;
              });
              return;
            }
          }
          if (resp.status === 404) {
            setLocalMediaErrors((prev) => ({ ...prev, [errKey]: "file_deleted" }));
            return;
          }
        }
        if ((retriedTicketKeys[errKey] || 0) < 1 && nid) {
          setRetriedTicketKeys((prev) => ({ ...prev, [errKey]: (prev[errKey] || 0) + 1 }));
          const fresh = await refreshNodeTicket(nid);
          if (fresh) return;
        }
        setLocalMediaErrors((prev) => ({ ...prev, [errKey]: "agent_unreachable" }));
      } catch {
        setLocalMediaErrors((prev) => ({ ...prev, [errKey]: "agent_unreachable" }));
      }
    },
    [previewTickets, retriedTicketKeys, refreshNodeTicket],
  );

  const allPresets: Row[] = useMemo(
    () => (Array.isArray(overview?.platform_export_presets) ? overview.platform_export_presets : []),
    [overview],
  );

  const compatiblePresets: Row[] = useMemo(() => {
    const mod = String(activeJob?.primary_modality || "");
    if (!mod || mod === "text") return allPresets.filter((p) => p.modality === "image");
    return allPresets.filter((p) => p.modality === mod);
  }, [activeJob, allPresets]);

  // All jobs in queue & history (used to aggregate formal finals for THIS page's current work group ONLY)
  const runningList: Row[] = useMemo(() => (Array.isArray(queueData?.running) ? queueData.running : []), [queueData]);
  const queuedList: Row[] = useMemo(() => (Array.isArray(queueData?.queued) ? queueData.queued : []), [queueData]);
  const recentDone: Row[] = useMemo(() => (Array.isArray(queueData?.recent_done) ? queueData.recent_done : []), [queueData]);

  const rootWorkGroupId = useMemo(
    () => String(activeJob?.parent_demo_job_id || activeJob?.job_id || ""),
    [activeJob],
  );

  // All results in THIS work group (Demo preview + all formal finals) for unified Step 2 showcase
  const workGroupJobs: Row[] = useMemo(() => {
    if (!rootWorkGroupId) return activeJob ? [activeJob] : [];
    const seen = new Set<string>();
    const demos: Row[] = [];
    const finals: Row[] = [];
    const candidates: Row[] = [...runningList, ...queuedList, ...recentDone];
    if (activeJob) candidates.unshift(activeJob);
    for (const j of candidates) {
      const jid = String(j.job_id || "");
      if (!jid || seen.has(jid)) continue;
      if (j.status === "cancelled") continue;
      const belongs = jid === rootWorkGroupId || String(j.parent_demo_job_id || "") === rootWorkGroupId;
      if (!belongs) continue;
      seen.add(jid);
      if (isFormalFinalJob(j)) finals.push(j);
      else demos.push(j);
    }
    return [...demos, ...finals];
  }, [rootWorkGroupId, runningList, queuedList, recentDone, activeJob]);

  // Formal final jobs belonging ONLY to the current content work group (NEVER Demo previews, NEVER unrelated tasks!)
  const pageFinalJobs: Row[] = useMemo(
    () => workGroupJobs.filter((j) => isFormalFinalJob(j)),
    [workGroupJobs],
  );

  // Unified currently-viewed job in Step 2 (can be the Demo preview OR any generated formal final!)
  const viewingJob: Row | null = useMemo(() => {
    const targetId = viewingJobId || String(activeJob?.job_id || "");
    const picked =
      workGroupJobs.find((j) => String(j.job_id) === targetId) ||
      activeJob ||
      workGroupJobs[0] ||
      null;
    if (!picked) return null;
    if (viewingJobDetail && String(viewingJobDetail.job_id) === String(picked.job_id)) {
      return viewingJobDetail;
    }
    if (activeJob && String(activeJob.job_id) === String(picked.job_id)) {
      return activeJob;
    }
    return picked;
  }, [viewingJobId, workGroupJobs, activeJob, viewingJobDetail]);

  // Hydrate full detail whenever viewingJob changes
  useEffect(() => {
    const vid = String(viewingJob?.job_id || "");
    if (!vid) {
      setViewingJobDetail(null);
      return;
    }
    if (viewingJobDetail && String(viewingJobDetail.job_id) === vid && Array.isArray(viewingJobDetail.outputs) && viewingJobDetail.outputs.length > 0 && viewingJobDetail.status === viewingJob?.status) {
      return;
    }
    api<Row>(`/admin/local-workshop/jobs/${encodeURIComponent(vid)}`)
      .then((full) => setViewingJobDetail(full))
      .catch(() => {});
  }, [viewingJob?.job_id, viewingJob?.status, viewingJobDetail]);

  // Map platform_preset -> existing generated/running final job (blocks re-checking already-generated specs!)
  // Pass 1: exact platform_preset match; Pass 2: dimension match for generic/custom formal finals (e.g. 1080×1920)
  const generatedByPreset: Record<string, Row> = useMemo(() => {
    const map: Record<string, Row> = {};
    const validFinals = pageFinalJobs.filter(
      (fj) => fj.status !== "failed" && fj.status !== "cancelled" && fj.status !== "expired",
    );
    // Pass 1: explicit platform_preset matches
    for (const fj of validFinals) {
      const preset = String(fj.platform_preset || fj.render_spec?.platform_preset || "");
      if (preset && !map[preset]) {
        map[preset] = fj;
      }
    }
    // Pass 2: generic formal finals without platform_preset match compatible presets of identical dimensions
    for (const fj of validFinals) {
      const preset = String(fj.platform_preset || fj.render_spec?.platform_preset || "");
      if (preset) continue;
      const outputs: Row[] = Array.isArray(fj.outputs) ? fj.outputs : [];
      const firstMedia = outputs.find((o) => o.width && o.height);
      const w = Number(fj.render_spec?.width || firstMedia?.width || 0);
      const h = Number(fj.render_spec?.height || firstMedia?.height || 0);
      if (!w || !h) continue;
      for (const p of compatiblePresets) {
        const pid = String(p.id);
        if (!map[pid] && Number(p.width) === w && Number(p.height) === h) {
          map[pid] = fj;
        }
      }
    }
    return map;
  }, [pageFinalJobs, compatiblePresets]);

  // STRICT effective selection: ONLY presets visible in current modality AND NOT yet generated!
  const effectiveSelectedPresets: string[] = useMemo(() => {
    const compatSet = new Set(compatiblePresets.map((p) => String(p.id)));
    return selectedPresets.filter((id) => compatSet.has(id) && !generatedByPreset[id]);
  }, [selectedPresets, compatiblePresets, generatedByPreset]);

  // Clean stale preset IDs whenever activeJob modality or generated presets change
  useEffect(() => {
    if (effectiveSelectedPresets.length !== selectedPresets.length) {
      setSelectedPresets(effectiveSelectedPresets);
    }
  }, [effectiveSelectedPresets, selectedPresets.length]);

  // Active selected formal final for in-page viewing & Step 4 Publishing
  const selectedFinalJob: Row | null = useMemo(() => {
    const succeededFinals = pageFinalJobs.filter((j) => j.status === "succeeded");
    if (succeededFinals.length === 0) return null;
    const picked =
      succeededFinals.find((j) => String(j.job_id) === selectedFinalJobId) ||
      (activeJob && isFormalFinalJob(activeJob) && activeJob.status === "succeeded" ? activeJob : null) ||
      succeededFinals[0];
    if (selectedFinalJobDetail && String(selectedFinalJobDetail.job_id) === String(picked.job_id)) {
      return selectedFinalJobDetail;
    }
    return picked;
  }, [pageFinalJobs, selectedFinalJobId, activeJob, selectedFinalJobDetail]);

  // Hydrate full detail (outputs + tickets) whenever selectedFinalJob changes
  useEffect(() => {
    const fid = String(selectedFinalJob?.job_id || "");
    if (!fid) {
      setSelectedFinalJobDetail(null);
      return;
    }
    if (selectedFinalJobDetail && String(selectedFinalJobDetail.job_id) === fid && Array.isArray(selectedFinalJobDetail.outputs) && selectedFinalJobDetail.outputs.length > 0) {
      return;
    }
    api<Row>(`/admin/local-workshop/jobs/${encodeURIComponent(fid)}`)
      .then((full) => setSelectedFinalJobDetail(full))
      .catch(() => {});
  }, [selectedFinalJob?.job_id, selectedFinalJobDetail]);

  // Auto-sync Step 4 Platform, Content Type, Title & Account whenever selectedFinalJob changes!
  const selectedFinalContentType = useMemo(() => inferPublishContentType(selectedFinalJob), [selectedFinalJob]);
  const lockedPlatformForFinal = useMemo(() => inferLockedPlatform(selectedFinalJob), [selectedFinalJob]);

  const availablePlatformsForFinal: Row[] = useMemo(() => {
    const allP = publishTargets.platforms.length > 0 ? publishTargets.platforms : DEFAULT_PUBLISH_PLATFORMS;
    if (lockedPlatformForFinal) {
      return allP.filter((p) => String(p.id) === lockedPlatformForFinal);
    }
    return allP.filter((p) => !Array.isArray(p.modalities) || p.modalities.includes(selectedFinalContentType.modality));
  }, [publishTargets.platforms, lockedPlatformForFinal, selectedFinalContentType.modality]);

  useEffect(() => {
    if (!selectedFinalJob) return;
    setPubTitle(String(selectedFinalJob.title || ""));
    if (lockedPlatformForFinal) {
      setPubPlatform(lockedPlatformForFinal);
      setPubAccountId("");
    } else if (availablePlatformsForFinal.length > 0 && !availablePlatformsForFinal.some((p) => String(p.id) === pubPlatform)) {
      setPubPlatform(String(availablePlatformsForFinal[0].id));
      setPubAccountId("");
    }
  }, [selectedFinalJob?.job_id, lockedPlatformForFinal, availablePlatformsForFinal]);

  const openTemplatePicker = (inspectId?: string) => {
    setInspectTemplateId(inspectId || selectedTemplate?.id || "");
    setPickerOpen(true);
  };

  const handleSelectContentType = (nextType: ContentInputType) => {
    setContentType(nextType);
    // If current template doesn't support the newly chosen input type, smoothly auto-switch to the best match
    if (selectedTemplate && !matchesInputType(selectedTemplate, nextType)) {
      const match = allTemplates.find((t) => matchesInputType(t, nextType));
      if (match) {
        setSelectedTemplateId(String(match.id));
        setSelectedPresets(defaultPresetsForTemplate(match, allPresets));
      }
    }
  };

  const handleUploadStyleRef = async (file: File) => {
    setUploadingRef(true);
    try {
      const fd = new FormData();
      fd.append("file", file);
      fd.append("use_vlm", "true");
      const res = await fetch("/api/admin/local-workshop/style-reference/analyze", {
        method: "POST",
        body: fd,
        credentials: "include",
      });
      if (!res.ok) throw new Error("参考图解析失败");
      const data = await res.json();
      setStyleRef(data);
      if (data.primary_color) setPrimaryColor(String(data.primary_color));
      if (data.tone_mode === "dark" || data.tone_mode === "light") setToneMode(data.tone_mode);
      notify("已提取参考图风格配色");
      setActionError("");
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "参考图解析失败");
    } finally {
      setUploadingRef(false);
    }
  };

  const handleGenerateDemo = async () => {
    if (!selectedTemplate) return;
    setActionError("");
    if (contentType === "text" && !sourceText.trim() && !title.trim()) {
      setActionError("请先输入一段要创作的内容");
      return;
    }
    if (contentType === "video" && !selectedMediaRefId) {
      setActionError("请先选择一段已有视频或音频素材");
      return;
    }
    if (contentType === "image" && !styleRef?.ref_id && !selectedMediaRefId && !sourceText.trim()) {
      setActionError("请先上传参考图片或选择已有图片素材");
      return;
    }
    setSubmitting(true);
    try {
      const opts: Record<string, unknown> = {
        primary_color: primaryColor,
        tone_mode: toneMode,
      };
      if (styleRef?.ref_id) opts.style_ref_id = styleRef.ref_id;
      const job = await post("/admin/local-workshop/jobs", {
        skill_id: selectedTemplate.id,
        node_id: primaryNodeId || undefined,
        title: title.trim() || sourceText.trim().slice(0, 24) || cleanTemplateName(selectedTemplate.name),
        source_text: sourceText.trim(),
        media_ref_id: selectedMediaRefId || undefined,
        options: opts,
        render_tier: "demo",
        initial_feedback: upfrontIdea.trim(),
        auto_install_packs: true,
      });
      setActiveJobId(String(job.job_id));
      setViewingJobId(String(job.job_id));
      setHighlightedPresetId("");
      setActiveJob(job);
      setQueueOpen(true);
      notify("已加入本机队列，正在快速生成预览（可继续新建下一条）");
      void refreshQueue();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "提交任务失败");
    } finally {
      setSubmitting(false);
    }
  };

  const handleRefine = async () => {
    if (!activeJob?.job_id || !refineText.trim()) return;
    setActionError("");
    setRefining(true);
    try {
      const res = await post(`/admin/local-workshop/jobs/${encodeURIComponent(String(activeJob.job_id))}/refine`, {
        feedback_text: refineText.trim(),
        node_id: primaryNodeId || undefined,
      });
      if (res?.job?.job_id) {
        setActiveJobId(String(res.job.job_id));
        setViewingJobId(String(res.job.job_id));
        setHighlightedPresetId("");
        setActiveJob(res.job);
      }
      setRefineText("");
      setQueueOpen(true);
      notify("已按修改意见加入队列重新生成");
      void refreshQueue();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "重新生成失败");
    } finally {
      setRefining(false);
    }
  };

  const handleSaveTemplate = async () => {
    const sessId = String(activeJob?.revision_session_id || "");
    if (!sessId || !tplName.trim()) return;
    setSavingTpl(true);
    try {
      await post(`/admin/local-workshop/revisions/${encodeURIComponent(sessId)}/save-customer-skill`, {
        revision_no: Number(activeJob?.revision_no || 0),
        name: tplName.trim(),
        scope_type: me?.role === "admin" ? "team" : "user",
        save_as_demo: true,
      });
      setShowSaveTpl(false);
      setTplName("");
      notify("已收藏到「我的常用模板」，下次可在模板选择器中直接选用");
      void loadAll();
    } catch (err) {
      notify(err instanceof Error ? err.message : "保存模板失败");
    } finally {
      setSavingTpl(false);
    }
  };

  const handleBatchRenderFinal = async () => {
    const sourceJobId = String(rootWorkGroupId || activeJob?.job_id || "");
    if (!sourceJobId) return;
    if (effectiveSelectedPresets.length === 0) {
      notify("请先勾选尚未生成的目标发布渠道规格");
      return;
    }
    setExportingMulti(true);
    try {
      const res = await post("/admin/local-workshop/jobs/batch-render-final", {
        job_id: sourceJobId,
        platform_presets: effectiveSelectedPresets,
        quality_tier: "standard",
        node_id: primaryNodeId || undefined,
        auto_install_packs: true,
      });
      setSelectedPresets([]);
      setQueueOpen(true);
      const firstNew = Array.isArray(res?.jobs) && res.jobs[0]?.job_id ? String(res.jobs[0].job_id) : "";
      if (firstNew) {
        setSelectedFinalJobId(firstNew);
        setViewingJobId(firstNew);
      }
      notify(`已将 ${res.count || effectiveSelectedPresets.length} 个渠道成品加入本机排队，生成后将直接显示在本页`);
      void refreshQueue();
    } catch (err) {
      notify(err instanceof Error ? err.message : "发起多端生成失败");
    } finally {
      setExportingMulti(false);
    }
  };

  const handleCustomRenderFinal = async () => {
    const sourceJobId = String(rootWorkGroupId || activeJob?.job_id || "");
    if (!sourceJobId) return;
    setExportingMulti(true);
    try {
      const res = await post(`/admin/local-workshop/jobs/${encodeURIComponent(sourceJobId)}/render-final`, {
        custom_width: Math.max(240, Math.min(3840, Number(customWidth) || 1080)),
        custom_height: Math.max(180, Math.min(3840, Number(customHeight) || 1440)),
        quality_tier: customQuality,
        node_id: primaryNodeId || undefined,
        auto_install_packs: true,
      });
      if (res?.job_id) {
        setSelectedFinalJobId(String(res.job_id));
        setViewingJobId(String(res.job_id));
      }
      setQueueOpen(true);
      notify(`已将自定义规格 (${customWidth}×${customHeight}) 加入本机队列`);
      void refreshQueue();
    } catch (err) {
      notify(err instanceof Error ? err.message : "发起自定义规格生成失败");
    } finally {
      setExportingMulti(false);
    }
  };

  const handleRollbackMyTemplate = async (tplId: string) => {
    try {
      const res = await post(`/admin/local-workshop/customer-skills/${encodeURIComponent(tplId)}/rollback`, {});
      notify(`已回滚常用模板至 v${res?.version || 1}`);
      void loadAll();
    } catch (err) {
      notify(err instanceof Error ? err.message : "回滚模板失败");
    }
  };

  const handleDeleteMyTemplate = async (tplId: string) => {
    try {
      await del(`/admin/local-workshop/customer-skills/${encodeURIComponent(tplId)}`);
      if (selectedTemplateId === tplId) setSelectedTemplateId("workshop-social-card-local");
      notify("已删除该常用模板");
      void loadAll();
    } catch (err) {
      notify(err instanceof Error ? err.message : "删除模板失败");
    }
  };

  const handleCancelQueued = async (jid: string) => {
    try {
      await post(`/admin/local-workshop/jobs/${encodeURIComponent(jid)}/cancel`, {});
      notify("已取消排队任务");
      void refreshQueue();
    } catch (err) {
      notify(err instanceof Error ? err.message : "取消失败");
    }
  };

  const handleSchedulePublish = async () => {
    if (!selectedFinalJob?.job_id || selectedFinalJob.status !== "succeeded") {
      notify("请先在步骤 3 生成并选中一份正式成品，再安排定时发布");
      return;
    }
    const targetPlatform = lockedPlatformForFinal || pubPlatform;
    setScheduling(true);
    try {
      const res = await post(`/admin/local-workshop/jobs/${encodeURIComponent(String(selectedFinalJob.job_id))}/schedule-publish`, {
        platform: targetPlatform,
        content_type: selectedFinalContentType.id,
        planned_at: pubTime,
        title: pubTitle.trim() || String(selectedFinalJob.title || "定时发布内容"),
        caption: pubCaption.trim() || sourceText.trim(),
        account_id: pubAccountId,
        mode: "scheduled",
      });
      setScheduledList((prev) => [res, ...prev]);
      notify(`已为「${selectedFinalJob.preset_label || selectedFinalJob.title}」排定定时发布`);
      void refreshQueue();
    } catch (err) {
      notify(err instanceof Error ? err.message : "创建定时发布失败");
    } finally {
      setScheduling(false);
    }
  };

  const handleCancelSchedule = async (schedId: string) => {
    try {
      await post(`/admin/local-workshop/scheduled-publishes/${encodeURIComponent(schedId)}/cancel`, {});
      setScheduledList((prev) => prev.map((s) => (s.schedule_id === schedId ? { ...s, status: "cancelled" } : s)));
      notify("已取消该定时发布");
    } catch (err) {
      notify(err instanceof Error ? err.message : "取消发布失败");
    }
  };

const DEFAULT_BRAND_PRESETS: Row[] = [
  { id: "vermilion", name: "暖白朱红", primary_color: "#C8442C", tone_mode: "light" },
  { id: "indigo", name: "商务靛蓝", primary_color: "#22509E", tone_mode: "light" },
  { id: "forest", name: "健康森绿", primary_color: "#226448", tone_mode: "light" },
  { id: "gold_dark", name: "高奢黑金", primary_color: "#EAB308", tone_mode: "dark" },
  { id: "amber", name: "温暖琥珀", primary_color: "#D97706", tone_mode: "light" },
  { id: "berry", name: "知性酒红", primary_color: "#9F1239", tone_mode: "light" },
  { id: "cyan_dark", name: "科技青黑", primary_color: "#22D3EE", tone_mode: "dark" },
  { id: "charcoal", name: "极简炭墨", primary_color: "#334155", tone_mode: "light" },
];

function cleanTemplateDesc(tpl: Row | null | undefined): string {
  const demoSummary = String(tpl?.default_demo?.summary || "").trim();
  const desc = String(tpl?.description || "").trim();
  const pick =
    demoSummary && !/Skill\s*准入中心|本机试跑验收/.test(demoSummary)
      ? demoSummary
      : desc || demoSummary;
  return (
    pick
      .replace(/Skill\s*准入中心/gi, "模板库")
      .replace(/\bSkills?\b/gi, "模板")
      .trim() || "一键生成适配渠道规格的高品质内容"
  );
}

  const brandPresets: Row[] =
    Array.isArray(overview?.brand_color_presets) && overview.brand_color_presets.length > 0
      ? overview.brand_color_presets
      : DEFAULT_BRAND_PRESETS;
  const activeColorPreset = brandPresets.find(
    (bp) => String(bp.primary_color || bp.hex || "").toLowerCase() === primaryColor.toLowerCase(),
  );
  const succeededJobs = recentDone.filter((j) => j.status === "succeeded");
  const currentRunning = runningList[0] || null;
  const effectivePubPlatform = lockedPlatformForFinal || pubPlatform;
  const filteredAccounts = publishTargets.accounts.filter((a) => {
    const ap = String(a.platform || "").toLowerCase();
    const normAp = ap === "channels" ? "wechat_channels" : ap;
    return normAp === effectivePubPlatform;
  });
  const pageFinalJobIds = new Set(pageFinalJobs.map((j) => String(j.job_id)));
  const pageScheduledList = scheduledList.filter(
    (s) => pageFinalJobIds.has(String(s.job_id || "")) || (rootWorkGroupId && String(s.parent_demo_job_id || "") === rootWorkGroupId),
  );
  const selectedCover = getDemoCover(selectedTemplate);
  const filteredMedia = mediaPool.filter((m) =>
    contentType === "image" ? m.modality === "image" : m.modality === "video",
  );

  if (loading) {
    return (
      <div className="wc-shell" style={{ alignItems: "center", padding: 48 }}>
        <Loader2 size={24} className="spin" />
        <span style={{ color: "var(--wc-muted)", fontSize: 13.5 }}>正在打开创作空间...</span>
      </div>
    );
  }

  return (
    <div className="wc-shell">
      {/* Top Bar + Always-Visible Local Async Queue Pill */}
      <div className="wc-topbar">
        <div className="wc-title-group">
          <h2>内容创作（试用）</h2>
          <p>输入内容 → 挑选创作模板与风格 → 预览确认 → 多端一键生成并定时发布</p>
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
          <button
            type="button"
            className="wc-queue-pill"
            onClick={() => setQueueOpen((v) => !v)}
            title="点击展开或收起本机任务排队列表"
          >
            <span className={`dot ${activeCount > 0 ? "busy" : ""}`} />
            {currentRunning ? (
              <span>
                处理中：{String(currentRunning.title || "").slice(0, 14)} ({currentRunning.percent}%) · 排队 {queuedList.length} 项
              </span>
            ) : queuedList.length > 0 ? (
              <span>排队等待：{queuedList.length} 项任务</span>
            ) : (
              <span>本机任务队列空闲 · 已完成 {queueData?.summary?.completed_count || 0} 项</span>
            )}
          </button>
          <button type="button" className="wc-btn-ghost" onClick={() => void refreshQueue()} title="刷新进度">
            <RefreshCw size={14} />
          </button>
        </div>
      </div>

      {actionError && (
        <div
          role="alert"
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 12,
            padding: "10px 14px",
            borderRadius: 10,
            background: "rgba(239, 68, 68, 0.14)",
            border: "1px solid rgba(248, 113, 113, 0.45)",
            color: "#fecaca",
            fontSize: 13,
            lineHeight: 1.5,
          }}
        >
          <span>⚠️ {actionError}</span>
          <button
            type="button"
            className="wc-btn-ghost"
            style={{ padding: "2px 6px", color: "#fecaca", flexShrink: 0 }}
            onClick={() => setActionError("")}
            aria-label="关闭错误提示"
          >
            <X size={14} />
          </button>
        </div>
      )}

      {/* Expandable Local Async Queue Drawer */}
      {queueOpen && (
        <div className="wc-queue-panel">
          <div className="wc-queue-head">
            <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
              <strong style={{ fontSize: 13.5, color: "#fff", display: "inline-flex", alignItems: "center", gap: 6 }}>
                <Layers size={15} /> 本机异步任务队列
              </strong>
              <span className="wc-chip cyan">进行中 {runningList.length}</span>
              <span className="wc-chip amber">排队中 {queuedList.length}</span>
              <span className="wc-chip green">最近完成 {succeededJobs.length}</span>
            </div>
            <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
              <span style={{ fontSize: 12, color: "var(--wc-muted)" }}>
                连续提交多个任务将在本机按序自动处理，可继续创作下一条
              </span>
              {recentDone.length > 4 && (
                <button
                  type="button"
                  className="wc-btn-ghost"
                  style={{ padding: "4px 10px", fontSize: 12 }}
                  onClick={() => setShowAllDone((v) => !v)}
                >
                  {showAllDone ? "收起（只看最近 4 条）" : `展开全部已完成 (${recentDone.length})`}
                </button>
              )}
            </div>
          </div>

          <div className={`wc-queue-list ${showAllDone ? "expanded" : ""}`}>
            {runningList.map((j) => (
              <div
                key={String(j.job_id)}
                className="wc-q-item running"
                style={{ cursor: "pointer" }}
                onClick={() => void handleSelectQueueJob(j)}
              >
                <div style={{ display: "flex", justifyContent: "space-between", gap: 8, alignItems: "center" }}>
                  <strong style={{ fontSize: 13, color: "#fff" }}>{j.title}</strong>
                  <span className="wc-chip cyan">{j.percent}%</span>
                </div>
                <div style={{ fontSize: 12, color: "#cbd5e1" }}>
                  {j.stage_label} · {j.preset_label}
                </div>
                <div className="wc-progress-bar">
                  <div className="wc-progress-fill" style={{ width: `${Math.max(8, Number(j.percent || 10))}%` }} />
                </div>
              </div>
            ))}

            {queuedList.map((j) => (
              <div
                key={String(j.job_id)}
                className="wc-q-item queued"
                style={{ cursor: "pointer" }}
                onClick={() => void handleSelectQueueJob(j)}
              >
                <div style={{ display: "flex", justifyContent: "space-between", gap: 8, alignItems: "center" }}>
                  <strong style={{ fontSize: 13, color: "#fff" }}>
                    #{j.queue_position} {j.title}
                  </strong>
                  <button
                    type="button"
                    className="wc-btn-ghost"
                    style={{ padding: "3px 8px", fontSize: 11 }}
                    onClick={(e) => {
                      e.stopPropagation();
                      void handleCancelQueued(String(j.job_id));
                    }}
                  >
                    取消
                  </button>
                </div>
                <div style={{ fontSize: 12, color: "var(--wc-amber)" }}>
                  排队等待中（前序剩余 {Number(j.queue_position || 1) - 1 + runningList.length} 项）· {j.preset_label}
                </div>
              </div>
            ))}

            {(showAllDone ? recentDone : recentDone.slice(0, 4)).map((j) => (
              <div
                key={String(j.job_id)}
                className="wc-q-item done"
                style={{ borderColor: activeJobId === j.job_id ? "rgba(52,211,153,0.75)" : undefined }}
                onClick={() => void handleSelectQueueJob(j)}
              >
                <div style={{ display: "flex", justifyContent: "space-between", gap: 8, alignItems: "center" }}>
                  <strong style={{ fontSize: 13, color: "#fff", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                    {j.title}
                  </strong>
                  <span className={`wc-chip ${j.status === "succeeded" ? "green" : "amber"}`}>
                    {j.status === "succeeded" ? "已完成" : j.stage_label}
                  </span>
                </div>
                <div style={{ fontSize: 12, color: "var(--wc-muted)", display: "flex", justifyContent: "space-between" }}>
                  <span>{j.preset_label}</span>
                  <span>{j.output_count ? `${j.output_count} 个成果` : "查看"}</span>
                </div>
              </div>
            ))}

            {runningList.length === 0 && queuedList.length === 0 && recentDone.length === 0 && (
              <div style={{ fontSize: 12.5, color: "var(--wc-muted)", padding: "6px 2px" }}>
                暂无排队任务，在下方输入内容并点击「生成快速预览」即可开始。
              </div>
            )}
          </div>
        </div>
      )}

      {/* Main Workspace */}
      <div className="wc-grid">
        {/* LEFT COLUMN */}
        <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
          <div className="wc-card">
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
              <div className="wc-step-label">
                <span className="wc-step-num">1</span> 准备内容 &amp; 选用创作模板
              </div>
              {/* Content Input Type Switch -> auto-syncs Template Picker default input filter */}
              <div className="wc-seg" role="tablist" aria-label="内容类型">
                <button
                  type="button"
                  className={`wc-seg-btn ${contentType === "text" ? "active" : ""}`}
                  onClick={() => handleSelectContentType("text")}
                >
                  <FileText size={13} /> 我有文字
                </button>
                <button
                  type="button"
                  className={`wc-seg-btn ${contentType === "image" ? "active" : ""}`}
                  onClick={() => handleSelectContentType("image")}
                >
                  <ImageIcon size={13} /> 我有图片
                </button>
                <button
                  type="button"
                  className={`wc-seg-btn ${contentType === "video" ? "active" : ""}`}
                  onClick={() => handleSelectContentType("video")}
                >
                  <Film size={13} /> 我有视频
                </button>
              </div>
            </div>

            {contentType === "text" && drafts.length > 0 && (
              <select
                aria-label="导入已有草稿"
                defaultValue=""
                onChange={(e) => {
                  const hit = drafts.find((d) => String(d.ref_id || d.id) === e.target.value);
                  if (hit) {
                    setTitle(String(hit.title || ""));
                    setSourceText(String(hit.text || hit.body || ""));
                  }
                }}
              >
                <option value="">可从已有草稿一键导入内容（选填）...</option>
                {drafts.slice(0, 12).map((d) => (
                  <option key={String(d.ref_id || d.id)} value={String(d.ref_id || d.id)}>
                    {String(d.title || "未命名草稿").slice(0, 34)}
                  </option>
                ))}
              </select>
            )}

            {contentType !== "text" && (
              <div style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" }}>
                <select
                  style={{ flex: 1, minWidth: 220 }}
                  value={selectedMediaRefId}
                  onChange={(e) => setSelectedMediaRefId(e.target.value)}
                >
                  <option value="">
                    {filteredMedia.length > 0
                      ? `选择已有${contentType === "image" ? "图片" : "视频"}素材...`
                      : `暂无已有${contentType === "image" ? "图片" : "视频"}素材`}
                  </option>
                  {filteredMedia.map((m) => (
                    <option key={String(m.ref_id)} value={String(m.ref_id)}>
                      {String(m.title || m.ref_id)}
                    </option>
                  ))}
                </select>
                {contentType === "image" && (
                  <label className="wc-btn-ghost" style={{ cursor: "pointer" }}>
                    <Upload size={13} />
                    {uploadingRef ? "解析图片中..." : styleRef ? "已上传图片（更换）" : "本地上传图片"}
                    <input
                      type="file"
                      accept="image/*"
                      style={{ display: "none" }}
                      onChange={(e) => {
                        const f = e.target.files?.[0];
                        if (f) void handleUploadStyleRef(f);
                      }}
                    />
                  </label>
                )}
              </div>
            )}

            <input
              type="text"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="标题（例如：35岁家庭重疾险保额规划四步法）"
            />
            <textarea
              rows={4}
              value={sourceText}
              onChange={(e) => setSourceText(e.target.value)}
              placeholder={
                contentType === "text"
                  ? "粘贴或输入你的原始内容要点，每行一个重点效果更佳..."
                  : "补充要搭配展示的文字或说明（选填）..."
              }
            />

            {/* Compact Selected Template Card + Modal Picker Trigger */}
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
              <span style={{ fontSize: 13.5, fontWeight: 800, color: "#fff" }}>当前创作模板</span>
              <button type="button" className="wc-btn-primary" style={{ padding: "8px 14px", fontSize: 13 }} onClick={() => openTemplatePicker()}>
                <LayoutGrid size={14} /> 更换 / 挑选模板（共 {allTemplates.length} 款）
              </button>
            </div>

            {selectedTemplate && (
              <div className="wc-selected-tpl">
                <div
                  className="wc-selected-thumb"
                  onClick={() => {
                    if (selectedCover.kind === "image" && selectedCover.url) {
                      setLightbox({ url: selectedCover.url, title: `${cleanTemplateName(selectedTemplate.name)} · 效果示例` });
                    } else {
                      openTemplatePicker(String(selectedTemplate.id));
                    }
                  }}
                  title="点击放大查看效果示例"
                >
                  {selectedCover.kind === "image" && selectedCover.url ? (
                    <img src={selectedCover.url} alt={cleanTemplateName(selectedTemplate.name)} />
                  ) : (
                    <div className="wc-text-cover">
                      <span className="wc-text-cover-title">{selectedCover.title}</span>
                      <span className="wc-text-cover-body">{selectedCover.text}</span>
                    </div>
                  )}
                </div>

                <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <strong style={{ fontSize: 15.5, color: "#fff" }}>{cleanTemplateName(selectedTemplate.name)}</strong>
                    {selectedTemplate.is_customer_skill && <span className="wc-chip amber">我的常用模板</span>}
                  </div>
                  <p style={{ margin: 0, fontSize: 12.5, color: "var(--wc-muted)", lineHeight: 1.55 }}>
                    {cleanTemplateDesc(selectedTemplate)}
                  </p>
                  <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                    <span className="wc-chip cyan">输入：{inputLabels(selectedTemplate).join(" / ")}</span>
                    <span className="wc-chip green">输出：{primaryOutputLabel(selectedTemplate)}</span>
                    {(selectedTemplate.tags?.target_channels || []).slice(0, 3).map((ch: string) => (
                      <span key={ch} className="wc-chip">
                        {CHANNEL_LABELS[ch] || ch}
                      </span>
                    ))}
                  </div>
                  <div style={{ display: "flex", gap: 8, marginTop: 2 }}>
                    <button
                      type="button"
                      className="wc-btn-ghost"
                      onClick={() => openTemplatePicker(String(selectedTemplate.id))}
                    >
                      <Maximize2 size={13} /> 查看模板详情与大图示例
                    </button>
                  </div>
                </div>
              </div>
            )}

            {/* Style Controls: Primary Color + Tone + Style Reference + Upfront Idea */}
            <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 8 }}>
                <span style={{ fontSize: 13, fontWeight: 700, color: "#e2e8f0", display: "inline-flex", alignItems: "center", gap: 7 }}>
                  <Palette size={14} /> 风格与主色调
                  <span className="wc-chip" style={{ gap: 5, paddingLeft: 6 }}>
                    <span
                      style={{
                        width: 10,
                        height: 10,
                        borderRadius: 999,
                        backgroundColor: primaryColor,
                        display: "inline-block",
                        border: "1px solid rgba(255,255,255,0.5)",
                      }}
                    />
                    {activeColorPreset ? `${String(activeColorPreset.name)} · ` : "自定义 · "}
                    {primaryColor.toUpperCase()}
                  </span>
                </span>
                <div style={{ display: "flex", gap: 6 }}>
                  {(["light", "dark", "auto"] as const).map((tm) => (
                    <button
                      key={tm}
                      type="button"
                      className={`wc-btn-ghost wc-tone-btn ${toneMode === tm ? "active" : ""}`}
                      onClick={() => setToneMode(tm)}
                    >
                      {tm === "light" ? "浅色底" : tm === "dark" ? "深色底" : "自动"}
                    </button>
                  ))}
                </div>
              </div>

              <div className="wc-swatch-row">
                {brandPresets.map((bp, idx) => {
                  const hex = String(bp.primary_color || bp.hex || "#22509E");
                  const presetTone = String(bp.tone_mode || bp.default_tone || "");
                  const isSelected = primaryColor.toLowerCase() === hex.toLowerCase();
                  return (
                    <button
                      key={String(bp.id || hex || idx)}
                      type="button"
                      title={`${String(bp.name || "主题色")} (${hex})`}
                      aria-label={`选择主色调 ${String(bp.name || hex)}`}
                      className={`wc-swatch ${isSelected ? "active" : ""}`}
                      style={{ backgroundColor: hex }}
                      onClick={() => {
                        setPrimaryColor(hex);
                        if (presetTone === "dark" || presetTone === "light") setToneMode(presetTone);
                      }}
                    />
                  );
                })}
                <label className="wc-color-custom" title="点击自由选择任意主色调">
                  <input
                    type="color"
                    value={/^#[0-9a-fA-F]{6}$/.test(primaryColor) ? primaryColor : "#22509E"}
                    onChange={(e) => setPrimaryColor(e.target.value.toUpperCase())}
                  />
                  <span>自定义颜色</span>
                </label>
                <label className="wc-btn-ghost" style={{ cursor: "pointer" }}>
                  <Upload size={13} />
                  {uploadingRef ? "解析参考图中..." : styleRef ? "已选风格图（更换）" : "上传风格参考图（可选）"}
                  <input
                    type="file"
                    accept="image/*"
                    style={{ display: "none" }}
                    onChange={(e) => {
                      const f = e.target.files?.[0];
                      if (f) void handleUploadStyleRef(f);
                    }}
                  />
                </label>
                {styleRef && (
                  <button type="button" className="wc-btn-ghost" onClick={() => setStyleRef(null)} title="清除参考图">
                    <X size={13} />
                  </button>
                )}
              </div>

              <input
                type="text"
                value={upfrontIdea}
                onChange={(e) => setUpfrontIdea(e.target.value)}
                placeholder="生成前可先提一句要求（可选，如：字号大一点、精简为 3 页、语气更干练）"
              />
            </div>

            <button type="button" className="wc-btn-primary" disabled={submitting} onClick={() => void handleGenerateDemo()}>
              <Wand2 size={16} />
              {submitting ? "正在加入队列..." : "生成快速预览"}
            </button>
          </div>
        </div>

        {/* RIGHT COLUMN */}
        <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
          {/* Step 2: Unified Result Showcase (Demo + All Generated Finals) & Quick Refine */}
          <div id="wc-result-stage" className="wc-card">
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <div className="wc-step-label">
                <span className="wc-step-num">2</span> 预览确认 &amp; 成品查看
              </div>
              {viewingJob && (
                <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                  <span className={`wc-chip ${viewingJob.status === "succeeded" ? "green" : "cyan"}`}>
                    {viewingJob.status === "succeeded"
                      ? isFormalFinalJob(viewingJob)
                        ? "正式成品已就绪"
                        : "预览小样已就绪"
                      : `${viewingJob.percent || 10}% 生成中`}
                  </span>
                  {activeJob?.revision_session_id && activeJob?.status === "succeeded" && (
                    <button type="button" className="wc-btn-ghost" onClick={() => setShowSaveTpl((v) => !v)}>
                      <BookmarkPlus size={13} /> 收藏为常用模板
                    </button>
                  )}
                </div>
              )}
            </div>

            {showSaveTpl && (
              <div style={{ display: "flex", gap: 8 }}>
                <input
                  type="text"
                  style={{ flex: 1 }}
                  value={tplName}
                  onChange={(e) => setTplName(e.target.value)}
                  placeholder="给模板起个好记的名字（如：我的品牌蓝3页卡）"
                />
                <button type="button" className="wc-btn-green" disabled={savingTpl} onClick={() => void handleSaveTemplate()}>
                  {savingTpl ? "保存中..." : "保存"}
                </button>
              </div>
            )}

            {/* Unified Result Set Tabs: Demo + All Multi-Platform Finals in ONE place */}
            {workGroupJobs.length > 0 && (
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
                {workGroupJobs.map((wj) => {
                  const wid = String(wj.job_id);
                  const isFormal = isFormalFinalJob(wj);
                  const isActiveView = String(viewingJob?.job_id || "") === wid;
                  const ct = inferPublishContentType(wj);
                  const lockedP = inferLockedPlatform(wj);
                  const specLabel = String(
                    wj.render_spec?.preset_label ||
                      wj.preset_label ||
                      (isFormal ? "正式成品" : "快速预览小样"),
                  );
                  return (
                    <button
                      key={wid}
                      type="button"
                      className={`wc-final-pill ${isActiveView ? "active" : ""}`}
                      onClick={() => {
                        setViewingJobId(wid);
                        setHighlightedPresetId(String(wj.platform_preset || wj.render_spec?.platform_preset || ""));
                        if (isFormal && wj.status === "succeeded") {
                          setSelectedFinalJobId(wid);
                        }
                      }}
                    >
                      <span style={{ fontWeight: 700 }}>{isFormal ? specLabel : "快速预览小样"}</span>
                      <span className={`wc-chip ${isFormal ? "green" : "indigo"}`}>
                        {isFormal ? ct.label : "预览"}
                      </span>
                      {lockedP && <span className="wc-chip cyan">{CHANNEL_LABELS[lockedP] || lockedP}</span>}
                      {wj.status !== "succeeded" && (
                        <span className="wc-chip amber">
                          {wj.status === "failed" ? "失败" : wj.status === "running" ? `${wj.percent || 15}%` : "排队中"}
                        </span>
                      )}
                    </button>
                  );
                })}
              </div>
            )}

            {!viewingJob ? (
              <div style={{ padding: "28px 12px", textAlign: "center", color: "var(--wc-muted)", fontSize: 13 }}>
                在左侧准备好内容并点击「生成快速预览」，这里将展示高清预览与多端正式成品。
              </div>
            ) : viewingJob.status !== "succeeded" ? (
              <div style={{ padding: "20px 8px", display: "flex", flexDirection: "column", gap: 10 }}>
                <div style={{ fontSize: 13.5, color: "#fff", fontWeight: 700 }}>
                  {viewingJob.render_spec?.preset_label || viewingJob.preset_label || viewingJob.title}
                </div>
                <div style={{ fontSize: 12.5, color: "var(--wc-cyan)" }}>
                  {viewingJob.status === "failed" ? viewingJob.error_message || "生成失败" : "正在本机处理中，可先继续提交其他任务..."}
                </div>
                <div className="wc-progress-bar">
                  <div className="wc-progress-fill" style={{ width: `${Math.max(12, Number(viewingJob.percent || 15))}%` }} />
                </div>
              </div>
            ) : (
              <>
                <div className="wc-media-grid">
                  {(viewingJob.outputs || []).map((out: Row, idx: number) => {
                    const fallbackNid = String(viewingJob.node_id || primaryNodeId);
                    const url = outputPreviewUrl(out, previewTickets, fallbackNid, viewNonce);
                    const errKey = `${String(viewingJob.job_id || "")}:${String(out.local_asset_id || idx)}`;
                    const mediaErr = localMediaErrors[errKey];
                    const isLocalOnly = Boolean(out.local_asset_id && !out.asset_url);

                    if ((out.modality === "video" || out.modality === "image") && mediaErr) {
                      return (
                        <div
                          key={idx}
                          className="wc-media-card"
                          style={out.modality === "video" ? { gridColumn: "1 / -1" } : undefined}
                        >
                          <div className="wc-media-missing">
                            <strong>
                              {mediaErr === "file_deleted"
                                ? "本机文件已被删除或移动，无法查看"
                                : "仅支持在原生成本机查看（本机客户端未连接）"}
                            </strong>
                            <small>
                              {mediaErr === "file_deleted"
                                ? `真实成品仅保存在本机磁盘、不会上传服务器。本地文件「${String(out.filename || out.title || "成品文件")}」已不存在，可在下方重新生成对应规格。`
                                : `真实成品仅保存在「${String(viewingJob.node_name || "原生成电脑")}」本地磁盘、不上传服务器。请在该电脑启动本机客户端后重试。`}
                            </small>
                            <button
                              type="button"
                              className="wc-btn-ghost"
                              style={{ padding: "5px 11px", fontSize: 11.5 }}
                              onClick={() => {
                                setLocalMediaErrors((prev) => {
                                  const next = { ...prev };
                                  delete next[errKey];
                                  return next;
                                });
                                setRetriedTicketKeys((prev) => ({ ...prev, [errKey]: 0 }));
                                setViewNonce((n) => n + 1);
                                void refreshNodeTicket(String(out.node_id || fallbackNid));
                              }}
                            >
                              <RefreshCw size={12} /> 重新检测本机文件
                            </button>
                          </div>
                          <div className="wc-media-cap">
                            <span>{out.title || `第 ${idx + 1} 页`}</span>
                            <span>{out.width && out.height ? `${out.width}×${out.height}` : "仅存本机"}</span>
                          </div>
                        </div>
                      );
                    }

                    if (out.modality === "video" && url) {
                      return (
                        <div key={idx} className="wc-media-card" style={{ gridColumn: "1 / -1" }}>
                          <video
                            key={url}
                            src={url}
                            controls
                            playsInline
                            style={{ maxHeight: 360 }}
                            onError={() => {
                              if (isLocalOnly) void handleLocalMediaError(errKey, out, fallbackNid);
                            }}
                          />
                          <div className="wc-media-cap">
                            <span>{out.title || viewingJob.render_spec?.preset_label || "视频成品"}</span>
                            <span>{out.width && out.height ? `${out.width}×${out.height}` : ""}</span>
                          </div>
                        </div>
                      );
                    }
                    if (out.modality === "image" && url) {
                      return (
                        <div key={idx} className="wc-media-card">
                          <img
                            key={url}
                            src={url}
                            alt={String(out.title || `第${idx + 1}页`)}
                            onClick={() => setLightbox({ url, title: String(out.title || `第 ${idx + 1} 页`) })}
                            onError={() => {
                              if (isLocalOnly) void handleLocalMediaError(errKey, out, fallbackNid);
                            }}
                          />
                          <div className="wc-media-cap">
                            <span>{out.title || `第 ${idx + 1} 页`}</span>
                            <span>{out.width && out.height ? `${out.width}×${out.height}` : "点击放大"}</span>
                          </div>
                        </div>
                      );
                    }
                    if ((out.modality === "image" || out.modality === "video") && !url && isLocalOnly) {
                      return (
                        <div
                          key={idx}
                          className="wc-media-card"
                          style={out.modality === "video" ? { gridColumn: "1 / -1" } : undefined}
                        >
                          <div className="wc-media-missing">
                            <span style={{ color: "var(--wc-cyan)", fontSize: 12 }}>正在连接本机客户端获取预览票据...</span>
                          </div>
                          <div className="wc-media-cap">
                            <span>{out.title || `第 ${idx + 1} 页`}</span>
                            <span>{out.width && out.height ? `${out.width}×${out.height}` : ""}</span>
                          </div>
                        </div>
                      );
                    }
                    return (
                      <div
                        key={idx}
                        style={{
                          gridColumn: "1 / -1",
                          padding: 13,
                          borderRadius: 12,
                          background: "rgba(9, 14, 28, 0.88)",
                          border: "1px solid var(--wc-border)",
                          fontSize: 13,
                          lineHeight: 1.65,
                          whiteSpace: "pre-wrap",
                          maxHeight: 260,
                          overflowY: "auto",
                        }}
                      >
                        {String(out.text || out.title || "")}
                      </div>
                    );
                  })}
                </div>

                {/* One-line feedback */}
                <div style={{ display: "flex", gap: 8 }}>
                  <input
                    type="text"
                    style={{ flex: 1 }}
                    value={refineText}
                    onChange={(e) => setRefineText(e.target.value)}
                    placeholder="不满意？直接说怎么改（如：换深色鎏金风、字号更大、精简为3页）"
                  />
                  <button type="button" className="wc-btn-ghost" disabled={refining || !refineText.trim()} onClick={() => void handleRefine()}>
                    {refining ? "提交中..." : "按意见再改"}
                  </button>
                </div>
              </>
            )}
          </div>

          {/* Step 3: Multi-Platform Final Export (Clicks on '已生成' switch Step 2 viewer above!) */}
          {activeJob?.status === "succeeded" && activeJob?.execution_mode === "client_hybrid" && (
            <div className="wc-card" style={{ borderColor: "rgba(52, 211, 153, 0.35)" }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                <div className="wc-step-label">
                  <span className="wc-step-num" style={{ background: "linear-gradient(135deg,#34d399,#22d3ee)" }}>3</span>
                  确认满意 → 多端一键生成高清成品
                </div>
                {pageFinalJobs.length > 0 && (
                  <span className="wc-chip green">已生成 {pageFinalJobs.filter((j) => j.status === "succeeded").length} 份正式成品</span>
                )}
              </div>

              <div className="wc-plat-grid">
                {compatiblePresets.map((p) => {
                  const id = String(p.id);
                  const existingFinal = generatedByPreset[id];
                  const isDone = existingFinal?.status === "succeeded";
                  const isBusy = existingFinal && (existingFinal.status === "queued" || existingFinal.status === "running");
                  const exactPresetMatch = String(existingFinal?.platform_preset || existingFinal?.render_spec?.platform_preset || "") === id;
                  const isViewing =
                    isDone &&
                    String(viewingJob?.job_id || "") === String(existingFinal.job_id) &&
                    (exactPresetMatch || !highlightedPresetId || highlightedPresetId === id);
                  const checked = effectiveSelectedPresets.includes(id);

                  if (isDone) {
                    return (
                      <div
                        key={id}
                        className={`wc-plat-opt generated ${isViewing ? "viewing" : ""}`}
                        onClick={() => {
                          const fid = String(existingFinal.job_id);
                          setViewingJobId(fid);
                          setSelectedFinalJobId(fid);
                          setHighlightedPresetId(id);
                          const mappedPlat = PRESET_TO_PLATFORM[id];
                          if (mappedPlat && !inferLockedPlatform(existingFinal)) {
                            setPubPlatform(mappedPlat);
                            setPubAccountId("");
                          }
                          document.getElementById("wc-result-stage")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
                        }}
                      >
                        <div style={{ flex: 1 }}>
                          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 6 }}>
                            <span>{p.name || p.label || p.id}</span>
                            <span className="wc-chip green" style={{ flexShrink: 0 }}>已生成</span>
                          </div>
                          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginTop: 4 }}>
                            <small style={{ fontSize: 11, color: "var(--wc-muted)" }}>{p.width}×{p.height}</small>
                            <span style={{ fontSize: 11.5, color: "#67e8f9", fontWeight: 700, display: "inline-flex", alignItems: "center", gap: 4 }}>
                              <Eye size={12} /> {isViewing ? "上方查看中" : "点击在上方查看"}
                            </span>
                          </div>
                        </div>
                      </div>
                    );
                  }

                  if (isBusy) {
                    return (
                      <div key={id} className="wc-plat-opt busy">
                        <div style={{ flex: 1 }}>
                          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 6 }}>
                            <span>{p.name || p.label || p.id}</span>
                            <span className="wc-chip cyan" style={{ flexShrink: 0 }}>
                              {existingFinal.status === "running" ? `${existingFinal.percent || 15}%` : "排队中"}
                            </span>
                          </div>
                          <small style={{ display: "block", fontSize: 11, color: "var(--wc-muted)", marginTop: 4 }}>
                            {p.width}×{p.height} · 本机渲染中
                          </small>
                        </div>
                      </div>
                    );
                  }

                  return (
                    <label key={id} className={`wc-plat-opt ${checked ? "checked" : ""}`}>
                      <input
                        type="checkbox"
                        checked={checked}
                        style={{ width: 15, height: 15, padding: 0 }}
                        onChange={() =>
                          setSelectedPresets((prev) =>
                            prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id],
                          )
                        }
                      />
                      <span>
                        {p.name || p.label || p.id}
                        <small style={{ display: "block", fontSize: 11, color: "var(--wc-muted)", fontWeight: 500 }}>
                          {p.width}×{p.height}
                        </small>
                      </span>
                    </label>
                  );
                })}
              </div>

              <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
                <button
                  type="button"
                  className="wc-btn-green"
                  style={{ flex: 1 }}
                  disabled={exportingMulti || effectiveSelectedPresets.length === 0}
                  onClick={() => void handleBatchRenderFinal()}
                >
                  <CheckCircle2 size={16} />
                  {exportingMulti
                    ? "正在加入队列..."
                    : effectiveSelectedPresets.length > 0
                      ? `一键生成已选 ${effectiveSelectedPresets.length} 个渠道正式成品`
                      : "请先勾选上方待生成的渠道规格"}
                </button>
                <button type="button" className="wc-btn-ghost" onClick={() => setShowCustomExport((v) => !v)}>
                  {showCustomExport ? "收起自定义尺寸" : "自定义尺寸"}
                </button>
              </div>

              {showCustomExport && (
                <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr 1fr auto", gap: 8, alignItems: "center" }}>
                  <input
                    type="number"
                    min={240}
                    max={3840}
                    value={customWidth}
                    onChange={(e) => setCustomWidth(e.target.value)}
                    placeholder="宽度 px"
                    aria-label="自定义宽度"
                  />
                  <input
                    type="number"
                    min={180}
                    max={3840}
                    value={customHeight}
                    onChange={(e) => setCustomHeight(e.target.value)}
                    placeholder="高度 px"
                    aria-label="自定义高度"
                  />
                  <select
                    value={customQuality}
                    onChange={(e) => setCustomQuality(e.target.value as "fast" | "standard" | "high")}
                    aria-label="导出清晰度"
                  >
                    <option value="fast">快速</option>
                    <option value="standard">标准高清</option>
                    <option value="high">超清</option>
                  </select>
                  <button type="button" className="wc-btn-ghost" disabled={exportingMulti} onClick={() => void handleCustomRenderFinal()}>
                    导出自定义
                  </button>
                </div>
              )}
            </div>
          )}

          {/* Step 4: One-Click Scheduled Publish (Strictly for THIS Page's Selected Formal Final!) */}
          <div className="wc-card">
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <div className="wc-step-label">
                <span className="wc-step-num">4</span> 安排定时发布（仅发布本页正式成品）
              </div>
              {selectedFinalJob && (
                <span className="wc-chip indigo">内容类型：{selectedFinalContentType.label}（自动带出）</span>
              )}
            </div>

            {!selectedFinalJob ? (
              <div style={{ padding: "18px 12px", textAlign: "center", color: "var(--wc-muted)", fontSize: 13, borderRadius: 12, background: "rgba(9, 14, 28, 0.6)", border: "1px dashed rgba(148,163,184,0.22)" }}>
                预览小样不可直接发布，请先在上方步骤 3 生成并选中一份正式成品后再配置发布任务。
              </div>
            ) : (
              <>
                <div
                  style={{
                    padding: "10px 13px",
                    borderRadius: 12,
                    background: "rgba(16, 185, 129, 0.1)",
                    border: "1px solid rgba(52, 211, 153, 0.35)",
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    gap: 10,
                    flexWrap: "wrap",
                  }}
                >
                  <div style={{ fontSize: 13, color: "#fff" }}>
                    <strong>当前待发布成品：</strong>
                    {selectedFinalJob.preset_label || selectedFinalJob.title}
                  </div>
                  <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                    <span className="wc-chip green">{selectedFinalContentType.label}</span>
                    {lockedPlatformForFinal && (
                      <span className="wc-chip cyan">
                        <Lock size={10} /> 已匹配 {CHANNEL_LABELS[lockedPlatformForFinal] || lockedPlatformForFinal}
                      </span>
                    )}
                  </div>
                </div>

                <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
                  <select
                    value={effectivePubPlatform}
                    disabled={Boolean(lockedPlatformForFinal)}
                    onChange={(e) => {
                      setPubPlatform(e.target.value);
                      setPubAccountId("");
                    }}
                    title={lockedPlatformForFinal ? "已按成品规格自动匹配对应发布渠道" : "选择发布渠道"}
                  >
                    {availablePlatformsForFinal.map((p) => (
                      <option key={String(p.id)} value={String(p.id)}>
                        发布渠道：{p.label}{lockedPlatformForFinal ? "（按规格锁定）" : ""}
                      </option>
                    ))}
                  </select>

                  <select value={pubAccountId} onChange={(e) => setPubAccountId(e.target.value)} aria-label="选择业务账号">
                    <option value="">
                      {filteredAccounts.length > 0
                        ? `选择${CHANNEL_LABELS[effectivePubPlatform] || ""}业务账号（自动默认）`
                        : `暂无已绑定的${CHANNEL_LABELS[effectivePubPlatform] || ""}账号（先保存排期）`}
                    </option>
                    {filteredAccounts.map((a) => (
                      <option key={String(a.id)} value={String(a.id)}>
                        {a.name}（{CHANNEL_LABELS[effectivePubPlatform] || effectivePubPlatform}）
                      </option>
                    ))}
                  </select>

                  <input
                    type="datetime-local"
                    value={pubTime}
                    onChange={(e) => setPubTime(e.target.value)}
                    aria-label="定时发布时间"
                  />

                  <input
                    type="text"
                    value={`发布类型：${selectedFinalContentType.label}（由成品自动带出）`}
                    readOnly
                    aria-label="发布内容类型"
                    style={{ opacity: 0.85, cursor: "default" }}
                  />
                </div>

                <input
                  type="text"
                  value={pubTitle}
                  onChange={(e) => setPubTitle(e.target.value)}
                  placeholder="发布标题（留空则沿用内容标题）"
                />

                <button
                  type="button"
                  className="wc-btn-primary"
                  disabled={scheduling}
                  onClick={() => void handleSchedulePublish()}
                >
                  <CalendarClock size={16} />
                  {scheduling ? "排期保存中..." : `确认排定「${CHANNEL_LABELS[effectivePubPlatform] || effectivePubPlatform} · ${selectedFinalContentType.label}」定时发布`}
                </button>
              </>
            )}

            {pageScheduledList.length > 0 && (
              <div className="wc-sched-list">
                {pageScheduledList.slice(0, 6).map((s) => (
                  <div key={String(s.schedule_id)} className="wc-sched-item">
                    <div style={{ display: "flex", flexDirection: "column", gap: 3 }}>
                      <strong style={{ fontSize: 13, color: "#fff" }}>{s.title}</strong>
                      <span style={{ fontSize: 12, color: "var(--wc-muted)", display: "inline-flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                        <Send size={11} /> {s.platform_label}
                        {s.content_type_label && <span className="wc-chip indigo">{s.content_type_label}</span>}
                        <Clock size={11} /> {String(s.planned_at || "").replace("T", " ")}
                      </span>
                    </div>
                    <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                      <span className={`wc-chip ${s.status === "scheduled" ? "green" : "amber"}`}>
                        {s.status === "scheduled" ? "已排期" : "已取消"}
                      </span>
                      {s.status === "scheduled" && (
                        <button
                          type="button"
                          className="wc-btn-ghost"
                          style={{ padding: "4px 9px", fontSize: 11.5 }}
                          onClick={() => void handleCancelSchedule(String(s.schedule_id))}
                        >
                          取消
                        </button>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      </div>

      {/* ================= SHARED TEMPLATE SELECTOR MODAL ================= */}
      <WorkshopTemplatePickerModal
        open={pickerOpen}
        mode="creator"
        items={allTemplates}
        selectedId={String(selectedTemplate?.id || "")}
        initialInspectId={inspectTemplateId}
        initialInputFilter={contentType}
        customerCount={(overview?.customer_skills || []).length}
        onClose={() => setPickerOpen(false)}
        onConfirm={(tpl) => {
          setSelectedTemplateId(String(tpl.id));
          setSelectedPresets(defaultPresetsForTemplate(tpl, allPresets));
          setPickerOpen(false);
          notify(`已切换创作模板：${cleanTemplateName(tpl.name)}`);
        }}
        onRollbackCustomerTemplate={(id) => void handleRollbackMyTemplate(id)}
        onDeleteCustomerTemplate={(id) => void handleDeleteMyTemplate(id)}
      />

      {/* ================= FULLSCREEN IMAGE LIGHTBOX ================= */}
      {lightbox && (
        <div className="wc-lightbox" onClick={() => setLightbox(null)} role="dialog" aria-modal="true">
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", width: "min(92vw, 1100px)", color: "#fff" }}>
            <strong style={{ fontSize: 14.5 }}>{lightbox.title}</strong>
            <button type="button" className="wc-btn-ghost" onClick={() => setLightbox(null)}>
              <X size={15} /> 关闭 (ESC)
            </button>
          </div>
          <img src={lightbox.url} alt={lightbox.title} onClick={(e) => e.stopPropagation()} />
        </div>
      )}
    </div>
  );
}
