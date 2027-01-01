import { useEffect, useMemo, useRef, useState } from "react";
import { flushSync } from "react-dom";
import {
  AlertTriangle,
  FolderOpen,
  FolderPlus,
  KeyRound,
  Copy,
  CheckCircle2,
  Sparkles,
  MessageSquarePlus,
  RefreshCw,
  Save,
  Tag,
  Calendar,
  Monitor,
  Wand2,
  ExternalLink,
  Rocket,
  Clock,
  X,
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
import { Badge, Card, Field, Modal, fmt, getError } from "../../components/ui";
import CartoonLoading from "../../components/CartoonLoading";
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

const CRM_SKILL_VERSION = "2.1.2";
const DECRYPT_SKILL_VERSION = "1.2.7";
const SKILL_TRIGGER_PROMPT =
  "请使用 crm-wechat-sync 技能执行今天的 CRM 客户微信导出任务（自动同步 CRM 最新保存的标签关键字、时间范围与导出目录，完整处理语音转写、图片解密，并将聊天中及历史遗留的保单/体检/方案等 .zip 压缩包自动解压后按内含文件真实类别分别存入保单与核保理赔/体检与医疗/方案与计划书等十类目录，再自动同步导入 CRM 客户档案；若自动同步失败请明确报错提示）。";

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
    `   - 往来文件分类下载与压缩包自动解压归类：运行 \`prepare_files.py --decrypted-dir decrypted --session <该联系人wxid> ${sinceArg} --out-dir "${outDir}/<export_folder_name>"\`（严禁传 --flat 或 --no-unzip），自动提取微信已缓存的 PDF/Word/Excel/PPT/ZIP/音视频/分享链接；针对聊天中及目录内历史遗留的保单/体检/方案等 \`.zip\` 压缩包，自动安全解压并把包内每份文件按真实业务类别分别存至 \`"${outDir}/<export_folder_name>/files/保单与核保理赔/"\`、\`"files/体检与医疗/"\`、\`"files/方案与计划书/"\` 等十类子目录（清理已解压原压缩包），并生成 \`文件分类归档清单.md\`；\n` +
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

  // Export condition builder for WorkBuddy scheduled task (auto-imports to CRM by default)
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
  const [savingExportRule, setSavingExportRule] = useState<boolean>(false);
  const [exportRuleSavedAt, setExportRuleSavedAt] = useState<string>("");
  const [skillReloadNote, setSkillReloadNote] = useState<string>("");
  const [exportRuleError, setExportRuleError] = useState<string>("");
  const sinceDateInputRef = useRef<HTMLInputElement>(null);

  const hasPendingRuleChanges = useMemo(() => {
    if (!cfg) return false;
    const savedMode = cfg.export_time_mode === "since_date" ? "since_date" : "recent_days";
    const savedDays = Math.max(1, Number(cfg.export_lookback_days || 1));
    const savedSince = String(cfg.export_since_date || "").trim();
    const savedTagsList: string[] = Array.isArray(cfg.whitelist_tags)
      ? cfg.whitelist_tags.map((x: any) => String(x || "").trim()).filter(Boolean)
      : [];
    const curSince = timeMode === "since_date" ? (sinceDate > todayDate ? todayDate : sinceDate) : "";
    const normSavedTags = [...savedTagsList].sort().join("\u0001");
    const normCurTags = [...selectedTags].sort().join("\u0001");
    const savedDir = String(cfg.local_export_dir || "").trim();
    const curDir = saveDir.trim();
    if (customTagInput.trim()) return true;
    if (savedDir && curDir && savedDir !== curDir) return true;
    if (timeMode !== savedMode) return true;
    if (timeMode === "recent_days" && lookbackDays !== savedDays) return true;
    if (timeMode === "since_date" && curSince !== savedSince) return true;
    if (normCurTags !== normSavedTags) return true;
    return false;
  }, [cfg, timeMode, lookbackDays, sinceDate, todayDate, selectedTags, saveDir, customTagInput]);

  function formatLocalDateTimeNow(): string {
    const d = new Date();
    const pad = (n: number) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  }

  async function persistExportRules(patch: Row, toastMsg?: string) {
    setSavingExportRule(true);
    setExportRuleError("");
    try {
      const next = await put("/crm/wechat-sync/config", { auto_push_after_export: true, ...patch });
      if (next) setCfg(next);
      setExportRuleSavedAt(formatLocalDateTimeNow());
      if (toastMsg) c.notify(toastMsg);
      return next;
    } catch (e) {
      const errMsg = getError(e);
      setExportRuleError(`规则保存失败：${errMsg}`);
      c.notify(`规则保存失败：${errMsg}`);
      return null;
    } finally {
      setSavingExportRule(false);
    }
  }

  async function triggerLocalSkillReload(exportDefaults: Row, targetDir: string): Promise<{ reloaded: boolean; detail: string }> {
    if (bridgeSource === "local_host") {
      try {
        const res = await post("/crm/wechat-sync/local-host/reload-skill-rules", {
          archive_dir: targetDir,
        });
        if (res?.status) setWbStatus(res.status);
        const liveOk = Boolean(res?.live_fetched);
        const cfgWritten = Boolean(res?.config_written);
        return {
          reloaded: Boolean(res?.skill_reloaded),
          detail: liveOk
            ? "本机 Skill 已实时重新读取 CRM 最新规则"
            : cfgWritten
              ? "已同步最新规则至本机 Skill"
              : "CRM 最新规则已生效",
        };
      } catch {
        return { reloaded: false, detail: "CRM 最新规则已保存，本机 Skill 下次执行自动读取" };
      }
    }

    if (bridgeSource === "agent") {
      try {
        const bundle = await post("/crm/wechat-sync/skill-bundle", { archive_dir: targetDir });
        try {
          const res = await callLocalAgent<Row>("/local/workbuddy/reload-rules", {
            server_url: bundle.server_url,
            sync_token: bundle.sync_token,
            archive_dir: bundle.archive_dir || targetDir,
            export_defaults: exportDefaults,
          });
          if (res?.status) setWbStatus(res.status);
          return {
            reloaded: Boolean(res?.skill_reloaded),
            detail: res?.live_fetched
              ? "本机 Skill 已实时重新读取 CRM 最新规则"
              : "已同步最新规则至本机 Skill",
          };
        } catch {
          // Compatibility fallback for deployed desktop Agents before `/local/workbuddy/reload-rules`:
          // lightweight `/local/workbuddy/install-skills` call refreshes local skill rules immediately!
          const minimalFiles = bundle?.files?.["SKILL.md"] ? { "SKILL.md": bundle.files["SKILL.md"] } : undefined;
          const res = await callLocalAgent<Row>("/local/workbuddy/install-skills", {
            server_url: bundle.server_url,
            sync_token: bundle.sync_token,
            archive_dir: bundle.archive_dir || targetDir,
            export_defaults: exportDefaults,
            ...(minimalFiles ? { files: minimalFiles } : {}),
            init_wx4_venv: false,
          });
          if (res?.status) setWbStatus(res.status);
          return {
            reloaded: true,
            detail: "已通过本机执行端刷新本机 Skill 最新规则",
          };
        }
      } catch {
        return { reloaded: false, detail: "CRM 最新规则已保存，本机 Skill 下次执行自动读取" };
      }
    }

    return { reloaded: false, detail: "CRM 最新规则已保存，WorkBuddy 下次执行 Skill 时将自动拉取最新规则" };
  }

  async function handleConfirmRuleChanges(opts?: { silentToast?: boolean }) {
    if (savingExportRule) return;
    setSavingExportRule(true);
    setExportRuleError("");
    try {
      const pendingCustom = customTagInput.trim();
      let nextCustom = [...customTags];
      let nextSelected = [...selectedTags];
      if (pendingCustom) {
        if (!QUICK_TAGS.includes(pendingCustom) && !nextCustom.includes(pendingCustom)) {
          nextCustom = [...nextCustom, pendingCustom];
        }
        if (!nextSelected.includes(pendingCustom)) {
          nextSelected = [...nextSelected, pendingCustom];
        }
        setCustomTags(nextCustom);
        setSelectedTags(nextSelected);
        setCustomTagInput("");
      }

      const clampedSince = timeMode === "since_date" ? (!sinceDate || sinceDate > todayDate ? todayDate : sinceDate) : "";
      if (timeMode === "since_date" && clampedSince !== sinceDate) {
        setSinceDate(clampedSince);
      }
      const targetDir = saveDir.trim();

      const nextCfg = await put("/crm/wechat-sync/config", {
        ...(targetDir ? { local_export_dir: targetDir } : {}),
        export_time_mode: timeMode,
        export_lookback_days: lookbackDays,
        export_since_date: clampedSince,
        whitelist_tags: nextSelected,
        custom_tags: nextCustom,
        auto_push_after_export: true,
      });
      if (nextCfg) setCfg(nextCfg);

      const exportDefaults = {
        tags: nextSelected,
        time_mode: timeMode,
        lookback_days: lookbackDays,
        export_since_date: clampedSince,
        auto_push_after_export: true,
      };
      const reloadRes = await triggerLocalSkillReload(exportDefaults, targetDir);
      const tsStr = formatLocalDateTimeNow();
      setExportRuleSavedAt(tsStr);
      setSkillReloadNote(
        reloadRes.reloaded
          ? `Skill 已重新读取最新规则（${tsStr} · ${reloadRes.detail}）`
          : `规则已保存生效（${tsStr} · ${reloadRes.detail}）`,
      );

      if (!opts?.silentToast) {
        const rangeTxt = timeMode === "since_date" ? `从 ${clampedSince} 起` : `最近 ${lookbackDays} 天`;
        const tagTxt = nextSelected.length ? nextSelected.join("、") : "全部已打标签/备注客户";
        c.notify(
          reloadRes.reloaded
            ? `变更已生效，Skill 已重新读取最新规则（${rangeTxt} · ${tagTxt}）`
            : `变更已保存至 CRM（${rangeTxt} · ${tagTxt}），WorkBuddy 下次执行自动读取最新规则`,
        );
      }
    } catch (e) {
      const errMsg = getError(e);
      setExportRuleError(`变更保存失败：${errMsg}`);
      c.notify(`变更保存失败：${errMsg}`);
    } finally {
      setSavingExportRule(false);
    }
  }

  function handleSinceDateChange(nextVal: string) {
    const clean = String(nextVal || "").trim();
    if (!clean) {
      setTimeMode("since_date");
      setSinceDate(todayDate);
      return;
    }
    if (clean > todayDate) {
      setTimeMode("since_date");
      setSinceDate(todayDate);
      c.notify(`起始日期不能晚于当天 0 点（已自动调整为 ${todayDate}）`);
      return;
    }
    setTimeMode("since_date");
    setSinceDate(clean);
  }

  // Advanced / admin-only tools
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
    const targetDir = saveDir.trim();
    if (!targetDir) {
      c.notify("请先在上方自行选择或新建微信记录导出目录，再安装 / 更新 Skill");
      return;
    }
    setInstallingSkill(true);
    try {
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
          auto_push_after_export: true,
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
        const picked = String(res.path).trim();
        setSaveDir(picked);
        const nextCfg = await put("/crm/wechat-sync/config", { local_export_dir: picked }).catch(() => null);
        if (nextCfg) setCfg(nextCfg);
        const reloadRes = await triggerLocalSkillReload(
          {
            tags: selectedTags,
            time_mode: timeMode,
            lookback_days: lookbackDays,
            export_since_date: timeMode === "since_date" ? (sinceDate > todayDate ? todayDate : sinceDate) : "",
            auto_push_after_export: true,
          },
          picked,
        );
        c.notify(
          reloadRes.reloaded
            ? `已设定导出目录并通知 Skill 重新读取：${picked}`
            : `已设定微信聊天导出目录：${picked}`,
        );
      }
    } catch (e) {
      c.notify(getError(e));
    } finally {
      setPickingDir(false);
    }
  }

  function flashCopiedBadge() {
    setCopiedPrompt(true);
    window.setTimeout(() => setCopiedPrompt(false), 2500);
  }

  async function handleCopyAndOpenWorkbuddy() {
    // 1. Copy IMMEDIATELY inside the browser click gesture BEFORE any await or WorkBuddy stealing focus!
    const copiedInBrowser = await copyTextToClipboard(schedulePrompt);
    if (copiedInBrowser) {
      flashCopiedBadge();
    }
    const shortcut = clientOs === "windows" ? "Ctrl+V" : "Cmd+V";

    // 2. If there are pending unconfirmed rule edits, persist & reload Skill rules in background without blocking launch
    if (hasPendingRuleChanges) {
      void handleConfirmRuleChanges({ silentToast: true });
    }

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
            : "已打开 WorkBuddy，但自动复制未生效，请手动选中下方文案复制",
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
            : "已打开 WorkBuddy，但自动复制未生效，请手动选中下方文案复制",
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

  function toggleTag(tag: string) {
    const next = selectedTags.includes(tag) ? selectedTags.filter((x) => x !== tag) : [...selectedTags, tag];
    setSelectedTags(next);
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
      { custom_tags: nextCustom },
      pending
        ? `已添加自定义分组「${pending}」并选中，请点击「确定变更」让 Skill 重新读取最新规则`
        : `已保存自定义分组列表（共 ${nextCustom.length} 个）`,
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

  // 4 readiness tile pass/pending states (highlighted when passed, amber hint when pending)
  const tileOsPassed = Boolean(wbStatus?.workbuddy_installed);
  const tileSkillPassed = bothSkillsReady;
  const tileDirPassed = Boolean(saveDir.trim());
  const tileBridgePassed = bridgeSource === "local_host" || bridgeSource === "agent";

  const autoSyncErrorMsg =
    exportRuleError ||
    (cfg?.last_auto_sync_status === "failed"
      ? String(cfg.last_auto_sync_error || "自动同步导入 CRM 失败，请检查 WorkBuddy 与 CRM 连接状态")
      : cfg?.last_auto_import_status === "failed"
        ? String(cfg.last_auto_import_summary || "自动导入执行失败，请检查导出目录与同步配置")
        : "");
  const isAdmin = c.me.role === "admin";

  return (
    <>
      {/* One-Click Install crm-wechat-sync v2.0 + wechat-4x-decrypt Skill into WorkBuddy */}
      <Card
        title={`一键安装 / 升级 WorkBuddy 同步技能（crm-wechat-sync v${CRM_SKILL_VERSION}）`}
        action={
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <button onClick={() => void detectBridgeAndStatus()}>
              <RefreshCw size={14} /> 重新检测状态
            </button>
          </div>
        }
      >
        <div className="wb-readiness-grid">
          <div className={`wb-status-tile ${tileOsPassed ? "is-passed" : "is-pending"}`} data-testid="wb-tile-os">
            <div className="wb-status-tile-head">
              <span className="wb-status-label">
                <Monitor size={14} /> 当前本机系统
              </span>
              <span className={`wb-status-badge ${tileOsPassed ? "is-passed" : "is-pending"}`}>
                {tileOsPassed ? "✓ 已通过" : "待安装"}
              </span>
            </div>
            <strong>{wbStatus?.os_label || osDisplay}</strong>
            <small>{tileOsPassed ? "已检测到本地 WorkBuddy 客户端" : "未检测到本机 WorkBuddy 客户端，请先安装并启动 WorkBuddy"}</small>
          </div>
          <div className={`wb-status-tile ${tileDirPassed ? "is-passed" : "is-pending"}`} data-testid="wb-tile-dir">
            <div className="wb-status-tile-head">
              <span className="wb-status-label">
                <FolderOpen size={14} /> 约定共享文件夹
              </span>
              <span className={`wb-status-badge ${tileDirPassed ? "is-passed" : "is-pending"}`}>
                {tileDirPassed ? "✓ 已通过" : "待自行选择"}
              </span>
            </div>
            <strong>{tileDirPassed ? "已指定导出目录" : "请自行选择目录"}</strong>
            <small style={{ wordBreak: "break-all" }}>
              {saveDir.trim() || "请在下方点击「弹窗选择 / 新建目录」自行选择"}
            </small>
          </div>
          <div className={`wb-status-tile ${tileSkillPassed ? "is-passed" : "is-pending"}`} data-testid="wb-tile-skill">
            <div className="wb-status-tile-head">
              <span className="wb-status-label">
                <Sparkles size={14} /> WorkBuddy 编排技能
              </span>
              <span className={`wb-status-badge ${tileSkillPassed ? "is-passed" : "is-pending"}`}>
                {tileSkillPassed ? "✓ 已通过" : anySkillNeedsUpdate ? "待升级" : "待安装"}
              </span>
            </div>
            <strong>
              {tileSkillPassed
                ? `crm-wechat-sync v${crmSkillVersion || CRM_SKILL_VERSION} 已就绪`
                : crmSkillInstalled || decryptInstalled
                  ? `当前 v${crmSkillVersion || "1.x"}（可升级 v${CRM_SKILL_VERSION} 编排版）`
                  : "待一键安装到 WorkBuddy"}
            </strong>
            <small>
              内置 wechat-4x-decrypt v{decryptVersion || decryptTargetVersion} · 语音转写 / 图片解密 / 压缩包解压 / 十类归档
            </small>
          </div>
          <div className={`wb-status-tile ${tileBridgePassed ? "is-passed" : "is-pending"}`} data-testid="wb-tile-bridge">
            <div className="wb-status-tile-head">
              <span className="wb-status-label">
                <Rocket size={14} /> 本机执行端助手
              </span>
              <span className={`wb-status-badge ${tileBridgePassed ? "is-passed" : "is-pending"}`}>
                {tileBridgePassed ? "✓ 已通过" : "待连接"}
              </span>
            </div>
            <strong>
              {bridgeSource === "agent"
                ? `在线 v${agentProbe?.agent_version || "3.7.1"}`
                : bridgeSource === "local_host"
                  ? "本机直连已就绪"
                  : "未连接本机执行端"}
            </strong>
            <small>{tileBridgePassed ? "已支持一键装技能与原生弹窗选目录" : "建议安装并启动本机执行端以启用弹窗选目录与一键装技能"}</small>
          </div>
        </div>

        {/* User-chosen export directory — placed right after system detection and directly above Skill install/update */}
        <div
          className="wb-cmd-block"
          data-testid="wb-export-dir-block"
          style={{
            marginTop: 12,
            marginBottom: 12,
            borderColor: tileDirPassed ? "#bbf7d0" : "#fcd34d",
            background: tileDirPassed ? "#f8fafc" : "#fffbeb",
          }}
        >
          <div className="wb-cmd-step-title">
            <FolderOpen size={15} style={{ color: tileDirPassed ? "#0f766e" : "#b45309", flexShrink: 0 }} />
            <span>指定微信记录保存文件夹（由你自行选择，WorkBuddy 将导出到这里并自动增量导入 CRM）</span>
          </div>
          <div className="wb-dir-picker-row">
            <input
              value={saveDir}
              onChange={(e) => setSaveDir(e.target.value)}
              onBlur={async () => {
                const trimmed = saveDir.trim();
                if (trimmed && trimmed !== (cfg?.local_export_dir || "")) {
                  const saved = await persistExportRules({ local_export_dir: trimmed });
                  if (saved) {
                    const reloadRes = await triggerLocalSkillReload(
                      {
                        tags: selectedTags,
                        time_mode: timeMode,
                        lookback_days: lookbackDays,
                        export_since_date: timeMode === "since_date" ? (sinceDate > todayDate ? todayDate : sinceDate) : "",
                        auto_push_after_export: true,
                      },
                      trimmed,
                    );
                    c.notify(
                      reloadRes.reloaded
                        ? `已保存导出目录并通知 Skill 重新读取：${trimmed}`
                        : `已同步最新导出目录至 CRM：${trimmed}`,
                    );
                  }
                }
              }}
              placeholder={
                clientOs === "windows"
                  ? "请点击右侧「弹窗选择 / 新建目录」自行选择文件夹（例如 D:\\我的微信归档）"
                  : "请点击右侧「弹窗选择 / 新建目录」自行选择文件夹（例如 /Users/你的用户名/我的微信归档）"
              }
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
          </div>
          {!tileDirPassed && (
            <div style={{ fontSize: 12, color: "#b45309", marginTop: 6 }}>
              尚未选择导出目录：请先点击右侧「弹窗选择 / 新建目录」自行设定本地保存文件夹，再进行下方 Skill 安装或更新。
            </div>
          )}
        </div>

        <div className="wb-installer-bar">
          <div className="wb-installer-copy">
            <strong>Skill v{CRM_SKILL_VERSION} 极简协作原理（一次配置，终身免改定时指令）：</strong>
            <p>
              全部解密、标签+备注筛选、语音/图片/压缩包解压与十类文件归档、增量合并与自动导入 CRM 逻辑均已封装进 <code>crm-wechat-sync</code> 技能；你在页面修改范围、关键字或目录并确认变更后，Skill 会立即重新读取最新规则，<strong>WorkBuddy 定时任务只需保存一句话</strong>，无需再粘贴长命令或暴露密钥。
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
          </div>
        </div>
      </Card>

      {/* Configure Live Sync Rules -> 1-Line WorkBuddy Skill Trigger (Auto-Imports to CRM by Default) */}
      <Card title="设定导出时间范围与匹配关键字 → 一句话保存到 WorkBuddy 定时任务">
        <div className="wb-commander-grid">
          <div className="wb-cmd-block">
            <div className="wb-cmd-step-title">
              指定每次导出的时间范围与匹配关键字（从微信通讯录「标签 + 备注」模糊匹配个人客户）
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
              <div className="wb-inline-add" style={{ marginTop: 6, maxWidth: 520, flexWrap: "wrap" }}>
                <input
                  placeholder="输入自定义分组 / 微信标签关键字（如：系统测试组、重疾客户），回车或点击保存…"
                  value={customTagInput}
                  onChange={(e) => setCustomTagInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      void handleSaveCustomGroups();
                    }
                  }}
                />
                <button
                  type="button"
                  onClick={() => void handleSaveCustomGroups()}
                  disabled={savingExportRule}
                  data-testid="wb-save-custom-tags-btn"
                >
                  <Save size={13} /> 保存分组
                </button>
              </div>
            </div>

            <div
              style={{
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
                gap: 12,
                flexWrap: "wrap",
                marginTop: 12,
                paddingTop: 12,
                borderTop: "1px dashed #cbd5e1",
              }}
            >
              <div style={{ fontSize: 12.5, lineHeight: 1.5, minWidth: 0 }}>
                {hasPendingRuleChanges ? (
                  <span style={{ color: "#b45309", fontWeight: 600, display: "inline-flex", alignItems: "center", gap: 6 }}>
                    <AlertTriangle size={14} /> 范围或关键字已修改，请点击「确定变更」让 Skill 重新读取最新规则
                  </span>
                ) : skillReloadNote ? (
                  <span style={{ color: "#047857", fontWeight: 600, display: "inline-flex", alignItems: "center", gap: 6 }}>
                    <CheckCircle2 size={14} /> {skillReloadNote}
                  </span>
                ) : (
                  <span style={{ color: "#64748b" }}>
                    修改时间范围或匹配关键字后，点击「确定变更」即可保存并让本机 Skill 立即重新读取最新规则
                  </span>
                )}
              </div>
              <button
                type="button"
                className="primary"
                onClick={() => void handleConfirmRuleChanges()}
                disabled={savingExportRule}
                data-testid="wb-confirm-rules-btn"
                style={
                  hasPendingRuleChanges
                    ? {
                        background: "linear-gradient(135deg, #2563eb 0%, #1d4ed8 100%)",
                        boxShadow: "0 4px 12px rgba(37, 99, 235, 0.3)",
                      }
                    : undefined
                }
              >
                {savingExportRule ? (
                  <>
                    <RefreshCw size={14} className="crm-spin-icon" /> 正在更新并刷新 Skill…
                  </>
                ) : (
                  <>
                    <CheckCircle2 size={14} /> 确定变更
                  </>
                )}
              </button>
            </div>
          </div>

          <div className="wb-cmd-block" style={{ background: "#f0fdfa", borderColor: "#99f6e4" }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
              <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                <strong style={{ fontSize: 13.5, color: "#0f766e" }}>
                  WorkBuddy 定时任务极简指令（复制这一句话保存到 WorkBuddy「定时任务」即可，导出后默认自动导入 CRM）：
                </strong>
                <span
                  style={{
                    fontSize: 11.5,
                    fontWeight: 600,
                    padding: "2px 8px",
                    borderRadius: 999,
                    background: hasPendingRuleChanges ? "#fef3c7" : "#ccfbf1",
                    color: hasPendingRuleChanges ? "#92400e" : "#0f766e",
                  }}
                >
                  {savingExportRule
                    ? "正在通知 Skill 重新读取规则…"
                    : hasPendingRuleChanges
                      ? "有未确认变更（请点「确定变更」）"
                      : exportRuleSavedAt
                        ? `Skill 已读取最新规则 (${exportRuleSavedAt})`
                        : `Skill v${CRM_SKILL_VERSION} 自动读取最新规则`}
                </span>
              </div>
              <div style={{ display: "flex", gap: 8 }}>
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
              当前生效配置：保存目录{" "}
              <code>{saveDir.trim() || "尚未选择（请在上方自行选择导出目录）"}</code> · 时间范围{" "}
              <strong>
                {timeMode === "since_date" ? `从 ${sinceDate} 起` : `最近 ${lookbackDays} 天`}
              </strong>{" "}
              · 标签/备注关键字{" "}
              <strong>{selectedTags.length > 0 ? selectedTags.join("、") : "全部已打标签/备注客户"}</strong> · 导出后默认自动同步导入 CRM
            </div>

            {autoSyncErrorMsg && (
              <div
                role="alert"
                data-testid="wb-auto-sync-error-banner"
                style={{
                  marginTop: 6,
                  padding: "10px 12px",
                  borderRadius: 8,
                  background: "#fef2f2",
                  border: "1px solid #fca5a5",
                  color: "#b91c1c",
                  display: "flex",
                  alignItems: "flex-start",
                  gap: 8,
                  fontSize: 12.5,
                  lineHeight: 1.6,
                }}
              >
                <AlertTriangle size={16} style={{ flexShrink: 0, marginTop: 2 }} />
                <div>
                  <strong>自动同步失败提示：</strong>
                  {autoSyncErrorMsg}
                  {cfg?.last_auto_sync_at && (
                    <span style={{ marginLeft: 8, color: "#991b1b" }}>（时间：{fmt(cfg.last_auto_sync_at)}）</span>
                  )}
                </div>
              </div>
            )}

            {!autoSyncErrorMsg && cfg?.last_auto_sync_status === "succeeded" && cfg?.last_auto_sync_at && (
              <div
                style={{
                  marginTop: 4,
                  fontSize: 12,
                  color: "#047857",
                  display: "flex",
                  alignItems: "center",
                  gap: 6,
                  flexWrap: "wrap",
                }}
              >
                <CheckCircle2 size={13} />
                <span>最近一次自动同步成功（{fmt(cfg.last_auto_sync_at)}）</span>
                {cfg.last_auto_sync_summary && <span>· {cfg.last_auto_sync_summary}</span>}
              </div>
            )}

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

      {!cfg && <CartoonLoading compact text="正在加载配置…" />}

      {/* Admin-Only Collapsible Advanced / Manual Paste Tools */}
      {isAdmin && (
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
                      placeholder="客户微信名称（必填，如：某某）"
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
                    placeholder="粘贴微信聊天记录正文（系统将自动分析客户想法与意图、按天导入「客户档案与跟进」，并归档到知识库 客户档案/<微信名称>）…"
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
      )}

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
