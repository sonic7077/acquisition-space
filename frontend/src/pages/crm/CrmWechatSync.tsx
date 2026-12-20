import { useEffect, useRef, useState } from "react";
import {
  Download,
  FolderSearch,
  FolderOpen,
  FolderPlus,
  KeyRound,
  Upload,
  Copy,
  CheckCircle2,
  Sparkles,
  Play,
  BookOpen,
  MessageSquarePlus,
  RefreshCw,
  Tag,
  User,
  Users,
  Calendar,
  Monitor,
  Wand2,
  PackageCheck,
  AlertCircle,
  ExternalLink,
  Rocket,
} from "lucide-react";
import {
  api,
  callLocalAgent,
  post,
  probeLocalAgentHealth,
  put,
  type LocalAgentHealthProbe,
  type Row,
} from "../../api";
import { Badge, Card, Empty, Field, Notice, fmt, getError } from "../../components/ui";
import CartoonLoading from "../../components/CartoonLoading";
import type { Ctx } from "../../context";

const CHANNEL_LABEL: Record<string, string> = {
  workbuddy_commander: "页面指挥 WorkBuddy 导出",
  workbuddy_skill: "WorkBuddy Skill 定时推送",
  local_dir_scan: "本机固定目录扫描",
  manual_upload: "手动上传文件/ZIP",
  manual_paste: "手动粘贴聊天记录",
};

const QUICK_TAGS = ["抖音", "小红书", "视频号", "保险咨询", "高意向", "老客", "VIP"];

function detectClientOs(): "windows" | "macos" {
  if (typeof navigator === "undefined") return "macos";
  const ua = `${navigator.userAgent} ${(navigator as any).platform || ""}`.toLowerCase();
  return ua.includes("win") ? "windows" : "macos";
}

function isLoopbackPage(): boolean {
  if (typeof window === "undefined") return false;
  const h = window.location.hostname.toLowerCase();
  return h === "127.0.0.1" || h === "localhost" || h === "::1";
}

function daysAgoDate(days: number): string {
  const d = new Date();
  d.setDate(d.getDate() - days);
  return d.toLocaleDateString("en-CA", { timeZone: "Asia/Shanghai" });
}

function yearStartDate(): string {
  const d = new Date();
  const y = d.toLocaleDateString("en-CA", { timeZone: "Asia/Shanghai" }).slice(0, 4);
  return `${y}-01-01`;
}

export default function CrmWechatSync(c: Ctx & { onOpenDeploy?: () => void }) {
  const [cfg, setCfg] = useState<Row | null>(null);
  const [runs, setRuns] = useState<Row[]>([]);
  const [newToken, setNewToken] = useState<string>("");
  const [busy, setBusy] = useState(false);
  const [commandBusy, setCommandBusy] = useState(false);
  const [installingSkill, setInstallingSkill] = useState(false);
  const [pickingDir, setPickingDir] = useState(false);

  // Client OS & Local bridge status
  const [clientOs, setClientOs] = useState<"windows" | "macos">(() => detectClientOs());
  const [agentProbe, setAgentProbe] = useState<LocalAgentHealthProbe | null>(null);
  const [wbStatus, setWbStatus] = useState<Row | null>(null);
  const [bridgeSource, setBridgeSource] = useState<"agent" | "local_host" | "none">("none");

  // Command Center states
  const [targetMode, setTargetMode] = useState<"tags" | "contact" | "all">("tags");
  const [selectedTags, setSelectedTags] = useState<string[]>(["抖音", "保险咨询"]);
  const [customTagInput, setCustomTagInput] = useState("");
  const [contactName, setContactName] = useState("");
  const [sinceDate, setSinceDate] = useState<string>(() => daysAgoDate(7));
  const [cmdIncludeGroups, setCmdIncludeGroups] = useState(false);
  const [saveDir, setSaveDir] = useState("");
  const [commandResult, setCommandResult] = useState<Row | null>(null);

  // Config & rules states
  const [filterMode, setFilterMode] = useState("ai_business");
  const [whitelistText, setWhitelistText] = useState("");
  const [autoApprove, setAutoApprove] = useState(false);
  const [includeGroups, setIncludeGroups] = useState(false);
  const [skillPrompt, setSkillPrompt] = useState("");

  // Fallback quick paste / upload states
  const [lastResult, setLastResult] = useState<Row | null>(null);
  const [pasteName, setPasteName] = useState("");
  const [pasteRemark, setPasteRemark] = useState("");
  const [pasteTags, setPasteTags] = useState("");
  const [pasteText, setPasteText] = useState("");

  const fileInputRef = useRef<HTMLInputElement>(null);
  const dirInputRef = useRef<HTMLInputElement>(null);

  async function detectBridgeAndStatus() {
    const probe = await probeLocalAgentHealth(true).catch(() => null);
    setAgentProbe(probe);

    if (probe?.reachable && probe.paired && probe.supports_workbuddy_bridge) {
      try {
        const st = await callLocalAgent<Row>("/local/workbuddy/status", {});
        setWbStatus(st);
        setBridgeSource("agent");
        if (String(st.os_platform || "").startsWith("win")) setClientOs("windows");
        else if (st.os_platform === "darwin") setClientOs("macos");
        if (st.saved_archive_dir) setSaveDir((cur) => cur || st.saved_archive_dir);
        else if (st.default_suggested_dir) setSaveDir((cur) => cur || st.default_suggested_dir);
        return;
      } catch {
        // fall through to local_host check
      }
    }

    if (isLoopbackPage()) {
      try {
        const st = await post("/crm/wechat-sync/local-host/status", {});
        setWbStatus(st);
        setBridgeSource("local_host");
        if (String(st.os_platform || "").startsWith("win")) setClientOs("windows");
        else if (st.os_platform === "darwin") setClientOs("macos");
        if (st.saved_archive_dir) setSaveDir((cur) => cur || st.saved_archive_dir);
        else if (st.default_suggested_dir) setSaveDir((cur) => cur || st.default_suggested_dir);
        return;
      } catch {
        // ignore
      }
    }

    setBridgeSource("none");
  }

  function loadAll() {
    Promise.all([api<Row>("/crm/wechat-sync/config"), api<Row[]>("/crm/wechat-sync/runs")])
      .then(([configData, runList]) => {
        setCfg(configData);
        if (configData.local_export_dir) setSaveDir(configData.local_export_dir);
        setFilterMode(configData.filter_mode || "ai_business");
        setWhitelistText((configData.whitelist_tags || []).join("，"));
        setAutoApprove(Boolean(configData.auto_approve));
        setIncludeGroups(Boolean(configData.include_groups));
        setSkillPrompt(configData.summary_skill_prompt || "");
        setRuns(Array.isArray(runList) ? runList : []);
      })
      .catch((e) => c.notify(getError(e)));
  }

  useEffect(() => {
    loadAll();
    void detectBridgeAndStatus();
  }, [c.version]);

  async function handlePickDirectory() {
    setPickingDir(true);
    try {
      let res: Row;
      if (bridgeSource === "agent") {
        res = await callLocalAgent<Row>("/local/pick-directory", {
          prompt: "请选择或新建微信聊天记录保存目录",
          initial_dir: saveDir,
        });
      } else if (bridgeSource === "local_host") {
        res = await post("/crm/wechat-sync/local-host/pick-directory", {
          prompt: "请选择或新建微信聊天记录保存目录",
          initial_dir: saveDir,
        });
      } else {
        c.notify("请先点击上方「下载桌面端一次性安装包」安装并配对本机执行端（v3.4+），即可调用本机弹窗选择/新建目录");
        c.onOpenDeploy?.();
        return;
      }
      if (!res.cancelled && res.path) {
        setSaveDir(res.path);
        await put("/crm/wechat-sync/config", { local_export_dir: res.path }).catch(() => {});
        c.notify(`已选择本机保存目录：${res.path}`);
        void detectBridgeAndStatus();
      }
    } catch (e) {
      c.notify(getError(e));
    } finally {
      setPickingDir(false);
    }
  }

  async function handleOpenSaveDir() {
    const dir = saveDir.trim();
    if (!dir) {
      c.notify("请先点击「选择 / 新建保存目录」");
      return;
    }
    try {
      if (bridgeSource === "agent") {
        await callLocalAgent("/local/open-dir", { path: dir });
      } else if (bridgeSource === "local_host") {
        await post("/crm/wechat-sync/local-host/open-dir", { path: dir });
      } else {
        c.notify("当前未连接本机执行端，请先通过一次性安装包安装本机执行端");
      }
    } catch (e) {
      c.notify(getError(e));
    }
  }

  async function handleOneClickInstallSkill() {
    setInstallingSkill(true);
    try {
      const targetDir = saveDir.trim() || wbStatus?.default_suggested_dir || "";
      if (bridgeSource === "agent") {
        const bundle = await post("/crm/wechat-sync/skill-bundle", { archive_dir: targetDir });
        const res = await callLocalAgent<Row>("/local/workbuddy/install-skills", {
          server_url: bundle.server_url,
          sync_token: bundle.sync_token,
          archive_dir: bundle.archive_dir || targetDir,
          files: bundle.files,
          init_wx4_venv: clientOs === "windows",
        });
        if (res?.status) setWbStatus(res.status);
        c.notify("WorkBuddy 微信同步技能已全自动安装并写入密钥配置，无需手动操作！");
        loadAll();
      } else if (bridgeSource === "local_host") {
        const res = await post("/crm/wechat-sync/local-host/install-skills", {
          archive_dir: targetDir,
          init_wx4_venv: clientOs === "windows",
        });
        if (res?.status) setWbStatus(res.status);
        c.notify("WorkBuddy 微信同步技能已全自动安装并写入密钥配置，无需手动操作！");
        loadAll();
      } else {
        // Trigger platform-native double-click installer automatically
        const url = `/api/crm/wechat-sync/oneclick-installer?os_type=${clientOs}&archive_dir=${encodeURIComponent(targetDir)}`;
        window.location.href = url;
        c.notify("已开始下载免解压一键安装器，双击运行一次即可完成全部技能与密钥配置！");
      }
    } catch (e) {
      c.notify(getError(e));
    } finally {
      setInstallingSkill(false);
    }
  }

  async function handleDispatchWorkbuddyCommand() {
    if (targetMode === "contact" && !contactName.trim()) {
      c.notify("请输入要导出的客户微信名称或群聊名称");
      return;
    }
    if (targetMode === "tags" && selectedTags.length === 0) {
      c.notify("请至少选择一个微信标签");
      return;
    }
    const targetDir = saveDir.trim() || wbStatus?.default_suggested_dir || "";
    if (!targetDir) {
      c.notify("请先点击「选择 / 新建保存目录」指定聊天记录保存位置");
      return;
    }

    setCommandBusy(true);
    setCommandResult(null);
    try {
      let res: Row;
      if (bridgeSource === "agent") {
        const bundle = await post("/crm/wechat-sync/skill-bundle", { archive_dir: targetDir });
        res = await callLocalAgent<Row>("/local/workbuddy/run-export", {
          target_mode: targetMode,
          tags: targetMode === "tags" ? selectedTags : [],
          contact_name: targetMode === "contact" ? contactName.trim() : "",
          since_date: sinceDate,
          include_groups: cmdIncludeGroups || targetMode === "contact",
          save_dir: targetDir,
          server_url: bundle.server_url,
          sync_token: bundle.sync_token,
          force: true,
        });
      } else if (bridgeSource === "local_host") {
        res = await post("/crm/wechat-sync/local-host/run-export", {
          target_mode: targetMode,
          tags: targetMode === "tags" ? selectedTags : [],
          contact_name: targetMode === "contact" ? contactName.trim() : "",
          since_date: sinceDate,
          include_groups: cmdIncludeGroups || targetMode === "contact",
          save_dir: targetDir,
          force: true,
        });
      } else {
        c.notify("请先安装或升级「获客空间桌面执行端（v3.4+）」后再从网页直接指挥本机 WorkBuddy");
        c.onOpenDeploy?.();
        return;
      }

      setCommandResult(res);
      if (res.ok) {
        const sr = res.sync_result || {};
        c.notify(
          sr.matched > 0
            ? `指挥执行完成：已将 ${sr.matched} 位客户聊天归纳并写入知识库 7-客户档案（${sr.kb_docs || 0} 份文档）`
            : sr.message || "指挥执行完成",
        );
        loadAll();
        void detectBridgeAndStatus();
      } else if (res.needs_export_source) {
        c.notify("已自动创建保存目录！请按下方提示放入导出文件或在 Windows 微信端执行导出。");
      } else {
        c.notify(res.error || "指挥执行未完成，请查看步骤日志");
      }
    } catch (e) {
      c.notify(getError(e));
    } finally {
      setCommandBusy(false);
    }
  }

  function toggleTag(tag: string) {
    setSelectedTags((prev) => (prev.includes(tag) ? prev.filter((x) => x !== tag) : [...prev, tag]));
  }

  function addCustomTag() {
    const t = customTagInput.trim();
    if (!t) return;
    if (!selectedTags.includes(t)) setSelectedTags((prev) => [...prev, t]);
    setCustomTagInput("");
  }

  async function saveConfig() {
    setBusy(true);
    try {
      const updated = await c.run(
        () =>
          put("/crm/wechat-sync/config", {
            local_export_dir: saveDir.trim(),
            filter_mode: filterMode,
            whitelist_tags: whitelistText,
            auto_approve: autoApprove,
            include_groups: includeGroups,
            summary_skill_prompt: skillPrompt,
          }),
        "已保存同步与 AI 加工配置",
      );
      if (updated) setCfg(updated);
    } finally {
      setBusy(false);
    }
  }

  async function generateToken() {
    setBusy(true);
    try {
      const res = await c.run(() => post("/crm/wechat-sync/token", {}), "已重置个人同步密钥");
      if (res?.sync_token) {
        setNewToken(res.sync_token);
        loadAll();
      }
    } finally {
      setBusy(false);
    }
  }

  async function handleFileUpload(fileList: FileList | null) {
    if (!fileList || !fileList.length) return;
    setBusy(true);
    try {
      const fd = new FormData();
      for (const file of Array.from(fileList)) {
        const rel = (file as any).webkitRelativePath || file.name;
        fd.append("files", file, rel);
      }
      fd.append("include_groups", String(includeGroups));
      fd.append("force", "false");
      const res = await c.run(
        () => api("/crm/wechat-sync/import-files", { method: "POST", body: fd }),
        "微信聊天记录已导入并完成 AI 归纳归档",
      );
      if (res) {
        setLastResult(res);
        loadAll();
      }
    } finally {
      setBusy(false);
      if (fileInputRef.current) fileInputRef.current.value = "";
      if (dirInputRef.current) dirInputRef.current.value = "";
    }
  }

  async function handlePasteImport() {
    if (!pasteName.trim() || !pasteText.trim()) {
      c.notify("请填写客户微信名称并粘贴聊天内容");
      return;
    }
    setBusy(true);
    try {
      const res = await c.run(
        () =>
          post("/crm/wechat-sync/import-text", {
            wechat_name: pasteName.trim(),
            wechat_remark: pasteRemark.trim(),
            wechat_tags: pasteTags,
            raw_text: pasteText.trim(),
            force: true,
          }),
        `已归纳「${pasteName.trim()}」并写入知识库 7-客户档案`,
      );
      if (res) {
        setLastResult(res);
        setPasteName("");
        setPasteRemark("");
        setPasteTags("");
        setPasteText("");
        loadAll();
      }
    } finally {
      setBusy(false);
    }
  }

  const osDisplay = clientOs === "windows" ? "Windows" : "macOS";
  const agentNeedsUpgrade = Boolean(agentProbe?.reachable && agentProbe.paired && !agentProbe.supports_workbuddy_bridge);
  const oneclickInstallerUrl = `/api/crm/wechat-sync/oneclick-installer?os_type=${clientOs}&archive_dir=${encodeURIComponent(saveDir.trim())}`;

  return (
    <>
      {/* SECTION 1: One-Click Installer & Local Environment Readiness */}
      <Card
        title="一次性安装包与本机 WorkBuddy 就绪检测"
        subtitle="客户无需手动下载解压或改写配置文件：通过桌面安装包或页面一键安装，即可自动部署 WorkBuddy 技能并启用页面指挥"
        action={
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <button onClick={() => void detectBridgeAndStatus()}>
              <RefreshCw size={14} /> 重新检测本机环境
            </button>
            {c.can("knowledge") && (
              <button onClick={() => c.go("knowledge", "customers")}>
                <BookOpen size={14} /> 查看 7-客户档案目录
              </button>
            )}
            {c.can("crm-inbox") && (
              <button className="primary" onClick={() => c.go("crm-inbox")}>
                <CheckCircle2 size={14} /> 前往 AI 检阅审批
              </button>
            )}
          </div>
        }
      >
        <div className="wb-readiness-grid">
          <div className="wb-status-tile">
            <span className="wb-status-label">
              <Monitor size={14} /> 当前客户设备
            </span>
            <strong>{wbStatus?.os_label || osDisplay}</strong>
            <small>{wbStatus?.hostname || (bridgeSource === "none" ? "浏览器自动识别" : "本机已连接")}</small>
          </div>
          <div className="wb-status-tile">
            <span className="wb-status-label">
              <Rocket size={14} /> 桌面执行端桥接
            </span>
            <strong>
              {bridgeSource === "agent"
                ? `在线 v${agentProbe?.agent_version || "3.4.0"}`
                : bridgeSource === "local_host"
                  ? "本机直连已就绪"
                  : agentNeedsUpgrade
                    ? `旧版 v${agentProbe?.agent_version}（建议升级）`
                    : "尚未安装执行端"}
            </strong>
            <small>
              {bridgeSource !== "none" ? "支持系统弹窗自选目录与页面指挥" : "安装桌面执行端后即可在任意线上页面弹窗选目录"}
            </small>
          </div>
          <div className="wb-status-tile">
            <span className="wb-status-label">
              <PackageCheck size={14} /> WorkBuddy 同步技能
            </span>
            <strong style={{ color: wbStatus?.crm_skill_configured ? "#0f766e" : undefined }}>
              {wbStatus?.crm_skill_configured
                ? "已自动安装并配好密钥"
                : wbStatus?.crm_skill_installed
                  ? "已安装（待注入密钥）"
                  : "待一键安装"}
            </strong>
            <small>crm-wechat-sync（零手动解压与改配置）</small>
          </div>
          <div className="wb-status-tile">
            <span className="wb-status-label">
              <Sparkles size={14} /> 微信导出引擎
            </span>
            <strong>
              {wbStatus?.wx4_reader_installed
                ? "已检测到 wx4-chat-reader"
                : wbStatus?.wechat_cli_installed
                  ? "已检测到 wechat-cli"
                  : clientOs === "windows"
                    ? "待装 wx4-chat-reader"
                    : "macOS 目录同步模式"}
            </strong>
            <small>{wbStatus?.can_direct_export_wechat ? "可直接一键导出本地微信" : "支持导出目录归档与 WorkBuddy 联动"}</small>
          </div>
        </div>

        <div className="wb-installer-bar">
          <div className="wb-installer-copy">
            <strong>一次性安装引导（无需客户自行解压、改文件名或复制密钥）：</strong>
            <p>
              {bridgeSource !== "none"
                ? "检测到当前电脑已连接本机通道：点击右侧「一键自动安装并配置 WorkBuddy 技能」，系统将自动把技能与个人加密密钥写入 WorkBuddy 目录并创建默认保存目录。"
                : `已识别您的设备为 ${osDisplay}：建议下载「桌面端一次性安装包」（已内置 WorkBuddy 技能与本机弹窗选目录能力），或直接下载「免解压一键 Skill 安装器」双击完成配置。`}
            </p>
          </div>
          <div className="wb-installer-actions">
            <button
              className="primary crm-primary-btn"
              onClick={() => void handleOneClickInstallSkill()}
              disabled={installingSkill}
            >
              <Wand2 size={15} />{" "}
              {installingSkill
                ? "正在自动安装与配置…"
                : bridgeSource !== "none"
                  ? "一键自动安装并配置 WorkBuddy 技能"
                  : `一键安装 ${osDisplay} WorkBuddy 技能`}
            </button>
            {c.onOpenDeploy && (
              <button onClick={c.onOpenDeploy}>
                <Download size={14} />{" "}
                {agentNeedsUpgrade
                  ? `升级桌面执行端安装包（${osDisplay} v3.4+）`
                  : `下载桌面端一次性安装包（${osDisplay}）`}
              </button>
            )}
            <a className="crm-btn-link" href={oneclickInstallerUrl} download>
              <Download size={14} /> 下载免解压一键安装器（{clientOs === "windows" ? ".bat" : ".command"}）
            </a>
          </div>
        </div>

        {wbStatus?.export_capability_hint && <Notice>{wbStatus.export_capability_hint}</Notice>}
      </Card>

      {/* SECTION 2: WorkBuddy Interactive Command Center */}
      <Card
        title="WorkBuddy 页面指挥台"
        subtitle="直接在页面指定要导出的微信标签或客户/群聊、起始时间与本机保存目录，一键下发导出并自动归档至共享知识库「7-客户档案/<微信名称>」"
      >
        <div className="wb-commander-grid">
          {/* Step 1: Export Target */}
          <div className="wb-cmd-block">
            <div className="wb-cmd-step-title">
              <span className="wb-step-num">1</span> 选择要导出的对象（按标签 / 指定客户或群 / 全部单聊）
            </div>
            <div className="wb-mode-tabs" role="tablist" aria-label="导出对象模式">
              <button
                type="button"
                role="tab"
                aria-selected={targetMode === "tags"}
                className={targetMode === "tags" ? "active" : ""}
                onClick={() => setTargetMode("tags")}
              >
                <Tag size={14} /> 按微信标签导出
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={targetMode === "contact"}
                className={targetMode === "contact" ? "active" : ""}
                onClick={() => setTargetMode("contact")}
              >
                <User size={14} /> 按指定客户 / 群名导出
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={targetMode === "all"}
                className={targetMode === "all" ? "active" : ""}
                onClick={() => setTargetMode("all")}
              >
                <Users size={14} /> 导出全部个人单聊
              </button>
            </div>

            {targetMode === "tags" && (
              <div className="wb-tag-selector">
                <div className="wb-tag-pills">
                  {Array.from(new Set([...QUICK_TAGS, ...selectedTags])).map((tag) => {
                    const active = selectedTags.includes(tag);
                    return (
                      <button
                        type="button"
                        key={tag}
                        className={"wb-tag-pill " + (active ? "active" : "")}
                        onClick={() => toggleTag(tag)}
                      >
                        <Tag size={12} /> {tag}
                      </button>
                    );
                  })}
                </div>
                <div className="wb-inline-add">
                  <input
                    placeholder="输入自定义微信标签（如：储蓄险意向、北京老客），回车添加…"
                    value={customTagInput}
                    onChange={(e) => setCustomTagInput(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") {
                        e.preventDefault();
                        addCustomTag();
                      }
                    }}
                  />
                  <button type="button" onClick={addCustomTag}>
                    添加标签
                  </button>
                </div>
              </div>
            )}

            {targetMode === "contact" && (
              <div style={{ display: "grid", gap: 10 }}>
                <input
                  placeholder="输入客户微信名称、备注或群名（例如：张敏、悄咪搞系统小分队）"
                  value={contactName}
                  onChange={(e) => setContactName(e.target.value)}
                />
                <label className="crm-checkbox-label">
                  <input
                    type="checkbox"
                    checked={cmdIncludeGroups}
                    onChange={(e) => setCmdIncludeGroups(e.target.checked)}
                  />
                  <span>目标为微信群聊时勾选此项（同时扫描群聊目录并按群名归档至 7-客户档案/&lt;群名&gt;）</span>
                </label>
              </div>
            )}

            {targetMode === "all" && (
              <div style={{ display: "grid", gap: 8 }}>
                <p className="crm-row-sub">
                  导出指定起始日期以来的全部 1 对 1 微信私聊，并自动由 AI 结合「1-老板说明书」剔除日常闲聊，仅将业务客户按微信名称导入知识库。
                </p>
                <label className="crm-checkbox-label">
                  <input
                    type="checkbox"
                    checked={cmdIncludeGroups}
                    onChange={(e) => setCmdIncludeGroups(e.target.checked)}
                  />
                  <span>同时包含群聊记录</span>
                </label>
              </div>
            )}
          </div>

          {/* Step 2: Start Date */}
          <div className="wb-cmd-block">
            <div className="wb-cmd-step-title">
              <span className="wb-step-num">2</span> 选择导出起始时间（从什么日期起的聊天记录）
            </div>
            <div className="wb-date-row">
              <div className="wb-date-quick">
                {[
                  ["最近 2 天", daysAgoDate(2)],
                  ["最近 7 天", daysAgoDate(7)],
                  ["最近 30 天", daysAgoDate(30)],
                  ["今年以来", yearStartDate()],
                  ["全部历史", ""],
                ].map(([label, val]) => (
                  <button
                    type="button"
                    key={label}
                    className={sinceDate === val ? "primary" : ""}
                    onClick={() => setSinceDate(val)}
                  >
                    {label}
                  </button>
                ))}
              </div>
              <label className="wb-date-picker">
                <Calendar size={14} />
                <span>起始日期：</span>
                <input type="date" value={sinceDate} onChange={(e) => setSinceDate(e.target.value)} />
              </label>
            </div>
          </div>

          {/* Step 3: Native Device Folder Picker */}
          <div className="wb-cmd-block">
            <div className="wb-cmd-step-title">
              <span className="wb-step-num">3</span> 选择本机保存目录（自动适配 {osDisplay} 系统弹窗，支持现场新建文件夹）
            </div>
            <div className="wb-dir-picker-row">
              <input
                value={saveDir}
                onChange={(e) => setSaveDir(e.target.value)}
                placeholder={
                  clientOs === "windows"
                    ? "点击右侧按钮弹窗选择/新建目录，例如 D:\\wx_archive"
                    : "点击右侧按钮弹出 Finder 选择/新建目录，例如 /Users/你的用户名/wx_archive"
                }
              />
              <button
                type="button"
                className="primary"
                onClick={() => void handlePickDirectory()}
                disabled={pickingDir}
                data-testid="wb-pick-dir-btn"
              >
                <FolderPlus size={15} /> {pickingDir ? "正在打开系统弹窗…" : "弹窗选择 / 新建目录"}
              </button>
              <button type="button" onClick={() => void handleOpenSaveDir()} disabled={!saveDir.trim()}>
                <ExternalLink size={14} /> 打开目录
              </button>
            </div>
            <p className="crm-row-sub">
              {clientOs === "windows"
                ? "点击「弹窗选择 / 新建目录」将呼出 Windows 原生文件夹选择窗口（内置「新建文件夹」按钮），导出文件将保存在你选择的目录中。"
                : "点击「弹窗选择 / 新建目录」将呼出 macOS 原生 Finder 目录选择窗口（左下角支持「新建文件夹」），导出文件将保存在你选择的目录中。"}
            </p>
          </div>

          {/* Step 4: Dispatch Button */}
          <div className="wb-cmd-footer">
            <div className="wb-cmd-summary">
              本次指挥：
              <strong>
                {targetMode === "tags"
                  ? `标签「${selectedTags.join("、") || "未选"}」`
                  : targetMode === "contact"
                    ? `客户/群「${contactName || "未填"}」`
                    : "全部个人单聊"}
              </strong>
              {" · "}
              起始时间：<strong>{sinceDate || "全部历史"}</strong>
              {" · "}
              保存至：<code>{saveDir || "尚未选择目录"}</code>
            </div>
            <button
              type="button"
              className="primary crm-primary-btn wb-run-btn"
              onClick={() => void handleDispatchWorkbuddyCommand()}
              disabled={commandBusy}
              data-testid="wb-run-command-btn"
            >
              <Play size={15} /> {commandBusy ? "正在指挥执行并归纳入库…" : "立即指挥 WorkBuddy 导出并归档至知识库"}
            </button>
          </div>
        </div>

        {/* Execution Steps & Live Result */}
        {commandResult && (
          <div className={"wb-cmd-result " + (commandResult.ok ? "ok" : "warn")}>
            <div className="wb-cmd-result-head">
              <strong>
                {commandResult.ok ? (
                  <>
                    <CheckCircle2 size={15} /> 指挥任务执行完成
                  </>
                ) : (
                  <>
                    <AlertCircle size={15} /> 执行提示与下一步指引
                  </>
                )}
              </strong>
              <span className="crm-row-sub">保存目录：{commandResult.save_dir}</span>
            </div>

            <div className="wb-step-log">
              {(commandResult.steps || []).map((st: Row, idx: number) => (
                <div key={idx} className={"wb-step-log-item " + st.status}>
                  <Badge
                    value={
                      st.status === "ok"
                        ? "完成"
                        : st.status === "needs_source"
                          ? "待放入导出"
                          : st.status === "warn"
                            ? "提示"
                            : "失败"
                    }
                  />
                  <span>{st.message}</span>
                </div>
              ))}
            </div>

            {Array.isArray(commandResult.sync_result?.details) && commandResult.sync_result.details.length > 0 && (
              <div className="crm-sync-detail-chips" style={{ marginTop: 8 }}>
                {commandResult.sync_result.details.map((d: Row, idx: number) => (
                  <span key={idx} className="crm-chip teal">
                    {d.wechat_name} → {d.kb_category_path || d.reason}
                  </span>
                ))}
              </div>
            )}

            {commandResult.workbuddy_prompt && (
              <div style={{ marginTop: 10 }}>
                <div className="crm-row-sub" style={{ marginBottom: 4 }}>
                  本次条件对应的 WorkBuddy 定时/聊天指令（可直接复制给 WorkBuddy 桌面端执行或设为每日定时任务）：
                </div>
                <div className="crm-copyable-prompt">
                  <code>{commandResult.workbuddy_prompt}</code>
                  <button
                    type="button"
                    onClick={() => {
                      void navigator.clipboard?.writeText(commandResult.workbuddy_prompt || "");
                      c.notify("已复制本次指挥指令");
                    }}
                  >
                    <Copy size={12} /> 复制指令
                  </button>
                </div>
              </div>
            )}
          </div>
        )}
      </Card>

      {!cfg && <CartoonLoading compact text="正在加载同步配置…" />}

      {/* SECTION 3: Manual Import Fallback (Files / Folder / Paste) */}
      <Card
        title="手动导入聊天文件 / 粘贴单聊记录（兜底通道）"
        subtitle="也可随时直接上传本地已导出的聊天文件夹/ZIP/MD/CSV/TXT，或粘贴聊天正文立即归纳归档到 7-客户档案/<微信名称>"
      >
        {lastResult && (
          <div className="crm-sync-result-banner" style={{ marginBottom: 14, marginTop: 0 }}>
            <div>
              <strong>本次导入结果：</strong>
              扫描 <strong>{lastResult.scanned ?? 0}</strong> 位 · 业务命中{" "}
              <strong>{lastResult.business_matched ?? 0}</strong> 位 · 写入知识库{" "}
              <strong>{lastResult.kb_docs_written ?? 0}</strong> 份文档 · 新建客户目录{" "}
              <strong>{lastResult.kb_dirs_created ?? 0}</strong> 个 · 新增检阅{" "}
              <strong>{lastResult.review_items_created ?? 0}</strong> 条
            </div>
            {Array.isArray(lastResult.details) && lastResult.details.length > 0 && (
              <div className="crm-sync-detail-chips">
                {lastResult.details.slice(0, 12).map((d: Row, idx: number) => (
                  <span
                    key={idx}
                    className={
                      "crm-chip " +
                      (d.result === "queued_for_review" || d.result === "auto_approved" ? "teal" : "neutral")
                    }
                  >
                    {d.wechat_name}：{d.kb_category_path || d.reason}
                  </span>
                ))}
              </div>
            )}
          </div>
        )}

        <div className="two-columns">
          <div style={{ display: "grid", gap: 12, alignContent: "start" }}>
            <strong style={{ fontSize: 13 }}>上传聊天记录文件或整个导出目录</strong>
            <p className="crm-row-sub">
              支持 <code>.zip</code>、<code>.md</code>、<code>.txt</code>、<code>.csv</code>、<code>.json</code>；系统将按文件夹名或文件名自动识别微信名称，归档至{" "}
              <code>7-客户档案 / &lt;微信名称&gt;</code>。
            </p>
            <input
              ref={fileInputRef}
              type="file"
              multiple
              accept=".zip,.md,.txt,.csv,.json"
              style={{ display: "none" }}
              onChange={(e) => void handleFileUpload(e.target.files)}
            />
            <input
              ref={dirInputRef}
              type="file"
              multiple
              {...({ webkitdirectory: "", directory: "" } as any)}
              style={{ display: "none" }}
              onChange={(e) => void handleFileUpload(e.target.files)}
            />
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              <button className="primary" onClick={() => fileInputRef.current?.click()} disabled={busy}>
                <Upload size={14} /> 上传文件 / ZIP 归档
              </button>
              <button onClick={() => dirInputRef.current?.click()} disabled={busy}>
                <FolderSearch size={14} /> 选择本地整个聊天目录
              </button>
              <button onClick={() => void generateToken()} disabled={busy}>
                <KeyRound size={14} /> {cfg?.has_sync_token ? "重置同步密钥" : "生成个人同步密钥"}
              </button>
            </div>
            {newToken && (
              <div className="crm-token-box">
                <div style={{ fontSize: 12, color: "#0f766e", fontWeight: 600 }}>
                  新同步密钥（系统已加密托管，通过上方一键安装会自动注入，无需手动复制）：
                </div>
                <code>{newToken}</code>
              </div>
            )}
          </div>

          <div style={{ display: "grid", gap: 10 }}>
            <strong style={{ fontSize: 13 }}>
              <MessageSquarePlus size={14} style={{ verticalAlign: "-2px", marginRight: 5 }} />
              快速粘贴单段微信聊天记录（立即归档至 7-客户档案）
            </strong>
            <div className="crm-form-row-3">
              <input
                placeholder="客户微信名称（必填，如：张敏）"
                value={pasteName}
                onChange={(e) => setPasteName(e.target.value)}
              />
              <input
                placeholder="微信备注（可选）"
                value={pasteRemark}
                onChange={(e) => setPasteRemark(e.target.value)}
              />
              <input
                placeholder="微信标签（如：抖音,重疾）"
                value={pasteTags}
                onChange={(e) => setPasteTags(e.target.value)}
              />
            </div>
            <textarea
              rows={4}
              placeholder="粘贴微信聊天记录正文（系统将自动执行业务筛选、写入知识库 7-客户档案/<微信名称> 并生成 AI 跟进归纳）…"
              value={pasteText}
              onChange={(e) => setPasteText(e.target.value)}
            />
            <div style={{ display: "flex", justifyContent: "flex-end" }}>
              <button className="primary" onClick={() => void handlePasteImport()} disabled={busy}>
                <Sparkles size={14} /> 立即归纳并写入知识库
              </button>
            </div>
          </div>
        </div>
      </Card>

      {/* SECTION 4: 3-Step Processing Rules & Custom Summary Skill */}
      <Card
        title="三步 AI 加工规则与专属总结 Skill 配置"
        subtitle="自定义聊天筛选方式、微信标签来源规则以及大模型沟通归纳风格"
      >
        <div style={{ display: "grid", gap: 14 }}>
          <div className="crm-form-row-2">
            <Field label="第一步：业务相关性筛选策略">
              <select value={filterMode} onChange={(e) => setFilterMode(e.target.value)}>
                <option value="ai_business">结合「1-老板说明书」AI 自动识别业务相关聊天（推荐，无需逐个打标签）</option>
                <option value="label_whitelist">仅同步命中下方微信标签/备注白名单的联系人</option>
                <option value="all">全量导入全部单聊（适合纯工作微信专用号）</option>
              </select>
            </Field>
            <Field label="微信标签 / 备注白名单关键词（逗号分隔，同时用于来源自动识别）">
              <input
                value={whitelistText}
                onChange={(e) => setWhitelistText(e.target.value)}
                placeholder="保险，咨询，客户，抖音，小红书，视频号"
              />
            </Field>
          </div>

          <Field label="第三步：微信沟通总结 Skill 提示词（可按你的历史跟进习惯随时调优）">
            <textarea rows={3} value={skillPrompt} onChange={(e) => setSkillPrompt(e.target.value)} />
          </Field>

          <div style={{ display: "flex", gap: 20, flexWrap: "wrap", alignItems: "center" }}>
            <label className="crm-checkbox-label">
              <input type="checkbox" checked={autoApprove} onChange={(e) => setAutoApprove(e.target.checked)} />
              <span>开启自动采纳（跳过「AI 检阅审批」队列，归纳后直接建档并写入跟进记录）</span>
            </label>
            <label className="crm-checkbox-label">
              <input type="checkbox" checked={includeGroups} onChange={(e) => setIncludeGroups(e.target.checked)} />
              <span>手动上传目录时默认包含群聊</span>
            </label>
          </div>

          <div>
            <button className="primary" onClick={() => void saveConfig()} disabled={busy}>
              <FolderOpen size={14} /> 保存同步与 AI 加工配置
            </button>
          </div>
        </div>
      </Card>

      {/* SECTION 5: Run History */}
      <Card title="同步执行历史" subtitle="保留最近 30 次页面指挥 WorkBuddy / 本机扫描 / 手动导入的审计日志">
        {runs.length ? (
          <table>
            <thead>
              <tr>
                <th>时间</th>
                <th>通道</th>
                <th>扫描</th>
                <th>业务命中</th>
                <th>写入知识库</th>
                <th>新建客户目录</th>
                <th>跳过（重复/非业务）</th>
              </tr>
            </thead>
            <tbody>
              {runs.map((r) => (
                <tr key={r.id}>
                  <td>{fmt(r.synced_at || r.created_at)}</td>
                  <td>
                    <Badge value={CHANNEL_LABEL[r.channel] || r.channel} />
                  </td>
                  <td>{r.scanned ?? 0}</td>
                  <td>
                    <strong>{r.business_matched ?? 0}</strong>
                  </td>
                  <td>{r.kb_docs_written ?? 0} 份</td>
                  <td>{r.kb_dirs_created ?? 0} 个</td>
                  <td>
                    {r.skipped_duplicate ?? 0} / {r.skipped_irrelevant ?? 0}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <Empty title="暂无同步记录" body="在上方指挥台执行导出并同步后，这里会展示完整统计明细。" />
        )}
      </Card>
    </>
  );
}
