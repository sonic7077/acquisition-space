import { useCallback, useEffect, useMemo, useState } from "react";
import { motion } from "framer-motion";
import {
  Cpu,
  Download,
  FolderOpen,
  Image as ImageIcon,
  Play,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  Trash2,
  Video,
  FileText,
  ArrowRight,
  CheckCircle2,
  AlertCircle,
  MessageSquarePlus,
  BookmarkPlus,
  History,
  RotateCcw,
  Eye,
  Wand2,
  Palette,
  Upload,
  Zap,
} from "lucide-react";
import {
  api,
  callLocalAgent,
  del,
  issueLocalAgentTicket,
  post,
  type LocalAgentTicket,
  type Row,
} from "../api";
import { Card } from "../components/ui";
import type { Ctx } from "../context";
import "./LocalWorkshop.css";

const CHANNEL_LABELS: Record<string, string> = {
  all: "全部渠道",
  xiaohongshu: "小红书",
  douyin: "抖音",
  channels: "视频号",
  wechat_mp: "公众号",
  moments: "朋友圈",
  universal: "通用",
};

const MODALITY_LABELS: Record<string, string> = {
  text: "文字",
  copywriting: "文案",
  image: "图片",
  card_images: "图文卡片",
  cover_image: "封面图",
  video: "视频",
  video_portrait: "竖屏视频",
  video_landscape: "横屏视频",
  audio: "音频",
};

const INPUT_FILTER_OPTIONS = [
  { id: "all", label: "全部输入" },
  { id: "text", label: "我有文字" },
  { id: "image", label: "我有图片" },
  { id: "video", label: "我有视频" },
  { id: "audio", label: "我有音频" },
];

const OUTPUT_FILTER_OPTIONS = [
  { id: "all", label: "全部输出" },
  { id: "text", label: "生成文字" },
  { id: "image", label: "生成图片" },
  { id: "video", label: "生成视频" },
];

const DEMO_SOURCE_LABELS: Record<string, string> = {
  preset: "官方业务样片",
  studio_verify: "准入试跑样片",
  manual_upload: "人工维护样片",
  customer_revision: "客户专属样片",
};

function matchesOutputBucket(rawMods: string[], bucket: string): boolean {
  if (bucket === "all") return true;
  const set = new Set((rawMods || []).map((x) => String(x || "").toLowerCase()));
  if (bucket === "text") {
    return set.has("text") || set.has("copywriting") || set.has("script") || set.has("transcript");
  }
  if (bucket === "image") {
    return set.has("image") || set.has("card_images") || set.has("cover_image") || set.has("poster");
  }
  if (bucket === "video") {
    return (
      set.has("video") ||
      set.has("video_portrait") ||
      set.has("video_landscape") ||
      set.has("short_video") ||
      set.has("explainer_video")
    );
  }
  return set.has(bucket);
}

function matchesSkillFilters(sk: Row, channelFilter: string, inputFilter: string, outputFilter: string): boolean {
  if (channelFilter !== "all" && !(sk.tags?.target_channels || []).includes(channelFilter)) {
    return false;
  }
  if (inputFilter !== "all" && !(sk.tags?.input_modalities || []).includes(inputFilter)) {
    return false;
  }
  if (!matchesOutputBucket(sk.tags?.output_modalities || [], outputFilter)) {
    return false;
  }
  return true;
}

function formatBytes(bytes?: number | null): string {
  const n = Number(bytes || 0);
  if (!n) return "—";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

export default function LocalWorkshopPage({ notify }: Ctx) {
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [overview, setOverview] = useState<Row | null>(null);
  const [inputsPool, setInputsPool] = useState<{
    texts: Row[];
    media: Row[];
    knowledge_items: Row[];
  }>({ texts: [], media: [], knowledge_items: [] });

  const [selectedNodeId, setSelectedNodeId] = useState("");
  const [selectedSkillId, setSelectedSkillId] = useState("workshop-social-card-local");
  const [channelFilter, setChannelFilter] = useState("all");
  const [inputModFilter, setInputModFilter] = useState("all");
  const [outputModFilter, setOutputModFilter] = useState("all");
  const [selectedDemoId, setSelectedDemoId] = useState("");
  const [selectedDemoImageIdx, setSelectedDemoImageIdx] = useState(0);
  const [zoomedDemoImageUrl, setZoomedDemoImageUrl] = useState("");

  // Input state (supports existing platform texts, existing videos/images, and local files)
  const [inputTab, setInputTab] = useState<"text" | "media" | "local">("text");
  const [title, setTitle] = useState("");
  const [sourceText, setSourceText] = useState("");
  const [selectedTextRef, setSelectedTextRef] = useState("");
  const [selectedMediaRef, setSelectedMediaRef] = useState("");
  const [selectedMediaLabel, setSelectedMediaLabel] = useState("");
  const [localFilePath, setLocalFilePath] = useState("");
  const [pinnedKbIds, setPinnedKbIds] = useState<string[]>([]);

  // Skill options
  const [cardTheme, setCardTheme] = useState("bone_vermilion");
  const [deckFormat, setDeckFormat] = useState("xhs_3x4");
  const [maxCards, setMaxCards] = useState(4);
  const [videoTheme, setVideoTheme] = useState("arcade");
  const [aspectRatio, setAspectRatio] = useState("9:16");
  const [secondsPerSlide, setSecondsPerSlide] = useState(3.0);
  const [enrichChannel, setEnrichChannel] = useState("xiaohongshu");
  const [enrichGoal, setEnrichGoal] = useState("事实与数据补全");
  const [autoInstallPacks, setAutoInstallPacks] = useState(true);

  // Priority 1/2/3: Semantic primary color palette + Style Reference Image Overlay + Style Clone
  const [usePrimaryColor, setUsePrimaryColor] = useState(false);
  const [primaryColor, setPrimaryColor] = useState("#22509E");
  const [toneMode, setToneMode] = useState<"auto" | "light" | "dark">("light");
  const [palettePreview, setPalettePreview] = useState<Row | null>(null);
  const [layoutArchetype, setLayoutArchetype] = useState("editorial_framed");
  const [useHtmlCloneRender, setUseHtmlCloneRender] = useState(false);
  const [styleRefProfile, setStyleRefProfile] = useState<Row | null>(null);
  const [analyzingRef, setAnalyzingRef] = useState(false);

  // Unified Demo-first preview & Zero-AI Final Export (Platform Presets + Custom Specs)
  const [startWithDemoPreview, setStartWithDemoPreview] = useState(true);
  const [selectedPlatformPreset, setSelectedPlatformPreset] = useState("");
  const [showCustomFinal, setShowCustomFinal] = useState(false);
  const [customFinalWidth, setCustomFinalWidth] = useState("");
  const [customFinalHeight, setCustomFinalHeight] = useState("");
  const [customFinalFps, setCustomFinalFps] = useState("");
  const [customQualityTier, setCustomQualityTier] = useState<"fast" | "standard" | "high">("standard");
  const [customMaxFileMb, setCustomMaxFileMb] = useState("");
  const [customImageFormat, setCustomImageFormat] = useState<"" | "png" | "jpeg" | "webp">("");
  const [renderingFinal, setRenderingFinal] = useState(false);

  // Active job, revision timeline & customer skill overlay saving
  const [initialFeedback, setInitialFeedback] = useState("");
  const [activeJob, setActiveJob] = useState<Row | null>(null);
  const [revisionSession, setRevisionSession] = useState<Row | null>(null);
  const [feedbackText, setFeedbackText] = useState("");
  const [refining, setRefining] = useState(false);
  const [savingRevNo, setSavingRevNo] = useState<number | null>(null);
  const [saveSkillName, setSaveSkillName] = useState("");
  const [saveScopeType, setSaveScopeType] = useState<"user" | "ip" | "team">("user");
  const [saveAsDemo, setSaveAsDemo] = useState(true);
  const [savingCustomerSkill, setSavingCustomerSkill] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [bootstrapping, setBootstrapping] = useState(false);
  const [previewTickets, setPreviewTickets] = useState<Record<string, LocalAgentTicket>>({});

  const ensurePreviewTicket = useCallback(async (nodeId: string) => {
    if (!nodeId) return null;
    try {
      const tk = await issueLocalAgentTicket(nodeId);
      setPreviewTickets((prev) => ({ ...prev, [nodeId]: tk }));
      return tk;
    } catch {
      return null;
    }
  }, []);

  const loadAll = useCallback(async () => {
    setError("");
    try {
      const [ov, inp] = await Promise.all([
        api<Row>("/admin/local-workshop/overview"),
        api<{ texts: Row[]; media: Row[]; knowledge_items: Row[] }>("/admin/local-workshop/inputs"),
      ]);
      setOverview(ov);
      setInputsPool(inp || { texts: [], media: [], knowledge_items: [] });
      const nodes: Row[] = ov?.nodes || [];
      setSelectedNodeId((prev) => {
        if (prev && nodes.some((n) => n.id === prev)) return prev;
        const ready = nodes.find((n) => n.workshop_ready) || nodes.find((n) => n.reachable) || nodes[0];
        return ready ? String(ready.id) : "";
      });
      const recent: Row[] = ov?.recent_jobs || [];
      setActiveJob((prev) => {
        if (!prev) return recent[0] || null;
        const updated = recent.find((j) => j.job_id === prev.job_id);
        return updated || prev;
      });
    } catch (e) {
      setError(e instanceof Error ? e.message : "加载本机工坊失败");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  // Poll active hybrid job while queued/running
  useEffect(() => {
    if (!activeJob || !["queued", "running"].includes(String(activeJob.status || ""))) {
      return;
    }
    const timer = window.setInterval(async () => {
      try {
        const latest = await api<Row>(`/admin/local-workshop/jobs/${activeJob.job_id}`);
        setActiveJob(latest);
        if (["succeeded", "failed", "cancelled", "expired"].includes(String(latest.status || ""))) {
          void loadAll();
          if (latest.node_id) {
            void ensurePreviewTicket(String(latest.node_id));
          }
        }
      } catch {
        // ignore transient poll error
      }
    }, 1500);
    return () => window.clearInterval(timer);
  }, [activeJob, loadAll, ensurePreviewTicket]);

  // Load full revision timeline whenever activeJob changes or completes
  const loadRevisions = useCallback(async (jobId: string) => {
    if (!jobId) {
      setRevisionSession(null);
      return;
    }
    try {
      const res = await api<{ revision_session: Row | null }>(`/admin/local-workshop/jobs/${jobId}/revisions`);
      setRevisionSession(res?.revision_session || null);
    } catch {
      setRevisionSession(null);
    }
  }, []);

  useEffect(() => {
    if (activeJob?.job_id) {
      void loadRevisions(String(activeJob.job_id));
    } else {
      setRevisionSession(null);
    }
  }, [activeJob?.job_id, activeJob?.status, loadRevisions]);

  // Fetch local preview ticket whenever we inspect a job with local outputs
  useEffect(() => {
    const nid = String(activeJob?.node_id || selectedNodeId || "");
    if (nid && !previewTickets[nid]) {
      void ensurePreviewTicket(nid);
    }
  }, [activeJob?.node_id, selectedNodeId, previewTickets, ensurePreviewTicket]);

  const nodes: Row[] = overview?.nodes || [];
  const selectedNode = useMemo(
    () => nodes.find((n) => n.id === selectedNodeId) || null,
    [nodes, selectedNodeId],
  );
  const platformSkills: Row[] = overview?.skills || [];
  const customerSkills: Row[] = overview?.customer_skills || [];
  const allSkills: Row[] = useMemo(() => [...customerSkills, ...platformSkills], [customerSkills, platformSkills]);
  const filteredSkills = useMemo(
    () => platformSkills.filter((s) => matchesSkillFilters(s, channelFilter, inputModFilter, outputModFilter)),
    [platformSkills, channelFilter, inputModFilter, outputModFilter],
  );
  const filteredCustomerSkills = useMemo(
    () => customerSkills.filter((s) => matchesSkillFilters(s, channelFilter, inputModFilter, outputModFilter)),
    [customerSkills, channelFilter, inputModFilter, outputModFilter],
  );
  const selectedSkill = useMemo(
    () => allSkills.find((s) => s.id === selectedSkillId) || filteredSkills[0] || platformSkills[0] || null,
    [allSkills, filteredSkills, platformSkills, selectedSkillId],
  );
  const selectedSkillDemos: Row[] = useMemo(() => selectedSkill?.demos || [], [selectedSkill]);
  const activeDemo: Row | null = useMemo(() => {
    if (!selectedSkillDemos.length) return null;
    return (
      selectedSkillDemos.find((d) => d.demo_id === selectedDemoId) ||
      selectedSkill?.default_demo ||
      selectedSkillDemos[0] ||
      null
    );
  }, [selectedSkillDemos, selectedDemoId, selectedSkill]);

  useEffect(() => {
    const defId = String(selectedSkill?.default_demo?.demo_id || selectedSkill?.demos?.[0]?.demo_id || "");
    setSelectedDemoId(defId);
    setSelectedDemoImageIdx(0);
    setZoomedDemoImageUrl("");
  }, [selectedSkill?.id]);
  const packCatalog: Record<string, Row> = overview?.pack_catalog?.packs || {};

  const handleBootstrapPacks = async () => {
    setBootstrapping(true);
    setError("");
    try {
      const res = await post("/admin/local-workshop/packs/bootstrap", { force: false });
      const builtCount = (res?.built || []).length;
      const warnList: string[] = res?.warnings || [];
      notify(
        builtCount > 0
          ? `已构建 ${builtCount} 个服务端插件包`
          : warnList[0] || "服务端插件包已就绪",
      );
      await loadAll();
    } catch (e) {
      setError(e instanceof Error ? e.message : "准备服务端插件包失败");
    } finally {
      setBootstrapping(false);
    }
  };

  const handleInstallPack = async (packId: string) => {
    if (!selectedNodeId) {
      setError("请先选择一个在线的本机执行节点");
      return;
    }
    setError("");
    try {
      await post(`/admin/local-workshop/nodes/${selectedNodeId}/packs/install`, { pack_id: packId });
      notify(`已下发插件包 ${packId} 安装指令，请稍候刷新查看状态`);
      window.setTimeout(() => void loadAll(), 2500);
    } catch (e) {
      setError(e instanceof Error ? e.message : "安装插件包失败");
    }
  };

  const handleUninstallPack = async (packId: string) => {
    if (!selectedNodeId) return;
    setError("");
    try {
      await post(`/admin/local-workshop/nodes/${selectedNodeId}/packs/uninstall`, { pack_id: packId });
      notify(`已下发卸载插件包 ${packId} 指令`);
      window.setTimeout(() => void loadAll(), 2000);
    } catch (e) {
      setError(e instanceof Error ? e.message : "卸载插件包失败");
    }
  };

  const handlePruneCache = async () => {
    if (!selectedNodeId) return;
    setError("");
    try {
      await post(`/admin/local-workshop/nodes/${selectedNodeId}/packs/prune`, {});
      notify("已下发清理本机临时缓存指令");
    } catch (e) {
      setError(e instanceof Error ? e.message : "清理缓存失败");
    }
  };

  const handlePickLocalFile = async (kind: "video" | "image") => {
    setError("");
    try {
      const tk = selectedNodeId ? await ensurePreviewTicket(selectedNodeId) : undefined;
      const res = await callLocalAgent<Row>("/local/pick-file", { kind }, tk || undefined);
      if (res?.path) {
        setLocalFilePath(String(res.path));
        setSelectedMediaRef("");
        setSelectedMediaLabel(`本机文件：${res.filename || res.path}`);
        notify("已选择本机文件（零上传）");
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "打开本机文件选择器失败，请确认本机执行端已启动");
    }
  };

  const handleRevealLocalPath = async (localPath: string, nodeId?: string) => {
    try {
      const tk = nodeId ? await ensurePreviewTicket(nodeId) : undefined;
      await callLocalAgent("/local/reveal", { path: localPath }, tk || undefined);
    } catch (e) {
      setError(e instanceof Error ? e.message : "打开本机文件夹失败");
    }
  };

  useEffect(() => {
    if (!usePrimaryColor || !primaryColor) {
      setPalettePreview(null);
      return;
    }
    let cancelled = false;
    void post("/admin/local-workshop/palette/preview", {
      primary_color: primaryColor,
      tone_mode: toneMode,
    })
      .then((res) => {
        if (!cancelled) setPalettePreview(res?.palette || null);
      })
      .catch(() => {
        if (!cancelled) setPalettePreview(null);
      });
    return () => {
      cancelled = true;
    };
  }, [usePrimaryColor, primaryColor, toneMode]);

  const handleAnalyzeStyleReference = async (file: File | null) => {
    if (!file) return;
    setAnalyzingRef(true);
    setError("");
    try {
      const fd = new FormData();
      fd.append("file", file);
      fd.append("use_vlm", "true");
      const resp = await fetch("/api/admin/local-workshop/style-reference/analyze", {
        method: "POST",
        body: fd,
        credentials: "include",
      });
      if (!resp.ok) {
        const txt = await resp.text();
        throw new Error(txt || "参考图风格解析失败");
      }
      const prof: Row = await resp.json();
      setStyleRefProfile(prof);
      if (prof.primary_color) {
        setUsePrimaryColor(true);
        setPrimaryColor(String(prof.primary_color));
      }
      if (prof.tone_mode === "dark" || prof.tone_mode === "light") {
        setToneMode(prof.tone_mode);
      }
      if (prof.palette) setPalettePreview(prof.palette);
      if (prof.layout_archetype) setLayoutArchetype(String(prof.layout_archetype));
      if (prof.deck_format) setDeckFormat(String(prof.deck_format));
      if (prof.aspect_ratio === "16:9" || prof.aspect_ratio === "9:16") {
        setAspectRatio(String(prof.aspect_ratio));
      }
      notify(`已解析参考图风格：主色 ${prof.primary_color} · ${prof.layout_label || prof.layout_archetype}`);
    } catch (e) {
      setError(e instanceof Error ? e.message : "解析参考图失败");
    } finally {
      setAnalyzingRef(false);
    }
  };

  const handleRunSkill = async () => {
    if (!selectedSkill) return;
    setSubmitting(true);
    setError("");
    try {
      const baseId = String(selectedSkill.parent_skill_id || selectedSkill.id);
      const options: Record<string, any> =
        baseId === "workshop-social-card-local"
          ? { theme: cardTheme, deck_format: deckFormat, max_cards: maxCards, layout_archetype: layoutArchetype }
          : baseId === "workshop-style-clone-local"
            ? {
                deck_format: deckFormat,
                max_cards: maxCards,
                layout_archetype: layoutArchetype,
                use_html_render: useHtmlCloneRender,
              }
            : baseId === "workshop-media-video-local"
              ? { theme: videoTheme, aspect_ratio: aspectRatio, seconds_per_slide: secondsPerSlide }
              : { target_channel: enrichChannel, enrich_goal: enrichGoal };

      if (usePrimaryColor && primaryColor) {
        options.primary_color = primaryColor;
        options.tone_mode = toneMode;
      }
      if (styleRefProfile?.ref_id) {
        options.style_reference_id = String(styleRefProfile.ref_id);
      }

      const job = await post("/admin/local-workshop/jobs", {
        skill_id: selectedSkill.id,
        node_id: selectedSkill.execution_mode === "cloud_only" ? null : selectedNodeId || null,
        title: title.trim(),
        source_text: sourceText,
        media_ref_id: selectedMediaRef || null,
        local_file_path: localFilePath || null,
        pinned_knowledge_ids: pinnedKbIds,
        options,
        auto_install_packs: autoInstallPacks,
        render_tier: selectedSkill.execution_mode === "cloud_only" ? "final" : startWithDemoPreview ? "demo" : "final",
        initial_feedback: initialFeedback.trim(),
      });
      setActiveJob(job);
      setFeedbackText("");
      setSavingRevNo(null);
      notify(
        selectedSkill.execution_mode === "cloud_only"
          ? "云端执行已完成"
          : startWithDemoPreview
            ? "已派发「统一极速 Demo 预览」至本机，确认效果后可零 AI 一键渲高清正片"
            : "已下发高清正片渲染计划至本机执行端",
      );
      if (job?.node_id) {
        void ensurePreviewTicket(String(job.node_id));
      }
      void loadAll();
    } catch (e) {
      setError(e instanceof Error ? e.message : "发起端云任务失败");
    } finally {
      setSubmitting(false);
    }
  };

  const activeJobModality: "image" | "video" = useMemo(() => {
    if (activeJob?.primary_modality === "video") return "video";
    if ((activeJob?.outputs || []).some((o: Row) => o.modality === "video")) return "video";
    return "image";
  }, [activeJob]);

  const matchingExportPresets: Row[] = useMemo(() => {
    const all: Row[] = overview?.platform_export_presets || [];
    return all.filter((p) => p.modality === activeJobModality);
  }, [overview?.platform_export_presets, activeJobModality]);

  useEffect(() => {
    if (!matchingExportPresets.length) return;
    if (!selectedPlatformPreset || !matchingExportPresets.some((p) => p.id === selectedPlatformPreset)) {
      setSelectedPlatformPreset(String(matchingExportPresets[0].id));
    }
  }, [matchingExportPresets, selectedPlatformPreset]);

  const handleRenderFinalFromDemo = async () => {
    if (!activeJob?.job_id) return;
    setRenderingFinal(true);
    setError("");
    try {
      const payload: Record<string, any> = {
        platform_preset: selectedPlatformPreset || null,
        quality_tier: customQualityTier,
        node_id: selectedNodeId || activeJob.node_id || null,
        auto_install_packs: autoInstallPacks,
      };
      if (showCustomFinal) {
        if (customFinalWidth.trim()) payload.custom_width = Number(customFinalWidth);
        if (customFinalHeight.trim()) payload.custom_height = Number(customFinalHeight);
        if (customFinalFps.trim()) payload.custom_fps = Number(customFinalFps);
        if (customMaxFileMb.trim()) payload.max_file_mb = Number(customMaxFileMb);
        if (customImageFormat) payload.image_format = customImageFormat;
      }
      const finalJob = await post(`/admin/local-workshop/jobs/${activeJob.job_id}/render-final`, payload);
      setActiveJob(finalJob);
      notify("已零 AI 复用母版计划，正在本机渲染目标平台高清正片…");
      if (finalJob?.node_id) {
        void ensurePreviewTicket(String(finalJob.node_id));
      }
      void loadAll();
    } catch (e) {
      setError(e instanceof Error ? e.message : "渲染高清正片失败");
    } finally {
      setRenderingFinal(false);
    }
  };

  const handleSubmitFeedbackRefine = async () => {
    if (!activeJob?.job_id || !feedbackText.trim()) {
      setError("请先填写针对本次结果的修改意见");
      return;
    }
    setRefining(true);
    setError("");
    try {
      const res = await post(`/admin/local-workshop/jobs/${activeJob.job_id}/refine`, {
        feedback_text: feedbackText.trim(),
        base_revision_no: activeJob.revision_no ?? undefined,
        node_id: selectedNodeId || activeJob.node_id || null,
      });
      if (res?.job) setActiveJob(res.job);
      if (res?.revision_session) setRevisionSession(res.revision_session);
      setFeedbackText("");
      notify("已根据修改意见生成新一轮临时覆写（Overlay）并重新执行；未另存为前不会影响原 Skill");
      void loadAll();
    } catch (e) {
      setError(e instanceof Error ? e.message : "提交修改意见重生成失败");
    } finally {
      setRefining(false);
    }
  };

  const handleApplyDemoRecommendedOptions = (demo: Row) => {
    const rec = demo?.recommended_options || {};
    if (rec.theme) {
      if (selectedSkill?.id === "workshop-media-video-local" || selectedSkill?.parent_skill_id === "workshop-media-video-local") {
        setVideoTheme(String(rec.theme));
      } else {
        setCardTheme(String(rec.theme));
      }
    }
    if (rec.deck_format) setDeckFormat(String(rec.deck_format));
    if (rec.max_cards) setMaxCards(Number(rec.max_cards));
    if (rec.aspect_ratio) setAspectRatio(String(rec.aspect_ratio));
    if (rec.seconds_per_slide) setSecondsPerSlide(Number(rec.seconds_per_slide));
    if (rec.target_channel) setEnrichChannel(String(rec.target_channel));
    if (rec.enrich_goal) setEnrichGoal(String(rec.enrich_goal));
    if (rec.primary_color) {
      setUsePrimaryColor(true);
      setPrimaryColor(String(rec.primary_color));
    }
    if (rec.tone_mode === "light" || rec.tone_mode === "dark" || rec.tone_mode === "auto") {
      setToneMode(rec.tone_mode);
    }
    if (rec.layout_archetype) setLayoutArchetype(String(rec.layout_archetype));
    notify("已按该固定 Demo 的风格参数填充下方配置");
  };

  const handleSaveOverlayAsCustomerSkill = async (revNo: number) => {
    if (!revisionSession?.session_id || !saveSkillName.trim()) {
      setError("请为要另存为的客户级 Skill 输入名称");
      return;
    }
    setSavingCustomerSkill(true);
    setError("");
    try {
      const saved = await post(
        `/admin/local-workshop/revisions/${revisionSession.session_id}/save-customer-skill`,
        {
          revision_no: revNo,
          name: saveSkillName.trim(),
          scope_type: saveScopeType,
          save_as_demo: saveAsDemo,
        },
      );
      // If server is remote and couldn't read local output files directly, upload via unified presign -> PUT -> commit
      if (saveAsDemo && saved?.demo?.needs_client_asset_upload) {
        const revObj = (revisionSession.revisions || []).find((r: Row) => Number(r.revision_no) === Number(revNo));
        const revOutputs: Row[] = revObj?.outputs || [];
        const uploadedObjs: Row[] = [];
        let textOut = "";
        for (const out of revOutputs) {
          if (out.modality === "text" && out.text) {
            textOut = String(out.text);
            continue;
          }
          const localUrl = buildLocalPreviewUrl(out);
          if (!localUrl) continue;
          try {
            const r = await fetch(localUrl);
            if (!r.ok) continue;
            const blob = await r.blob();
            const fname = String(out.filename || (out.modality === "video" ? "demo.mp4" : "demo.webp"));
            const presign = await post(`/admin/local-workshop/demos/${encodeURIComponent(saved.id)}/presign-upload`, {
              filename: fname,
              content_type: blob.type || (out.modality === "video" ? "video/mp4" : "image/webp"),
              size_bytes: Math.max(1, blob.size),
              max_duration_sec: 30,
            });
            const isServerPut = presign.upload_transport !== "cos_direct" && String(presign.upload_url || "").startsWith("/");
            const putResp = await fetch(String(presign.upload_url), {
              method: String(presign.upload_method || "PUT"),
              headers: presign.headers || {},
              body: blob,
              credentials: isServerPut ? "include" : "omit",
            });
            if (putResp.ok) {
              if (isServerPut) {
                uploadedObjs.push(await putResp.json());
              } else {
                uploadedObjs.push({
                  filename: fname,
                  object_key: presign.object_key,
                  storage_mode: "oss",
                  asset_url: presign.read_url,
                  mime_type: blob.type || "application/octet-stream",
                  size_bytes: blob.size,
                });
              }
            }
          } catch {
            // ignore if browser cannot reach local preview
          }
        }
        if (uploadedObjs.length > 0 || textOut) {
          await post(`/admin/local-workshop/demos/${encodeURIComponent(saved.id)}/commit-upload`, {
            title: `${saved.name} · 专属效果样片`,
            summary: `固化自第 ${revNo} 轮修改效果`,
            input_title: String(revisionSession.base_inputs?.title || ""),
            input_text: String(revisionSession.base_inputs?.source_text || ""),
            output_text: textOut,
            uploaded_objects: uploadedObjs,
            demo_id: String(saved.demo.demo_id || ""),
            source_type: "customer_revision",
          }).catch(() => undefined);
        }
      }
      setSavingRevNo(null);
      setSaveSkillName("");
      notify(
        saveAsDemo
          ? `已将第 ${revNo} 轮覆写另存为客户级 Skill「${saved.name}」，并已固化本轮效果为专属 Demo`
          : `已将第 ${revNo} 轮覆写另存为可复用的客户级 Skill「${saved.name}」`,
      );
      await loadAll();
      if (activeJob?.job_id) await loadRevisions(String(activeJob.job_id));
    } catch (e) {
      setError(e instanceof Error ? e.message : "另存为客户级 Skill 失败");
    } finally {
      setSavingCustomerSkill(false);
    }
  };

  const handleRollbackCustomerSkill = async (cskillId: string) => {
    setError("");
    try {
      const res = await post(`/admin/local-workshop/customer-skills/${cskillId}/rollback`, {});
      notify(`已回滚客户级 Skill 至 v${res.version}`);
      await loadAll();
    } catch (e) {
      setError(e instanceof Error ? e.message : "回滚客户级 Skill 失败");
    }
  };

  const handleDeleteCustomerSkill = async (cskillId: string) => {
    setError("");
    try {
      await del(`/admin/local-workshop/customer-skills/${cskillId}`);
      if (selectedSkillId === cskillId) setSelectedSkillId(platformSkills[0]?.id || "");
      notify("已移除该客户级 Skill（不影响平台原 Skill）");
      await loadAll();
    } catch (e) {
      setError(e instanceof Error ? e.message : "删除客户级 Skill 失败");
    }
  };

  const handleUseOutputAsNextInput = (out: Row) => {
    if (out.modality === "text") {
      setTitle(String(out.title || ""));
      setSourceText(String(out.text || ""));
      setSelectedTextRef(`workshop_output:${out.output_record_id}`);
      setInputTab("text");
      if (selectedSkillId === "workshop-text-kb-enrich") {
        setSelectedSkillId("workshop-social-card-local");
      }
      notify("已将生成文字填入下一步入参，可直接生成图文卡片或视频");
    } else if (out.modality === "video" || out.modality === "image") {
      setSelectedMediaRef(`workshop_output:${out.output_record_id}`);
      setLocalFilePath("");
      setSelectedMediaLabel(`${out.modality === "video" ? "工坊视频" : "工坊图片"}：${out.title || out.filename}`);
      setInputTab("media");
      setSelectedSkillId("workshop-media-video-local");
      notify("已将生成的媒体设为下一步入参");
    }
  };

  const buildLocalPreviewUrl = (out: Row) => {
    const nid = String(out.node_id || activeJob?.node_id || selectedNodeId || "");
    const tk = previewTickets[nid];
    if (!tk || !out.local_asset_id) return "";
    const port = Number(tk.local_port || out.local_port || 18899);
    return `http://127.0.0.1:${port}/local/workshop/preview/${encodeURIComponent(String(out.local_asset_id))}?ticket=${encodeURIComponent(tk.ticket)}`;
  };

  if (loading) {
    return (
      <Card>
        <p className="muted">正在加载管理员专属「本机工坊（Beta）」…</p>
      </Card>
    );
  }

  return (
    <motion.div
      className="lw-shell"
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.32, ease: "easeOut" }}
    >
      {/* Header & Node/Pack Control Bar */}
      <div className="lw-hero">
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 12, flexWrap: "wrap" }}>
          <div>
            <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
              <span
                style={{
                  width: 34,
                  height: 34,
                  borderRadius: 10,
                  background: "linear-gradient(135deg, #4f46e5, #06b6d4)",
                  display: "inline-grid",
                  placeItems: "center",
                  boxShadow: "0 0 20px rgba(34,211,238,0.45)",
                }}
              >
                <Cpu size={18} color="#fff" />
              </span>
              <h2 className="lw-hero-title">本机工坊 · 端云协同创作引擎</h2>
              <span className="lw-badge-cyan">
                <Zap size={11} /> Beta 管理员专属
              </span>
              <span className="lw-badge-emerald">
                <ShieldCheck size={11} /> Skill 核心零下发
              </span>
            </div>
            <p className="muted" style={{ margin: "8px 0 0", fontSize: 13 }}>
              云端锁死 Skill 规则与已核验知识库，客户本机按需懒加载轻量插件包完成高速渲染；支持统一极轻 Demo 秒开预览、多轮覆写迭代、品牌主色/仿版与零 AI 多平台高清正片导出。
            </p>
          </div>
          <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
            <button type="button" className="text-button" onClick={() => void loadAll()}>
              <RefreshCw size={14} /> 刷新状态
            </button>
            <button
              type="button"
              className="primary"
              disabled={bootstrapping}
              onClick={() => void handleBootstrapPacks()}
            >
              <Download size={14} /> {bootstrapping ? "构建中…" : "准备服务端插件包"}
            </button>
            {selectedNodeId && (
              <button type="button" className="text-button" onClick={() => void handlePruneCache()}>
                <Trash2 size={14} /> 清理本机缓存
              </button>
            )}
          </div>
        </div>

        {/* Live Telemetry Strip */}
        <div className="lw-metrics-strip">
          <div className="lw-metric-tile">
            <span className="lw-metric-label">本机算力节点</span>
            <span className="lw-metric-value" style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
              <span className={`lw-pulse-dot ${selectedNode?.workshop_ready ? "" : "offline"}`} />
              {selectedNode ? selectedNode.name : "待连接本机执行端"}
            </span>
          </div>
          <div className="lw-metric-tile">
            <span className="lw-metric-label">可用 Skills / 客户级定制</span>
            <span className="lw-metric-value">
              {platformSkills.length} 平台 · <span style={{ color: "#c4b5fd" }}>{customerSkills.length} 客户定制</span>
            </span>
          </div>
          <div className="lw-metric-tile">
            <span className="lw-metric-label">统一 Demo 展示标准</span>
            <span className="lw-metric-value" style={{ color: "#67e8f9", fontSize: 13 }}>
              图 480px WebP · 视 360p@12fps
            </span>
          </div>
          <div className="lw-metric-tile">
            <span className="lw-metric-label">对象存储与分发（仅新菜单生效）</span>
            <span className="lw-metric-value" style={{ color: "#6ee7b7", fontSize: 13 }}>
              {overview?.cos_status?.cos_enabled
                ? `腾讯云 COS 直读 · ${overview.cos_status.bucket}`
                : "服务端极轻压缩直存"}
            </span>
          </div>
        </div>

        {/* COS Direct Downloads Strip (Agent Installers & Plugin Packs — New Admin Menu Only) */}
        {overview?.downloads_catalog && (
          <div className="lw-subbox" style={{ marginTop: 12, display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12, flexWrap: "wrap" }}>
            <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
              <span style={{ fontSize: 12.5, fontWeight: 700, color: "#67e8f9" }}>
                <Download size={13} style={{ verticalAlign: "-2px", marginRight: 5 }} />
                客户端与组件分发（{overview.cos_status?.cos_enabled ? "COS 直下" : "本地直下"}）
              </span>
              {Object.values((overview.downloads_catalog.installers || {}) as Record<string, Row>).map((inst) =>
                inst.available ? (
                  <a
                    key={String(inst.os_key)}
                    href={String(inst.download_url)}
                    className="lw-badge"
                    style={{ textDecoration: "none", color: "#6ee7b7", borderColor: "rgba(52,211,153,0.4)" }}
                    title={inst.storage_mode === "oss" ? `直连 COS 下载 (${inst.cos_object_key})` : "本机下载"}
                  >
                    <Download size={11} /> {inst.filename} ({formatBytes(inst.size_bytes)})
                    {inst.storage_mode === "oss" ? " · COS" : ""}
                  </a>
                ) : (
                  <span key={String(inst.os_key)} className="lw-badge" style={{ opacity: 0.55 }}>
                    {inst.os_key} 待构建
                  </span>
                ),
              )}
            </div>
            {overview.cos_status?.cos_enabled && (
              <button
                type="button"
                className="text-button"
                onClick={async () => {
                  try {
                    const res = await post("/admin/local-workshop/downloads/sync-cos", { force: false });
                    notify(
                      `COS 同步完成：安装包 ${res.installers?.uploaded?.length || 0}、插件包 ${res.packs?.uploaded?.length || 0}、Demo ${res.demos?.uploaded || 0}`,
                    );
                    await loadAll();
                  } catch (err) {
                    setError(err instanceof Error ? err.message : "同步 COS 失败");
                  }
                }}
              >
                <Upload size={13} /> 同步安装包/插件/Demo 到 COS
              </button>
            )}
          </div>
        )}

        {error && (
          <div className="lw-error-banner" style={{ marginTop: 12 }}>
            <AlertCircle size={16} />
            <span>{error}</span>
          </div>
        )}

        {/* Node selector & capabilities */}
        <div className="lw-subbox" style={{ marginTop: 14, display: "grid", gap: 10 }}>
          <div style={{ display: "flex", gap: 12, alignItems: "center", flexWrap: "wrap" }}>
            <label style={{ fontSize: 13, fontWeight: 600 }}>目标本机执行节点：</label>
            <select
              value={selectedNodeId}
              onChange={(e) => setSelectedNodeId(e.target.value)}
              style={{ minWidth: 260, width: "auto" }}
            >
              {nodes.length === 0 && <option value="">暂无已配对本机节点（请先启动融合执行端）</option>}
              {nodes.map((n) => (
                <option key={n.id} value={n.id}>
                  {n.name} · {n.workshop_ready ? "工坊就绪" : n.reachable ? "在线(旧版)" : "离线"} ({n.platform_key || n.os_platform || "unknown"})
                </option>
              ))}
            </select>
            {selectedNode && (
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap", fontSize: 12 }}>
                <span className={`badge ${selectedNode.workshop_ready ? "good" : "warn"}`}>
                  {selectedNode.workshop_ready ? "协议 v1 在线" : selectedNode.reachable ? "在线但未启用工坊" : "节点离线"}
                </span>
                {selectedNode.cpu_cores && <span className="badge">{selectedNode.cpu_cores} 核 CPU</span>}
                {selectedNode.disk_free_gb != null && <span className="badge">可用磁盘 {selectedNode.disk_free_gb} GB</span>}
                {(selectedNode.hw_encoders || []).length > 0 && (
                  <span className="badge good">硬编加速: {(selectedNode.hw_encoders || []).join(", ")}</span>
                )}
              </div>
            )}
          </div>

          {/* Plugin packs strip */}
          <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
            {["pack-media-core", "pack-fonts-cjk", "pack-web-render"].map((pid) => {
              const spec = packCatalog[pid];
              const installed = selectedNode?.installed_packs?.[pid];
              const platKey = selectedNode?.platform_key || overview?.pack_catalog?.host_platform || "";
              const allArts = (spec?.artifacts || {}) as Record<string, Row>;
              const srvArt = allArts[platKey] || allArts.noarch;
              const readyPlats = Object.keys(allArts);
              return (
                <div
                  key={pid}
                  style={{
                    padding: "8px 12px",
                    borderRadius: 10,
                    border: installed ? "1px solid rgba(16,185,129,0.4)" : "1px solid rgba(148,163,184,0.18)",
                    background: installed ? "rgba(16,185,129,0.08)" : "rgba(15,23,42,0.7)",
                    display: "flex",
                    alignItems: "center",
                    gap: 10,
                    fontSize: 12,
                  }}
                >
                  <div>
                    <strong>{pid}</strong>
                    <div className="muted">
                      {installed
                        ? `本机已装 v${installed.version} (${formatBytes(installed.size_bytes)})`
                        : srvArt
                          ? `服务端就绪 v${srvArt.version} (${formatBytes(srvArt.size_bytes)}${srvArt.cos_object_key ? " · COS" : ""})`
                          : readyPlats.length > 0
                            ? `已就绪: ${readyPlats.join(", ")}`
                            : "按需自动构建 / 零下载兜底"}
                    </div>
                  </div>
                  {selectedNode?.workshop_ready && !installed && srvArt && (
                    <button type="button" className="text-button" onClick={() => void handleInstallPack(pid)}>
                      安装
                    </button>
                  )}
                  {selectedNode?.workshop_ready && installed && (
                    <button type="button" className="text-button" onClick={() => void handleUninstallPack(pid)}>
                      卸载
                    </button>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      </div>

      {/* Main 2-column workspace: Left Input + Skill Picker, Right Execution & Preview */}
      <div className="lw-two-col" style={{ display: "grid", gridTemplateColumns: "minmax(360px, 1.08fr) minmax(380px, 1fr)", gap: 18, alignItems: "start" }}>
        {/* Left Column: Inputs + Skills */}
        <div style={{ display: "grid", gap: 18 }}>
          {/* Step 1: Reusable Inputs */}
          <div className="lw-panel">
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 10 }}>
              <h3 style={{ margin: 0, fontSize: 15 }}>1. 选择入参（支持平台已有文字 / 视频 / 图片及本机文件）</h3>
              <div style={{ display: "flex", gap: 6 }}>
                <button
                  type="button"
                  className={inputTab === "text" ? "primary" : "text-button"}
                  style={{ padding: "4px 10px", fontSize: 12 }}
                  onClick={() => setInputTab("text")}
                >
                  <FileText size={13} /> 已有文字 ({inputsPool.texts.length})
                </button>
                <button
                  type="button"
                  className={inputTab === "media" ? "primary" : "text-button"}
                  style={{ padding: "4px 10px", fontSize: 12 }}
                  onClick={() => setInputTab("media")}
                >
                  <Video size={13} /> 已有视频/图片 ({inputsPool.media.length})
                </button>
                <button
                  type="button"
                  className={inputTab === "local" ? "primary" : "text-button"}
                  style={{ padding: "4px 10px", fontSize: 12 }}
                  onClick={() => setInputTab("local")}
                >
                  <FolderOpen size={13} /> 本机文件
                </button>
              </div>
            </div>

            {inputTab === "text" && (
              <div style={{ display: "grid", gap: 10 }}>
                <select
                  value={selectedTextRef}
                  onChange={(e) => {
                    const val = e.target.value;
                    setSelectedTextRef(val);
                    const found = inputsPool.texts.find((t) => t.ref_id === val);
                    if (found) {
                      setTitle(String(found.title || ""));
                      setSourceText(String(found.text || ""));
                    }
                  }}
                >
                  <option value="">-- 从平台已有稿件 / 选题逐字稿 / 工坊产出中选择文字 --</option>
                  {inputsPool.texts.map((t) => (
                    <option key={t.ref_id} value={t.ref_id}>
                      [{t.source_label}] {t.title}
                    </option>
                  ))}
                </select>
                <input
                  type="text"
                  placeholder="标题 / 主题（选填，将用于封面或视频顶部标题条）"
                  value={title}
                  onChange={(e) => setTitle(e.target.value)}
                />
                <textarea
                  rows={5}
                  placeholder="选择上方已有文字后会自动填充于此，也可以直接粘贴或编辑文字作为入参…"
                  value={sourceText}
                  onChange={(e) => setSourceText(e.target.value)}
                />
                {selectedSkill?.knowledge_policy?.enabled && inputsPool.knowledge_items.length > 0 && (
                  <div style={{ fontSize: 12, padding: 8, borderRadius: 8, background: "rgba(37,99,235,0.05)" }}>
                    <div style={{ fontWeight: 600, marginBottom: 6 }}>
                      可选：指定必须参考的已核验知识条目（不选时云端也会自动检索知识库）：
                    </div>
                    <div style={{ display: "flex", gap: 6, flexWrap: "wrap", maxHeight: 84, overflowY: "auto" }}>
                      {inputsPool.knowledge_items.slice(0, 12).map((kb) => {
                        const checked = pinnedKbIds.includes(kb.id);
                        return (
                          <button
                            key={kb.id}
                            type="button"
                            className={checked ? "primary" : "text-button"}
                            style={{ fontSize: 11, padding: "2px 8px" }}
                            onClick={() =>
                              setPinnedKbIds((prev) =>
                                checked ? prev.filter((x) => x !== kb.id) : [...prev, kb.id],
                              )
                            }
                          >
                            {checked ? "✓ " : ""}{kb.title}
                          </button>
                        );
                      })}
                    </div>
                  </div>
                )}
              </div>
            )}

            {inputTab === "media" && (
              <div style={{ display: "grid", gap: 8 }}>
                {inputsPool.media.length === 0 ? (
                  <p className="muted" style={{ fontSize: 13 }}>
                    平台暂未查到历史生成的视频或图片，可先用文字生成一个图文卡片/视频，或切到「本机文件」直接选取。
                  </p>
                ) : (
                  <div style={{ maxHeight: 210, overflowY: "auto", display: "grid", gap: 6 }}>
                    {inputsPool.media.map((m) => {
                      const active = selectedMediaRef === m.ref_id;
                      return (
                        <button
                          key={m.ref_id}
                          type="button"
                          onClick={() => {
                            if (active) {
                              setSelectedMediaRef("");
                              setSelectedMediaLabel("");
                            } else {
                              setSelectedMediaRef(String(m.ref_id));
                              setLocalFilePath("");
                              setSelectedMediaLabel(`[${m.source_label}] ${m.title}`);
                            }
                          }}
                          style={{
                            textAlign: "left",
                            padding: "8px 10px",
                            borderRadius: 8,
                            border: active ? "1.5px solid var(--accent, #2563eb)" : "1px solid var(--line)",
                            background: active ? "rgba(37,99,235,0.06)" : "transparent",
                            display: "flex",
                            justifyContent: "space-between",
                            alignItems: "center",
                            cursor: "pointer",
                          }}
                        >
                          <span style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 13 }}>
                            {m.modality === "video" ? <Video size={14} /> : <ImageIcon size={14} />}
                            <strong>{m.title}</strong>
                          </span>
                          <span className="badge">{m.source_label}</span>
                        </button>
                      );
                    })}
                  </div>
                )}
              </div>
            )}

            {inputTab === "local" && (
              <div style={{ display: "grid", gap: 10 }}>
                <div style={{ display: "flex", gap: 8 }}>
                  <button type="button" className="text-button" onClick={() => void handlePickLocalFile("image")}>
                    <ImageIcon size={14} /> 选择本机图片（零上传）
                  </button>
                  <button type="button" className="text-button" onClick={() => void handlePickLocalFile("video")}>
                    <Video size={14} /> 选择本机视频（零上传）
                  </button>
                </div>
                <input
                  type="text"
                  placeholder="或直接输入本机文件绝对路径（仅在本机执行端读取，不上传服务器）"
                  value={localFilePath}
                  onChange={(e) => {
                    setLocalFilePath(e.target.value);
                    setSelectedMediaRef("");
                    setSelectedMediaLabel(e.target.value ? `本机路径：${e.target.value}` : "");
                  }}
                />
              </div>
            )}

            {(selectedMediaLabel || sourceText.trim()) && (
              <div style={{ marginTop: 10, paddingTop: 10, borderTop: "1px dashed var(--line)", display: "flex", gap: 8, flexWrap: "wrap", fontSize: 12 }}>
                {sourceText.trim() && <span className="badge good">已选文字：{sourceText.trim().length} 字</span>}
                {selectedMediaLabel && (
                  <span className="badge good">
                    已选媒体：{selectedMediaLabel}{" "}
                    <button
                      type="button"
                      style={{ marginLeft: 4, border: 0, background: "transparent", cursor: "pointer", color: "inherit" }}
                      onClick={() => {
                        setSelectedMediaRef("");
                        setLocalFilePath("");
                        setSelectedMediaLabel("");
                      }}
                    >
                      ×
                    </button>
                  </span>
                )}
              </div>
            )}
          </div>

          {/* Step 2: Tag-driven Skill Selection + WYSIWYG Fixed Demo Showcase */}
          <div className="lw-panel">
            <div style={{ display: "grid", gap: 8, marginBottom: 12 }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8 }}>
                <h3 style={{ margin: 0, fontSize: 15 }}>2. 选择 Skill（按输入/输出/渠道筛选 · 所见即所得预览效果）</h3>
                {(channelFilter !== "all" || inputModFilter !== "all" || outputModFilter !== "all") && (
                  <button
                    type="button"
                    className="text-button"
                    style={{ padding: "2px 8px", fontSize: 11 }}
                    onClick={() => {
                      setChannelFilter("all");
                      setInputModFilter("all");
                      setOutputModFilter("all");
                    }}
                  >
                    重置筛选
                  </button>
                )}
              </div>

              {/* Input / Output / Channel 3-row quick filter */}
              <div style={{ display: "grid", gap: 6, padding: "8px 10px", borderRadius: 8, background: "rgba(15,23,42,0.025)", border: "1px solid var(--line)" }}>
                <div style={{ display: "flex", gap: 4, flexWrap: "wrap", alignItems: "center" }}>
                  <span className="muted" style={{ fontSize: 11, minWidth: 52 }}>手里素材：</span>
                  {INPUT_FILTER_OPTIONS.map((opt) => (
                    <button
                      key={opt.id}
                      type="button"
                      className={inputModFilter === opt.id ? "primary" : "text-button"}
                      style={{ padding: "2px 8px", fontSize: 11 }}
                      onClick={() => setInputModFilter(opt.id)}
                    >
                      {opt.label}
                    </button>
                  ))}
                </div>
                <div style={{ display: "flex", gap: 4, flexWrap: "wrap", alignItems: "center" }}>
                  <span className="muted" style={{ fontSize: 11, minWidth: 52 }}>目标产物：</span>
                  {OUTPUT_FILTER_OPTIONS.map((opt) => (
                    <button
                      key={opt.id}
                      type="button"
                      className={outputModFilter === opt.id ? "primary" : "text-button"}
                      style={{ padding: "2px 8px", fontSize: 11 }}
                      onClick={() => setOutputModFilter(opt.id)}
                    >
                      {opt.label}
                    </button>
                  ))}
                </div>
                <div style={{ display: "flex", gap: 4, flexWrap: "wrap", alignItems: "center" }}>
                  <span className="muted" style={{ fontSize: 11, minWidth: 52 }}>投放渠道：</span>
                  {["all", "xiaohongshu", "douyin", "channels", "wechat_mp", "moments"].map((ch) => (
                    <button
                      key={ch}
                      type="button"
                      className={channelFilter === ch ? "primary" : "text-button"}
                      style={{ padding: "2px 8px", fontSize: 11 }}
                      onClick={() => setChannelFilter(ch)}
                    >
                      {CHANNEL_LABELS[ch] || ch}
                    </button>
                  ))}
                </div>
              </div>
            </div>

            {filteredCustomerSkills.length > 0 && (
              <div style={{ marginBottom: 12, display: "grid", gap: 8 }}>
                <div style={{ fontSize: 12, fontWeight: 600, color: "var(--accent, #2563eb)" }}>
                  已另存为的客户级 Skill（仅展示显式保存项，临时修改覆写不可见）
                </div>
                {filteredCustomerSkills.map((sk) => {
                  const isSelected = sk.id === selectedSkill?.id;
                  return (
                    <div
                      key={sk.id}
                      className={`lw-skill-card customer ${isSelected ? "active" : ""}`}
                      onClick={() => setSelectedSkillId(sk.id)}
                    >
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                        <strong style={{ fontSize: 13, display: "inline-flex", alignItems: "center", gap: 6 }}>
                          <BookmarkPlus size={14} /> {sk.name}
                        </strong>
                        <div style={{ display: "flex", gap: 4, alignItems: "center" }} onClick={(e) => e.stopPropagation()}>
                          <span className="badge good">客户定制 v{sk.customer_version || 1}</span>
                          {Number(sk.history_count || 0) > 0 && (
                            <button
                              type="button"
                              className="text-button"
                              style={{ padding: "2px 6px", fontSize: 11 }}
                              onClick={() => void handleRollbackCustomerSkill(sk.id)}
                              title="回滚到上一版本"
                            >
                              <RotateCcw size={12} /> 回滚
                            </button>
                          )}
                          <button
                            type="button"
                            className="text-button"
                            style={{ padding: "2px 6px", fontSize: 11 }}
                            onClick={() => void handleDeleteCustomerSkill(sk.id)}
                            title="删除此客户级 Skill（不影响平台原 Skill）"
                          >
                            <Trash2 size={12} />
                          </button>
                        </div>
                      </div>
                      <p className="muted" style={{ margin: "4px 0 0", fontSize: 11 }}>
                        继承自「{sk.parent_skill_name}」· 作用域：{sk.scope_type} · 规则 {(sk.overlays?.prompt_rules || []).length} 条
                      </p>
                    </div>
                  );
                })}
              </div>
            )}

            <div style={{ display: "grid", gap: 10 }}>
              {filteredSkills.length === 0 && filteredCustomerSkills.length === 0 && (
                <p className="muted" style={{ fontSize: 13 }}>
                  当前「输入/输出/渠道」筛选条件下暂无匹配 Skill，请点击右上角「重置筛选」查看全部。
                </p>
              )}
              {filteredSkills.map((sk) => {
                const isSelected = sk.id === selectedSkill?.id;
                const reqPacks: string[] = sk.required_packs || [];
                const missingPacks = reqPacks.filter((p) => !selectedNode?.installed_packs?.[p]);
                return (
                  <div
                    key={sk.id}
                    className={`lw-skill-card ${isSelected ? "active" : ""}`}
                    onClick={() => setSelectedSkillId(sk.id)}
                  >
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                      <strong style={{ fontSize: 14, display: "inline-flex", alignItems: "center", gap: 6 }}>
                        <Sparkles size={14} /> {sk.name}
                      </strong>
                      <span className={`badge ${sk.execution_mode === "cloud_only" ? "" : "good"}`}>
                        {sk.execution_mode === "cloud_only" ? "纯云端 + 知识库" : "云端编排 + 本机执行"}
                      </span>
                    </div>
                    <p className="muted" style={{ margin: "6px 0", fontSize: 12, lineHeight: 1.5 }}>{sk.summary}</p>
                    <div style={{ display: "flex", gap: 6, flexWrap: "wrap", fontSize: 11 }}>
                      <span className="badge">
                        入参：{(sk.tags?.input_modalities || []).map((m: string) => MODALITY_LABELS[m] || m).join("/")}
                      </span>
                      <span className="badge">
                        出参：{(sk.tags?.output_modalities || []).map((m: string) => MODALITY_LABELS[m] || m).join("/")}
                      </span>
                      <span className="badge">
                        渠道：{(sk.tags?.target_channels || []).map((c: string) => CHANNEL_LABELS[c] || c).join("/")}
                      </span>
                      {sk.knowledge_policy?.enabled && <span className="badge good">自动挂载已核验知识库</span>}
                      {reqPacks.length === 0 && sk.execution_mode === "client_hybrid" && (
                        <span className="badge good">内置 Pillow（零额外插件下载）</span>
                      )}
                      {reqPacks.length > 0 && (
                        <span className={`badge ${missingPacks.length === 0 ? "good" : "warn"}`}>
                          {missingPacks.length === 0
                            ? `所需插件已就绪 (${reqPacks.join(", ")})`
                            : `首次将懒加载：${missingPacks.join(", ")}`}
                        </span>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>

            {/* WYSIWYG Fixed Demo Showcase for the Selected Skill */}
            {selectedSkill && activeDemo && (
              <motion.div
                key={activeDemo.demo_id}
                className="lw-stage"
                initial={{ opacity: 0, y: 6 }}
                animate={{ opacity: 1, y: 0 }}
                transition={{ duration: 0.22 }}
                style={{ marginTop: 14 }}
              >
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                    <Eye size={15} color="#2563eb" />
                    <strong style={{ fontSize: 13 }}>所见即所得 · 固定效果 Demo 预览</strong>
                    <span className="badge good">
                      {activeDemo.inherited_from_parent
                        ? "继承自底座官方样片"
                        : DEMO_SOURCE_LABELS[activeDemo.source_type] || "固定样片"}
                    </span>
                  </div>
                  {activeDemo.recommended_options && Object.keys(activeDemo.recommended_options).length > 0 && (
                    <button
                      type="button"
                      className="text-button"
                      style={{ padding: "2px 8px", fontSize: 11 }}
                      onClick={() => handleApplyDemoRecommendedOptions(activeDemo)}
                    >
                      <Wand2 size={12} /> 按此 Demo 风格配置参数
                    </button>
                  )}
                </div>

                {selectedSkillDemos.length > 1 && (
                  <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                    {selectedSkillDemos.map((dm: Row) => (
                      <button
                        key={dm.demo_id}
                        type="button"
                        className={dm.demo_id === activeDemo.demo_id ? "primary" : "text-button"}
                        style={{ padding: "2px 8px", fontSize: 11 }}
                        onClick={() => {
                          setSelectedDemoId(dm.demo_id);
                          setSelectedDemoImageIdx(0);
                          setZoomedDemoImageUrl("");
                        }}
                      >
                        {dm.title}
                      </button>
                    ))}
                  </div>
                )}

                <div className="muted" style={{ fontSize: 12 }}>
                  <strong>{activeDemo.title}</strong>
                  {activeDemo.summary ? ` — ${activeDemo.summary}` : ""}
                </div>

                {/* Input Sample -> Output Showcase */}
                <div style={{ display: "grid", gap: 8 }}>
                  {activeDemo.input_sample && (activeDemo.input_sample.title || activeDemo.input_sample.text) && (
                    <div style={{ padding: "8px 10px", borderRadius: 8, background: "var(--surface, #fff)", border: "1px dashed var(--line)", fontSize: 12 }}>
                      <div style={{ fontWeight: 600, marginBottom: 4, color: "var(--muted)" }}>
                        示例输入（{MODALITY_LABELS[activeDemo.input_sample.modality] || "文字"}）：{activeDemo.input_sample.title}
                      </div>
                      {activeDemo.input_sample.text && (
                        <div style={{ whiteSpace: "pre-wrap", lineHeight: 1.5, maxHeight: 88, overflowY: "auto" }}>
                          {activeDemo.input_sample.text}
                        </div>
                      )}
                    </div>
                  )}

                  {/* Demo Outputs */}
                  {(() => {
                    const demoOuts: Row[] = activeDemo.outputs || [];
                    const imgOuts = demoOuts.filter((o) => o.modality === "image" && o.asset_url);
                    const vidOuts = demoOuts.filter((o) => o.modality === "video" && o.asset_url);
                    const txtOuts = demoOuts.filter((o) => o.modality === "text" && o.text);
                    const activeImg = imgOuts[selectedDemoImageIdx] || imgOuts[0];
                    return (
                      <div style={{ display: "grid", gap: 8 }}>
                        {vidOuts.map((v, vIdx) => (
                          <div key={vIdx} style={{ display: "grid", gap: 4 }}>
                            <video
                              key={v.asset_url}
                              src={v.asset_url}
                              poster={String(v.poster_url || activeDemo.cover?.asset_url || "") || undefined}
                              controls
                              preload="metadata"
                              style={{ width: "100%", maxHeight: 320, borderRadius: 8, background: "#000" }}
                            />
                            <div className="muted" style={{ fontSize: 11 }}>
                              固定样片视频：{v.title || v.filename}
                              {v.width && v.height ? ` · ${v.width}×${v.height}` : ""}
                              {v.duration_sec ? ` · ${v.duration_sec}s` : ""}
                              {v.size_bytes ? ` · ${formatBytes(v.size_bytes)}` : ""}
                            </div>
                          </div>
                        ))}

                        {imgOuts.length > 0 && (
                          <div style={{ display: "grid", gap: 8 }}>
                            {activeImg && (
                              <div style={{ display: "grid", gap: 4 }}>
                                <img
                                  src={zoomedDemoImageUrl || activeImg.asset_url}
                                  alt={activeImg.title || "固定 Demo 效果预览"}
                                  onClick={() =>
                                    setZoomedDemoImageUrl((prev) => (prev ? "" : String(activeImg.asset_url)))
                                  }
                                  style={{
                                    width: "100%",
                                    maxHeight: zoomedDemoImageUrl ? 560 : 320,
                                    objectFit: "contain",
                                    borderRadius: 8,
                                    background: "rgba(15,23,42,0.04)",
                                    border: "1px solid var(--line)",
                                    cursor: "zoom-in",
                                  }}
                                />
                                <div className="muted" style={{ fontSize: 11, display: "flex", justifyContent: "space-between" }}>
                                  <span>
                                    第 {Math.min(selectedDemoImageIdx + 1, imgOuts.length)} / {imgOuts.length} 张 · {activeImg.title || activeImg.filename}
                                    {activeImg.width && activeImg.height ? ` (${activeImg.width}×${activeImg.height})` : ""}
                                  </span>
                                  <span>点击图片可放大/还原</span>
                                </div>
                              </div>
                            )}
                            {imgOuts.length > 1 && (
                              <div style={{ display: "flex", gap: 6, overflowX: "auto", paddingBottom: 2 }}>
                                {imgOuts.map((im, iIdx) => (
                                  <button
                                    key={im.filename || iIdx}
                                    type="button"
                                    onClick={() => {
                                      setSelectedDemoImageIdx(iIdx);
                                      setZoomedDemoImageUrl("");
                                    }}
                                    style={{
                                      padding: 2,
                                      borderRadius: 6,
                                      border: iIdx === selectedDemoImageIdx ? "2px solid var(--accent, #38bdf8)" : "1px solid var(--line)",
                                      background: "rgba(15, 23, 42, 0.85)",
                                      cursor: "pointer",
                                      flexShrink: 0,
                                    }}
                                  >
                                    <img
                                      src={im.asset_url}
                                      alt={im.title || `样图 ${iIdx + 1}`}
                                      style={{ width: 58, height: 74, objectFit: "cover", borderRadius: 4, display: "block" }}
                                    />
                                  </button>
                                ))}
                              </div>
                            )}
                          </div>
                        )}

                        {txtOuts.map((t, tIdx) => (
                          <div
                            key={tIdx}
                            style={{
                              padding: 10,
                              borderRadius: 8,
                              background: "var(--surface, #fff)",
                              border: "1px solid var(--line)",
                              display: "grid",
                              gap: 4,
                            }}
                          >
                            <div style={{ fontSize: 12, fontWeight: 600, color: "#15803d" }}>
                              固定生成效果：{t.title || "成稿样片"}
                            </div>
                            <div style={{ whiteSpace: "pre-wrap", fontSize: 12, lineHeight: 1.6, maxHeight: 200, overflowY: "auto" }}>
                              {t.text}
                            </div>
                          </div>
                        ))}
                      </div>
                    );
                  })()}
                </div>
              </motion.div>
            )}

            {/* Dynamic Skill Options + Brand Primary Color + Reference Image Style Guide */}
            {selectedSkill && (
              <div style={{ marginTop: 14, paddingTop: 12, borderTop: "1px solid var(--line)", display: "grid", gap: 10 }}>
                {(selectedSkill.id === "workshop-social-card-local" ||
                  selectedSkill.parent_skill_id === "workshop-social-card-local") && (
                  <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr 1fr", gap: 8 }}>
                    <label style={{ fontSize: 12 }}>
                      版式规格
                      <select value={deckFormat} onChange={(e) => setDeckFormat(e.target.value)}>
                        <option value="xhs_3x4">小红书 3:4 组图</option>
                        <option value="wechat_cover_pair">公众号双封面</option>
                        <option value="square_1x1">朋友圈 1:1 方图</option>
                      </select>
                    </label>
                    <label style={{ fontSize: 12 }}>
                      配色风格
                      <select value={cardTheme} onChange={(e) => setCardTheme(e.target.value)} disabled={usePrimaryColor}>
                        {(overview?.themes?.card || []).map((t: Row) => (
                          <option key={t.id} value={t.id}>{t.name}</option>
                        ))}
                      </select>
                    </label>
                    <label style={{ fontSize: 12 }}>
                      最大页数
                      <select value={maxCards} onChange={(e) => setMaxCards(Number(e.target.value))}>
                        {[3, 4, 6, 8].map((n) => (
                          <option key={n} value={n}>{n} 页</option>
                        ))}
                      </select>
                    </label>
                  </div>
                )}

                {(selectedSkill.id === "workshop-style-clone-local" ||
                  selectedSkill.parent_skill_id === "workshop-style-clone-local") && (
                  <div style={{ display: "grid", gap: 8 }}>
                    <div style={{ display: "grid", gridTemplateColumns: "1.4fr 1fr 0.8fr", gap: 8 }}>
                      <label style={{ fontSize: 12 }}>
                        仿版版式骨架（可由下方参考图自动识别）
                        <select value={layoutArchetype} onChange={(e) => setLayoutArchetype(e.target.value)}>
                          {(overview?.layout_archetypes || []).map((a: Row) => (
                            <option key={a.id} value={a.id}>{a.label}</option>
                          ))}
                        </select>
                      </label>
                      <label style={{ fontSize: 12 }}>
                        输出规格
                        <select value={deckFormat} onChange={(e) => setDeckFormat(e.target.value)}>
                          <option value="xhs_3x4">小红书 3:4 组图</option>
                          <option value="square_1x1">朋友圈 1:1 方图</option>
                          <option value="wechat_cover_pair">公众号双封面</option>
                        </select>
                      </label>
                      <label style={{ fontSize: 12 }}>
                        页数
                        <select value={maxCards} onChange={(e) => setMaxCards(Number(e.target.value))}>
                          {[3, 4, 6].map((n) => (
                            <option key={n} value={n}>{n} 页</option>
                          ))}
                        </select>
                      </label>
                    </div>
                    <label style={{ fontSize: 12, display: "inline-flex", alignItems: "center", gap: 6 }}>
                      <input
                        type="checkbox"
                        checked={useHtmlCloneRender}
                        onChange={(e) => setUseHtmlCloneRender(e.target.checked)}
                      />
                      本机已安装 pack-web-render 时优先启用无头浏览器 HTML/CSS 高保真渲染（未装时自动回落零下载 Pillow）
                    </label>
                  </div>
                )}

                {(selectedSkill.id === "workshop-media-video-local" ||
                  selectedSkill.parent_skill_id === "workshop-media-video-local") && (
                  <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr 1fr", gap: 8 }}>
                    <label style={{ fontSize: 12 }}>
                      目标画幅
                      <select value={aspectRatio} onChange={(e) => setAspectRatio(e.target.value)}>
                        <option value="9:16">9:16 竖屏</option>
                        <option value="16:9">16:9 横屏</option>
                      </select>
                    </label>
                    <label style={{ fontSize: 12 }}>
                      视觉风格
                      <select value={videoTheme} onChange={(e) => setVideoTheme(e.target.value)} disabled={usePrimaryColor}>
                        {(overview?.themes?.video || []).map((t: Row) => (
                          <option key={t.id} value={t.id}>{t.name}</option>
                        ))}
                      </select>
                    </label>
                    <label style={{ fontSize: 12 }}>
                      单页时长
                      <select value={secondsPerSlide} onChange={(e) => setSecondsPerSlide(Number(e.target.value))}>
                        <option value={2.5}>2.5 秒/页</option>
                        <option value={3.0}>3.0 秒/页</option>
                        <option value={4.5}>4.5 秒/页</option>
                      </select>
                    </label>
                  </div>
                )}

                {selectedSkill.execution_mode === "client_hybrid" && (
                  <div style={{ padding: 10, borderRadius: 10, border: "1px solid var(--line)", background: "rgba(15,23,42,0.02)", display: "grid", gap: 10 }}>
                    {/* Priority 1: Brand Primary Color & Safe Semantic Palette */}
                    <div style={{ display: "grid", gap: 8 }}>
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                        <label style={{ fontSize: 12, fontWeight: 600, display: "inline-flex", alignItems: "center", gap: 6 }}>
                          <input
                            type="checkbox"
                            checked={usePrimaryColor}
                            onChange={(e) => setUsePrimaryColor(e.target.checked)}
                          />
                          <Palette size={14} /> 指定主色调（自动派生 WCAG 安全色板，直通图文与视频）
                        </label>
                        {usePrimaryColor && (
                          <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                            <input
                              type="color"
                              value={primaryColor}
                              onChange={(e) => setPrimaryColor(e.target.value.toUpperCase())}
                              style={{ width: 28, height: 24, padding: 0, border: "1px solid var(--line)", borderRadius: 4, cursor: "pointer" }}
                            />
                            <code style={{ fontSize: 11 }}>{primaryColor}</code>
                            <select
                              value={toneMode}
                              onChange={(e) => setToneMode(e.target.value as "auto" | "light" | "dark")}
                              style={{ fontSize: 11, padding: "2px 6px" }}
                            >
                              <option value="light">浅底基底</option>
                              <option value="dark">深底基底</option>
                              <option value="auto">智能基底</option>
                            </select>
                          </div>
                        )}
                      </div>

                      <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                        {(overview?.brand_color_presets || []).map((bp: Row) => {
                          const active = usePrimaryColor && primaryColor.toUpperCase() === String(bp.primary_color).toUpperCase();
                          return (
                            <button
                              key={bp.id}
                              type="button"
                              className={active ? "primary" : "text-button"}
                              style={{ padding: "2px 8px", fontSize: 11, display: "inline-flex", alignItems: "center", gap: 5 }}
                              onClick={() => {
                                setUsePrimaryColor(true);
                                setPrimaryColor(String(bp.primary_color));
                                setToneMode(bp.tone_mode === "dark" ? "dark" : "light");
                              }}
                            >
                              <span
                                style={{
                                  width: 10,
                                  height: 10,
                                  borderRadius: 99,
                                  background: bp.primary_color,
                                  border: "1px solid rgba(0,0,0,0.2)",
                                  display: "inline-block",
                                }}
                              />
                              {bp.name}
                            </button>
                          );
                        })}
                      </div>

                      {usePrimaryColor && palettePreview && (
                        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", fontSize: 11 }}>
                          <span className="muted">派生安全色板：</span>
                          {[
                            ["背景", palettePreview.bg],
                            ["卡片", palettePreview.surface],
                            ["主强调", palettePreview.accent],
                            ["主字", palettePreview.ink],
                            ["辅助", palettePreview.secondary],
                          ].map(([lbl, hex]) => (
                            <span key={String(lbl)} style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                              <span style={{ width: 12, height: 12, borderRadius: 3, background: String(hex), border: "1px solid rgba(0,0,0,0.18)" }} />
                              <span>{lbl}</span>
                            </span>
                          ))}
                          <span className="badge good">文字对比度 {palettePreview.ink_contrast}:1</span>
                        </div>
                      )}
                    </div>

                    {/* Priority 2 & 3: Style Reference Image Guide (吸色 + 调性 Overlay + 仿版参考图) */}
                    <div style={{ paddingTop: 8, borderTop: "1px dashed var(--line)", display: "grid", gap: 8 }}>
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                        <span style={{ fontSize: 12, fontWeight: 600, display: "inline-flex", alignItems: "center", gap: 6 }}>
                          <Upload size={13} />
                          {selectedSkill.id === "workshop-style-clone-local"
                            ? "上传参考案例图（提取主色、深浅基底与版式骨架）"
                            : "可选：上传风格参考图（自动吸色 & 调性引导，作为风格覆写注入当前 Skill）"}
                        </span>
                        <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                          <label className="text-button" style={{ padding: "3px 8px", fontSize: 11, cursor: "pointer" }}>
                            {analyzingRef ? "解析参考图中…" : styleRefProfile ? "更换参考图" : "选择参考图片"}
                            <input
                              type="file"
                              accept="image/png,image/jpeg,image/webp"
                              style={{ display: "none" }}
                              disabled={analyzingRef}
                              onChange={(e) => void handleAnalyzeStyleReference(e.target.files?.[0] || null)}
                            />
                          </label>
                          {styleRefProfile && (
                            <button
                              type="button"
                              className="text-button"
                              style={{ padding: "2px 6px", fontSize: 11 }}
                              onClick={() => setStyleRefProfile(null)}
                            >
                              清除
                            </button>
                          )}
                        </div>
                      </div>

                      {styleRefProfile && (
                        <div style={{ display: "flex", gap: 10, alignItems: "flex-start", padding: 8, borderRadius: 8, background: "var(--surface, #fff)", border: "1px solid var(--line)", fontSize: 11 }}>
                          <img
                            src={styleRefProfile.preview_url}
                            alt="风格参考图"
                            style={{ width: 64, height: 80, objectFit: "cover", borderRadius: 6, border: "1px solid var(--line)", flexShrink: 0 }}
                          />
                          <div style={{ display: "grid", gap: 4 }}>
                            <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                              <strong>{styleRefProfile.layout_label || styleRefProfile.layout_archetype}</strong>
                              <span className="badge good">
                                主色 {styleRefProfile.primary_color} · {styleRefProfile.tone_mode === "dark" ? "深底" : "浅底"}
                              </span>
                              <span className="badge">{styleRefProfile.vlm_used ? "VLM 视觉增强" : "确定性视觉算法"}</span>
                            </div>
                            <div className="muted">{styleRefProfile.style_summary}</div>
                          </div>
                        </div>
                      )}
                    </div>
                  </div>
                )}

                {selectedSkill.id === "workshop-text-kb-enrich" && (
                  <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8 }}>
                    <label style={{ fontSize: 12 }}>
                      目标渠道
                      <select value={enrichChannel} onChange={(e) => setEnrichChannel(e.target.value)}>
                        <option value="xiaohongshu">小红书</option>
                        <option value="douyin">抖音</option>
                        <option value="wechat_mp">公众号</option>
                        <option value="universal">通用</option>
                      </select>
                    </label>
                    <label style={{ fontSize: 12 }}>
                      补全方向
                      <select value={enrichGoal} onChange={(e) => setEnrichGoal(e.target.value)}>
                        <option value="事实与数据补全">事实与数据补全</option>
                        <option value="口播化改写补全">口播化改写补全</option>
                        <option value="小红书干货结构化">小红书干货结构化</option>
                      </select>
                    </label>
                  </div>
                )}

                <div style={{ display: "grid", gap: 8 }}>
                  {/* Upfront optional instructions/ideas applied directly on first run (Rev 0 Overlay) */}
                  <div style={{ display: "grid", gap: 4 }}>
                    <label style={{ fontSize: 12, fontWeight: 600, display: "inline-flex", alignItems: "center", gap: 6 }}>
                      <MessageSquarePlus size={13} /> 本次执行附加要求 / 想法（选填 · 首次调用即生效，不改原 Skill）
                    </label>
                    <textarea
                      rows={2}
                      placeholder="例如：开头不要寒暄直接上数据对比、标题控制在12字以内、字号放大一点、精简为3页、多结合客户理赔案例…"
                      value={initialFeedback}
                      onChange={(e) => setInitialFeedback(e.target.value)}
                    />
                  </div>
                  {selectedSkill.execution_mode === "client_hybrid" && (
                    <label
                      style={{
                        fontSize: 12,
                        display: "inline-flex",
                        alignItems: "center",
                        gap: 6,
                        padding: "6px 10px",
                        borderRadius: 8,
                        background: "rgba(37,99,235,0.06)",
                        border: "1px solid rgba(37,99,235,0.2)",
                      }}
                    >
                      <input
                        type="checkbox"
                        checked={startWithDemoPreview}
                        onChange={(e) => setStartWithDemoPreview(e.target.checked)}
                      />
                      <span>
                        <strong>先出统一极速 Demo 预览</strong>（图 480px WebP / 视频 360p@12fps），确认效果后再零 AI 渲高清正片
                      </span>
                    </label>
                  )}
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10 }}>
                    <label style={{ fontSize: 12, display: "inline-flex", alignItems: "center", gap: 6 }}>
                      <input
                        type="checkbox"
                        checked={autoInstallPacks}
                        onChange={(e) => setAutoInstallPacks(e.target.checked)}
                      />
                      缺失插件包时自动从服务端懒加载
                    </label>
                    <button
                      type="button"
                      className="primary"
                      disabled={submitting}
                      onClick={() => void handleRunSkill()}
                    >
                      <Play size={14} />{" "}
                      {submitting
                        ? "正在派发…"
                        : selectedSkill.execution_mode === "client_hybrid" && startWithDemoPreview
                          ? "极速生成 Demo 预览"
                          : "开始执行"}
                    </button>
                  </div>
                </div>
              </div>
            )}
          </div>
        </div>

        {/* Right Column: Live Execution, Security Audit & Local Preview */}
        <div style={{ display: "grid", gap: 18 }}>
          <div className="lw-panel">
            <h3 style={{ margin: "0 0 10px", fontSize: 15 }}>3. 实时执行看板与本机 127.0.0.1 预览</h3>
            {!activeJob ? (
              <p className="muted" style={{ fontSize: 13 }}>
                选择左侧入参与 Skill 后点击「开始执行」，即可在此查看云端安全审计、本机懒加载插件进度与高清成片预览。
              </p>
            ) : (
              <div style={{ display: "grid", gap: 12 }}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  <div>
                    <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                      <strong>{activeJob.skill_name || activeJob.skill_id}</strong>
                      {activeJob.execution_mode === "client_hybrid" && (
                        <span className={`badge ${activeJob.render_tier === "demo" ? "" : "good"}`}>
                          {activeJob.render_tier === "demo"
                            ? `极速 Demo 预览${activeJob.render_spec?.width ? ` (${activeJob.render_spec.width}×${activeJob.render_spec.height})` : ""}`
                            : `${activeJob.zero_ai_retarget ? "零 AI 母版渲染 · " : ""}高清正片${activeJob.render_spec?.width ? ` (${activeJob.render_spec.width}×${activeJob.render_spec.height})` : ""}`}
                        </span>
                      )}
                    </div>
                    <div className="muted" style={{ fontSize: 12 }}>
                      任务号：{activeJob.job_id}
                      {activeJob.node_name ? ` · 执行节点：${activeJob.node_name}` : " · 云端执行"}
                      {activeJob.render_spec?.preset_label ? ` · ${activeJob.render_spec.preset_label}` : ""}
                    </div>
                  </div>
                  <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                    {activeJob.parent_demo_job_id && (
                      <button
                        type="button"
                        className="text-button"
                        style={{ padding: "2px 8px", fontSize: 11 }}
                        onClick={async () => {
                          const src = await api<Row>(`/admin/local-workshop/jobs/${activeJob.parent_demo_job_id}`);
                          setActiveJob(src);
                        }}
                      >
                        返回原 Demo 继续导出
                      </button>
                    )}
                    <span
                      className={`badge ${
                        activeJob.status === "succeeded"
                          ? "good"
                          : activeJob.status === "failed"
                            ? "warn"
                            : ""
                      }`}
                    >
                      {activeJob.status} ({activeJob.percent ?? 0}%)
                    </span>
                  </div>
                </div>

                {/* Progress bar */}
                <div className="lw-progress-track">
                  <div
                    className={`lw-progress-fill ${activeJob.status === "failed" ? "failed" : ""}`}
                    style={{
                      width: `${Math.max(5, Math.min(100, Number(activeJob.percent || 0)))}%`,
                    }}
                  />
                </div>
                <div style={{ fontSize: 13 }}>{activeJob.detail}</div>

                {/* Cloud-Client Security Audit Badge */}
                {activeJob.plan_audit && (
                  <div className="lw-audit-banner">
                    <ShieldCheck size={15} color="#34d399" />
                    <span>
                      <strong>安全审计通过：</strong>Skill 原文零下发
                      {activeJob.plan_audit.plan_bytes
                        ? ` · 仅下发 ${activeJob.plan_audit.plan_bytes} B 声明式指令 (${(activeJob.plan_audit.atomic_ops || []).join(" → ")})`
                        : " · 纯云端执行"}
                    </span>
                  </div>
                )}

                {/* Outputs Preview */}
                {(activeJob.outputs || []).length > 0 && (
                  <div style={{ display: "grid", gap: 12 }}>
                    {(activeJob.outputs || []).map((out: Row, idx: number) => {
                      const previewUrl = out.storage_mode === "local_path" ? buildLocalPreviewUrl(out) : "";
                      return (
                        <div
                          key={out.output_record_id || idx}
                          style={{ padding: 12, borderRadius: 10, border: "1px solid var(--line)", display: "grid", gap: 8 }}
                        >
                          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                            <strong style={{ fontSize: 13, display: "inline-flex", alignItems: "center", gap: 6 }}>
                              <CheckCircle2 size={14} color="#16a34a" />
                              {out.title || out.filename}
                            </strong>
                            <div style={{ display: "flex", gap: 6 }}>
                              <button
                                type="button"
                                className="primary"
                                style={{ padding: "3px 10px", fontSize: 12 }}
                                onClick={() => handleUseOutputAsNextInput(out)}
                              >
                                <ArrowRight size={13} /> 作为下一步入参
                              </button>
                              {out.local_path && (
                                <button
                                  type="button"
                                  className="text-button"
                                  style={{ padding: "3px 8px", fontSize: 12 }}
                                  onClick={() => void handleRevealLocalPath(String(out.local_path), String(out.node_id || activeJob.node_id || ""))}
                                >
                                  <FolderOpen size={13} /> 打开文件夹
                                </button>
                              )}
                            </div>
                          </div>

                          {out.modality === "text" && (
                            <div style={{ whiteSpace: "pre-wrap", fontSize: 13, lineHeight: 1.65, padding: 10, borderRadius: 8, background: "rgba(15,23,42,0.03)", maxHeight: 280, overflowY: "auto" }}>
                              {out.text}
                            </div>
                          )}

                          {out.modality === "image" && previewUrl && (
                            <img
                              src={previewUrl}
                              alt={out.title || "本机预览图"}
                              style={{ maxWidth: "100%", maxHeight: 360, borderRadius: 8, objectFit: "contain", background: "#0f172a0a" }}
                            />
                          )}

                          {out.modality === "video" && previewUrl && (
                            <video
                              src={previewUrl}
                              controls
                              style={{ width: "100%", maxHeight: 380, borderRadius: 8, background: "#000" }}
                            />
                          )}

                          {out.local_path && (
                            <div className="muted" style={{ fontSize: 11, wordBreak: "break-all" }}>
                              本机落盘：{out.local_path}
                              {out.width && out.height ? ` · ${out.width}×${out.height}` : ""}
                              {out.duration_sec ? ` · ${out.duration_sec}s` : ""}
                              {out.size_bytes ? ` · ${formatBytes(out.size_bytes)}` : ""}
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>
                )}
                {/* Zero-AI High-Res Final Export Panel (Platform Presets + Custom Specs) */}
                {activeJob.execution_mode === "client_hybrid" &&
                  activeJob.status === "succeeded" &&
                  activeJob.master_plan && (
                    <div className="lw-final-panel">
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                        <strong style={{ fontSize: 13, color: "#6ee7b7", display: "inline-flex", alignItems: "center", gap: 6 }}>
                          <CheckCircle2 size={15} />
                          {activeJob.render_tier === "demo"
                            ? "确认 Demo 效果无误？零 AI 一键渲染目标平台高清正片"
                            : "零 AI 复用当前母版 · 导出其他平台规格正片"}
                        </strong>
                        <span className="badge good">零 AI 调用 · 100% 内容一致</span>
                      </div>

                      <div style={{ display: "grid", gap: 6 }}>
                        <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                          {matchingExportPresets.map((p: Row) => (
                            <button
                              key={p.id}
                              type="button"
                              className={selectedPlatformPreset === p.id ? "primary" : "text-button"}
                              style={{ padding: "4px 10px", fontSize: 11 }}
                              onClick={() => setSelectedPlatformPreset(String(p.id))}
                            >
                              {p.name}
                            </button>
                          ))}
                        </div>
                        {(() => {
                          const curP = matchingExportPresets.find((p) => p.id === selectedPlatformPreset);
                          return curP ? (
                            <div className="muted" style={{ fontSize: 11 }}>
                              规格说明：{curP.width}×{curP.height}
                              {curP.fps ? ` · ${curP.fps} fps` : ""}
                              {curP.image_format ? ` · ${String(curP.image_format).toUpperCase()}` : ""}
                              {curP.max_file_mb ? ` · 上限 ≤ ${curP.max_file_mb} MB` : ""}
                              {" — "}
                              {curP.note}
                            </div>
                          ) : null;
                        })()}
                      </div>

                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                        <button
                          type="button"
                          className="text-button"
                          style={{ padding: "2px 8px", fontSize: 11 }}
                          onClick={() => setShowCustomFinal((v) => !v)}
                        >
                          {showCustomFinal ? "收起自定义分辨率/体积" : "高级：自定义分辨率 / 帧率 / 画质 / 文件大小上限"}
                        </button>
                        <button
                          type="button"
                          className="primary"
                          disabled={renderingFinal}
                          onClick={() => void handleRenderFinalFromDemo()}
                        >
                          <Sparkles size={13} />{" "}
                          {renderingFinal ? "正在本机渲染正片…" : "确认效果 · 零 AI 渲染高清正片"}
                        </button>
                      </div>

                      {showCustomFinal && (
                        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(110px, 1fr))", gap: 8, paddingTop: 6, borderTop: "1px dashed var(--line)" }}>
                          <label style={{ fontSize: 11 }}>
                            自定义宽 (px)
                            <input type="number" placeholder="如 1080" value={customFinalWidth} onChange={(e) => setCustomFinalWidth(e.target.value)} />
                          </label>
                          <label style={{ fontSize: 11 }}>
                            自定义高 (px)
                            <input type="number" placeholder="如 1920" value={customFinalHeight} onChange={(e) => setCustomFinalHeight(e.target.value)} />
                          </label>
                          {activeJobModality === "video" ? (
                            <label style={{ fontSize: 11 }}>
                              帧率 (FPS)
                              <input type="number" placeholder="24 / 30 / 60" value={customFinalFps} onChange={(e) => setCustomFinalFps(e.target.value)} />
                            </label>
                          ) : (
                            <label style={{ fontSize: 11 }}>
                              图片格式
                              <select value={customImageFormat} onChange={(e) => setCustomImageFormat(e.target.value as "" | "png" | "jpeg" | "webp")}>
                                <option value="">跟随预设</option>
                                <option value="png">PNG 无损</option>
                                <option value="jpeg">JPG 轻量</option>
                                <option value="webp">WebP 高压缩</option>
                              </select>
                            </label>
                          )}
                          <label style={{ fontSize: 11 }}>
                            画质档位
                            <select value={customQualityTier} onChange={(e) => setCustomQualityTier(e.target.value as "fast" | "standard" | "high")}>
                              <option value="fast">轻量极速</option>
                              <option value="standard">标准高清</option>
                              <option value="high">极致原画</option>
                            </select>
                          </label>
                          <label style={{ fontSize: 11 }}>
                            大小上限 (MB)
                            <input type="number" step="0.5" placeholder="如 2 或 50" value={customMaxFileMb} onChange={(e) => setCustomMaxFileMb(e.target.value)} />
                          </label>
                        </div>
                      )}

                      {(activeJob.final_exports || []).length > 0 && (
                        <div style={{ paddingTop: 6, borderTop: "1px dashed var(--line)", display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center", fontSize: 11 }}>
                          <span className="muted">已从此 Demo 导出的正片：</span>
                          {(activeJob.final_exports || []).map((ex: Row) => (
                            <button
                              key={ex.job_id}
                              type="button"
                              className="text-button"
                              style={{ padding: "2px 8px", fontSize: 11 }}
                              onClick={async () => {
                                const j = await api<Row>(`/admin/local-workshop/jobs/${ex.job_id}`);
                                setActiveJob(j);
                              }}
                            >
                              {ex.preset_label || ex.preset_id}
                            </button>
                          ))}
                        </div>
                      )}
                    </div>
                  )}

                {/* Multi-round Feedback & Ephemeral Overlay Revision Panel */}
                {activeJob.revision_session_id && ["succeeded", "failed"].includes(String(activeJob.status || "")) && (
                  <div className="lw-feedback-panel" style={{ marginTop: 6 }}>
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                      <strong style={{ fontSize: 13, display: "inline-flex", alignItems: "center", gap: 6 }}>
                        <MessageSquarePlus size={14} /> 针对当前结果提交修改意见（支持多轮连续迭代）
                      </strong>
                      <span className="muted" style={{ fontSize: 11 }}>
                        修改仅生成临时覆写层，不会影响原 Skill
                      </span>
                    </div>
                    <textarea
                      rows={2}
                      placeholder="例如：换暗夜鎏金风格、字号放大一点、标题精简到12字以内、多结合客户案例…"
                      value={feedbackText}
                      onChange={(e) => setFeedbackText(e.target.value)}
                    />
                    <div style={{ display: "flex", justifyContent: "flex-end" }}>
                      <button
                        type="button"
                        className="primary"
                        disabled={refining || !feedbackText.trim()}
                        onClick={() => void handleSubmitFeedbackRefine()}
                      >
                        <RefreshCw size={13} /> {refining ? "正在按意见重生成…" : "提交意见并重新生成"}
                      </button>
                    </div>

                    {/* Full Revision Chain Timeline */}
                    {revisionSession && (revisionSession.revisions || []).length > 0 && (
                      <div style={{ paddingTop: 8, borderTop: "1px dashed var(--line)", display: "grid", gap: 8 }}>
                        <div style={{ fontSize: 12, fontWeight: 600, display: "inline-flex", alignItems: "center", gap: 6 }}>
                          <History size={13} /> 完整修改流程记录（共 {(revisionSession.revisions || []).length} 轮）
                        </div>
                        <div style={{ display: "grid", gap: 6 }}>
                          {(revisionSession.revisions || []).map((rev: Row) => {
                            const isCurrent = rev.job_id === activeJob.job_id;
                            const isSaved = Boolean(rev.saved_as_skill_id);
                            const rulesCount = (rev.overlay_snapshot?.prompt_rules || []).length;
                            const styleCount = Object.keys(rev.overlay_snapshot?.style_overrides || {}).length;
                            return (
                              <div
                                key={rev.revision_no}
                                className={`lw-rev-node ${isCurrent ? "current" : ""}`}
                              >
                                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                                  <button
                                    type="button"
                                    className="text-button"
                                    style={{ padding: 0, fontWeight: 600, fontSize: 12 }}
                                    onClick={async () => {
                                      if (rev.job_id) {
                                        const j = await api<Row>(`/admin/local-workshop/jobs/${rev.job_id}`);
                                        setActiveJob(j);
                                      }
                                    }}
                                  >
                                    第 {rev.revision_no} 轮{rev.revision_no === 0 ? "（初始结果）" : ""} {isCurrent ? "· 当前查看" : "· 点击查看"}
                                  </button>
                                  <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                                    <span className={`badge ${isSaved ? "good" : ""}`}>
                                      {isSaved ? `已另存为：${rev.saved_as_skill_name}` : "临时覆写 · 创建时不可见"}
                                    </span>
                                    {(rev.revision_no > 0 || Boolean(rev.feedback_text) || rulesCount > 0 || styleCount > 0) && (
                                      <button
                                        type="button"
                                        className="text-button"
                                        style={{ padding: "2px 8px", fontSize: 11 }}
                                        onClick={() => {
                                          setSavingRevNo(savingRevNo === rev.revision_no ? null : rev.revision_no);
                                          setSaveSkillName(`${revisionSession.parent_skill_name || "定制Skill"}-定制版`);
                                        }}
                                      >
                                        <BookmarkPlus size={12} /> 另存为客户级 Skill
                                      </button>
                                    )}
                                  </div>
                                </div>
                                {rev.feedback_text && (
                                  <div><strong>修改意见：</strong>{rev.feedback_text}</div>
                                )}
                                <div className="muted" style={{ fontSize: 11 }}>
                                  覆写摘要：{(rev.change_summary || []).join("；")} · 累计规则 {rulesCount} 条 · 样式覆写 {styleCount} 项
                                </div>
                                {savingRevNo === rev.revision_no && (
                                  <div style={{ display: "grid", gap: 6, paddingTop: 4 }}>
                                    <div style={{ display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
                                      <input
                                        type="text"
                                        placeholder="输入可复用的客户级 Skill 名称"
                                        value={saveSkillName}
                                        onChange={(e) => setSaveSkillName(e.target.value)}
                                        style={{ flex: 1, minWidth: 160, fontSize: 12 }}
                                      />
                                      <select
                                        value={saveScopeType}
                                        onChange={(e) => setSaveScopeType(e.target.value as "user" | "ip" | "team")}
                                        style={{ fontSize: 12 }}
                                      >
                                        <option value="user">个人专属</option>
                                        <option value="team">团队共享</option>
                                        <option value="ip">绑定 IP</option>
                                      </select>
                                      <button
                                        type="button"
                                        className="primary"
                                        style={{ padding: "4px 10px", fontSize: 12 }}
                                        disabled={savingCustomerSkill}
                                        onClick={() => void handleSaveOverlayAsCustomerSkill(rev.revision_no)}
                                      >
                                        {savingCustomerSkill ? "保存中…" : "确认另存为"}
                                      </button>
                                    </div>
                                    <label style={{ fontSize: 11, display: "inline-flex", alignItems: "center", gap: 6 }}>
                                      <input
                                        type="checkbox"
                                        checked={saveAsDemo}
                                        onChange={(e) => setSaveAsDemo(e.target.checked)}
                                      />
                                      同时将本轮生成结果固化为该客户级 Skill 的专属 Demo（后续选 Skill 时所见即所得预览）
                                    </label>
                                  </div>
                                )}
                              </div>
                            );
                          })}
                        </div>
                      </div>
                    )}
                  </div>
                )}
              </div>
            )}
          </div>

          {/* Recent Jobs History */}
          <div className="lw-panel">
            <h3 style={{ margin: "0 0 10px", fontSize: 15 }}>近期验证记录</h3>
            {(overview?.recent_jobs || []).length === 0 ? (
              <p className="muted" style={{ fontSize: 13 }}>暂无执行记录</p>
            ) : (
              <div style={{ display: "grid", gap: 6, maxHeight: 240, overflowY: "auto" }}>
                {(overview?.recent_jobs || []).map((j: Row) => (
                  <button
                    key={j.job_id}
                    type="button"
                    className={`lw-skill-card ${activeJob?.job_id === j.job_id ? "active" : ""}`}
                    onClick={() => setActiveJob(j)}
                    style={{
                      textAlign: "left",
                      padding: "8px 10px",
                      display: "flex",
                      justifyContent: "space-between",
                      alignItems: "center",
                      fontSize: 12,
                      color: "#e2e8f0",
                    }}
                  >
                    <span>
                      <strong>{j.skill_name}</strong> · {j.title}
                    </span>
                    <span className={`badge ${j.status === "succeeded" ? "good" : j.status === "failed" ? "warn" : ""}`}>
                      {j.status}
                    </span>
                  </button>
                ))}
              </div>
            )}
          </div>
        </div>
      </div>
    </motion.div>
  );
}
