import { useCallback, useEffect, useMemo, useState } from "react";
import { motion } from "framer-motion";
import {
  AlertTriangle,
  CheckCircle2,
  Copy,
  Cpu,
  Download,
  Eye,
  LayoutGrid,
  Play,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  Star,
  Tag,
  Trash2,
  Upload,
  Wrench,
  Rocket,
} from "lucide-react";
import { api, del, post, put, type Row } from "../api";
import { Card } from "../components/ui";
import ToolLandscapePanel from "../components/ToolLandscapePanel";
import WorkshopTemplatePickerModal from "../components/WorkshopTemplatePickerModal";
import type { Ctx } from "../context";
import "./LocalWorkshop.css";

const STATUS_LABEL: Record<string, string> = {
  draft: "待审查改造",
  audited: "已改造待试跑",
  verified: "试跑通过",
  lab_published: "已上架统一工作台",
  disabled: "已停用",
};

function formatBytes(bytes?: number | null): string {
  const n = Number(bytes || 0);
  if (!n) return "—";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

const SEVERITY_LABEL: Record<string, { text: string; cls: string }> = {
  compatible: { text: "直接兼容", cls: "good" },
  normalized: { text: "自动归一", cls: "" },
  os_warning: { text: "跨平台提醒", cls: "warn" },
  blocked: { text: "高危阻断", cls: "warn" },
};

const ESCORT_CATEGORY_LABEL: Record<string, string> = {
  missing_pack: "缺插件包声明",
  compiler_or_mode_mismatch: "编译器/模式适配",
  media_param_invalid: "音视频渲染参数",
  input_or_schema_gap: "入参/结构约束",
  runtime_unknown: "运行期异常",
  node_offline: "本机节点离线（硬阻塞）",
  security_redline: "安全红线阻断（硬阻塞）",
  cos_network: "COS/网络异常（硬阻塞）",
  corrupt_media: "媒体素材缺失/损坏（硬阻塞）",
};

const ESCORT_ENGINE_LABEL: Record<string, string> = {
  platform_llm: "云端 AI 模型",
  "platform_llm+rule": "云端 AI + 规则引擎",
  rule_engine: "确定性自愈规则",
  security_and_env_guard: "安全与环境守卫",
};

function getSkillDemoCover(s: Row | null | undefined): { kind: "image" | "text"; url: string; title: string; text: string } {
  const demo = s?.default_demo || (Array.isArray(s?.demos) && s.demos[0]) || null;
  const outs: Row[] = Array.isArray(demo?.outputs) ? demo.outputs : [];
  const dedicatedCover = String(demo?.cover?.asset_url || "").trim();
  if (dedicatedCover) return { kind: "image", url: dedicatedCover, title: String(demo?.title || s?.name || ""), text: "" };
  const vid = outs.find((o) => o.modality === "video" && o.asset_url);
  const posterUrl = String(vid?.poster_url || vid?.thumb_url || "").trim();
  if (posterUrl) return { kind: "image", url: posterUrl, title: String(demo?.title || s?.name || ""), text: "" };
  const img = outs.find((o) => o.modality === "image" && o.asset_url);
  if (img) return { kind: "image", url: String(img.asset_url), title: String(demo?.title || s?.name || ""), text: "" };
  const txt = outs.find((o) => o.text);
  return {
    kind: "text",
    url: "",
    title: String(demo?.title || s?.name || "文本模板"),
    text: String(txt?.text || demo?.summary || s?.description || "纯云端知识库增强输出"),
  };
}

const ALL_INPUT_MODS = ["text", "image", "video", "audio"];
const ALL_OUTPUT_MODS = ["copywriting", "card_images", "cover_image", "video_portrait", "video_landscape"];
const ALL_CHANNELS = ["xiaohongshu", "douyin", "channels", "wechat_mp", "moments", "universal"];

export default function SkillStudioPage({ notify, go }: Ctx) {
  const [activeTab, setActiveTab] = useState<"admission" | "landscape" | "ops">("admission");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [overview, setOverview] = useState<Row | null>(null);
  const [opsBusy, setOpsBusy] = useState(false);
  const [skills, setSkills] = useState<Row[]>([]);
  const [legacyCatalog, setLegacyCatalog] = useState<Row[]>([]);
  const [nodes, setNodes] = useState<Row[]>([]);
  const [inputsPool, setInputsPool] = useState<{ texts: Row[]; media: Row[] }>({ texts: [], media: [] });

  const [selectedSkillId, setSelectedSkillId] = useState("");
  const [skillPickerOpen, setSkillPickerOpen] = useState(false);
  const [selectedNodeId, setSelectedNodeId] = useState("");
  const [verifyTextRef, setVerifyTextRef] = useState("");
  const [verifyText, setVerifyText] = useState("家庭经济支柱配置重疾险时，保额建议按年收入3至5倍测算，优先关注等待期与高发轻中症条款。");
  const [verifyMediaRef, setVerifyMediaRef] = useState("");
  const [verifyJob, setVerifyJob] = useState<Row | null>(null);
  const [aiEscortEnabled, setAiEscortEnabled] = useState(true);
  const [repairBusy, setRepairBusy] = useState(false);
  const [repairHint, setRepairHint] = useState("");
  const [normalizeBusy, setNormalizeBusy] = useState(false);
  const [busy, setBusy] = useState(false);

  // Upload custom SKILL.md form
  const [uploadName, setUploadName] = useState("");
  const [uploadMd, setUploadMd] = useState("");
  const [uploadMode, setUploadMode] = useState("cloud_only");

  // Manual fixed Demo upload/maintenance form
  const [demoTitle, setDemoTitle] = useState("");
  const [demoSummary, setDemoSummary] = useState("");
  const [demoInputText, setDemoInputText] = useState("");
  const [demoOutputText, setDemoOutputText] = useState("");
  const [demoFiles, setDemoFiles] = useState<File[]>([]);
  const [demoCoverFile, setDemoCoverFile] = useState<File | null>(null);
  const [demoBusy, setDemoBusy] = useState(false);

  const loadAll = useCallback(async () => {
    setError("");
    try {
      const [studioRes, ovRes, inpRes] = await Promise.all([
        api<Row>("/admin/local-workshop/studio/skills"),
        api<Row>("/admin/local-workshop/overview"),
        api<{ texts: Row[]; media: Row[] }>("/admin/local-workshop/inputs"),
      ]);
      const list: Row[] = studioRes?.skills || [];
      setSkills(list);
      setLegacyCatalog(studioRes?.legacy_catalog || []);
      setOverview(ovRes || null);
      const nList: Row[] = ovRes?.nodes || [];
      setNodes(nList);
      setInputsPool({ texts: inpRes?.texts || [], media: inpRes?.media || [] });
      setSelectedNodeId((prev) => {
        if (prev && nList.some((n) => n.id === prev)) return prev;
        const ready = nList.find((n) => n.workshop_ready) || nList[0];
        return ready ? String(ready.id) : "";
      });
      setSelectedSkillId((prev) => (prev && list.some((s) => s.id === prev) ? prev : list[0]?.id || ""));
    } catch (e) {
      setError(e instanceof Error ? e.message : "加载 Skill 准入中心失败");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const activeSkill = useMemo(
    () => skills.find((s) => s.id === selectedSkillId) || null,
    [skills, selectedSkillId],
  );

  const openSkillPicker = useCallback(() => {
    setSkillPickerOpen(true);
  }, []);

  // Poll verification job when running on local node (seamlessly tracks AI Escort auto-retries!)
  useEffect(() => {
    if (!activeSkill || !verifyJob || !["queued", "running"].includes(String(verifyJob.status || ""))) {
      return;
    }
    const timer = window.setInterval(async () => {
      try {
        const res = await post(`/admin/local-workshop/studio/skills/${activeSkill.id}/verify-sync`, {});
        if (res?.job) setVerifyJob(res.job);
        if (res?.escort_triggered) {
          notify("试跑报错，AI 保驾护航已自动诊断生成安全补丁并重跑…");
          void loadAll();
          return;
        }
        if (res?.job && ["succeeded", "failed", "cancelled", "expired"].includes(String(res.job.status))) {
          void loadAll();
        }
      } catch {
        // ignore transient errors
      }
    }, 1500);
    return () => window.clearInterval(timer);
  }, [activeSkill, verifyJob, loadAll, notify]);

  const handleImportAllLegacy = async () => {
    setBusy(true);
    setError("");
    try {
      const res = await post("/admin/local-workshop/studio/import/legacy", { import_all: true });
      notify(`已只读复制导入 ${(res?.imported || []).length} 个存量 Skill 副本（原 Skill 未修改）`);
      await loadAll();
    } catch (e) {
      setError(e instanceof Error ? e.message : "复制导入存量 Skill 失败");
    } finally {
      setBusy(false);
    }
  };

  const handleUploadCustom = async () => {
    if (!uploadName.trim() || !uploadMd.trim()) {
      setError("请填写 Skill 名称和 SKILL.md 正文");
      return;
    }
    setBusy(true);
    setError("");
    try {
      const fd = new FormData();
      fd.append("name", uploadName.trim());
      fd.append("markdown_text", uploadMd);
      fd.append("execution_mode", uploadMode);
      fd.append("compiler_kind", uploadMode === "cloud_only" ? "cloud_writer" : "guizang_html_card");
      const resp = await fetch("/api/admin/local-workshop/studio/import/upload", { method: "POST", body: fd });
      if (!resp.ok) throw new Error(await resp.text());
      const created = await resp.json();
      setUploadName("");
      setUploadMd("");
      setSelectedSkillId(created.id);
      notify(`已导入新 Skill 副本：${created.name}`);
      await loadAll();
    } catch (e) {
      setError(e instanceof Error ? e.message : "上传导入 Skill 失败");
    } finally {
      setBusy(false);
    }
  };

  const handleRefactorConfirm = async () => {
    if (!activeSkill) return;
    setBusy(true);
    setError("");
    try {
      await post(`/admin/local-workshop/studio/skills/${activeSkill.id}/refactor`, {});
      notify("已完成工具归一改造与云端/端侧边界锁定，可进入真机试跑验收");
      await loadAll();
    } catch (e) {
      setError(e instanceof Error ? e.message : "改造确认失败");
    } finally {
      setBusy(false);
    }
  };

  const handleAiNormalize = async () => {
    if (!activeSkill) return;
    setNormalizeBusy(true);
    setError("");
    try {
      const res = await post(`/admin/local-workshop/studio/skills/${activeSkill.id}/ai-normalize`, {
        admin_hint: repairHint.trim(),
      });
      const rpt = res?.normalize_report;
      notify(`AI 规范化完成：${rpt?.execution_mode === "cloud_only" ? "纯云端" : "端云协同"} / ${rpt?.compiler_kind || ""}`);
      await loadAll();
    } catch (e) {
      setError(e instanceof Error ? e.message : "AI 规范化适配失败");
    } finally {
      setNormalizeBusy(false);
    }
  };

  const handleDryRunVerify = async () => {
    if (!activeSkill) return;
    setBusy(true);
    setError("");
    try {
      const res = await post(`/admin/local-workshop/studio/skills/${activeSkill.id}/verify`, {
        node_id: activeSkill.execution_mode === "cloud_only" ? null : selectedNodeId || null,
        title: `${activeSkill.name} 试跑验收`,
        source_text: verifyText,
        media_ref_id: verifyMediaRef || null,
        auto_install_packs: true,
        ai_escort: aiEscortEnabled,
        max_auto_rounds: 3,
      });
      setVerifyJob(res?.job || null);
      if (res?.escort_triggered) {
        notify(
          res?.job?.status === "succeeded"
            ? "试跑前置异常已由 AI 保驾护航自动修复并验收通过"
            : res?.job
              ? "试跑报错，AI 保驾护航已自动生成安全补丁并重跑…"
              : "AI 保驾护航检测到硬阻塞项，请查看下方排查清单",
        );
      } else {
        notify(activeSkill.execution_mode === "cloud_only" ? "云端试跑验收通过" : "已派发至本机节点真机试跑…");
      }
      await loadAll();
    } catch (e) {
      setError(e instanceof Error ? e.message : "试跑验收失败");
    } finally {
      setBusy(false);
    }
  };

  const handleManualAiRepair = async () => {
    if (!activeSkill) return;
    setRepairBusy(true);
    setError("");
    try {
      const res = await post(`/admin/local-workshop/studio/skills/${activeSkill.id}/ai-repair`, {
        node_id: activeSkill.execution_mode === "cloud_only" ? null : selectedNodeId || null,
        admin_hint: repairHint.trim(),
        auto_install_packs: true,
      });
      setVerifyJob(res?.job || null);
      setRepairHint("");
      if (res?.job?.status === "succeeded") {
        notify("AI 诊断修复并重跑验收通过！");
      } else if (res?.job) {
        notify("AI 已生成安全补丁并派发新一轮真机重跑…");
      } else {
        notify("AI 诊断完成：命中环境或安全红线硬阻塞，请按排查清单处理");
      }
      await loadAll();
    } catch (e) {
      setError(e instanceof Error ? e.message : "一键 AI 诊断修复失败");
    } finally {
      setRepairBusy(false);
    }
  };

  const handleToggleTag = async (field: string, value: string) => {
    if (!activeSkill) return;
    const curTags = activeSkill.tags || {};
    const curList: string[] = Array.isArray(curTags[field]) ? curTags[field] : [];
    const nextList = curList.includes(value) ? curList.filter((x) => x !== value) : [...curList, value];
    try {
      await put(`/admin/local-workshop/studio/skills/${activeSkill.id}/tags`, {
        tags: { ...curTags, [field]: nextList },
      });
      await loadAll();
    } catch (e) {
      setError(e instanceof Error ? e.message : "更新标签失败");
    }
  };

  const handlePublish = async (action: "publish" | "disable") => {
    if (!activeSkill) return;
    setBusy(true);
    setError("");
    try {
      await post(`/admin/local-workshop/studio/skills/${activeSkill.id}/publish`, { action });
      notify(action === "publish" ? "已上架至「待发布任务」统一媒体制作工作台" : "已下架停用");
      await loadAll();
    } catch (e) {
      setError(e instanceof Error ? e.message : "发布操作失败");
    } finally {
      setBusy(false);
    }
  };

  const handlePinVerifyAsDemo = async () => {
    if (!activeSkill) return;
    const jid = String(verifyJob?.job_id || activeSkill.verification_report?.job_id || "");
    if (!jid) {
      setError("请先完成一次试跑验收，再将其结果设为官方 Demo");
      return;
    }
    setDemoBusy(true);
    setError("");
    try {
      await post(`/admin/local-workshop/demos/${activeSkill.id}/from-job`, {
        job_id: jid,
        title: `${activeSkill.name} · 官方验收样片`,
        summary: "由 Skill 准入中心真机试跑验收结果一键固化，供本机工坊选择时所见即所得预览。",
        replace_existing: true,
      });
      notify("已将试跑结果设为该 Skill 的官方固定 Demo");
      await loadAll();
    } catch (e) {
      setError(e instanceof Error ? e.message : "设为官方 Demo 失败");
    } finally {
      setDemoBusy(false);
    }
  };

  const uploadFilesViaPresign = async (skillId: string, files: File[]) => {
    const uploaded: Row[] = [];
    for (const f of files) {
      const presign = await post(`/admin/local-workshop/demos/${encodeURIComponent(skillId)}/presign-upload`, {
        filename: f.name || "demo.bin",
        content_type: f.type || "application/octet-stream",
        size_bytes: Math.max(1, f.size),
        max_duration_sec: 30,
      });
      const isServerPut = presign.upload_transport !== "cos_direct" && String(presign.upload_url || "").startsWith("/");
      const putResp = await fetch(String(presign.upload_url), {
        method: String(presign.upload_method || "PUT"),
        headers: presign.headers || { "Content-Type": f.type || "application/octet-stream" },
        body: f,
        credentials: isServerPut ? "include" : "omit",
      });
      if (!putResp.ok) {
        throw new Error(`上传 Demo 文件 ${f.name} 失败 (HTTP ${putResp.status})`);
      }
      if (isServerPut) {
        const meta = await putResp.json();
        uploaded.push(meta);
      } else {
        uploaded.push({
          filename: f.name,
          object_key: presign.object_key,
          storage_mode: "oss",
          asset_url: presign.read_url,
          mime_type: f.type || "application/octet-stream",
          size_bytes: f.size,
        });
      }
    }
    return uploaded;
  };

  const handleUploadManualDemo = async () => {
    if (!activeSkill) return;
    if (!demoTitle.trim()) {
      setError("请填写固定 Demo 标题");
      return;
    }
    if (!demoOutputText.trim() && demoFiles.length === 0) {
      setError("请填写输出效果文本，或选择要上传的样图/样片视频文件");
      return;
    }
    setDemoBusy(true);
    setError("");
    try {
      // Unified presign -> PUT -> commit flow (hits server today with auto WebP/360p compression; flips seamlessly to OSS tomorrow)
      const uploadedObjects = demoFiles.length > 0 ? await uploadFilesViaPresign(activeSkill.id, demoFiles) : [];
      const uploadedCoverList = demoCoverFile ? await uploadFilesViaPresign(activeSkill.id, [demoCoverFile]) : [];
      const coverObject = uploadedCoverList[0] || null;
      await post(`/admin/local-workshop/demos/${encodeURIComponent(activeSkill.id)}/commit-upload`, {
        title: demoTitle.trim(),
        summary: demoSummary.trim(),
        input_title: demoTitle.trim(),
        input_text: demoInputText.trim(),
        output_text: demoOutputText.trim(),
        uploaded_objects: uploadedObjects,
        ...(coverObject ? { cover_object: coverObject } : {}),
        replace_existing: false,
        source_type: "manual_upload",
      });
      setDemoTitle("");
      setDemoSummary("");
      setDemoInputText("");
      setDemoOutputText("");
      setDemoFiles([]);
      setDemoCoverFile(null);
      const savedMsg = uploadedObjects.some((u) => Number(u.saved_percent || 0) > 0)
        ? `（服务端已自动压缩为极轻 WebP/360p 样片）`
        : "";
      notify(`已上传并保存固定 Demo 样片${savedMsg}`);
      await loadAll();
    } catch (e) {
      setError(e instanceof Error ? e.message : "上传固定 Demo 失败");
    } finally {
      setDemoBusy(false);
    }
  };

  const handleSetDefaultDemo = async (demoId: string) => {
    if (!activeSkill) return;
    try {
      await post(`/admin/local-workshop/demos/${activeSkill.id}/${demoId}/default`, {});
      notify("已切换默认展示 Demo");
      await loadAll();
    } catch (e) {
      setError(e instanceof Error ? e.message : "切换默认 Demo 失败");
    }
  };

  const handleDeleteDemo = async (demoId: string) => {
    if (!activeSkill) return;
    try {
      await del(`/admin/local-workshop/demos/${activeSkill.id}/${demoId}`);
      notify("已删除该固定 Demo");
      await loadAll();
    } catch (e) {
      setError(e instanceof Error ? e.message : "删除 Demo 失败");
    }
  };

  const handleBootstrapAllDemos = async () => {
    setDemoBusy(true);
    setError("");
    try {
      const res = await post("/admin/local-workshop/demos/bootstrap", { force: false });
      notify(`已为 ${res?.skill_count || 0} 个 Skill 补齐 ${res?.demo_count || 0} 份真实业务默认 Demo`);
      await loadAll();
    } catch (e) {
      setError(e instanceof Error ? e.message : "初始化业务默认 Demo 失败");
    } finally {
      setDemoBusy(false);
    }
  };

  const handleBootstrapPacks = async (includeBrowserShell = false) => {
    setOpsBusy(true);
    setError("");
    try {
      const res = await post("/admin/local-workshop/packs/bootstrap", {
        force: false,
        include_cross_platform: true,
        include_browser_shell: includeBrowserShell,
      });
      const warns: string[] = Array.isArray(res?.warnings) ? res.warnings : [];
      notify(
        `${includeBrowserShell ? "含便携浏览器内核" : "多平台"}插件包就绪：新建 ${(res?.built || []).length} 个，已复用 ${(res?.skipped || []).length} 个${warns.length ? `（告警 ${warns.length} 条）` : ""}`,
      );
      if (warns.length > 0) {
        setError(warns.join("；"));
      }
      await loadAll();
    } catch (e) {
      setError(e instanceof Error ? e.message : "准备服务端插件包失败");
    } finally {
      setOpsBusy(false);
    }
  };

  const handleSyncCos = async () => {
    setOpsBusy(true);
    setError("");
    try {
      const res = await post("/admin/local-workshop/downloads/sync-cos", { force: false });
      notify(
        `COS 同步完成：安装包 ${res?.installers?.uploaded?.length || 0}、插件包 ${res?.packs?.uploaded?.length || 0}、Demo ${res?.demos?.uploaded || 0}`,
      );
      await loadAll();
    } catch (e) {
      setError(e instanceof Error ? e.message : "同步到 COS 失败");
    } finally {
      setOpsBusy(false);
    }
  };

  const handleInstallPack = async (packId: string) => {
    if (!selectedNodeId) return;
    setOpsBusy(true);
    setError("");
    try {
      await post(`/admin/local-workshop/nodes/${selectedNodeId}/packs/install`, { pack_id: packId });
      notify(`已下发插件包 ${packId} 安装指令（客户端将从 COS 自动拉取）`);
      await loadAll();
    } catch (e) {
      setError(e instanceof Error ? e.message : `安装 ${packId} 失败`);
    } finally {
      setOpsBusy(false);
    }
  };

  const handleUninstallPack = async (packId: string) => {
    if (!selectedNodeId) return;
    setOpsBusy(true);
    setError("");
    try {
      await post(`/admin/local-workshop/nodes/${selectedNodeId}/packs/uninstall`, { pack_id: packId });
      notify(`已下发卸载 ${packId} 指令`);
      await loadAll();
    } catch (e) {
      setError(e instanceof Error ? e.message : `卸载 ${packId} 失败`);
    } finally {
      setOpsBusy(false);
    }
  };

  const handlePruneCache = async () => {
    if (!selectedNodeId) return;
    setOpsBusy(true);
    setError("");
    try {
      await post(`/admin/local-workshop/nodes/${selectedNodeId}/packs/prune`, {});
      notify("已下发清理本机临时缓存指令");
    } catch (e) {
      setError(e instanceof Error ? e.message : "清理本机缓存失败");
    } finally {
      setOpsBusy(false);
    }
  };

  const selectedNode = useMemo(
    () => nodes.find((n) => n.id === selectedNodeId) || nodes[0] || null,
    [nodes, selectedNodeId],
  );

  if (loading) {
    return (
      <Card>
        <p className="muted">正在加载管理员「Skill 准入中心」…</p>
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
      <div className="lw-hero">
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 12, flexWrap: "wrap" }}>
          <div>
            <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
              <span
                style={{
                  width: 34,
                  height: 34,
                  borderRadius: 10,
                  background: "linear-gradient(135deg, #4f46e5, #10b981)",
                  display: "inline-grid",
                  placeItems: "center",
                  boxShadow: "0 0 20px rgba(16,185,129,0.4)",
                }}
              >
                <ShieldCheck size={18} color="#fff" />
              </span>
              <h2 className="lw-hero-title">Skill 准入中心 · 管理员后台</h2>
              <span className="lw-badge-emerald">绝不修改原 Skill 文件</span>
            </div>
            <p className="muted" style={{ margin: "8px 0 0", fontSize: 13 }}>
              统一承接全部管理员运维职责：Skill 副本准入与工具归一、真机试跑验收、固定 Demo 托管、以及本机节点/插件包/腾讯云 COS 安装包分发。
            </p>
          </div>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <button type="button" className="text-button" onClick={() => void loadAll()}>
              <RefreshCw size={14} /> 刷新
            </button>
            <button type="button" className="text-button" disabled={demoBusy} onClick={() => void handleBootstrapAllDemos()}>
              <Sparkles size={14} /> {demoBusy ? "生成中…" : "补齐默认业务 Demo"}
            </button>
            <button type="button" className="primary" disabled={busy} onClick={() => void handleImportAllLegacy()}>
              <Copy size={14} /> 一键导入存量 Skills ({legacyCatalog.length})
            </button>
            <button type="button" className="text-button" onClick={() => go("assets")}>
              <Rocket size={14} /> 前往待发布工作台
            </button>
          </div>
        </div>

        {/* Admin Sub-Navigation Tabs */}
        <div style={{ display: "flex", gap: 8, marginTop: 14, flexWrap: "wrap" }}>
          <button
            type="button"
            className={activeTab === "admission" ? "primary" : "text-button"}
            onClick={() => setActiveTab("admission")}
          >
            <ShieldCheck size={14} /> Skill 准入、标签与 Demo 管理 ({skills.length})
          </button>
          <button
            type="button"
            className={activeTab === "landscape" ? "primary" : "text-button"}
            onClick={() => setActiveTab("landscape")}
          >
            <Wrench size={14} /> Skills 与厚客户端工具台账
          </button>
          <button
            type="button"
            className={activeTab === "ops" ? "primary" : "text-button"}
            onClick={() => setActiveTab("ops")}
          >
            <Cpu size={14} /> 节点、插件包与 COS 分发
            {overview?.cos_status?.cos_enabled ? " · COS 已启用" : ""}
          </button>
        </div>

        {error && (
          <div className="lw-error-banner" style={{ marginTop: 10 }}>
            {error}
          </div>
        )}
      </div>

      {activeTab === "landscape" ? (
        <ToolLandscapePanel notify={notify} />
      ) : activeTab === "ops" ? (
        <div style={{ display: "grid", gap: 18 }}>
          {/* COS & Agent Installer Distribution */}
          <div className="lw-panel" style={{ display: "grid", gap: 14 }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
              <div>
                <h3 style={{ margin: 0, fontSize: 16 }}>腾讯云 COS 对象存储与客户端安装包分发</h3>
                <p className="muted" style={{ margin: "4px 0 0", fontSize: 12.5 }}>
                  仅在新菜单体系下启用，不影响原有线上下载与业务链路。
                </p>
              </div>
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                <button type="button" className="primary" disabled={opsBusy} onClick={() => void handleBootstrapPacks(false)}>
                  <Download size={14} /> {opsBusy ? "处理中…" : "准备服务端插件包"}
                </button>
                <button
                  type="button"
                  className="text-button"
                  disabled={opsBusy}
                  onClick={() => void handleBootstrapPacks(true)}
                  title="为未装 Chrome/Edge 的裸机预构建多平台 chrome-headless-shell 兜底包并上传 COS"
                >
                  <Download size={14} /> 预构建便携浏览器兜底包
                </button>
                {overview?.cos_status?.cos_enabled && (
                  <button type="button" className="text-button" disabled={opsBusy} onClick={() => void handleSyncCos()}>
                    <Upload size={14} /> 一键同步安装包 / 插件 / Demo 到 COS
                  </button>
                )}
              </div>
            </div>

            <div className="lw-metrics-strip">
              <div className="lw-metric-tile">
                <span className="lw-metric-label">对象存储状态</span>
                <span className="lw-metric-value" style={{ color: "#6ee7b7", fontSize: 13.5 }}>
                  {overview?.cos_status?.cos_enabled
                    ? `腾讯云 COS · ${overview.cos_status.bucket}`
                    : "本地服务端存储模式"}
                </span>
              </div>
              <div className="lw-metric-tile">
                <span className="lw-metric-label">地域与访问模式</span>
                <span className="lw-metric-value" style={{ color: "#67e8f9", fontSize: 13.5 }}>
                  {overview?.cos_status?.cos_enabled
                    ? `${overview.cos_status.region} · ${overview.cos_status.browser_direct_upload ? "浏览器/客户端全直传直读" : "客户端直传 · COS 直读"}`
                    : "本机磁盘 Range 流式"}
                </span>
              </div>
              <div className="lw-metric-tile">
                <span className="lw-metric-label">已上架可用创作模板</span>
                <span className="lw-metric-value">
                  {(overview?.skills || []).length} 平台 · {(overview?.customer_skills || []).length} 客户常用
                </span>
              </div>
            </div>

            {overview?.downloads_catalog && (
              <div className="lw-subbox" style={{ display: "grid", gap: 10 }}>
                <strong style={{ fontSize: 13.5 }}>融合客户端安装包（302 直跳 COS 下载）</strong>
                <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
                  {Object.values((overview.downloads_catalog.installers || {}) as Record<string, Row>).map((inst) =>
                    inst.available ? (
                      <a
                        key={String(inst.os_key)}
                        href={String(inst.download_url)}
                        className="lw-badge"
                        style={{ textDecoration: "none", color: "#6ee7b7", borderColor: "rgba(52,211,153,0.45)", padding: "6px 12px" }}
                      >
                        <Download size={13} /> {inst.filename} ({formatBytes(inst.size_bytes)})
                        {inst.storage_mode === "oss" ? " · COS 直下" : ""}
                      </a>
                    ) : (
                      <span key={String(inst.os_key)} className="lw-badge" style={{ opacity: 0.55, padding: "6px 12px" }}>
                        {inst.os_key} · 暂未构建上传
                      </span>
                    ),
                  )}
                </div>
              </div>
            )}
          </div>

          {/* Local Nodes & Lazy Plugin Packs Operations */}
          <div className="lw-panel" style={{ display: "grid", gap: 14 }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
              <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
                <h3 style={{ margin: 0, fontSize: 16 }}>本机算力节点与懒加载插件包运维</h3>
                <select
                  value={selectedNodeId}
                  onChange={(e) => setSelectedNodeId(e.target.value)}
                  style={{ minWidth: 240, width: "auto" }}
                >
                  {nodes.length === 0 && <option value="">暂无已配对本机节点</option>}
                  {nodes.map((n) => (
                    <option key={String(n.id)} value={String(n.id)}>
                      {n.name} ({n.reachable ? "在线" : "离线"})
                    </option>
                  ))}
                </select>
              </div>
              {selectedNode && (
                <button type="button" className="text-button" disabled={opsBusy} onClick={() => void handlePruneCache()}>
                  <Trash2 size={14} /> 清理该节点临时缓存
                </button>
              )}
            </div>

            {selectedNode && (
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap", fontSize: 12.5 }}>
                <span className="lw-badge-emerald">{selectedNode.workshop_ready ? "协议 v1 在线" : "离线"}</span>
                {selectedNode.cpu_count && <span className="lw-badge">{selectedNode.cpu_count} 核 CPU</span>}
                {selectedNode.free_disk_gb && <span className="lw-badge">可用磁盘 {selectedNode.free_disk_gb} GB</span>}
                {(selectedNode.hw_encoders || []).length > 0 && (
                  <span className="lw-badge-emerald">硬编加速: {(selectedNode.hw_encoders || []).join(", ")}</span>
                )}
              </div>
            )}

            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(280px, 1fr))", gap: 12 }}>
              {Object.values(((overview?.pack_catalog?.packs || {}) as Record<string, Row>)).map((pack) => {
                const pid = String(pack.pack_id);
                const installed = Boolean((selectedNode?.installed_packs || {})[pid]);
                const isOptionalOnly = Boolean(pack.optional_only);
                const isBrowserFallback = Boolean(pack.browser_fallback_only);
                const platKey = String(selectedNode?.platform_key || overview?.pack_catalog?.host_platform || "");
                const allArtifacts = (pack.artifacts || {}) as Record<string, Row>;
                const art = allArtifacts[platKey] || allArtifacts.noarch;
                const readyPlatforms = Object.entries(allArtifacts);
                return (
                  <div key={pid} className="lw-subbox" style={{ display: "grid", gap: 8 }}>
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                      <strong style={{ fontSize: 13.5 }}>{pid}</strong>
                      <span className={installed ? "lw-badge-emerald" : art ? "lw-badge-cyan" : "lw-badge"}>
                        {installed
                          ? "节点已装"
                          : isOptionalOnly
                            ? "可选增强"
                            : isBrowserFallback && !art
                              ? "无 Chrome 时自动兜底"
                              : art
                                ? "待按需拉取"
                                : "按需自动构建"}
                      </span>
                    </div>
                    <div className="muted" style={{ fontSize: 12 }}>
                      {pack.name} ·{" "}
                      {isOptionalOnly
                        ? "未装自动降级保留纯音轨"
                        : art
                          ? `${formatBytes(art.size_bytes)}${art.cos_object_key ? " · COS 直下" : ""}`
                          : isBrowserFallback
                            ? readyPlatforms.length > 0
                              ? `已就绪 ${readyPlatforms.length} 个平台（已装 Chrome/Edge 的机器零下载）`
                              : "裸机缺 Chrome/Edge 时自动拉取（已装机器零下载）"
                            : readyPlatforms.length > 0
                              ? `已就绪 ${readyPlatforms.length} 个平台（当前节点 ${platKey || "未选"} 待补齐）`
                              : "首次执行或点击上方按钮自动构建"}
                    </div>
                    {readyPlatforms.length > 0 && (
                      <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                        {readyPlatforms.map(([pk, pa]) => (
                          <span
                            key={pk}
                            className="lw-badge"
                            style={{
                              fontSize: 11,
                              padding: "2px 7px",
                              borderColor: pk === platKey || pk === "noarch" ? "rgba(52,211,153,0.45)" : undefined,
                            }}
                          >
                            {pk}
                            {pa?.cos_object_key ? " · COS" : ""}
                          </span>
                        ))}
                      </div>
                    )}
                    {selectedNode && art && !isOptionalOnly && (
                      <div style={{ display: "flex", gap: 8 }}>
                        <button
                          type="button"
                          className="text-button"
                          disabled={opsBusy}
                          onClick={() => void handleInstallPack(pid)}
                        >
                          {installed ? "重新安装" : "下发安装"}
                        </button>
                        {installed && (
                          <button
                            type="button"
                            className="text-button"
                            disabled={opsBusy}
                            onClick={() => void handleUninstallPack(pid)}
                          >
                            卸载
                          </button>
                        )}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          </div>
        </div>
      ) : (
      <div className="lw-two-col" style={{ display: "grid", gridTemplateColumns: "minmax(290px, 0.85fr) minmax(420px, 1.4fr)", gap: 18, alignItems: "start" }}>
        {/* Left: Compact Current Skill Selector Card + Upload External Skill */}
        <div style={{ display: "grid", gap: 18 }}>
          <div className="lw-panel" style={{ display: "grid", gap: 12 }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <h3 style={{ margin: 0, fontSize: 15 }}>当前调试 Skill 副本</h3>
              <button type="button" className="primary" onClick={openSkillPicker} disabled={skills.length === 0}>
                <LayoutGrid size={14} /> 切换 / 选择 Skill（共 {skills.length} 个）
              </button>
            </div>
            {!activeSkill ? (
              <p className="muted" style={{ fontSize: 13, margin: 0 }}>
                尚未创建副本，点击顶部「一键导入存量 Skills」即可将现有全部写手、像素、蓝书、FrameVideo、歸藏、转写 Skill 只读复制进来调试。
              </p>
            ) : (
              (() => {
                const cover = getSkillDemoCover(activeSkill);
                const packs: string[] = Array.isArray(activeSkill.required_packs) ? activeSkill.required_packs : [];
                const demoCount = Array.isArray(activeSkill.demos) ? activeSkill.demos.length : 0;
                return (
                  <div className="lw-selected-skill-box">
                    <div className="lw-selected-cover" onClick={openSkillPicker} style={{ cursor: "pointer" }} title="点击打开 Skill 选择器">
                      {cover.kind === "image" && cover.url ? (
                        <img src={cover.url} alt={String(activeSkill.name || "")} />
                      ) : (
                        <div className="lw-cover-text">
                          <strong>{cover.title}</strong>
                          <span>{cover.text}</span>
                        </div>
                      )}
                    </div>
                    <div style={{ display: "grid", gap: 7, minWidth: 0 }}>
                      <div style={{ display: "flex", alignItems: "flex-start", justifyContent: "space-between", gap: 8 }}>
                        <strong style={{ fontSize: 14.5, color: "#f8fafc", lineHeight: 1.35, wordBreak: "break-word" }}>
                          {activeSkill.name}
                        </strong>
                        <span
                          className={`badge ${activeSkill.status === "lab_published" || activeSkill.status === "verified" ? "good" : ""}`}
                          style={{ flexShrink: 0, whiteSpace: "nowrap" }}
                        >
                          {STATUS_LABEL[activeSkill.status] || activeSkill.status}
                        </span>
                      </div>
                      <div className="muted" style={{ fontSize: 11.5 }}>
                        副本 ID：{activeSkill.id}
                      </div>
                      <div className="lw-skill-card-meta">
                        <span className={`lw-meta-pill ${activeSkill.execution_mode === "cloud_only" ? "mode-cloud" : "mode-hybrid"}`}>
                          {activeSkill.execution_mode === "cloud_only" ? "纯云端" : "端云协同"}
                        </span>
                        <span className="lw-meta-pill demo">样片 {demoCount}</span>
                        {packs.length > 0 ? (
                          packs.map((pk) => (
                            <span key={pk} className="lw-meta-pill pack">
                              {pk}
                            </span>
                          ))
                        ) : (
                          <span className="lw-meta-pill">免插件</span>
                        )}
                      </div>
                    </div>
                  </div>
                );
              })()
            )}
          </div>

          <div className="lw-panel">
            <h3 style={{ margin: "0 0 10px", fontSize: 15, display: "inline-flex", alignItems: "center", gap: 6 }}>
              <Upload size={14} /> 导入外部新 Skill（独立副本）
            </h3>
            <div style={{ display: "grid", gap: 8 }}>
              <input
                type="text"
                placeholder="新 Skill 名称（如：小红书竞品拆解专家）"
                value={uploadName}
                onChange={(e) => setUploadName(e.target.value)}
              />
              <select value={uploadMode} onChange={(e) => setUploadMode(e.target.value)}>
                <option value="cloud_only">纯云端文本 + 知识库模式</option>
                <option value="client_hybrid">云端编排 + 本机渲染模式</option>
              </select>
              <textarea
                rows={4}
                placeholder="粘贴 SKILL.md 内容，系统将在独立副本目录中完成静态工具与安全红线扫描…"
                value={uploadMd}
                onChange={(e) => setUploadMd(e.target.value)}
              />
              <button type="button" className="text-button" disabled={busy} onClick={() => void handleUploadCustom()}>
                读入并创建副本
              </button>
            </div>
          </div>
        </div>

        {/* Right: 5-Stage Inspection & Actions */}
        <div style={{ display: "grid", gap: 18 }}>
          {!activeSkill ? (
            <div className="lw-panel">
              <p className="muted">请从左侧选择一个 Skill 副本查看审查报告、试跑验收与多维标签。</p>
            </div>
          ) : (
            <>
              {/* Stage 1 & 2: Audit & Refactor */}
              <div className="lw-panel">
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8 }}>
                  <div>
                    <h3 style={{ margin: 0, fontSize: 16 }}>{activeSkill.name}</h3>
                    <div className="muted" style={{ fontSize: 12 }}>
                      副本 ID：{activeSkill.id} · 状态：{STATUS_LABEL[activeSkill.status] || activeSkill.status}
                    </div>
                  </div>
                  <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                    <button type="button" className="text-button" disabled={busy || normalizeBusy} onClick={() => void handleAiNormalize()}>
                      <Sparkles size={14} /> {normalizeBusy ? "AI 适配中…" : "AI 智能规范化"}
                    </button>
                    <button type="button" className="primary" disabled={busy} onClick={() => void handleRefactorConfirm()}>
                      <Wrench size={14} /> 确认工具归一改造
                    </button>
                    <button
                      type="button"
                      className={activeSkill.status === "lab_published" ? "text-button" : "primary"}
                      disabled={busy || (activeSkill.status !== "verified" && activeSkill.status !== "lab_published")}
                      onClick={() => void handlePublish(activeSkill.status === "lab_published" ? "disable" : "publish")}
                    >
                      {activeSkill.status === "lab_published" ? "停用下架" : "上架至统一工作台"}
                    </button>
                  </div>
                </div>

                <div style={{ marginTop: 12, display: "grid", gap: 8 }}>
                  <div style={{ fontSize: 13, fontWeight: 600 }}>步骤 2：工具依赖静态审查与归一清单</div>
                  {(activeSkill.audit_report?.findings || []).length === 0 ? (
                    <div className="badge good">纯云端文本规则，未检测到外部本地工具冲突</div>
                  ) : (
                    <div style={{ display: "grid", gap: 6 }}>
                      {(activeSkill.audit_report?.findings || []).map((f: Row, idx: number) => {
                        const sev = SEVERITY_LABEL[f.severity] || { text: f.severity, cls: "" };
                        return (
                          <div key={idx} style={{ padding: "8px 10px", borderRadius: 8, border: "1px solid var(--line)", fontSize: 12, display: "grid", gap: 4 }}>
                            <div style={{ display: "flex", justifyContent: "space-between", gap: 8 }}>
                              <strong>{f.detected} → {f.target_op}</strong>
                              <span className={`badge ${sev.cls}`}>{sev.text}</span>
                            </div>
                            <div className="muted">目标插件包：{f.target_pack} · {f.reason}</div>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              </div>

              {/* Stage 3: Real Dry-run Verification */}
              <div className="lw-panel">
                <h3 style={{ margin: "0 0 10px", fontSize: 15, display: "inline-flex", alignItems: "center", gap: 6 }}>
                  <Play size={14} /> 步骤 3：平台真实案例试跑验收
                </h3>
                <div style={{ display: "grid", gap: 8 }}>
                  {activeSkill.execution_mode !== "cloud_only" && (
                    <select value={selectedNodeId} onChange={(e) => setSelectedNodeId(e.target.value)}>
                      <option value="">-- 选择在线本机节点进行真机试跑 --</option>
                      {nodes.map((n) => (
                        <option key={n.id} value={n.id}>
                          {n.name} ({n.workshop_ready ? "就绪" : "离线"})
                        </option>
                      ))}
                    </select>
                  )}
                  <select
                    value={verifyTextRef}
                    onChange={(e) => {
                      const val = e.target.value;
                      setVerifyTextRef(val);
                      const found = inputsPool.texts.find((t) => t.ref_id === val);
                      if (found) setVerifyText(String(found.text || ""));
                    }}
                  >
                    <option value="">-- 可选：从平台已有文字/稿件选取试跑样本 --</option>
                    {inputsPool.texts.map((t) => (
                      <option key={t.ref_id} value={t.ref_id}>[{t.source_label}] {t.title}</option>
                    ))}
                  </select>
                  <textarea rows={3} value={verifyText} onChange={(e) => setVerifyText(e.target.value)} />
                  {inputsPool.media.length > 0 && (
                    <select value={verifyMediaRef} onChange={(e) => setVerifyMediaRef(e.target.value)}>
                      <option value="">-- 可选：从平台已有视频/图片选取试跑媒体 --</option>
                      {inputsPool.media.map((m) => (
                        <option key={m.ref_id} value={m.ref_id}>[{m.source_label}] {m.title}</option>
                      ))}
                    </select>
                  )}
                  <div className="lw-escort-bar">
                    <label className="lw-escort-toggle">
                      <input
                        type="checkbox"
                        checked={aiEscortEnabled}
                        onChange={(e) => setAiEscortEnabled(e.target.checked)}
                      />
                      <ShieldCheck size={15} color="#22d3ee" />
                      <span>开启 AI 自动保驾护航（报错自动诊断 → 安全补丁 → 自动重跑，最多 3 轮）</span>
                    </label>
                    <span className="badge good">白名单算子 + 红线复核</span>
                  </div>

                  <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
                    <button type="button" className="primary" disabled={busy || repairBusy} onClick={() => void handleDryRunVerify()}>
                      <Play size={14} /> 执行真机试跑与品质对标
                    </button>
                    <button
                      type="button"
                      className={
                        verifyJob?.status === "failed" ||
                        ["exhausted", "hard_blocked"].includes(String(activeSkill.ai_escort?.status || ""))
                          ? "primary"
                          : "text-button"
                      }
                      disabled={busy || repairBusy}
                      onClick={() => void handleManualAiRepair()}
                    >
                      <Sparkles size={14} /> {repairBusy ? "AI 诊断修复中…" : "一键 AI 诊断并修复重跑"}
                    </button>
                    {(verifyJob?.status === "succeeded" || activeSkill.verification_report?.job_id) && (
                      <button type="button" className="text-button" disabled={demoBusy} onClick={() => void handlePinVerifyAsDemo()}>
                        <Star size={14} /> {demoBusy ? "固化中…" : "将本次试跑结果设为官方 Demo"}
                      </button>
                    )}
                    <span className="muted" style={{ fontSize: 11 }}>
                      首次试跑通过后自动固化为默认固定 Demo
                    </span>
                  </div>

                  <input
                    type="text"
                    value={repairHint}
                    onChange={(e) => setRepairHint(e.target.value)}
                    placeholder="可选：给 AI 排障补充一句说明（如：切换软件编码兜底、改用图文卡片渲染、补齐中文字体）"
                  />

                  {activeSkill.verification_report && (
                    <div style={{ padding: 10, borderRadius: 8, background: "rgba(22,163,74,0.1)", border: "1px solid rgba(52,211,153,0.3)", fontSize: 12, display: "flex", gap: 8, alignItems: "center" }}>
                      <CheckCircle2 size={15} color="#34d399" />
                      <span>
                        试跑验收通过 · 零源码泄露校验通过 · 已验证环境：{(activeSkill.verification_report.verified_os || []).join(", ")}
                      </span>
                    </div>
                  )}

                  {verifyJob && (
                    <div className="muted" style={{ fontSize: 12 }}>
                      本次试跑任务：{verifyJob.job_id} · 状态：{verifyJob.status} ({verifyJob.percent ?? 0}%) · {verifyJob.detail || verifyJob.error_message || ""}
                    </div>
                  )}

                  {/* AI Escort Diagnosis & Self-Healing Timeline */}
                  {activeSkill.ai_escort &&
                    ((activeSkill.ai_escort.rounds || []).length > 0 ||
                      ["auto_retrying", "hard_blocked", "exhausted", "healed"].includes(String(activeSkill.ai_escort.status || "")) ||
                      activeSkill.ai_escort.last_normalize) && (
                      <div className={`lw-escort-card ${String(activeSkill.ai_escort.status || "")}`}>
                        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                          <strong style={{ fontSize: 13.5, display: "inline-flex", alignItems: "center", gap: 6, color: "#f8fafc" }}>
                            <Sparkles size={14} color="#22d3ee" /> AI 保驾护航诊断与自愈记录
                          </strong>
                          <span
                            className={`badge ${
                              activeSkill.ai_escort.status === "healed" || activeSkill.ai_escort.status === "passed"
                                ? "good"
                                : activeSkill.ai_escort.status === "hard_blocked" || activeSkill.ai_escort.status === "exhausted"
                                  ? "warn"
                                  : ""
                            }`}
                          >
                            {activeSkill.ai_escort.status === "healed"
                              ? `AI 自愈通过（共修复 ${(activeSkill.ai_escort.rounds || []).length} 轮）`
                              : activeSkill.ai_escort.status === "auto_retrying"
                                ? `自动修复重跑中（${activeSkill.ai_escort.auto_rounds_used || 0}/${activeSkill.ai_escort.max_rounds || 3} 轮）`
                                : activeSkill.ai_escort.status === "hard_blocked"
                                  ? "命中硬阻塞 · 已安全停机"
                                  : activeSkill.ai_escort.status === "exhausted"
                                    ? `已达自动重试上限（${activeSkill.ai_escort.auto_rounds_used || 0}/${activeSkill.ai_escort.max_rounds || 3} 轮）`
                                    : "AI 适配已记录"}
                          </span>
                        </div>

                        {activeSkill.ai_escort.last_normalize && (
                          <div style={{ fontSize: 12, color: "#bae6fd", padding: "7px 10px", borderRadius: 8, background: "rgba(14,165,233,0.1)", border: "1px solid rgba(56,189,248,0.25)" }}>
                            <strong>AI 智能规范化：</strong>
                            {(activeSkill.ai_escort.last_normalize.notes || []).join("；")}
                          </div>
                        )}

                        {(activeSkill.ai_escort.rounds || []).map((rd: Row) => (
                          <div key={String(rd.round)} className="lw-escort-round">
                            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                              <div style={{ display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
                                <span className="lw-meta-pill mode-hybrid">第 {rd.round} 轮 · {rd.trigger === "manual" ? "手动触发" : "自动保驾"}</span>
                                <span className="lw-meta-pill">{ESCORT_ENGINE_LABEL[String(rd.engine)] || String(rd.engine)}</span>
                                <span className="lw-meta-pill">{ESCORT_CATEGORY_LABEL[String(rd.category)] || String(rd.category)}</span>
                              </div>
                              <span className={`badge ${rd.outcome === "passed" ? "good" : rd.outcome === "hard_blocked" || rd.outcome === "failed" ? "warn" : ""}`}>
                                {rd.outcome === "passed"
                                  ? "修复并通过 ✅"
                                  : rd.outcome === "retrying"
                                    ? "已补丁重跑中…"
                                    : rd.outcome === "hard_blocked"
                                      ? "硬阻塞停机"
                                      : "本轮仍失败"}
                              </span>
                            </div>
                            <div style={{ color: "#e2e8f0", lineHeight: 1.5 }}>
                              <strong>诊断：</strong>{String(rd.diagnosis || "")}
                            </div>
                            {Array.isArray(rd.changes) && rd.changes.length > 0 && (
                              <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                                {rd.changes.map((c: string, i: number) => (
                                  <span key={i} className="lw-meta-pill demo">✓ {c}</span>
                                ))}
                              </div>
                            )}
                            {rd.security_audit?.reason && (
                              <div className="muted" style={{ fontSize: 11 }}>
                                安全红线复核：{rd.security_audit.passed ? "通过 ✅" : "拦截 ⛔"} · {String(rd.security_audit.reason)}
                                {rd.retry_job_id ? ` · 重跑任务 ${rd.retry_job_id}` : ""}
                              </div>
                            )}
                          </div>
                        ))}

                        {Array.isArray(activeSkill.ai_escort.manual_checklist) && activeSkill.ai_escort.manual_checklist.length > 0 && (
                          <div className="lw-escort-checklist">
                            <strong>人工排查建议清单：</strong>
                            <ul>
                              {activeSkill.ai_escort.manual_checklist.map((item: string, idx: number) => (
                                <li key={idx}>{item}</li>
                              ))}
                            </ul>
                          </div>
                        )}
                      </div>
                    )}
                </div>
              </div>

              {/* Stage 4: Multi-dimensional Tagging */}
              <div className="lw-panel">
                <h3 style={{ margin: "0 0 10px", fontSize: 15, display: "inline-flex", alignItems: "center", gap: 6 }}>
                  <Tag size={14} /> 步骤 4：多维标签标定（驱动统一媒体工作台智能推荐）
                </h3>
                <div style={{ display: "grid", gap: 10, fontSize: 12 }}>
                  <div>
                    <strong>输入模态：</strong>
                    <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginTop: 4 }}>
                      {ALL_INPUT_MODS.map((m) => {
                        const on = (activeSkill.tags?.input_modalities || []).includes(m);
                        return (
                          <button key={m} type="button" className={on ? "primary" : "text-button"} style={{ padding: "2px 8px", fontSize: 11 }} onClick={() => void handleToggleTag("input_modalities", m)}>
                            {m}
                          </button>
                        );
                      })}
                    </div>
                  </div>
                  <div>
                    <strong>输出模态：</strong>
                    <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginTop: 4 }}>
                      {ALL_OUTPUT_MODS.map((m) => {
                        const on = (activeSkill.tags?.output_modalities || []).includes(m);
                        return (
                          <button key={m} type="button" className={on ? "primary" : "text-button"} style={{ padding: "2px 8px", fontSize: 11 }} onClick={() => void handleToggleTag("output_modalities", m)}>
                            {m}
                          </button>
                        );
                      })}
                    </div>
                  </div>
                  <div>
                    <strong>适配渠道：</strong>
                    <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginTop: 4 }}>
                      {ALL_CHANNELS.map((c) => {
                        const on = (activeSkill.tags?.target_channels || []).includes(c);
                        return (
                          <button key={c} type="button" className={on ? "primary" : "text-button"} style={{ padding: "2px 8px", fontSize: 11 }} onClick={() => void handleToggleTag("target_channels", c)}>
                            {c}
                          </button>
                        );
                      })}
                    </div>
                  </div>
                  {activeSkill.audit_report?.blocked && (
                    <div style={{ display: "flex", gap: 6, alignItems: "center", color: "#b91c1c" }}>
                      <AlertTriangle size={14} /> 存在高危阻断项，必须清理后才可放行。
                    </div>
                  )}
                </div>
              </div>

              {/* Stage 5: Fixed Demo Gallery & Manual Maintenance */}
              <div className="lw-panel">
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 10, gap: 8 }}>
                  <h3 style={{ margin: 0, fontSize: 15, display: "inline-flex", alignItems: "center", gap: 6 }}>
                    <Eye size={14} /> 步骤 5：固定效果 Demo 管理（供统一工作台所见即所得预览）
                  </h3>
                  <span className="badge">{(activeSkill.demos || []).length} 份固定样片</span>
                </div>

                {(activeSkill.demos || []).length > 0 ? (
                  <div style={{ display: "grid", gap: 10, marginBottom: 14 }}>
                    {(activeSkill.demos || []).map((dm: Row) => (
                      <div
                        key={dm.demo_id}
                        style={{
                          padding: 10,
                          borderRadius: 10,
                          border: dm.is_default ? "1.5px solid var(--accent, #2563eb)" : "1px solid var(--line)",
                          background: dm.is_default ? "rgba(37,99,235,0.03)" : "transparent",
                          display: "grid",
                          gap: 8,
                          fontSize: 12,
                        }}
                      >
                        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                          <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                            <strong>{dm.title}</strong>
                            {dm.is_default && <span className="badge good">默认展示</span>}
                            <span className="badge">
                              {dm.source_type === "studio_verify"
                                ? "试跑验收样片"
                                : dm.source_type === "manual_upload"
                                  ? "人工维护样片"
                                  : "预置业务样片"}
                            </span>
                          </div>
                          <div style={{ display: "flex", gap: 6 }}>
                            {!dm.is_default && (
                              <button type="button" className="text-button" style={{ padding: "2px 8px", fontSize: 11 }} onClick={() => void handleSetDefaultDemo(dm.demo_id)}>
                                设为默认
                              </button>
                            )}
                            <button type="button" className="text-button" style={{ padding: "2px 6px", fontSize: 11 }} onClick={() => void handleDeleteDemo(dm.demo_id)}>
                              <Trash2 size={12} />
                            </button>
                          </div>
                        </div>
                        {dm.input_sample?.text && (
                          <div className="muted" style={{ fontSize: 11 }}>
                            <strong>示例输入：</strong>{String(dm.input_sample.text).slice(0, 120)}
                          </div>
                        )}
                        <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                          {dm.cover?.asset_url &&
                            !(dm.outputs || []).some(
                              (o: Row) => o.modality === "image" && o.filename && o.filename === dm.cover?.filename,
                            ) && (
                              <div style={{ maxWidth: 140, display: "grid", gap: 4 }}>
                                <img
                                  src={dm.cover.asset_url}
                                  alt="列表小图"
                                  style={{ width: 120, height: 150, objectFit: "cover", borderRadius: 6, border: "1px dashed var(--accent, #2563eb)" }}
                                />
                                <span className="muted" style={{ fontSize: 10.5 }}>选择器列表小图</span>
                              </div>
                            )}
                          {(dm.outputs || []).map((o: Row, oIdx: number) => (
                            <div key={oIdx} style={{ maxWidth: o.modality === "text" ? "100%" : 180 }}>
                              {o.modality === "image" && o.asset_url && (
                                <img
                                  src={o.asset_url}
                                  alt={o.title || "Demo 图"}
                                  style={{ width: 120, height: 150, objectFit: "cover", borderRadius: 6, border: "1px solid var(--line)" }}
                                />
                              )}
                              {o.modality === "video" && o.asset_url && (
                                <video
                                  src={o.asset_url}
                                  poster={String(o.poster_url || dm.cover?.asset_url || "") || undefined}
                                  controls
                                  preload="metadata"
                                  style={{ width: 180, maxHeight: 160, borderRadius: 6, background: "#000" }}
                                />
                              )}
                              {o.modality === "text" && o.text && (
                                <div style={{ whiteSpace: "pre-wrap", padding: 8, borderRadius: 6, background: "rgba(15,23,42,0.03)", maxHeight: 110, overflowY: "auto", fontSize: 11 }}>
                                  {String(o.text).slice(0, 260)}
                                </div>
                              )}
                            </div>
                          ))}
                        </div>
                      </div>
                    ))}
                  </div>
                ) : (
                  <p className="muted" style={{ fontSize: 12, marginBottom: 12 }}>
                    当前 Skill 暂无固定 Demo，可完成上方试跑自动沉淀，或下方手动上传固定样片。
                  </p>
                )}

                <div style={{ paddingTop: 10, borderTop: "1px dashed var(--line)", display: "grid", gap: 8 }}>
                  <strong style={{ fontSize: 12 }}>手动上传 / 新增固定 Demo 样片</strong>
                  <input
                    type="text"
                    placeholder="Demo 标题（如：小红书 3:4 暖白杂志风样片）"
                    value={demoTitle}
                    onChange={(e) => setDemoTitle(e.target.value)}
                  />
                  <input
                    type="text"
                    placeholder="一句话说明（选填）"
                    value={demoSummary}
                    onChange={(e) => setDemoSummary(e.target.value)}
                  />
                  <textarea
                    rows={2}
                    placeholder="示例输入文本（展示给用户看：输入什么样的内容能生成下面这个效果）"
                    value={demoInputText}
                    onChange={(e) => setDemoInputText(e.target.value)}
                  />
                  <textarea
                    rows={2}
                    placeholder="文本类 Skill 可填固定输出成稿；图文/视频类可直接上传下方文件"
                    value={demoOutputText}
                    onChange={(e) => setDemoOutputText(e.target.value)}
                  />
                  <div style={{ display: "grid", gap: 8 }}>
                    <label style={{ fontSize: 11.5, display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                      <span className="muted">列表封面小图（选填，不传时上传视频将自动抽帧生成）：</span>
                      <input
                        type="file"
                        accept="image/png,image/jpeg,image/webp"
                        onChange={(e) => setDemoCoverFile((e.target.files && e.target.files[0]) || null)}
                        style={{ fontSize: 12 }}
                      />
                    </label>
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                      <label style={{ fontSize: 11.5, display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                        <span className="muted">真实 Demo 样片（图片/视频）：</span>
                        <input
                          type="file"
                          multiple
                          accept="image/png,image/jpeg,image/webp,video/mp4,video/webm"
                          onChange={(e) => setDemoFiles(Array.from(e.target.files || []))}
                          style={{ fontSize: 12 }}
                        />
                      </label>
                      <button type="button" className="primary" disabled={demoBusy} onClick={() => void handleUploadManualDemo()}>
                        <Upload size={13} /> {demoBusy ? "上传中…" : "保存固定 Demo"}
                      </button>
                    </div>
                  </div>
                </div>
              </div>
            </>
          )}
        </div>
      </div>
      )}

      {/* Shared Visual Template / Skill Picker Modal (exact same component as 内容创作) */}
      <WorkshopTemplatePickerModal
        open={skillPickerOpen}
        mode="studio"
        items={skills}
        selectedId={selectedSkillId}
        initialInspectId={selectedSkillId}
        initialInputFilter="all"
        onClose={() => setSkillPickerOpen(false)}
        onConfirm={(item) => {
          setSelectedSkillId(String(item.id));
          setVerifyJob(null);
          setSkillPickerOpen(false);
        }}
      />
    </motion.div>
  );
}
