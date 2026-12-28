import { useEffect, useMemo, useRef, useState } from "react";
import { flushSync } from "react-dom";
import {
  AlertTriangle,
  Download,
  FolderSearch,
  FolderOpen,
  FolderPlus,
  KeyRound,
  Upload,
  Copy,
  CheckCircle2,
  Sparkles,
  BookOpen,
  MessageSquarePlus,
  RefreshCw,
  Save,
  Tag,
  Calendar,
  Monitor,
  Wand2,
  ExternalLink,
  Rocket,
  Brain,
  ArrowRight,
  Clock,
  X,
} from "lucide-react";
import {
  api,
  callLocalAgent,
  post,
  probeLocalAgentHealth,
  put,
  syncLocalWechatFolderDaily,
  uploadWechatDailyFilesWithProgress,
  type LocalAgentHealthProbe,
  type Row,
  type WechatDailySyncProgress,
} from "../../api";
import { Badge, Card, Empty, Field, Modal, fmt, getError } from "../../components/ui";
import CartoonLoading from "../../components/CartoonLoading";
import ExecutorNodesPanel from "../../components/ExecutorNodesPanel";
import WechatSyncProgressBar from "../../components/WechatSyncProgressBar";
import type { Ctx } from "../../context";

const CHANNEL_LABEL: Record<string, string> = {
  folder_daily_sync: "本地文件夹按天导入跟进",
  upload_daily_sync: "选择文件夹按天导入跟进",
  workbuddy_mcp: "WorkBuddy MCP 同步",
  workbuddy_commander: "本机执行端同步",
  workbuddy_skill: "WorkBuddy Skill 推送",
  local_dir_scan: "本机固定目录扫描",
  manual_upload: "手动上传文件/ZIP",
  manual_paste: "手动粘贴聊天记录",
};

const QUICK_TAGS = ["抖音", "小红书", "视频号", "保险咨询", "保险顾问", "高意向", "老客", "VIP"];

const AUTO_IMPORT_STATUS_LABEL: Record<string, string> = {
  succeeded: "导入成功",
  no_changes: "无新增，已跳过",
  running: "执行中",
  failed: "执行失败",
  dir_missing: "目录不可读/无文件",
};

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

async function copyTextToClipboard(text: string): Promise<boolean> {
  const value = String(text || "");
  if (!value) return false;
  if (typeof navigator !== "undefined" && navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
    try {
      await navigator.clipboard.writeText(value);
      return true;
    } catch {
      // Fallback to DOM textarea copy below
    }
  }
  if (typeof document !== "undefined") {
    try {
      const ta = document.createElement("textarea");
      ta.value = value;
      ta.setAttribute("readonly", "");
      ta.style.position = "fixed";
      ta.style.top = "-9999px";
      ta.style.left = "-9999px";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.focus();
      ta.select();
      ta.setSelectionRange(0, value.length);
      const ok = document.execCommand("copy");
      document.body.removeChild(ta);
      if (ok) return true;
    } catch {
      // ignore
    }
  }
  return false;
}

const CRM_SKILL_VERSION = "2.0.0";
const DECRYPT_SKILL_VERSION = "1.2.4";
const SKILL_TRIGGER_PROMPT =
  "请使用 crm-wechat-sync 技能执行今天的 CRM 客户微信导出任务（自动同步 CRM 最新保存的标签关键字、时间范围与导出目录，完整处理语音转写、图片解密与十类文件分类归档，按配置自动同步至 CRM）。";

function splitFileMapByJsonBytes(filesMap: Record<string, string>, maxJsonBytes = 140_000): Record<string, string>[] {
  const entries = Object.entries(filesMap || {});
  if (!entries.length) return [];
  const encoder = typeof TextEncoder !== "undefined" ? new TextEncoder() : null;
  const byteLen = (s: string) => (encoder ? encoder.encode(s).length : s.length * 2);
  const batches: Record<string, string>[] = [];
  let current: Record<string, string> = {};
  let currentSize = 64;
  for (const [k, v] of entries) {
    const itemSize = byteLen(JSON.stringify(k)) + byteLen(JSON.stringify(String(v ?? ""))) + 8;
    if (Object.keys(current).length > 0 && currentSize + itemSize > maxJsonBytes) {
      batches.push(current);
      current = {};
      currentSize = 64;
    }
    current[k] = String(v ?? "");
    currentSize += itemSize;
  }
  if (Object.keys(current).length > 0) batches.push(current);
  return batches;
}

const LOCAL_INSTALLED_CRM_VER_KEY = "crm_wb_installed_crm_ver_v1";

function readCachedAgentCrmVer(nodeKey: string): string {
  if (!nodeKey || typeof window === "undefined") return "";
  try {
    const raw = window.localStorage.getItem(LOCAL_INSTALLED_CRM_VER_KEY);
    const map = raw ? JSON.parse(raw) : {};
    return typeof map?.[nodeKey] === "string" ? map[nodeKey] : "";
  } catch {
    return "";
  }
}

function writeCachedAgentCrmVer(nodeKey: string, ver: string) {
  if (!nodeKey || typeof window === "undefined") return;
  try {
    const raw = window.localStorage.getItem(LOCAL_INSTALLED_CRM_VER_KEY);
    const map = raw ? JSON.parse(raw) : {};
    map[nodeKey] = ver;
    window.localStorage.setItem(LOCAL_INSTALLED_CRM_VER_KEY, JSON.stringify(map));
  } catch {
    // ignore storage errors
  }
}

function parseSemver(version: string): number[] {
  const cleaned = String(version || "").trim().replace(/^v/i, "");
  if (!cleaned) return [0];
  return cleaned.split(".").map((seg) => {
    const m = /^(\d+)/.exec(seg.trim());
    return m ? parseInt(m[1], 10) : 0;
  });
}

function isSemverOlder(installed: string, target: string): boolean {
  if (!String(installed || "").trim()) return true;
  const a = parseSemver(installed);
  const b = parseSemver(target);
  const len = Math.max(a.length, b.length);
  for (let i = 0; i < len; i += 1) {
    const av = a[i] ?? 0;
    const bv = b[i] ?? 0;
    if (av !== bv) return av < bv;
  }
  return false;
}

function buildWorkbuddyExportPrompt(opts: {
  saveDir: string;
  timeMode: "recent_days" | "since_date";
  lookbackDays: number;
  sinceDate: string;
  tags: string[];
  bootstrapUrl?: string;
  clientOs?: "windows" | "macos";
}): string {
  const outDir = opts.saveDir.trim() || "~/wx_archive";
  const cleanTags = opts.tags.map((s) => s.trim()).filter(Boolean);
  const todayStr = daysAgoDate(0);
  const clampedSince = opts.sinceDate && opts.sinceDate > todayStr ? todayStr : opts.sinceDate;
  const timeDesc =
    opts.timeMode === "since_date" && clampedSince
      ? `从 ${clampedSince} 00:00 起至今`
      : opts.lookbackDays === 1
        ? "最近 1 天（昨天至今天）"
        : `最近 ${opts.lookbackDays} 天`;
  const sinceArg =
    opts.timeMode === "since_date" && clampedSince
      ? `--since ${clampedSince}`
      : `--since <今天往前推${opts.lookbackDays}天的YYYY-MM-DD日期>`;

  const scopeDesc =
    cleanTags.length > 0
      ? `微信通讯录「标签 + 备注」中模糊匹配包含关键字「${cleanTags.join("、")}」的个人联系人`
      : "微信通讯录中打有客户标签或填写了客户备注的个人联系人";
  const tagQueryArg = cleanTags.length > 0 ? `--tags "${cleanTags.join(",")}"` : "--all-tagged";

  const bUrl = (opts.bootstrapUrl || "").trim();
  const autoBootstrapCmd = bUrl
    ? opts.clientOs === "windows"
      ? `curl.exe -fsSL "${bUrl}" -o "%USERPROFILE%\\.workbuddy\\crm_bootstrap.py" && python "%USERPROFILE%\\.workbuddy\\crm_bootstrap.py"`
      : `curl -fsSL "${bUrl}" -o ~/.workbuddy/crm_bootstrap.py && python3 ~/.workbuddy/crm_bootstrap.py`
    : "";
  const precheckLine = autoBootstrapCmd
    ? `0. 【缺失或旧版技能自动安装/升级】先检查本机 ~/.workbuddy/skills/wechat-4x-decrypt/scripts/prepare_files.py 是否存在且包含 \`SKILL_VERSION = "${DECRYPT_SKILL_VERSION}"\`：若不存在或版本较旧，请先调用 MCP 工具 crm_install_wechat_decrypt_skill（传 force=true），或直接执行一次 \`${autoBootstrapCmd}\` 自动下载安装/升级至 v${DECRYPT_SKILL_VERSION} 并补齐依赖后再继续；若已是 v${DECRYPT_SKILL_VERSION} 则直接跳过本步。\n`
    : `0. 【缺失或旧版技能自动安装/升级】若本机尚未安装最新版 wechat-4x-decrypt v${DECRYPT_SKILL_VERSION}（含按标签+备注模糊匹配 scripts/query_contacts_by_tag.py 与十类文件自动归档 scripts/prepare_files.py），请先调用 MCP 工具 crm_install_wechat_decrypt_skill（force=true）自动拉取并升级该技能后再继续。\n`;

  return (
    `请使用 wechat-4x-decrypt 技能（v${DECRYPT_SKILL_VERSION}），在微信保持登录的状态下，从「微信通讯录标签 + 备注」中模糊匹配并导出 ${timeDesc} 内 ${scopeDesc} 的微信聊天记录、图片与分类往来文件：\n` +
    precheckLine +
    `1. 【每次重新解密，获取当日最新消息】每次执行都必须重新「提取密钥 + 解密」生成最新的 decrypted 快照，不要复用上一次的 decrypted 目录（旧快照里没有之后的新消息，包括当天消息）；若 export_chat.py 提示「[WARN] 解密快照生成于…」须先重新解密再导出；\n` +
    `2. 【从微信通讯录『标签 + 备注』模糊匹配筛选个人客户，严禁按聊天关键词或导出群聊】解密数据库后，必须运行 \`python scripts/query_contacts_by_tag.py --decrypted-dir decrypted ${tagQueryArg} --json\` 从 contact.db（contact_label 标签 + contact.remark 备注）模糊匹配包含上述任一关键字的个人联系人 wxid、标签与备注（同时自动检测完全重名联系人并返回 \`export_folder_name\`）；严禁使用 query_messages.py --keywords 搜索聊天正文关键词，严禁导出任何微信群聊（*@chatroom）；若无命中个人联系人则直接结束汇报；\n` +
    `3. 【三大媒体完整处理：语音转写 + 图片解密 + 其他往来文件十类分类提取】对每位命中的个人联系人（不得传 --flat 或 --no-files），依次执行：\n` +
    `   - 语音转文字：若含语音消息，运行 \`prepare_voices.py\` 并调用 \`AudioTranscribe\` 按天转写回填；\n` +
    `   - 图片解密配对：运行 \`prepare_images.py --decrypted-dir decrypted --session <该联系人wxid> --out-dir "${outDir}/<export_folder_name>"\` 解密 .dat(V2) 图片到 \`"${outDir}/<export_folder_name>/images/"\`（供 CRM 自动 OCR 识别）；\n` +
    `   - 往来文件分类下载整理：运行 \`prepare_files.py --decrypted-dir decrypted --session <该联系人wxid> ${sinceArg} --out-dir "${outDir}/<export_folder_name>"\`，自动提取微信已缓存的 PDF/Word/Excel/PPT/ZIP/音视频/分享链接，并按十类归类存至 \`"${outDir}/<export_folder_name>/files/<分类目录>/"\` 及生成 \`文件分类归档清单.md\`；\n` +
    `4. 每位命中的个人客户单独存放在目录 "${outDir}" 下的子文件夹中（调用 export_chat.py 时传 \`--decrypted-dir decrypted --session <该联系人wxid> ${sinceArg} --out-dir "${outDir}/<export_folder_name>" --name "<客户显示名>" --tags "<该客户微信标签>" --remark "<该客户微信备注>"\`）；\n` +
    `5. 【增量保存，不覆盖历史】export_chat.py / prepare_files.py 默认把本次导出的新消息与该客户目录里以前导出的聊天记录和往来文件去重合并（只追加新增内容），严禁删除或清空客户目录、严禁传 --overwrite；\n` +
    `6. 导出完成后简要汇报本次按微信「标签 + 备注」模糊匹配命中的个人客户名称、重名联系人提示（如有）、微信标签与备注、消息条数及各类文件归档数量。`
  );
}

export default function CrmWechatSync(c: Ctx & { onOpenDeploy?: () => void }) {
  const [cfg, setCfg] = useState<Row | null>(null);
  const [runs, setRuns] = useState<Row[]>([]);
  const [newToken, setNewToken] = useState<string>("");
  const [busy, setBusy] = useState(false);
  const [syncingDaily, setSyncingDaily] = useState(false);
  const [installingSkill, setInstallingSkill] = useState(false);
  const [pickingDir, setPickingDir] = useState(false);
  const [copiedPrompt, setCopiedPrompt] = useState(false);

  // Local OS & bridge detection
  const [clientOs, setClientOs] = useState<"windows" | "macos">(() => detectClientOs());
  const [agentProbe, setAgentProbe] = useState<LocalAgentHealthProbe | null>(null);
  const [wbStatus, setWbStatus] = useState<Row | null>(null);
  const [bridgeSource, setBridgeSource] = useState<"agent" | "local_host" | "none">("none");
  const [installedCrmVerOverride, setInstalledCrmVerOverride] = useState<string>("");
  const [bootstrapUrl, setBootstrapUrl] = useState<string>("");
  const [remoteMcpUrl, setRemoteMcpUrl] = useState<string>("");

  // Step 2: Simple export condition builder for WorkBuddy scheduled task (strictly WeChat Contact Tag based)
  const todayDate = daysAgoDate(0);
  const [saveDir, setSaveDir] = useState("");
  const [timeMode, setTimeMode] = useState<"recent_days" | "since_date">("recent_days");
  const [lookbackDays, setLookbackDays] = useState<number>(1);
  const [sinceDate, setSinceDate] = useState<string>(() => daysAgoDate(7));
  const [selectedTags, setSelectedTags] = useState<string[]>(["抖音", "保险咨询"]);
  const [customTags, setCustomTags] = useState<string[]>([]);
  const [customTagInput, setCustomTagInput] = useState("");
  const [deleteCustomTagTarget, setDeleteCustomTagTarget] = useState<string | null>(null);
  const [deletingCustomTag, setDeletingCustomTag] = useState<boolean>(false);
  const [autoPushAfterExport, setAutoPushAfterExport] = useState<boolean>(false);
  const [savingExportRule, setSavingExportRule] = useState<boolean>(false);
  const [exportRuleSavedAt, setExportRuleSavedAt] = useState<string>("");
  const sinceDateInputRef = useRef<HTMLInputElement>(null);

  async function persistExportRules(patch: Row, toastMsg?: string) {
    setSavingExportRule(true);
    try {
      const next = await put("/crm/wechat-sync/config", patch);
      if (next) setCfg(next);
      setExportRuleSavedAt(
        new Date().toLocaleTimeString("zh-CN", { hour12: false, hour: "2-digit", minute: "2-digit", second: "2-digit" }),
      );
      if (toastMsg) c.notify(toastMsg);
    } catch (e) {
      if (toastMsg) c.notify(getError(e));
    } finally {
      setSavingExportRule(false);
    }
  }

  function handleSinceDateChange(nextVal: string) {
    const clean = String(nextVal || "").trim();
    if (!clean) {
      setSinceDate(todayDate);
      void persistExportRules({ export_time_mode: "since_date", export_since_date: todayDate });
      return;
    }
    if (clean > todayDate) {
      setSinceDate(todayDate);
      c.notify(`起始日期不能晚于当天 0 点（已自动调整为 ${todayDate}）`);
      void persistExportRules({ export_time_mode: "since_date", export_since_date: todayDate });
      return;
    }
    setSinceDate(clean);
    void persistExportRules({ export_time_mode: "since_date", export_since_date: clean });
  }

  // Step 3: Real-time folder sync & AI thought/intent + daily import results
  const [dailySyncResult, setDailySyncResult] = useState<Row | null>(null);
  const [syncProgress, setSyncProgress] = useState<WechatDailySyncProgress | null>(null);
  const [forceResync, setForceResync] = useState(false);
  const [autoImportTime, setAutoImportTime] = useState("09:30");
  const [savingAutoImport, setSavingAutoImport] = useState(false);

  async function saveAutoImport(patch: Row) {
    setSavingAutoImport(true);
    try {
      const body: Row = { ...patch };
      if (saveDir.trim()) body.local_export_dir = saveDir.trim();
      if (patch.auto_import_enabled && !cfg?.auto_import_time) body.auto_import_time = autoImportTime || "09:30";
      const next = await put("/crm/wechat-sync/config", body);
      setCfg(next);
      if (next?.auto_import_time) setAutoImportTime(String(next.auto_import_time));
      c.notify(
        next?.auto_import_enabled
          ? `已开启每日 ${next.auto_import_time || autoImportTime} 自动导入（仅打标签客户）`
          : "已关闭每日自动导入",
      );
    } catch (e) {
      c.notify(getError(e));
    } finally {
      setSavingAutoImport(false);
    }
  }

  async function handleAutoImportRunNow() {
    setSavingAutoImport(true);
    try {
      if (saveDir.trim() && saveDir.trim() !== cfg?.local_export_dir) {
        await put("/crm/wechat-sync/config", { local_export_dir: saveDir.trim() }).catch(() => {});
      }
      const res = await post("/crm/wechat-sync/auto-import/run-now", {});
      c.notify(res?.message || (res?.started ? "已开始执行自动导入" : "未能启动自动导入"));
      if (res?.started) {
        window.setTimeout(() => {
          api<Row>("/crm/wechat-sync/config").then(setCfg).catch(() => {});
        }, 4000);
        window.setTimeout(() => {
          api<Row>("/crm/wechat-sync/config").then(setCfg).catch(() => {});
        }, 20000);
      }
    } catch (e) {
      c.notify(getError(e));
    } finally {
      setSavingAutoImport(false);
    }
  }

  // Advanced / fallback tools
  const [filterMode, setFilterMode] = useState("ai_business");
  const [whitelistText, setWhitelistText] = useState("");
  const [autoApprove, setAutoApprove] = useState(true);
  const [includeGroups, setIncludeGroups] = useState(true);
  const [skillPrompt, setSkillPrompt] = useState("");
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

    // On loopback (local deployment), prefer local-host bridge first so we read the exact latest
    // Skill v2.0 status and install directly without older desktop agent's 256KB body cap.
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
        // fall through to desktop agent
      }
    }

    if (probe?.reachable && probe.paired && probe.supports_workbuddy_bridge) {
      try {
        const st = await callLocalAgent<Row>("/local/workbuddy/status", {});
        setWbStatus(st);
        setBridgeSource("agent");
        const nodeKey = String(st.node_id || probe.node_id || st.hostname || "");
        const cachedVer = readCachedAgentCrmVer(nodeKey);
        if (cachedVer) setInstalledCrmVerOverride(cachedVer);
        if (String(st.os_platform || "").startsWith("win")) setClientOs("windows");
        else if (st.os_platform === "darwin") setClientOs("macos");
        if (st.saved_archive_dir) setSaveDir((cur) => cur || st.saved_archive_dir);
        else if (st.default_suggested_dir) setSaveDir((cur) => cur || st.default_suggested_dir);
        return;
      } catch {
        // fall through
      }
    }

    setBridgeSource("none");
  }

  function loadAll() {
    Promise.all([
      api<Row>("/crm/wechat-sync/config"),
      api<Row[]>("/crm/wechat-sync/runs"),
      post("/crm/wechat-sync/skill-bundle", {}).catch(() => null),
    ])
      .then(([configData, runList, bundleData]) => {
        setCfg(configData);
        if (configData.auto_import_time) setAutoImportTime(String(configData.auto_import_time));
        if (configData.local_export_dir) setSaveDir((cur) => cur || configData.local_export_dir);
        if (configData.export_time_mode === "recent_days" || configData.export_time_mode === "since_date") {
          setTimeMode(configData.export_time_mode);
        }
        if (Number(configData.export_lookback_days || 0) >= 1) {
          setLookbackDays(Number(configData.export_lookback_days));
        }
        if (configData.export_since_date) {
          setSinceDate(String(configData.export_since_date));
        }
        setAutoPushAfterExport(Boolean(configData.auto_push_after_export));
        setFilterMode(configData.filter_mode || "ai_business");
        const savedTags: string[] = Array.isArray(configData.whitelist_tags)
          ? configData.whitelist_tags.map((x: any) => String(x || "").trim()).filter(Boolean)
          : [];
        if (Array.isArray(configData.whitelist_tags)) {
          setSelectedTags(savedTags);
        }
        const savedCustomTags: string[] = Array.isArray(configData.custom_tags)
          ? Array.from(
              new Set(
                configData.custom_tags
                  .map((x: any) => String(x || "").trim())
                  .filter((x: string) => Boolean(x) && !QUICK_TAGS.includes(x)),
              ),
            )
          : savedTags.filter((x: string) => !QUICK_TAGS.includes(x) && !["保险", "咨询", "客户"].includes(x));
        setCustomTags(savedCustomTags);
        setWhitelistText(savedTags.join("，"));
        setAutoApprove(Boolean(configData.auto_approve ?? true));
        setIncludeGroups(Boolean(configData.include_groups ?? false));
        setSkillPrompt(configData.summary_skill_prompt || "");
        setRuns(Array.isArray(runList) ? runList : []);
        if (bundleData?.bootstrap_url) setBootstrapUrl(String(bundleData.bootstrap_url));
        if (bundleData?.remote_mcp_url) setRemoteMcpUrl(String(bundleData.remote_mcp_url));
      })
      .catch((e) => {
        setCfg((cur) => cur ?? {});
        c.notify(getError(e));
      });
  }

  useEffect(() => {
    loadAll();
    void detectBridgeAndStatus();
  }, [c.version]);

  const legacyFallbackPrompt = useMemo(
    () =>
      buildWorkbuddyExportPrompt({
        saveDir: saveDir || wbStatus?.default_suggested_dir || (clientOs === "windows" ? "D:\\wx_archive" : "~/wx_archive"),
        timeMode,
        lookbackDays,
        sinceDate,
        tags: selectedTags,
        bootstrapUrl,
        clientOs,
      }),
    [saveDir, wbStatus?.default_suggested_dir, clientOs, timeMode, lookbackDays, sinceDate, selectedTags, bootstrapUrl],
  );
  const schedulePrompt = SKILL_TRIGGER_PROMPT;

  const mcpInstallPrompt = useMemo(() => {
    const bUrl = bootstrapUrl.trim();
    const cmd =
      clientOs === "windows"
        ? `curl.exe -fsSL "${bUrl}" -o "%USERPROFILE%\\.workbuddy\\crm_bootstrap.py" && python "%USERPROFILE%\\.workbuddy\\crm_bootstrap.py"`
        : `curl -fsSL "${bUrl}" -o ~/.workbuddy/crm_bootstrap.py && python3 ~/.workbuddy/crm_bootstrap.py`;
    return (
      `请帮我在本机安装/升级 CRM 微信同步编排技能（crm-wechat-sync v${CRM_SKILL_VERSION} + wechat-4x-decrypt v${DECRYPT_SKILL_VERSION}）并接入 CRM 官方 MCP：\n` +
      `1. 若你已连接 crm-wechat-sync / crm-wechat-remote MCP，请直接调用工具 crm_install_wechat_decrypt_skill（force=true）自动拉取并安装两套技能；\n` +
      `2. 若尚未接入该 MCP，请直接执行一次命令：\`${cmd}\`（会自动将 crm-wechat-sync v${CRM_SKILL_VERSION} 与 wechat-4x-decrypt v${DECRYPT_SKILL_VERSION} 装入 ~/.workbuddy/skills/、补齐依赖并注册 ~/.workbuddy/mcp.json）；\n` +
      `3. 完成后告诉我安装目录与就绪状态即可。`
    );
  }, [bootstrapUrl, clientOs]);

  async function handleCopyMcpInstallPrompt() {
    const copiedInBrowser = await copyTextToClipboard(mcpInstallPrompt);
    const shortcut = clientOs === "windows" ? "Ctrl+V" : "Cmd+V";
    try {
      if (bridgeSource === "agent" && agentProbe?.supports_workbuddy_mcp) {
        const res = await callLocalAgent<Row>("/local/workbuddy/launch", {
          prompt: copiedInBrowser ? "" : mcpInstallPrompt,
        });
        const okCopy = copiedInBrowser || Boolean(res?.copied_to_clipboard);
        c.notify(
          okCopy
            ? `已复制自动安装指令到剪贴板并唤起 WorkBuddy，直接按 ${shortcut} 粘贴发送即可自动装好技能！`
            : "已唤起 WorkBuddy，但剪贴板写入受限，请手动复制指令发送给 WorkBuddy",
        );
        return;
      }
      if (isLoopbackPage()) {
        const res = await post("/crm/wechat-sync/local-host/launch-workbuddy", {
          prompt: copiedInBrowser ? "" : mcpInstallPrompt,
        });
        const okCopy = copiedInBrowser || Boolean(res?.copied_to_clipboard);
        c.notify(
          okCopy
            ? `已复制自动安装指令到剪贴板并唤起 WorkBuddy，直接按 ${shortcut} 粘贴发送即可自动装好技能！`
            : "已唤起 WorkBuddy，但剪贴板写入受限，请手动复制指令发送给 WorkBuddy",
        );
        return;
      }
      c.notify(
        copiedInBrowser
          ? "已复制一句话安装指令！直接发给 WorkBuddy，它会自动通过 MCP/自举脚本安装好 wechat-4x-decrypt 技能"
          : "浏览器限制自动复制，请手动全选指令复制发给 WorkBuddy",
      );
    } catch {
      c.notify(
        copiedInBrowser
          ? `已复制一句话安装指令到剪贴板，打开本机 WorkBuddy 按 ${shortcut} 粘贴即可自动完成安装`
          : "未能自动复制指令，请手动全选下方指令后复制",
      );
    }
  }

  async function handleOneClickInstallSkill() {
    setInstallingSkill(true);
    try {
      const targetDir = saveDir.trim() || wbStatus?.default_suggested_dir || "";
      if (bridgeSource === "local_host") {
        const res = await post("/crm/wechat-sync/local-host/install-skills", {
          archive_dir: targetDir,
          init_wx4_venv: false,
        });
        if (res?.status) setWbStatus(res.status);
        setInstalledCrmVerOverride(CRM_SKILL_VERSION);
        c.notify(`已将 crm-wechat-sync v${CRM_SKILL_VERSION} 编排技能与 wechat-4x-decrypt v${DECRYPT_SKILL_VERSION} 自动安装到本机 WorkBuddy！`);
        void detectBridgeAndStatus();
      } else if (bridgeSource === "agent") {
        const bundle = await post("/crm/wechat-sync/skill-bundle", { archive_dir: targetDir });
        const crmFiles: Record<string, string> = bundle.files || {};
        const decFiles: Record<string, string> = bundle.decrypt_files || {};
        const exportDefaults = {
          tags: selectedTags,
          time_mode: timeMode,
          lookback_days: lookbackDays,
          export_since_date: timeMode === "since_date" ? sinceDate : "",
          auto_push_after_export: autoPushAfterExport,
        };
        // Chunk requests strictly < 150 KB each so even older v3.4~v3.7.1 desktop Agents
        // (with a 256 KB HTTP body cap) install all files cleanly without JSON truncation!
        let lastRes: Row | null = null;
        const crmBatches = splitFileMapByJsonBytes(crmFiles, 135_000);
        for (const batch of crmBatches) {
          lastRes = await callLocalAgent<Row>("/local/workbuddy/install-skills", {
            server_url: bundle.server_url,
            sync_token: bundle.sync_token,
            archive_dir: bundle.archive_dir || targetDir,
            export_defaults: exportDefaults,
            files: batch,
            init_wx4_venv: false,
          });
        }
        const decBatches = splitFileMapByJsonBytes(decFiles, 135_000);
        const minimalCrm = crmFiles["SKILL.md"] ? { "SKILL.md": crmFiles["SKILL.md"] } : undefined;
        for (const decBatch of decBatches) {
          lastRes = await callLocalAgent<Row>("/local/workbuddy/install-skills", {
            server_url: bundle.server_url,
            sync_token: bundle.sync_token,
            archive_dir: bundle.archive_dir || targetDir,
            export_defaults: exportDefaults,
            ...(minimalCrm ? { files: minimalCrm } : {}),
            decrypt_files: decBatch,
            init_wx4_venv: false,
          });
        }
        const nodeKey = String(lastRes?.node_id || wbStatus?.node_id || agentProbe?.node_id || wbStatus?.hostname || "");
        writeCachedAgentCrmVer(nodeKey, CRM_SKILL_VERSION);
        setInstalledCrmVerOverride(CRM_SKILL_VERSION);
        if (lastRes?.status) setWbStatus(lastRes.status);
        c.notify(`已将 crm-wechat-sync v${CRM_SKILL_VERSION} 编排技能与 wechat-4x-decrypt v${DECRYPT_SKILL_VERSION} 自动安装到本机 WorkBuddy！`);
        void detectBridgeAndStatus();
      } else {
        const url = `/api/crm/wechat-sync/oneclick-installer?os_type=${clientOs}&archive_dir=${encodeURIComponent(targetDir)}`;
        window.location.href = url;
        c.notify(`已开始下载免解压一键安装器，双击运行一次即可自动装好 crm-wechat-sync v${CRM_SKILL_VERSION} 与 wechat-4x-decrypt！`);
      }
    } catch (e) {
      c.notify(getError(e));
    } finally {
      setInstallingSkill(false);
    }
  }

  async function handlePickDirectory() {
    setPickingDir(true);
    try {
      let res: Row;
      if (bridgeSource === "agent") {
        res = await callLocalAgent<Row>("/local/pick-directory", {
          prompt: "请选择或新建 WorkBuddy 微信聊天记录导出目录",
          initial_dir: saveDir,
        });
      } else if (bridgeSource === "local_host") {
        res = await post("/crm/wechat-sync/local-host/pick-directory", {
          prompt: "请选择或新建 WorkBuddy 微信聊天记录导出目录",
          initial_dir: saveDir,
        });
      } else {
        c.notify("当前未连接本机执行端，可直接在输入框填写目录路径，或先安装桌面执行端启用原生弹窗");
        c.onOpenDeploy?.();
        return;
      }
      if (!res.cancelled && res.path) {
        setSaveDir(res.path);
        await put("/crm/wechat-sync/config", { local_export_dir: res.path }).catch(() => {});
        c.notify(`已设定微信聊天导出目录：${res.path}`);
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
      c.notify("请先选择或输入保存目录");
      return;
    }
    try {
      if (bridgeSource === "agent") {
        await callLocalAgent("/local/open-dir", { path: dir });
      } else if (bridgeSource === "local_host") {
        await post("/crm/wechat-sync/local-host/open-dir", { path: dir });
      } else {
        c.notify("请先连接本机执行端以直接打开本地文件夹");
      }
    } catch (e) {
      c.notify(getError(e));
    }
  }

  function flashCopiedBadge() {
    setCopiedPrompt(true);
    window.setTimeout(() => setCopiedPrompt(false), 2500);
  }

  async function handleCopyPromptOnly() {
    const ok = await copyTextToClipboard(schedulePrompt);
    if (ok) {
      flashCopiedBadge();
      c.notify("已复制定时任务指令到剪贴板");
    } else {
      c.notify("当前页面无法自动写入剪贴板，请直接选中下方指令框复制");
    }
  }

  async function handleCopyAndOpenWorkbuddy() {
    // 1. Copy IMMEDIATELY inside the browser click gesture BEFORE any await or WorkBuddy stealing focus!
    const copiedInBrowser = await copyTextToClipboard(schedulePrompt);
    if (copiedInBrowser) {
      flashCopiedBadge();
    }
    const shortcut = clientOs === "windows" ? "Ctrl+V" : "Cmd+V";

    // 2. Save user preferences in background without blocking clipboard/launch
    void persistExportRules({
      local_export_dir: saveDir.trim() || undefined,
      whitelist_tags: selectedTags,
      export_time_mode: timeMode,
      export_lookback_days: lookbackDays,
      export_since_date: timeMode === "since_date" ? sinceDate : "",
      auto_push_after_export: autoPushAfterExport,
    });

    // 3. Bring WorkBuddy to foreground (only ask local bridge to write clipboard if browser copy failed!)
    try {
      if (bridgeSource === "agent" && agentProbe?.supports_workbuddy_mcp) {
        const res = await callLocalAgent<Row>("/local/workbuddy/launch", {
          prompt: copiedInBrowser ? "" : schedulePrompt,
        });
        const okCopy = copiedInBrowser || Boolean(res?.copied_to_clipboard);
        if (okCopy && !copiedInBrowser) flashCopiedBadge();
        c.notify(
          okCopy
            ? `已复制定时指令到剪贴板并打开 WorkBuddy，请直接按 ${shortcut} 粘贴到 WorkBuddy「定时任务」保存`
            : "已打开 WorkBuddy，但自动复制未生效，请点击「仅复制指令」或手动选中下方文案复制",
        );
        return;
      }
      if (isLoopbackPage()) {
        const res = await post("/crm/wechat-sync/local-host/launch-workbuddy", {
          prompt: copiedInBrowser ? "" : schedulePrompt,
        });
        const okCopy = copiedInBrowser || Boolean(res?.copied_to_clipboard);
        if (okCopy && !copiedInBrowser) flashCopiedBadge();
        c.notify(
          okCopy
            ? `已复制定时指令到剪贴板并打开 WorkBuddy，请直接按 ${shortcut} 粘贴到 WorkBuddy「定时任务」保存`
            : "已打开 WorkBuddy，但自动复制未生效，请点击「仅复制指令」或手动选中下方文案复制",
        );
        return;
      }
      c.notify(
        copiedInBrowser
          ? `已复制定时导出指令到剪贴板！请打开本机 WorkBuddy，按 ${shortcut} 粘贴到「定时任务」或对话框中即可`
          : "浏览器限制自动写入剪贴板，请直接全选下方指令框按快捷键复制",
      );
    } catch {
      c.notify(
        copiedInBrowser
          ? `已复制定时导出指令到剪贴板，请手动打开本机 WorkBuddy 按 ${shortcut} 粘贴到「定时任务」中`
          : "未能自动复制并打开 WorkBuddy，请直接全选下方指令框复制",
      );
    }
  }

  async function handleRealtimeFolderSync() {
    const targetDir = saveDir.trim() || wbStatus?.default_suggested_dir || "";
    if (!targetDir) {
      c.notify("请先在第 2 步指定微信记录保存目录");
      return;
    }
    setSyncingDaily(true);
    setSyncProgress({
      percent: 4,
      stage: "reading_folder",
      message: "正在扫描本地导出文件夹并读取客户聊天文件…",
    });
    try {
      const res = await syncLocalWechatFolderDaily(
        {
          dir_path: targetDir,
          since_date: timeMode === "since_date" ? sinceDate : daysAgoDate(Math.max(1, lookbackDays)),
          required_tags: selectedTags,
          include_groups: false,
          force: forceResync,
        },
        (p) => setSyncProgress(p),
      );
      setDailySyncResult(res);
      if (res?.sync_started_at) {
        setCfg((cur) => ({ ...(cur || {}), last_sync_local_at: res.sync_started_at }));
      }
      if ((res?.customers_synced || 0) > 0) {
        const dupWarns = Array.isArray(res?.duplicate_name_warnings) ? res.duplicate_name_warnings : [];
        const dupHint = dupWarns.length > 0 ? ` ⚠️ 重名提示：${dupWarns[0]}` : "";
        c.notify(
          `同步完成（${res.sync_started_at || ""}）：已增量分析 ${res.customers_synced} 位有新聊天的客户，并按天导入客户跟进（新增 ${res.days_created || 0} 天 / 追加更新 ${res.days_updated || 0} 天${Number(res.customers_unchanged || 0) > 0 ? ` / ${res.customers_unchanged} 位无新内容已跳过` : ""}）！${dupHint}`,
        );
        loadAll();
      } else {
        c.notify(res?.message || "该目录下暂未发现新的客户聊天记录，请先让 WorkBuddy 执行一次导出");
      }
    } catch (e) {
      setSyncProgress(null);
      c.notify(getError(e));
    } finally {
      setSyncingDaily(false);
    }
  }

  async function handleDailyFolderUpload(fileList: FileList | null) {
    if (!fileList || !fileList.length) return;
    setSyncingDaily(true);
    setSyncProgress({
      percent: 5,
      stage: "uploading",
      message: "正在上传所选聊天文件并解析日期分段…",
    });
    try {
      const fd = new FormData();
      for (const file of Array.from(fileList)) {
        const rel = (file as any).webkitRelativePath || file.name;
        fd.append("files", file, rel);
      }
      fd.append("include_groups", "false");
      fd.append("since_date", timeMode === "since_date" ? sinceDate : "");
      fd.append("force", String(forceResync));
      const res = await uploadWechatDailyFilesWithProgress(fd, (p) => setSyncProgress(p));
      setDailySyncResult(res);
      if ((res?.customers_synced || 0) > 0) {
        c.notify(
          `导入完成：已分析 ${res.customers_synced} 位客户的想法与意图，并按天导入客户跟进（新增 ${res.days_created || 0} 天 / 更新 ${res.days_updated || 0} 天）！`,
        );
        loadAll();
      }
    } catch (e) {
      setSyncProgress(null);
      c.notify(getError(e));
    } finally {
      setSyncingDaily(false);
      if (fileInputRef.current) fileInputRef.current.value = "";
      if (dirInputRef.current) dirInputRef.current.value = "";
    }
  }

  function toggleTag(tag: string) {
    const next = selectedTags.includes(tag) ? selectedTags.filter((x) => x !== tag) : [...selectedTags, tag];
    setSelectedTags(next);
    void persistExportRules({ whitelist_tags: next, custom_tags: customTags });
  }

  async function addCustomTag() {
    const t = customTagInput.trim();
    if (!t) return;
    setCustomTagInput("");
    if (QUICK_TAGS.includes(t)) {
      const nextSelected = selectedTags.includes(t) ? selectedTags : [...selectedTags, t];
      setSelectedTags(nextSelected);
      await persistExportRules(
        { whitelist_tags: nextSelected, custom_tags: customTags },
        `「${t}」为系统默认分组，已为你选中`,
      );
      return;
    }
    if (customTags.includes(t)) {
      const nextSelected = selectedTags.includes(t) ? selectedTags : [...selectedTags, t];
      setSelectedTags(nextSelected);
      await persistExportRules(
        { whitelist_tags: nextSelected, custom_tags: customTags },
        `自定义分组「${t}」已存在，已为你选中`,
      );
      return;
    }
    const nextCustom = [...customTags, t];
    const nextSelected = selectedTags.includes(t) ? selectedTags : [...selectedTags, t];
    setCustomTags(nextCustom);
    setSelectedTags(nextSelected);
    await persistExportRules(
      { custom_tags: nextCustom, whitelist_tags: nextSelected },
      `已添加并保存自定义分组「${t}」`,
    );
  }

  async function handleSaveCustomGroups() {
    const pending = customTagInput.trim();
    let nextCustom = [...customTags];
    let nextSelected = [...selectedTags];
    if (pending) {
      if (!QUICK_TAGS.includes(pending) && !nextCustom.includes(pending)) {
        nextCustom = [...nextCustom, pending];
      }
      if (!nextSelected.includes(pending)) {
        nextSelected = [...nextSelected, pending];
      }
      setCustomTags(nextCustom);
      setSelectedTags(nextSelected);
      setCustomTagInput("");
    }
    await persistExportRules(
      { custom_tags: nextCustom, whitelist_tags: nextSelected },
      `已保存分组配置（${nextCustom.length} 个自定义分组，当前选中 ${nextSelected.length} 个）`,
    );
  }

  async function confirmDeleteCustomTag() {
    if (!deleteCustomTagTarget || deletingCustomTag) return;
    const target = deleteCustomTagTarget;
    setDeletingCustomTag(true);
    try {
      const nextCustom = customTags.filter((x) => x !== target);
      const nextSelected = selectedTags.filter((x) => x !== target);
      setCustomTags(nextCustom);
      setSelectedTags(nextSelected);
      await persistExportRules(
        { custom_tags: nextCustom, whitelist_tags: nextSelected },
        `已永久删除自定义分组「${target}」`,
      );
      setDeleteCustomTagTarget(null);
    } finally {
      setDeletingCustomTag(false);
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
        "已保存高级 AI 加工配置",
      );
      if (updated) setCfg(updated);
    } finally {
      setBusy(false);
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
        `已分析「${pasteName.trim()}」的想法与意图，并按天导入客户档案与跟进！`,
      );
      if (res) {
        setLastResult(res);
        setDailySyncResult(res);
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
  const decryptInstalled = Boolean(wbStatus?.wechat_4x_decrypt_installed);
  const decryptVersion = String(wbStatus?.wechat_4x_decrypt_version || "");
  const reportedLatestVersion = String(wbStatus?.wechat_4x_decrypt_latest_version || "");
  const decryptTargetVersion =
    reportedLatestVersion && isSemverOlder(DECRYPT_SKILL_VERSION, reportedLatestVersion)
      ? reportedLatestVersion
      : DECRYPT_SKILL_VERSION;
  const decryptNeedsUpdate = Boolean(
    decryptInstalled &&
      (decryptVersion
        ? isSemverOlder(decryptVersion, decryptTargetVersion)
        : wbStatus?.wechat_4x_decrypt_needs_update),
  );
  const crmSkillInstalled = Boolean(wbStatus?.crm_skill_installed);
  const rawCrmSkillVersion = String(wbStatus?.crm_skill_version || "");
  const isLegacyAgentStatus = Boolean(
    wbStatus && wbStatus.crm_orchestrator_ready === undefined && wbStatus.crm_skill_latest_version === undefined,
  );
  const effectiveCrmVer =
    isLegacyAgentStatus && installedCrmVerOverride && !isSemverOlder(installedCrmVerOverride, CRM_SKILL_VERSION)
      ? installedCrmVerOverride
      : rawCrmSkillVersion;
  const crmOrchestratorReady = Boolean(
    wbStatus?.crm_orchestrator_ready ||
      (isLegacyAgentStatus && Boolean(effectiveCrmVer) && !isSemverOlder(effectiveCrmVer, CRM_SKILL_VERSION)),
  );
  const crmSkillVersion = effectiveCrmVer;
  const crmNeedsUpdate = Boolean(
    wbStatus && (!crmOrchestratorReady || (crmSkillVersion && isSemverOlder(crmSkillVersion, CRM_SKILL_VERSION))),
  );
  const anySkillNeedsUpdate = Boolean(decryptNeedsUpdate || crmNeedsUpdate);
  const bothSkillsReady = Boolean(decryptInstalled && !decryptNeedsUpdate && crmOrchestratorReady);
  const oneclickInstallerUrl = `/api/crm/wechat-sync/oneclick-installer?os_type=${clientOs}&archive_dir=${encodeURIComponent(saveDir.trim())}`;

  return (
    <>
      {/* STEP 1: One-Click Install crm-wechat-sync v2.0 + wechat-4x-decrypt Skill into WorkBuddy */}
      <Card
        title={`第 1 步：一键安装 / 升级 WorkBuddy 同步技能（crm-wechat-sync v${CRM_SKILL_VERSION}）`}
        subtitle={`将完整的 6 步微信导出与同步工作流封装为 WorkBuddy 技能（联动 wechat-4x-decrypt v${DECRYPT_SKILL_VERSION}），自动读取 CRM 最新标签/天数/目录，定时任务只需一句话即可触发`}
        action={
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <button onClick={() => void detectBridgeAndStatus()}>
              <RefreshCw size={14} /> 重新检测状态
            </button>
            {c.can("crm-customers") && (
              <button className="primary" onClick={() => c.go("crm-customers")}>
                <Brain size={14} /> 查看客户档案与按天跟进
              </button>
            )}
            {c.can("knowledge") && (
              <button onClick={() => c.go("knowledge", "customers")}>
                <BookOpen size={14} /> 7-客户档案知识库
              </button>
            )}
          </div>
        }
      >
        <div className="wb-readiness-grid">
          <div className="wb-status-tile">
            <span className="wb-status-label">
              <Monitor size={14} /> 当前本机系统
            </span>
            <strong>{wbStatus?.os_label || osDisplay}</strong>
            <small>{wbStatus?.workbuddy_installed ? "已检测到本地 WorkBuddy 客户端" : "支持 Windows / macOS 微信 4.x"}</small>
          </div>
          <div className="wb-status-tile">
            <span className="wb-status-label">
              <Sparkles size={14} /> WorkBuddy 编排技能
            </span>
            <strong style={{ color: bothSkillsReady ? "#0f766e" : anySkillNeedsUpdate ? "#b45309" : undefined }}>
              {bothSkillsReady
                ? `crm-wechat-sync v${crmSkillVersion || CRM_SKILL_VERSION} 已就绪`
                : crmSkillInstalled || decryptInstalled
                  ? `当前 v${crmSkillVersion || "1.x"}（可升级 v${CRM_SKILL_VERSION} 编排版）`
                  : "待一键安装到 WorkBuddy"}
            </strong>
            <small>
              内置 wechat-4x-decrypt v{decryptVersion || decryptTargetVersion} · 语音转写 / 图片解密 / 十类文件归档
            </small>
          </div>
          <div className="wb-status-tile">
            <span className="wb-status-label">
              <FolderOpen size={14} /> 约定共享文件夹
            </span>
            <strong>{saveDir ? "已指定导出目录" : "待选择目录"}</strong>
            <small style={{ wordBreak: "break-all" }}>{saveDir || wbStatus?.default_suggested_dir || "~/wx_archive"}</small>
          </div>
          <div className="wb-status-tile">
            <span className="wb-status-label">
              <Rocket size={14} /> 本机执行端助手
            </span>
            <strong>
              {bridgeSource === "agent"
                ? `在线 v${agentProbe?.agent_version || "3.6.1"}`
                : bridgeSource === "local_host"
                  ? "本机直连已就绪"
                  : "可选（支持直接选文件夹）"}
            </strong>
            <small>用于弹窗选目录与一键实时读取本地文件夹</small>
          </div>
        </div>

        <div className="wb-installer-bar">
          <div className="wb-installer-copy">
            <strong>Skill v2.0 极简协作原理（一次配置，终身免改定时指令）：</strong>
            <p>
              全部解密、标签+备注筛选、语音/图片/十类文件归档与增量合并逻辑均已封装进 <code>crm-wechat-sync</code> 技能；你在页面修改标签、天数或目录后自动同步至 CRM，<strong>WorkBuddy 定时任务只需保存一句话</strong>，无需再粘贴长命令或暴露密钥。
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
                ? "正在安装技能到 WorkBuddy…"
                : bothSkillsReady
                  ? `重新安装 / 更新 Skill (v${CRM_SKILL_VERSION})`
                  : anySkillNeedsUpdate
                    ? `立即一键升级到 Skill v${CRM_SKILL_VERSION}（编排技能版）`
                    : `一键安装同步 Skill 到 WorkBuddy (v${CRM_SKILL_VERSION})`}
            </button>
            <button
              type="button"
              onClick={() => void handleCopyMcpInstallPrompt()}
              disabled={!bootstrapUrl}
              data-testid="wb-mcp-bootstrap-btn"
            >
              <Copy size={14} /> 复制一句话让 WorkBuddy 通过 MCP 自动安装
            </button>
            <a className="crm-btn-link" href="/api/crm/wechat-sync/skill-package" download>
              <Download size={14} /> 下载 Skill 压缩包 (.zip)
            </a>
            <a className="crm-btn-link" href={oneclickInstallerUrl} download>
              <Download size={14} /> 免解压一键安装脚本（{clientOs === "windows" ? ".bat" : ".command"}）
            </a>
          </div>
        </div>

        {remoteMcpUrl && (
          <details style={{ marginTop: 10 }}>
            <summary className="crm-details-summary">
              客户未装任何本地组件？展开查看远程 Streamable HTTP MCP 接入地址（让 WorkBuddy 通过纯 MCP 协议拉取并安装技能）
            </summary>
            <div style={{ marginTop: 8, display: "grid", gap: 6 }}>
              <div className="crm-row-sub">
                在客户 WorkBuddy 的 <code>~/.workbuddy/mcp.json</code> 中添加以下远程 HTTP MCP 后，WorkBuddy 即可在无任何本地前置脚本的情况下直接调用{" "}
                <code>crm_install_wechat_decrypt_skill</code> 通过 MCP 协议传输并落盘安装 <code>wechat-4x-decrypt</code> 技能（第 2 步定时指令也已内置缺失技能首跑自动安装，跳过第 1 步也能自动补装）：
              </div>
              <pre className="crm-code-pre" style={{ margin: 0 }}>{`{
  "mcpServers": {
    "crm-wechat-remote": {
      "type": "streamableHttp",
      "url": "${remoteMcpUrl}"
    }
  }
}`}</pre>
            </div>
          </details>
        )}
      </Card>

      {/* STEP 2: Configure Live Sync Rules -> 1-Line WorkBuddy Skill Trigger */}
      <Card
        title="第 2 步：设定导出目录与匹配关键字 → 一句话保存到 WorkBuddy 定时任务"
        subtitle="所有配置实时同步至 CRM，crm-wechat-sync 技能每次执行时自动读取最新配置；后续修改标签、天数或目录无需再改动 WorkBuddy 定时任务"
      >
        <div className="wb-commander-grid">
          <div className="wb-cmd-block">
            <div className="wb-cmd-step-title">
              <span className="wb-step-num">1</span> 指定微信记录保存文件夹（WorkBuddy 导出到这里，CRM 从这里实时读取）
            </div>
            <div className="wb-dir-picker-row">
              <input
                value={saveDir}
                onChange={(e) => setSaveDir(e.target.value)}
                onBlur={() => {
                  const trimmed = saveDir.trim();
                  if (trimmed && trimmed !== (cfg?.local_export_dir || "")) {
                    void persistExportRules({ local_export_dir: trimmed }, "已同步最新导出目录至 CRM");
                  }
                }}
                placeholder={clientOs === "windows" ? "例如 D:\\wx_archive" : "例如 /Users/你的用户名/wx_archive"}
              />
              <button
                type="button"
                className="primary"
                onClick={() => void handlePickDirectory()}
                disabled={pickingDir}
                data-testid="wb-pick-dir-btn"
              >
                <FolderPlus size={15} /> {pickingDir ? "正在打开弹窗…" : "弹窗选择 / 新建目录"}
              </button>
              <button type="button" onClick={() => void handleOpenSaveDir()} disabled={!saveDir.trim()}>
                <ExternalLink size={14} /> 打开文件夹
              </button>
            </div>
          </div>

          <div className="wb-cmd-block">
            <div className="wb-cmd-step-title">
              <span className="wb-step-num">2</span> 指定每次导出的时间范围与匹配关键字（从微信通讯录「标签 + 备注」模糊匹配个人客户）
            </div>
            <div className="wb-date-row" style={{ marginBottom: 10 }}>
              <div className="wb-date-quick">
                {[
                  { label: "每天导最近 1 天（定时推荐）", days: 1 },
                  { label: "最近 3 天", days: 3 },
                  { label: "最近 7 天", days: 7 },
                  { label: "最近 30 天", days: 30 },
                ].map((opt) => (
                  <button
                    type="button"
                    key={opt.days}
                    className={timeMode === "recent_days" && lookbackDays === opt.days ? "primary" : ""}
                    onClick={() => {
                      setTimeMode("recent_days");
                      setLookbackDays(opt.days);
                      void persistExportRules({
                        export_time_mode: "recent_days",
                        export_lookback_days: opt.days,
                      });
                    }}
                  >
                    <Clock size={13} /> {opt.label}
                  </button>
                ))}
                <button
                  type="button"
                  className={timeMode === "since_date" ? "primary" : ""}
                  data-testid="wb-since-date-btn"
                  onClick={() => {
                    const nextSince = !sinceDate || sinceDate > todayDate ? todayDate : sinceDate;
                    flushSync(() => {
                      setTimeMode("since_date");
                      setSinceDate(nextSince);
                    });
                    const inp = sinceDateInputRef.current;
                    if (inp) {
                      inp.focus();
                      try {
                        const picker = inp as HTMLInputElement & { showPicker?: () => void };
                        if (typeof picker.showPicker === "function") {
                          picker.showPicker();
                        }
                      } catch {
                        // Browser may disallow programmatic showPicker in restricted contexts
                      }
                    }
                    void persistExportRules({
                      export_time_mode: "since_date",
                      export_since_date: nextSince,
                    });
                  }}
                >
                  <Calendar size={13} /> 指定起始日期
                </button>
                {timeMode === "since_date" && (
                  <label
                    className="wb-date-picker"
                    title={`起始日期不能晚于当天 0 点（最晚可选 ${todayDate}）`}
                    data-testid="wb-since-date-picker"
                  >
                    <span>从：</span>
                    <input
                      ref={sinceDateInputRef}
                      type="date"
                      max={todayDate}
                      value={sinceDate > todayDate ? todayDate : sinceDate}
                      onChange={(e) => handleSinceDateChange(e.target.value)}
                    />
                  </label>
                )}
              </div>
            </div>

            <div className="wb-tag-selector">
              <div className="crm-row-sub">
                点选或输入<strong>标签 / 备注关键字</strong>（可多选；只要客户的<strong>微信通讯录标签或通讯录备注中模糊包含所选关键字</strong>即命中，如选「抖音」自动命中标签「抖音客户」或备注「张女士-抖音重疾」；严禁搜聊天正文或导出群聊；留空则匹配所有打有微信标签或填写了备注的个人客户）：
              </div>
              <div className="wb-tag-pills">
                {Array.from(new Set([...QUICK_TAGS, ...customTags])).map((tag) => {
                  const active = selectedTags.includes(tag);
                  const isCustom = !QUICK_TAGS.includes(tag);
                  if (!isCustom) {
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
                  }
                  return (
                    <span className="wb-tag-pill-wrap is-custom" key={tag}>
                      <button
                        type="button"
                        className={"wb-tag-pill is-custom " + (active ? "active" : "")}
                        onClick={() => toggleTag(tag)}
                        title={active ? `点击取消选中「${tag}」（不会删除该分组）` : `点击选中自定义分组「${tag}」`}
                        data-testid={`wb-custom-tag-${tag}`}
                      >
                        <Tag size={12} /> {tag}
                      </button>
                      <button
                        type="button"
                        className="wb-tag-remove-btn"
                        aria-label={`删除自定义分组 ${tag}`}
                        title={`删除自定义分组「${tag}」`}
                        data-testid={`wb-delete-custom-tag-${tag}`}
                        onClick={(e) => {
                          e.stopPropagation();
                          setDeleteCustomTagTarget(tag);
                        }}
                      >
                        <X size={10} strokeWidth={2.6} />
                      </button>
                    </span>
                  );
                })}
              </div>
              <div className="wb-inline-add" style={{ marginTop: 6, maxWidth: 580, flexWrap: "wrap" }}>
                <input
                  placeholder="输入自定义分组 / 微信标签关键字（如：系统测试组、重疾客户），回车添加并保存…"
                  value={customTagInput}
                  onChange={(e) => setCustomTagInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      void addCustomTag();
                    }
                  }}
                />
                <button
                  type="button"
                  onClick={() => void addCustomTag()}
                  disabled={savingExportRule || !customTagInput.trim()}
                  data-testid="wb-add-custom-tag-btn"
                >
                  添加分组
                </button>
                <button
                  type="button"
                  className="primary"
                  onClick={() => void handleSaveCustomGroups()}
                  disabled={savingExportRule}
                  data-testid="wb-save-custom-tags-btn"
                >
                  <Save size={13} /> {savingExportRule ? "保存中…" : "保存分组"}
                </button>
              </div>
              <label className="crm-checkbox-label" style={{ marginTop: 10 }}>
                <input
                  type="checkbox"
                  checked={autoPushAfterExport}
                  onChange={(e) => {
                    const nextVal = e.target.checked;
                    setAutoPushAfterExport(nextVal);
                    void persistExportRules(
                      { auto_push_after_export: nextVal },
                      nextVal
                        ? "已开启：WorkBuddy 导出完成后自动推送至 CRM 客户档案"
                        : "已关闭导出后自动推送（改为第 3 步手动或定时读取）",
                    );
                  }}
                  data-testid="wb-auto-push-toggle"
                />
                <span>
                  <strong>导出完成后自动增量推送至 CRM 客户档案</strong>（开启后 WorkBuddy 导完聊天、图片与文件即直接导入客户档案与知识库，无需再手动点第 3 步按钮）
                </span>
              </label>
            </div>
          </div>

          <div className="wb-cmd-block" style={{ background: "#f0fdfa", borderColor: "#99f6e4" }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
              <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                <strong style={{ fontSize: 13.5, color: "#0f766e" }}>
                  WorkBuddy 定时任务极简指令（复制这一句话保存到 WorkBuddy「定时任务」即可，终身免改）：
                </strong>
                <span
                  style={{
                    fontSize: 11.5,
                    fontWeight: 600,
                    padding: "2px 8px",
                    borderRadius: 999,
                    background: "#ccfbf1",
                    color: "#0f766e",
                  }}
                >
                  {savingExportRule
                    ? "正在同步规则到 CRM…"
                    : exportRuleSavedAt
                      ? `已实时同步规则 (${exportRuleSavedAt})`
                      : "Skill v2.0 自动读取最新规则"}
                </span>
              </div>
              <div style={{ display: "flex", gap: 8 }}>
                <button
                  type="button"
                  onClick={() => void handleCopyPromptOnly()}
                  data-testid="wb-copy-prompt-only-btn"
                >
                  {copiedPrompt ? <CheckCircle2 size={13} /> : <Copy size={13} />}{" "}
                  {copiedPrompt ? "已复制指令" : "仅复制指令"}
                </button>
                <button
                  type="button"
                  className="primary"
                  onClick={() => void handleCopyAndOpenWorkbuddy()}
                  data-testid="wb-copy-and-open-btn"
                >
                  <ExternalLink size={13} /> {copiedPrompt ? "已复制并打开 WorkBuddy" : "复制指令并打开 WorkBuddy"}
                </button>
              </div>
            </div>
            <pre
              className="crm-code-pre"
              data-testid="wb-skill-trigger-prompt"
              style={{ margin: 0, whiteSpace: "pre-wrap", fontSize: 13.5, lineHeight: 1.7, color: "#0f172a", background: "#ffffff" }}
            >
              {schedulePrompt}
            </pre>
            <div className="crm-row-sub" style={{ margin: 0, fontSize: 12, color: "#0f766e" }}>
              当前生效配置（执行时自动从 CRM 拉取，不含明文密钥）：保存目录{" "}
              <code>{saveDir || wbStatus?.default_suggested_dir || "~/wx_archive"}</code> · 时间范围{" "}
              <strong>
                {timeMode === "since_date" ? `从 ${sinceDate} 起` : `最近 ${lookbackDays} 天`}
              </strong>{" "}
              · 标签/备注关键字{" "}
              <strong>{selectedTags.length > 0 ? selectedTags.join("、") : "全部已打标签/备注客户"}</strong> · 导出后自动推送 CRM{" "}
              <strong>{autoPushAfterExport ? "已开启" : "未开启"}</strong>
            </div>
            <details style={{ marginTop: 4 }}>
              <summary className="crm-details-summary" style={{ fontSize: 12 }}>
                尚未安装 v{CRM_SKILL_VERSION} 编排 Skill？展开查看完整兼容指令（备用）
              </summary>
              <div style={{ marginTop: 8, display: "grid", gap: 6 }}>
                <div style={{ display: "flex", justifyContent: "flex-end" }}>
                  <button
                    type="button"
                    onClick={async () => {
                      const ok = await copyTextToClipboard(legacyFallbackPrompt);
                      c.notify(ok ? "已复制完整兼容指令" : "复制受限，请手动选中复制");
                    }}
                  >
                    <Copy size={12} /> 复制兼容完整指令
                  </button>
                </div>
                <pre className="crm-code-pre" style={{ margin: 0, whiteSpace: "pre-wrap", fontSize: 11.5 }}>
                  {legacyFallbackPrompt}
                </pre>
              </div>
            </details>
          </div>
        </div>
      </Card>

      {/* STEP 3: One-Click Real-time Read Folder -> Mindset & Intent Analysis -> Per-Day Followup Import */}
      <Card
        title="第 3 步：一键实时读取文件夹 → AI 分析客户想法与意图 → 按天导入客户跟进"
        subtitle="随时点击按钮读取上方文件夹中的客户聊天目录，自动剖析客户想法思路与真实意图，并将聊天记录按天（YYYY-MM-DD）导入「客户档案与跟进」"
      >
        <input
          ref={dirInputRef}
          type="file"
          multiple
          {...({ webkitdirectory: "", directory: "" } as any)}
          style={{ display: "none" }}
          onChange={(e) => void handleDailyFolderUpload(e.target.files)}
        />
        <input
          ref={fileInputRef}
          type="file"
          multiple
          accept=".zip,.md,.txt,.csv,.json"
          style={{ display: "none" }}
          onChange={(e) => void handleDailyFolderUpload(e.target.files)}
        />

        <div className="wb-cmd-footer" style={{ marginTop: 0 }}>
          <div style={{ display: "grid", gap: 4 }}>
            <div className="wb-cmd-summary">
              读取目录：<code>{saveDir || wbStatus?.default_suggested_dir || "请先在上方选择目录"}</code>
            </div>
            <div className="crm-row-sub" style={{ margin: 0, fontSize: 12 }} data-testid="wb-last-sync-at">
              读取范围：
              {timeMode === "since_date"
                ? `从 ${sinceDate} 起`
                : `最近 ${lookbackDays} 天（从 ${daysAgoDate(Math.max(1, lookbackDays))} 起）`}
              ；增量导入：每位客户只导入上次同步之后的新聊天，无新内容自动跳过
              {cfg?.last_sync_local_at ? `；上次同步：${cfg.last_sync_local_at}` : ""}
            </div>
            <label className="crm-checkbox-label">
              <input type="checkbox" checked={forceResync} onChange={(e) => setForceResync(e.target.checked)} />
              <span>强制重新分析并合并刷新所选范围内的跟进记录（默认只增量导入上次同步之后的新聊天，以前的记录不会被覆盖）</span>
            </label>
          </div>

          <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
            <button
              type="button"
              className="primary crm-primary-btn wb-run-btn"
              onClick={() => void handleRealtimeFolderSync()}
              disabled={syncingDaily}
              data-testid="wb-run-command-btn"
            >
              <Brain size={16} />{" "}
              {syncingDaily
                ? `正在读取聊天记录并分析客户想法与意图… ${Math.round(syncProgress?.percent ?? 4)}%`
                : "实时获取聊天记录 · 分析客户想法意图并按天导入跟进"}
            </button>
            <button type="button" onClick={() => dirInputRef.current?.click()} disabled={syncingDaily}>
              <FolderSearch size={14} /> 手动选择客户文件夹导入
            </button>
            <button type="button" onClick={() => fileInputRef.current?.click()} disabled={syncingDaily}>
              <Upload size={14} /> 上传导出文件 / ZIP
            </button>
          </div>
        </div>

        <WechatSyncProgressBar progress={syncProgress} />

        {/* Scheduled daily auto-import */}
        <div
          data-testid="crm-auto-import-panel"
          style={{
            marginTop: 14,
            padding: "12px 14px",
            borderRadius: 10,
            border: "1px solid #bae6fd",
            background: "#f0f9ff",
            display: "grid",
            gap: 8,
          }}
        >
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, flexWrap: "wrap" }}>
            <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
              <Clock size={15} style={{ color: "#0369a1" }} />
              <strong style={{ fontSize: 13.5, color: "#0c4a6e" }}>每日定时自动导入</strong>
              <label className="crm-checkbox-label" style={{ margin: 0 }}>
                <input
                  type="checkbox"
                  checked={Boolean(cfg?.auto_import_enabled)}
                  disabled={savingAutoImport}
                  onChange={(e) => void saveAutoImport({ auto_import_enabled: e.target.checked })}
                  data-testid="crm-auto-import-toggle"
                />
                <span>{cfg?.auto_import_enabled ? "已开启" : "未开启"}</span>
              </label>
              <label style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 12.5, color: "#334155" }}>
                每天
                <input
                  type="time"
                  value={autoImportTime}
                  disabled={savingAutoImport}
                  onChange={(e) => setAutoImportTime(e.target.value)}
                  onBlur={() => {
                    if (autoImportTime && autoImportTime !== (cfg?.auto_import_time || "09:30")) {
                      void saveAutoImport({ auto_import_time: autoImportTime });
                    }
                  }}
                  style={{ width: 110 }}
                />
                执行
              </label>
            </div>
            <button
              type="button"
              onClick={() => void handleAutoImportRunNow()}
              disabled={savingAutoImport || !saveDir.trim()}
              title="按自动导入规则立即执行一次（仅打标签客户、增量）"
            >
              <RefreshCw size={13} /> 立即执行一次
            </button>
          </div>
          <div className="crm-row-sub" style={{ margin: 0, lineHeight: 1.6 }}>
            到点自动读取上方保存目录，<strong>只导入打了微信标签的个人客户</strong>（自动忽略群聊），且只处理有新增聊天或文件的客户。建议设在 WorkBuddy
            导出任务之后约 30 分钟（如导出 09:00 → 导入 09:30）。本地部署由服务端直接执行；线上版由本机执行端（Agent v3.6.3+）读取目录后推送。
          </div>
          {cfg?.last_auto_import_at && (
            <div style={{ fontSize: 12.5, color: "#0f172a", display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
              <span className="crm-row-sub" style={{ margin: 0 }}>上次自动导入：{fmt(cfg.last_auto_import_at)}</span>
              <span
                className={
                  "crm-chip " +
                  (cfg.last_auto_import_status === "succeeded" || cfg.last_auto_import_status === "no_changes"
                    ? "good"
                    : cfg.last_auto_import_status === "running"
                      ? "teal"
                      : "warn")
                }
              >
                {AUTO_IMPORT_STATUS_LABEL[String(cfg.last_auto_import_status || "")] || cfg.last_auto_import_status || "—"}
              </span>
              {cfg.last_auto_import_summary && <span>{cfg.last_auto_import_summary}</span>}
            </div>
          )}
        </div>

        {dailySyncResult && (
          <div style={{ marginTop: 16, display: "grid", gap: 12 }}>
            <div className="crm-sync-result-banner" style={{ margin: 0 }}>
              <div>
                <strong>
                  <CheckCircle2 size={15} style={{ verticalAlign: "-2px", marginRight: 6, color: "#0f766e" }} />
                  本次实时同步与意图分析结果：
                </strong>
                同步客户 <strong>{dailySyncResult.customers_synced ?? 0}</strong> 位（新建档案{" "}
                <strong>{dailySyncResult.customers_created ?? 0}</strong> 位） · 按天新增跟进{" "}
                <strong>{dailySyncResult.days_created ?? 0}</strong> 天 · 当日增量更新{" "}
                <strong>{dailySyncResult.days_updated ?? 0}</strong> 天 · 未变化跳过{" "}
                <strong>{dailySyncResult.days_unchanged ?? 0}</strong> 天 · 分类归档往来文件/图片至知识库{" "}
                <strong>{dailySyncResult.kb_docs_written ?? 0}</strong> 份
                {dailySyncResult.file_categories && Object.keys(dailySyncResult.file_categories).length > 0 && (
                  <div className="crm-sync-detail-chips" style={{ marginTop: 6 }}>
                    {Object.entries(dailySyncResult.file_categories as Record<string, number>).map(([catLbl, cnt]) => (
                      <span key={catLbl} className="crm-chip teal">
                        {catLbl} {cnt}
                      </span>
                    ))}
                  </div>
                )}
                {dailySyncResult.message && <div className="crm-row-sub" style={{ marginTop: 4 }}>{dailySyncResult.message}</div>}
              </div>
            </div>

            {Array.isArray(dailySyncResult.customers) && dailySyncResult.customers.length > 0 && (
              <div style={{ display: "grid", gap: 12 }}>
                {dailySyncResult.customers.map((item: Row) => {
                  const ins = item.ai_insight || {};
                  return (
                    <div
                      key={item.customer_id}
                      style={{
                        border: "1px solid #cbd5e1",
                        borderRadius: 12,
                        padding: "14px 16px",
                        background: "#ffffff",
                        display: "grid",
                        gap: 8,
                      }}
                    >
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
                        <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
                          <strong style={{ fontSize: 16 }}>{item.wechat_name}</strong>
                          {item.is_new && <span className="crm-chip good">新建客户档案</span>}
                          <span className="crm-chip teal">{ins.intent_level || "意图已识别"}</span>
                          <span className="crm-row-sub">
                            共 {item.message_count || 0} 条消息 · 按天导入 {(item.days || []).length} 天（
                            {(item.days || []).slice(-5).join("、")}）
                          </span>
                        </div>
                        <button
                          type="button"
                          className="primary"
                          onClick={() => c.go("crm-customers", item.customer_id)}
                        >
                          查看按天跟进档案 <ArrowRight size={13} />
                        </button>
                      </div>

                      <div style={{ fontSize: 13, lineHeight: 1.65 }}>
                        <div>
                          <strong>客户想法与思路：</strong>
                          {ins.thought_process || "已按天归档沟通内容"}
                        </div>
                        <div>
                          <strong>真实沟通意图：</strong>
                          {ins.intent_signals || "持续跟进沟通中"}
                        </div>
                        {Array.isArray(ins.key_concerns) && ins.key_concerns.length > 0 && (
                          <div style={{ marginTop: 4 }}>
                            <strong>核心顾虑 / 卡点：</strong>
                            {ins.key_concerns.map((kc: string, idx: number) => (
                              <span key={idx} className="crm-chip neutral" style={{ marginRight: 6 }}>
                                {kc}
                              </span>
                            ))}
                          </div>
                        )}
                        {ins.recommended_strategy && (
                          <div style={{ color: "#0f766e", marginTop: 4 }}>
                            <strong>下一步跟进策略：</strong>
                            {ins.recommended_strategy}
                          </div>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        )}
      </Card>

      {!cfg && <CartoonLoading compact text="正在加载配置…" />}

      {/* Collapsible Advanced / Manual Paste Tools */}
      <Card title="辅助工具与高级设置" subtitle="支持快速粘贴单段聊天归档、自定义 AI 总结提示词、同步密钥及查看同步历史">
        <details>
          <summary className="crm-details-summary" style={{ fontSize: 14, fontWeight: 600 }}>
            展开快速粘贴单段聊天记录 / 高级 AI 规则与同步历史（最近 {runs.length} 条）
          </summary>

          <div style={{ display: "grid", gap: 18, marginTop: 14 }}>
            {lastResult && (
              <div className="crm-sync-result-banner" style={{ margin: 0 }}>
                <div>
                  <strong>粘贴导入完成：</strong>
                  已分析客户 <strong>{lastResult.customers_synced ?? 1}</strong> 位 · 按天新增跟进{" "}
                  <strong>{lastResult.days_created ?? 0}</strong> 天（更新 <strong>{lastResult.days_updated ?? 0}</strong> 天） · 写入知识库{" "}
                  <strong>{lastResult.kb_docs_written ?? 0}</strong> 份文档
                </div>
              </div>
            )}

            <div className="two-columns">
              <div style={{ display: "grid", gap: 10 }}>
                <strong style={{ fontSize: 13 }}>
                  <MessageSquarePlus size={14} style={{ verticalAlign: "-2px", marginRight: 5 }} />
                  快速粘贴单段微信聊天记录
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
                  rows={3}
                  placeholder="粘贴微信聊天记录正文（系统将自动分析客户想法与意图、按天导入「客户档案与跟进」，并归档到知识库 7-客户档案/<微信名称>）…"
                  value={pasteText}
                  onChange={(e) => setPasteText(e.target.value)}
                />
                <div style={{ display: "flex", justifyContent: "space-between", flexWrap: "wrap", gap: 8 }}>
                  <button type="button" onClick={() => void generateToken()} disabled={busy}>
                    <KeyRound size={14} /> {cfg?.has_sync_token ? "重置同步密钥" : "生成个人同步密钥"}
                  </button>
                  <button className="primary" onClick={() => void handlePasteImport()} disabled={busy}>
                    <Sparkles size={14} /> 立即分析想法意图并按天入库
                  </button>
                </div>
                {newToken && (
                  <div className="crm-token-box">
                    <code>{newToken}</code>
                  </div>
                )}
              </div>

              <div style={{ display: "grid", gap: 10, alignContent: "start" }}>
                <Field label="自定义 AI 客户沟通总结与意图分析提示词">
                  <textarea rows={3} value={skillPrompt} onChange={(e) => setSkillPrompt(e.target.value)} />
                </Field>
                <div>
                  <button onClick={() => void saveConfig()} disabled={busy}>
                    保存高级配置
                  </button>
                </div>
              </div>
            </div>

            {runs.length > 0 && (
              <table>
                <thead>
                  <tr>
                    <th>时间</th>
                    <th>方式</th>
                    <th>扫描会话</th>
                    <th>同步客户</th>
                    <th>写入知识库</th>
                  </tr>
                </thead>
                <tbody>
                  {runs.slice(0, 10).map((r) => (
                    <tr key={r.id}>
                      <td>{fmt(r.synced_at || r.created_at)}</td>
                      <td>
                        <Badge value={CHANNEL_LABEL[r.channel] || r.channel} />
                      </td>
                      <td>{r.scanned ?? 0}</td>
                      <td>
                        <strong>{r.customers_synced ?? r.business_matched ?? 0}</strong>
                      </td>
                      <td>{r.kb_docs_written ?? 0} 篇</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </details>
      </Card>

      {/* Same Local Agent Upgrade / Probe / Deploy / Repair Panel as OpsAccounts (#ops-accounts) */}
      <ExecutorNodesPanel
        ctx={c}
        onChanged={() => {
          void detectBridgeAndStatus();
        }}
      />

      {deleteCustomTagTarget && (
        <Modal
          title="确认删除自定义分组"
          onClose={() => (deletingCustomTag ? undefined : setDeleteCustomTagTarget(null))}
        >
          <div style={{ display: "grid", gap: 12 }} data-testid="wb-delete-custom-tag-modal">
            <div style={{ display: "flex", alignItems: "flex-start", gap: 10, fontSize: 14, lineHeight: 1.7 }}>
              <AlertTriangle size={20} style={{ color: "#dc2626", flexShrink: 0, marginTop: 2 }} />
              <div>
                确定要删除自定义分组「<strong>{deleteCustomTagTarget}</strong>」吗？
              </div>
            </div>
            <div
              style={{
                fontSize: 12.5,
                lineHeight: 1.7,
                color: "#b91c1c",
                background: "#fef2f2",
                border: "1px solid #fecaca",
                borderRadius: 8,
                padding: "9px 11px",
              }}
            >
              删除后，该自定义分组将从分组列表中永久移除，并自动从当前导出匹配关键字中取消选中，此操作不可撤销。
            </div>
            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <button
                type="button"
                onClick={() => setDeleteCustomTagTarget(null)}
                disabled={deletingCustomTag}
              >
                取消
              </button>
              <button
                type="button"
                className="primary crm-solid-danger-btn"
                onClick={() => void confirmDeleteCustomTag()}
                disabled={deletingCustomTag}
                data-testid="wb-confirm-delete-custom-tag-btn"
              >
                {deletingCustomTag ? "正在删除…" : "确认删除"}
              </button>
            </div>
          </div>
        </Modal>
      )}
    </>
  );
}
