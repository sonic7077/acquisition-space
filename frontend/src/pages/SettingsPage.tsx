import { useEffect, useState, type FormEvent } from "react";
import { ChevronRight, HelpCircle } from "lucide-react";
import { api, post, type Row } from "../api";
import { Card, Field, Notice, getError } from "../components/ui";
import CartoonLoading from "../components/CartoonLoading";
import ExecutorNodesPanel from "../components/ExecutorNodesPanel";
import { type Ctx } from "../context";
import ChanjingAudioSettings from "./ChanjingAudioSettings";
import ChanjingPersonSettings from "./ChanjingPersonSettings";
import MiniMaxVoiceSettings from "./MiniMaxVoiceSettings";

type RuntimeStatus = "checking" | "ready" | "missing" | "error";
const LOW_FAN_PLATFORMS: ReadonlyArray<readonly [string, string]> = [
  ["douyin", "抖音"],
  ["xiaohongshu", "小红书"],
  ["wechat_channels", "视频号"],
];
const DEFAULT_LOW_FAN_RULES: Record<
  string,
  { min_likes: number; min_comments: number; max_followers: number; min_like_fan_ratio: number; hint: string }
> = {
  douyin: {
    min_likes: 500,
    min_comments: 15,
    max_followers: 30000,
    min_like_fan_ratio: 0.1,
    hint: "公域大盘 · 点赞容易、起量快",
  },
  xiaohongshu: {
    min_likes: 150,
    min_comments: 10,
    max_followers: 10000,
    min_like_fan_ratio: 0.08,
    hint: "搜索种草 · 小粉丝盘、重收藏评论",
  },
  wechat_channels: {
    min_likes: 100,
    min_comments: 5,
    max_followers: 20000,
    min_like_fan_ratio: 0.05,
    hint: "熟人社交 · 高客单、公开点赞克制",
  },
};
const DISCOVERY_INTEGER_KEYS = new Set([
  "min_likes_candidate",
  "likes_high",
  "likes_mid",
  "low_fan_min_likes",
  "min_comments",
  "rise_delta",
  "rise_new_likes",
  "rise_hours",
  "stale_days",
]);
const DEFAULT_DISCOVERY_RULES_BY_PLATFORM: Record<
  string,
  Record<string, number> & { _hint?: never }
> = {
  douyin: {
    denom_floor: 100,
    min_mult: 3,
    min_likes_candidate: 300,
    likes_high: 1000,
    likes_mid: 300,
    low_fan_min_likes: 500,
    low_fan_ratio: 1.0,
    traffic_high: 0.05,
    traffic_mid: 0.02,
    min_comments: 20,
    rise_delta: 300,
    rise_new_likes: 1000,
    rise_mult: 3,
    rise_hours: 48,
    stale_days: 180,
  },
  xiaohongshu: {
    denom_floor: 50,
    min_mult: 2.5,
    min_likes_candidate: 100,
    likes_high: 500,
    likes_mid: 100,
    low_fan_min_likes: 200,
    low_fan_ratio: 0.6,
    traffic_high: 0.08,
    traffic_mid: 0.03,
    min_comments: 15,
    rise_delta: 100,
    rise_new_likes: 300,
    rise_mult: 2.5,
    rise_hours: 72,
    stale_days: 365,
  },
  wechat_channels: {
    denom_floor: 30,
    min_mult: 2.5,
    min_likes_candidate: 80,
    likes_high: 300,
    likes_mid: 80,
    low_fan_min_likes: 150,
    low_fan_ratio: 0.3,
    traffic_high: 0.04,
    traffic_mid: 0.015,
    min_comments: 8,
    rise_delta: 80,
    rise_new_likes: 200,
    rise_mult: 2.5,
    rise_hours: 72,
    stale_days: 180,
  },
};
const DISCOVERY_PLATFORM_HINTS: Record<string, string> = {
  douyin: "公域超级大盘（DAU ~6亿）：点赞易起量、48h 快速赛马，高赞与倍数门槛最高，低粉高赞比 > 1.0。",
  xiaohongshu: "搜索长尾社区（DAU ~1.1亿）：赞数约为抖音 1/5 但评论/收藏占比极高，72h 起量、保鲜 365 天，低粉高赞比 > 0.6。",
  wechat_channels: "熟人社交高客单生态（30岁+中产）：朋友可见致点赞/评论克制，72h 社交转发发酵，低粉高赞比 > 0.3。",
};
function buildDiscoveryDraft(discoveryCfg: Row | null | undefined): Record<string, Record<string, string>> {
  const out: Record<string, Record<string, string>> = {};
  for (const [plat] of LOW_FAN_PLATFORMS) {
    const defs = DEFAULT_DISCOVERY_RULES_BY_PLATFORM[plat];
    const savedPlat = discoveryCfg?.platform_rules?.[plat] || {};
    const savedLowFan = discoveryCfg?.platform_low_fan?.[plat] || {};
    const item: Record<string, string> = {};
    for (const [k, defVal] of Object.entries(defs)) {
      const raw = savedPlat[k] ?? (k === "low_fan_min_likes" || k === "low_fan_ratio" ? savedLowFan[k] : undefined);
      item[k] = String(raw ?? defVal);
    }
    out[plat] = item;
  }
  return out;
}
const AI_MODEL_SUBTABS: ReadonlyArray<{
  key: "model" | "copywriting" | "vision" | "image_generation";
  name: string;
  shortLabel: string;
  desc: string;
  enableLabel: string;
  modelPlaceholder: string;
  fields: [string, string, string?][];
}> = [
  {
    key: "model",
    name: "通用与 CRM 模型（主模型）",
    shortLabel: "通用与 CRM",
    desc: "负责 CRM 逐日跟进与保单抽取、审稿一键改稿、搜词联想校准、评论需求分析、视频分镜与规则进化，同时作为未单独启用子分类的兜底模型。",
    enableLabel: "启用通用与 CRM 主模型（全站其余 AI 能力调用此服务）",
    modelPlaceholder: "例如 gpt-6.2-sol（推荐）或 deepseek-flash",
    fields: [
      ["base_url", "服务地址（包含 /v1）"],
      ["model", "模型名称"],
      ["api_key", "API Key", "password"],
      ["director_reasoning_effort", "视频导演推理强度", "director_reasoning_effort"],
    ],
  },
  {
    key: "copywriting",
    name: "文案转写模型（支持两阶段混搭）",
    shortLabel: "文案转写",
    desc: "专用于爆款口播复写与去 AI 味两阶段成稿：阶段 1（拆逻辑骨架与策略匹配）使用主配置（推荐 deepseek-flash），开启混搭后阶段 2（脱稿成文）切换为去 AI 味质感模型（推荐 claude-sonnet-5-6），兼顾低成本与真人质感。",
    enableLabel: "启用独立文案转写模型（阶段 1 拆骨架推荐 deepseek-flash；关闭时复用通用主模型）",
    modelPlaceholder: "例如 deepseek-flash（阶段 1 推荐）或 claude-sonnet-5-6",
    fields: [
      ["base_url", "阶段 1 服务地址（包含 /v1）"],
      ["model", "阶段 1 模型名称（拆骨架 / 策略匹配）"],
      ["api_key", "阶段 1 API Key", "password"],
      ["stage2_base_url", "阶段 2 服务地址（混搭脱稿成文，留空复用阶段 1）"],
      ["stage2_model", "阶段 2 模型名称（推荐 claude-sonnet-5-6）"],
      ["stage2_api_key", "阶段 2 API Key（留空复用阶段 1）", "password"],
    ],
  },
  {
    key: "vision",
    name: "视觉识别 OCR",
    shortLabel: "视觉识别 OCR",
    desc: "专用于 CRM 体检报告、扫描 PDF 与保单图片的高精度文字识别；留空或取消启用时自动复用「通用与 CRM 模型」。",
    enableLabel: "启用独立视觉识别模型（推荐 deepseek-flash 或 gpt-6.1-terra；关闭时复用通用主模型）",
    modelPlaceholder: "例如 deepseek-flash、gpt-6.1-terra 或 gpt-6.3-astra",
    fields: [
      ["base_url", "服务地址（包含 /v1）"],
      ["model", "视觉模型名称"],
      ["api_key", "API Key", "password"],
    ],
  },
  {
    key: "image_generation",
    name: "封面生图",
    shortLabel: "封面生图",
    desc: "根据已审稿件生成高清竖版和横版宣传封面及图文配图。兼容 /images/generations，密钥仅由服务端使用。",
    enableLabel: "启用封面生图（需兼容 /images/generations 的生图模型，如 gpt-image-2.6-sunburst）",
    modelPlaceholder: "例如 gpt-image-2.6-sunburst 或 gpt-image-2.6-flare",
    fields: [
      ["base_url", "服务地址（包含 /v1）"],
      ["model", "生图模型"],
      ["api_key", "API Key", "password"],
    ],
  },
];
const AI_SUBTAB_KEY_SET = new Set<string>(AI_MODEL_SUBTABS.map((s) => s.key));

const CONFIG: Record<
  string,
  { name: string; desc: string; fields: [string, string, string?][] }
> = {
  model: {
    name: "AI模型",
    desc: "统一分类管理通用与 CRM 模型、文案转写、视觉识别 OCR 及封面生图模型；密钥仅加密保存在服务端。",
    fields: [
      ["base_url", "服务地址（包含 /v1）"],
      ["model", "模型名称"],
      ["api_key", "API Key", "password"],
      ["director_reasoning_effort", "视频导演推理强度", "director_reasoning_effort"],
    ],
  },
  feishu: {
    name: "飞书",
    desc: "使用你指定的现有多维表格，不复制课程模板。",
    fields: [
      ["auth_mode", "授权方式", "auth_mode"],
      ["url", "多维表格 / 知识空间链接"],
      ["app_id", "应用 App ID"],
      ["app_secret", "App Secret", "password"],
      ["authors_table_id", "博主表ID（表名为博主时可留空）"],
      ["works_table_id", "作品表ID（表名为作品时可留空）"],
      ["comments_table_id", "评论表ID（表名为评论时可留空）"],
      ["field_mapping", "字段映射 JSON（可选）", "textarea"],
    ],
  },
  collection: {
    name: "TikHub / 多源采集",
    desc: "主源接入 TikHub（国内推荐 api.tikhub.dev / 国际 api.tikhub.io），单次超时 50 秒、超时自动退回当日配额；可选配置 JustOneAPI 或 302.ai 作为容灾备源，平时零消耗，仅在主源抖动时自动切换。",
    fields: [
      ["base_url", "主源 TikHub 服务地址", "tikhub_base_url"],
      ["api_key", "主源 TikHub API Key", "password"],
      ["daily_budget", "每日调用预算（每账号独立）", "number"],
      ["backup_provider", "备用采集源（主源异常时自动容灾）", "backup_provider"],
      ["backup_base_url", "备用源服务地址（留空使用官方默认）"],
      ["backup_api_key", "备用源 API Key", "password"],
    ],
  },
  framevideo: {
    name: "数字人",
    desc: "统一配置禅境开放平台 App ID 与 Secret Key，同时用于数字人口播、本人数字人形象绑定、数字人转场及禅境数字音频；通过连接测试确认存在可用音色后，即可在视频生成配音中直接选用禅境音频。",
    fields: [
      ["app_id", "App ID"],
      ["secret_key", "Secret Key", "password"],
    ],
  },
  minimax_tts: {
    name: "音频配置",
    desc: "统一配置系统音频合成与声音克隆服务；启用后用于动画视频与数字人视频的配音。",
    fields: [
      ["base_url", "音频服务地址"],
      ["api_key", "API Key", "password"],
      ["group_id", "分组 ID（可选，新版密钥请留空）"],
      ["model", "音频合成模型", "minimax_model"],
      ["voice_id", "默认克隆音色 ID（可选，也可下方上传音频克隆）"],
      ["voice_name", "默认音色名称（可选）"],
    ],
  },
  wechat: {
    name: "微信公众号",
    desc: "配置微信公众平台默认 AppID / AppSecret（服务端直连官方 API）。保存后可在「账号与授权」接入多个公众号，支持继承本组默认密钥或逐号独立配置。",
    fields: [
      ["app_id", "默认 AppID"],
      ["app_secret", "默认 AppSecret", "password"],
      ["author", "默认作者名（最多 8 字，可选）"],
    ],
  },
  oss: {
    name: "对象存储 OSS",
    desc: "对接阿里云 OSS / 腾讯云 COS / S3 兼容私有数据桶，统一托管视频、封面、图文配图、知识库原件、客户附件与数据库异地快照；保持历史本地文件无缝双读兼容。",
    fields: [
      ["provider", "对象存储厂商", "oss_provider"],
      ["bucket", "Bucket 数据桶名称"],
      ["endpoint", "公网 Endpoint（外网访问地域域名）"],
      ["internal_endpoint", "内网 Endpoint（同地域免流量直连，可选）"],
      ["public_domain", "自定义 CDN / 绑定域名（可选）"],
      ["region", "所属地域 Region（可选，留空自动推断）"],
      ["prefix", "对象路径前缀（默认 acq）"],
      ["access_key_id", "AccessKey ID / SecretId"],
      ["access_key_secret", "AccessKey Secret / SecretKey", "password"],
    ],
  },
  executor: {
    name: "发布执行器",
    desc: "1:1 本机伴生模式：每位操作者在个人电脑运行本机执行端，此处仅配置定时调度窗口、安全开关与安装包地址。",
    fields: [
      ["prepublish_lead_minutes", "提前推草稿提前量（分钟）", "int"],
      ["catchup_minutes", "超时追发窗口（分钟）", "int"],
      ["preflight_minutes", "到期预检提前量（分钟）", "int"],
      ["draft_retry_max", "推草稿最大重试次数", "int"],
      ["draft_retry_interval_minutes", "推草稿重试间隔（分钟）", "int"],
      ["account_active_probe_interval_minutes", "业务账号空闲主动探活间隔（分钟，30–1440）", "int"],
    ],
  },
  discovery: {
    name: "作品推荐规则",
    desc: "按抖音、小红书、视频号三大平台体量分别维护推荐参考阈值；切换平台动态展示与调整，保存后全站打分立即生效（不调用外部平台）。",
    fields: [
      ["denom_floor", "倍数分母下限", "number"],
      ["min_mult", "推荐最低倍数", "number"],
      ["min_likes_candidate", "倍数推荐最低点赞", "number"],
      ["likes_high", "高赞阈值（大于）", "number"],
      ["likes_mid", "普通点赞阈值（大于）", "number"],
      ["low_fan_min_likes", "低粉高赞最低点赞（大于）", "number"],
      ["low_fan_ratio", "低粉高赞比例（赞/粉，大于）", "number"],
      ["traffic_high", "高评赞比（0—1）", "number"],
      ["traffic_mid", "中评赞比（0—1）", "number"],
      ["min_comments", "评赞比最低评论数", "number"],
      ["rise_delta", "起量最低涨赞", "number"],
      ["rise_new_likes", "新作起量最低点赞", "number"],
      ["rise_mult", "新作起量最低倍数", "number"],
      ["rise_hours", "新作起量小时数", "number"],
      ["stale_days", "推荐保鲜天数", "number"],
    ],
  },
  rules: {
    name: "审稿规则",
    desc: "超过重合度上限时，须改稿后才能批准。其他自动检查与人工复核规则见下方。",
    fields: [
      ["overlap_min", "连续相同字符数下限（字）", "number"],
      ["overlap_max", "允许的最高重合度（%）", "number"],
    ],
  },
};
function resolveSettingsTab(initialTab?: string) {
  if (initialTab === "chanjing_agent") return "framevideo";
  if (initialTab && AI_SUBTAB_KEY_SET.has(initialTab)) return "model";
  return initialTab && CONFIG[initialTab] ? initialTab : "model";
}
function resolveAiSubTab(initialTab?: string): "model" | "copywriting" | "vision" | "image_generation" {
  if (initialTab === "copywriting" || initialTab === "vision" || initialTab === "image_generation") return initialTab;
  return "model";
}

export default function SettingsPage(c: Ctx & { initialTab?: string }) {
  const [settings, setSettings] = useState<Row | null>(null),
    [tab, setTab] = useState(() => resolveSettingsTab(c.initialTab)),
    [aiSubTab, setAiSubTab] = useState<"model" | "copywriting" | "vision" | "image_generation">(() => resolveAiSubTab(c.initialTab)),
    [busy, setBusy] = useState(false),
    [schema,setSchema] = useState<Row|null>(null),
    [syncPreview,setSyncPreview] = useState<Row|null>(null),
    [librarySchema,setLibrarySchema] = useState<Row|null>(null),
    [nodesInfo,setNodesInfo] = useState<Row|null>(null),
    [pairCmd,setPairCmd] = useState<Row|null>(null),
    [nodeLabel,setNodeLabel] = useState(""),
    [deployConfig,setDeployConfig] = useState<Row|null>(null),
    [customUrls,setCustomUrls] = useState<Record<string,string>>({}),
    [videoRuntime, setVideoRuntime] = useState<RuntimeStatus>("checking"),
    [agentRuntime, setAgentRuntime] = useState<RuntimeStatus>("checking"),
    [connectionCheck, setConnectionCheck] = useState<Record<string, { message: string; error?: boolean } | null>>({}),
    [discoveryPlat, setDiscoveryPlat] = useState<"douyin" | "xiaohongshu" | "wechat_channels">("douyin"),
    [discoveryDraft, setDiscoveryDraft] = useState<Record<string, Record<string, string>>>(() => buildDiscoveryDraft(null)),
    [discoveryVerify, setDiscoveryVerify] = useState<Row | null>(null),
    [verifyingDiscovery, setVerifyingDiscovery] = useState(false),
    [ossMigrateInfo, setOssMigrateInfo] = useState<Row | null>(null),
    [ossCleanupLocal, setOssCleanupLocal] = useState(false),
    [ossBackupResult, setOssBackupResult] = useState<Row | null>(null),
    [ossActionBusy, setOssActionBusy] = useState(false);
  const isChanjing = tab === "framevideo";
  const isAiModelTab = tab === "model";
  const activeAiSpec = AI_MODEL_SUBTABS.find((s) => s.key === aiSubTab) || AI_MODEL_SUBTABS[0];
  const effectiveSection = isAiModelTab ? activeAiSpec.key : tab;
  const activeFields = isAiModelTab ? activeAiSpec.fields : CONFIG[tab].fields;
  useEffect(() => {
    if (settings?.discovery) {
      setDiscoveryDraft(buildDiscoveryDraft(settings.discovery));
    }
  }, [settings?.discovery]);
  useEffect(() => {
    if (c.initialTab === "chanjing_agent" || (c.initialTab && (CONFIG[c.initialTab] || AI_SUBTAB_KEY_SET.has(c.initialTab)))) {
      setTab(resolveSettingsTab(c.initialTab));
      if (AI_SUBTAB_KEY_SET.has(c.initialTab)) setAiSubTab(resolveAiSubTab(c.initialTab));
    }
  }, [c.initialTab]);
  const loadNodes = () => api("/ops/nodes").then(setNodesInfo).catch(() => {});
  const loadDeployConfig = () =>
    api<Row>("/ops/agent/deploy-config")
      .then((res) => {
        setDeployConfig(res);
        setCustomUrls(res.custom_urls || {});
      })
      .catch(() => {});
  useEffect(() => {
    api("/settings")
      .then(setSettings)
      .catch((e) => c.notify(getError(e)));
    loadNodes();
    loadDeployConfig();
  }, [c.version]);
  useEffect(() => {
    if (!isChanjing) return;
    const controller = new AbortController();
    setVideoRuntime("checking");
    setAgentRuntime("checking");
    api<Record<string, boolean | undefined>>(
      "/assets/pixel/config", { signal: controller.signal },
    )
      .then(config => {
        if (controller.signal.aborted) return;
        setVideoRuntime(config.framevideo_runtime_ready ? "ready" : "missing");
        setAgentRuntime(config.chanjing_agent_runtime_ready ? "ready" : "missing");
      })
      .catch(() => {
        if (controller.signal.aborted) return;
        setVideoRuntime("error");
        setAgentRuntime("error");
      });
    return () => controller.abort();
  }, [tab, isChanjing, c.version]);
  async function checkFramevideoConnection() {
    setBusy(true);
    setConnectionCheck(previous => ({
      ...previous,
      [tab]: { message: "正在验证已保存的数字人统一凭据（开放平台直连 + Agent MCP）…" },
    }));
    try {
      const [directRes, agentRes] = await Promise.allSettled([
        post("/settings/framevideo/check", {}),
        post("/settings/chanjing-agent/check", {}),
      ]);
      const directOk = directRes.status === "fulfilled" && directRes.value?.ok === true;
      const agentOk = agentRes.status === "fulfilled" && agentRes.value?.ok === true;
      const directErr = directRes.status === "rejected"
        ? getError(directRes.reason)
        : directOk ? "" : "未能验证数字人开放平台直连，请重试。";
      const agentErr = agentRes.status === "rejected"
        ? getError(agentRes.reason)
        : agentOk ? "" : "未能验证数字人 Agent MCP 连接，请重试。";
      if (directOk) {
        api("/settings").then(setSettings).catch(() => {});
      }
      if (directOk && agentOk) {
        setConnectionCheck(previous => ({
          ...previous,
          [tab]: { message: "数字人连接测试通过（开放平台直连正常 · 禅境音频已核验 · Agent MCP 正常）" },
        }));
      } else {
        const parts = [
          directOk ? "开放平台直连正常" : `开放平台直连失败：${directErr}`,
          agentOk ? "Agent MCP 正常" : `Agent MCP 失败：${agentErr}`,
        ];
        setConnectionCheck(previous => ({
          ...previous,
          [tab]: { message: parts.join("；"), error: true },
        }));
      }
    } finally {
      setBusy(false);
    }
  }
  async function checkWechatConnection() {
    setBusy(true);
    setConnectionCheck(previous => ({
      ...previous,
      wechat: { message: "正在测试已保存的微信公众号 AppID / AppSecret 与草稿箱权限…" },
    }));
    try {
      const res = await post("/settings/wechat/check", {});
      setConnectionCheck(previous => ({
        ...previous,
        wechat: {
          message: `微信公众号接口连通正常（当前草稿箱已有 ${res?.draft_count ?? 0} 篇草稿）`,
        },
      }));
    } catch (err) {
      setConnectionCheck(previous => ({
        ...previous,
        wechat: { message: getError(err), error: true },
      }));
    } finally {
      setBusy(false);
    }
  }
  async function checkOssConnection() {
    setBusy(true);
    setConnectionCheck(previous => ({
      ...previous,
      oss: { message: "正在执行数据桶闭环读写探针（写入 → 读取校验 → 签名链接 → 清理探针）…" },
    }));
    try {
      const formEl = document.querySelector("form.settings-form") as HTMLFormElement | null;
      const override: Row = {};
      if (formEl) {
        const fd = new FormData(formEl);
        for (const k of ["provider", "bucket", "endpoint", "internal_endpoint", "public_domain", "region", "prefix", "access_key_id"]) {
          const val = fd.get(k);
          if (val !== null) override[k] = String(val).trim();
        }
        const rawSecret = String(fd.get("access_key_secret") || "").trim();
        if (rawSecret) override.access_key_secret = rawSecret;
        override.path_style = fd.get("path_style") === "on";
      }
      const res = await post("/settings/oss/test", override);
      const providerNames: Record<string, string> = {
        aliyun_oss: "阿里云 OSS (V1 原生签名)",
        tencent_cos: "腾讯云 COS (SigV4)",
        s3_compatible: "S3 兼容存储 (SigV4)",
      };
      setConnectionCheck(previous => ({
        ...previous,
        oss: {
          message: `OSS 读写连接测试通过：${providerNames[res.provider] || res.provider} · Bucket「${res.bucket}」· 地域 ${res.region} · 签名域名 ${res.presigned_host} · 耗时 ${res.latency_ms}ms`,
        },
      }));
    } catch (err) {
      setConnectionCheck(previous => ({
        ...previous,
        oss: { message: getError(err), error: true },
      }));
    } finally {
      setBusy(false);
    }
  }
  async function scanOrRunOssMigration(apply: boolean) {
    setOssActionBusy(true);
    try {
      const res = await post("/settings/oss/migrate", {
        apply,
        cleanup_local: apply ? ossCleanupLocal : false,
      });
      setOssMigrateInfo(res);
      if (apply) {
        c.notify(`已完成存量迁移：共同步 ${res?.migrated_count ?? 0} 个媒体文件至 OSS 数据桶`);
      }
    } catch (err) {
      c.notify(getError(err));
    } finally {
      setOssActionBusy(false);
    }
  }
  async function runOssDatabaseBackup() {
    setOssActionBusy(true);
    try {
      const res = await post("/settings/oss/backup", {});
      setOssBackupResult(res);
      c.notify(`数据库异地备份已上传至 OSS：${res?.object_key}`);
    } catch (err) {
      c.notify(getError(err));
    } finally {
      setOssActionBusy(false);
    }
  }
  async function verifyDiscoveryRulesLive() {
    setVerifyingDiscovery(true);
    try {
      const res = await post("/discovery/verify", {});
      setDiscoveryVerify(res);
      c.notify(res?.ok ? "三平台作品推荐与低粉筛选规则连通测试通过" : "部分平台规则连通检查未通过，请查看下方详情");
    } catch (err) {
      c.notify(getError(err));
    } finally {
      setVerifyingDiscovery(false);
    }
  }
  async function clearCredentials() {
    setBusy(true);
    try {
      await c.run(async () => {
        const clear: Row = {};
        for (const [key, , type] of activeFields) {
          if (type === "password") clear[key] = null;
        }
        setSettings(await api("/settings", {
          method: "PUT",
          body: JSON.stringify({ [effectiveSection]: clear }),
        }));
        if (isChanjing) setConnectionCheck(previous => ({ ...previous, [tab]: null }));
      }, "该分组凭证已清除");
    } finally {
      setBusy(false);
    }
  }
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setBusy(true);
    const form = e.currentTarget;
    const f = new FormData(form),
      data: Row = {};
    if (tab !== "discovery") {
      activeFields.forEach(([key, , type]) => {
        const v = f.get(key) as string;
        if (type === "password") {
          if (v) data[key] = v;
        } else if (type === "int") {
          data[key] = Math.round(Number(v));
        } else if (type === "float") {
          data[key] = Number(v);
        } else data[key] = key === "overlap_max" ? Number(v) / 100 : type === "number" ? Number(v) : v;
      });
    }
    if (isChanjing || isAiModelTab || ["collection","feishu","minimax_tts","wechat","oss"].includes(tab)) data.enabled = f.get("enabled") === "on";
    if (isAiModelTab && effectiveSection === "copywriting") data.stage2_enabled = f.get("stage2_enabled") === "on";
    if (tab === "collection") {
      data.backup_enabled = f.get("backup_enabled") === "on";
      const lowFanRules: Row = {};
      for (const [plat] of LOW_FAN_PLATFORMS) {
        const defs = DEFAULT_LOW_FAN_RULES[plat];
        const parseNonNegInt = (name: string, fallback: number) => {
          const raw = f.get(name);
          if (raw === null || String(raw).trim() === "") return fallback;
          const n = Math.round(Number(raw));
          return Number.isFinite(n) && n >= 0 ? n : fallback;
        };
        const parseNonNegFloat = (name: string, fallback: number) => {
          const raw = f.get(name);
          if (raw === null || String(raw).trim() === "") return fallback;
          const n = Number(raw);
          return Number.isFinite(n) && n >= 0 ? Math.round(n * 10000) / 10000 : fallback;
        };
        lowFanRules[plat] = {
          min_likes: parseNonNegInt(`low_fan_${plat}_min_likes`, defs.min_likes),
          min_comments: parseNonNegInt(`low_fan_${plat}_min_comments`, defs.min_comments),
          max_followers: parseNonNegInt(`low_fan_${plat}_max_followers`, defs.max_followers),
          min_like_fan_ratio: parseNonNegFloat(`low_fan_${plat}_min_like_fan_ratio`, defs.min_like_fan_ratio),
        };
      }
      data.low_fan_rules = lowFanRules;
    }
    if (tab === "discovery") {
      const platformRules: Row = {};
      for (const [plat] of LOW_FAN_PLATFORMS) {
        const defs = DEFAULT_DISCOVERY_RULES_BY_PLATFORM[plat];
        const draftPlat = discoveryDraft[plat] || {};
        const parsedPlat: Row = {};
        for (const [fieldKey, defVal] of Object.entries(defs)) {
          const raw = draftPlat[fieldKey];
          const n = raw === undefined || String(raw).trim() === "" ? defVal : Number(raw);
          if (!Number.isFinite(n)) {
            parsedPlat[fieldKey] = defVal;
          } else if (DISCOVERY_INTEGER_KEYS.has(fieldKey)) {
            parsedPlat[fieldKey] = Math.round(n);
          } else {
            parsedPlat[fieldKey] = Math.round(n * 10000) / 10000;
          }
        }
        platformRules[plat] = parsedPlat;
      }
      data.platform_rules = platformRules;
    }
    if (tab === "wechat") {
      data.enable_freepublish = f.get("enable_freepublish") === "on";
      data.need_open_comment = f.get("need_open_comment") === "on";
    }
    if (tab === "oss") {
      data.direct_upload = f.get("direct_upload") === "on";
      data.path_style = f.get("path_style") === "on";
    }
    if (tab === "executor") {
      data.allow_client_local = f.get("allow_client_local") === "on";
      data.allow_interaction_write = f.get("allow_interaction_write") === "on";
      data.allow_account_hard_delete = f.get("allow_account_hard_delete") === "on";
      data.account_active_probe_enabled = f.get("account_active_probe_enabled") === "on";
    }
    const payload = isChanjing
      ? {
          framevideo: data,
          chanjing_agent: { enabled: Boolean(data.enabled) },
        }
      : { [effectiveSection]: data };
    const result = await c.run(async () => {
      const s = await api("/settings", {
        method: "PUT",
        body: JSON.stringify(payload),
      });
      setSettings(s);
      return s;
    }, isChanjing ? `${CONFIG[tab].name}设置已保存` : isAiModelTab ? `${activeAiSpec.name}设置已保存` : "配置已保存；保存不代表外部连接验证成功");
    if (result) {
      form.reset();
      setSchema(null);
      setSyncPreview(null);
      setLibrarySchema(null);
      if (isChanjing) setConnectionCheck(previous => ({ ...previous, [tab]: null }));
    }
    setBusy(false);
  }
  return (
    <>
      <Notice>
        仅管理员可读取和修改本页。API
        Key和访问令牌加密保存，页面只显示是否已配置；留空保留原密钥。
      </Notice>
      <div className="settings-layout">
        <div className="settings-nav">
          {Object.entries(CONFIG).map(([k, v]) => (
            <button
              key={k}
              className={tab === k ? "active" : ""}
              onClick={() => setTab(k)}
            >
              {v.name}
              <ChevronRight size={14} />
            </button>
          ))}
        </div>
        <Card title={CONFIG[tab].name} subtitle={CONFIG[tab].desc}>
          {settings ? (
            <form
              key={tab === "discovery" ? "discovery-form" : effectiveSection + JSON.stringify(isChanjing ? [settings.framevideo, settings.chanjing_agent] : settings[effectiveSection])}
              onSubmit={submit}
              className="settings-form"
            >
              {isAiModelTab && (
                <div
                  data-testid="ai-model-category-tabs"
                  style={{
                    display: "grid",
                    gap: 10,
                    padding: "12px 14px",
                    borderRadius: 10,
                    background: "var(--surface-soft, #f8fafc)",
                    border: "1px solid var(--line, #e2e8f0)",
                  }}
                >
                  <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(160px, 1fr))", gap: 8 }}>
                    {AI_MODEL_SUBTABS.map((spec) => {
                      const sec = settings[spec.key] || {};
                      const active = aiSubTab === spec.key;
                      const isReady = Boolean(sec.enabled && sec.model && sec.api_key_configured);
                      const isHybridReady = Boolean(
                        spec.key === "copywriting" &&
                        isReady &&
                        sec.stage2_enabled &&
                        sec.stage2_model &&
                        (sec.stage2_api_key_configured || sec.api_key_configured),
                      );
                      const statusText = isHybridReady
                        ? `${sec.model} → ${sec.stage2_model}`
                        : isReady
                          ? String(sec.model)
                          : spec.key === "model" || spec.key === "image_generation"
                            ? (sec.model ? `${sec.model}（未启用）` : "未配置")
                            : "复用通用主模型";
                      return (
                        <button
                          key={spec.key}
                          type="button"
                          data-testid={`ai-subtab-${spec.key}`}
                          onClick={() => setAiSubTab(spec.key)}
                          style={{
                            textAlign: "left",
                            padding: "10px 12px",
                            borderRadius: 8,
                            border: active ? "1.5px solid #2563eb" : "1px solid #cbd5e1",
                            background: active ? "#eff6ff" : "#ffffff",
                            color: active ? "#1e3a8a" : "#334155",
                            cursor: "pointer",
                            display: "grid",
                            gap: 4,
                          }}
                        >
                          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 6 }}>
                            <strong style={{ fontSize: 13 }}>{spec.shortLabel}</strong>
                            <span
                              style={{
                                width: 8,
                                height: 8,
                                borderRadius: "50%",
                                background: isReady ? "#16a34a" : "#94a3b8",
                                flexShrink: 0,
                              }}
                            />
                          </div>
                          <span
                            style={{
                              fontSize: 11.5,
                              color: isReady ? "#15803d" : "#64748b",
                              overflow: "hidden",
                              textOverflow: "ellipsis",
                              whiteSpace: "nowrap",
                            }}
                            title={statusText}
                          >
                            {statusText}
                          </span>
                        </button>
                      );
                    })}
                  </div>
                  <div className="muted" style={{ fontSize: 12, lineHeight: 1.55 }} data-testid="ai-subtab-desc">
                    <strong>{activeAiSpec.name}：</strong>
                    {activeAiSpec.desc}
                  </div>
                </div>
              )}
              {tab === "discovery" && (
                <div
                  data-testid="discovery-platform-tabs"
                  style={{
                    display: "grid",
                    gap: 10,
                    padding: "12px 14px",
                    borderRadius: 10,
                    border: "1px solid var(--border, #e2e8f0)",
                    background: "#f8fafc",
                    marginBottom: 4,
                  }}
                >
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <div style={{ display: "inline-flex", gap: 6, flexWrap: "wrap" }} role="tablist" aria-label="选择媒体平台规则">
                      {LOW_FAN_PLATFORMS.map(([plat, label]) => {
                        const active = discoveryPlat === plat;
                        return (
                          <button
                            key={plat}
                            type="button"
                            role="tab"
                            aria-selected={active}
                            data-testid={`discovery-plat-tab-${plat}`}
                            className={active ? "primary" : ""}
                            style={{ padding: "6px 14px", fontSize: 13 }}
                            onClick={() => setDiscoveryPlat(plat as "douyin" | "xiaohongshu" | "wechat_channels")}
                          >
                            {label}
                          </button>
                        );
                      })}
                    </div>
                    <div style={{ display: "inline-flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
                      <button
                        type="button"
                        className="text-button"
                        style={{ fontSize: 12 }}
                        onClick={() => {
                          const defs = DEFAULT_DISCOVERY_RULES_BY_PLATFORM[discoveryPlat];
                          setDiscoveryDraft((prev) => ({
                            ...prev,
                            [discoveryPlat]: Object.fromEntries(Object.entries(defs).map(([k, v]) => [k, String(v)])),
                          }));
                          c.notify(`已填入${LOW_FAN_PLATFORMS.find(([p]) => p === discoveryPlat)?.[1] || ""}推荐默认值，请点击「保存设置」生效`);
                        }}
                      >
                        填入当前平台推荐值
                      </button>
                      <button
                        type="button"
                        className="text-button"
                        style={{ fontSize: 12 }}
                        onClick={() => {
                          setDiscoveryDraft(buildDiscoveryDraft(null));
                          c.notify("已恢复抖音 / 小红书 / 视频号三平台全部推荐默认值，请点击「保存设置」生效");
                        }}
                      >
                        三平台全部恢复推荐值
                      </button>
                      <button
                        type="button"
                        className="text-button"
                        style={{ fontSize: 12 }}
                        onClick={() => setTab("collection")}
                      >
                        采集入库低粉筛选配置 →
                      </button>
                    </div>
                  </div>
                  <div className="muted" style={{ fontSize: 12, lineHeight: 1.5 }} data-testid="discovery-platform-hint">
                    <strong>{LOW_FAN_PLATFORMS.find(([p]) => p === discoveryPlat)?.[1]}当前规则：</strong>
                    {DISCOVERY_PLATFORM_HINTS[discoveryPlat]}（切换上方平台即可分别查看与微调全部 15 项参数，点一次「保存设置」会同步保存三平台配置。）
                  </div>
                </div>
              )}
              {activeFields.map(([key, label, type]) => {
                if (tab === "discovery") {
                  const isIntField = DISCOVERY_INTEGER_KEYS.has(key);
                  const currentVal = discoveryDraft[discoveryPlat]?.[key] ?? String(DEFAULT_DISCOVERY_RULES_BY_PLATFORM[discoveryPlat]?.[key] ?? "");
                  return (
                    <Field key={`${discoveryPlat}-${key}`} label={label}>
                      <input
                        id={`sys-setting-discovery-${key}`}
                        data-testid={`discovery-input-${key}`}
                        name={key}
                        type="number"
                        step={isIntField ? "1" : "any"}
                        min={key === "stale_days" || key === "rise_hours" ? 1 : 0}
                        max={key === "traffic_high" || key === "traffic_mid" ? 1 : 100000000}
                        value={currentVal}
                        onChange={(ev) => {
                          const nextVal = ev.target.value;
                          setDiscoveryDraft((prev) => ({
                            ...prev,
                            [discoveryPlat]: {
                              ...(prev[discoveryPlat] || {}),
                              [key]: nextVal,
                            },
                          }));
                        }}
                      />
                    </Field>
                  );
                }
                const fullLabel =
                  label +
                  (type === "password"
                    ? (settings[effectiveSection]?.[key + "_configured"] || (isChanjing && settings.chanjing_agent?.[key + "_configured"]))
                      ? " · 已配置"
                      : " · 未配置"
                    : "");
                const wechatTip =
                  tab === "wechat" && key === "app_id"
                    ? "AppID 寻找位置：登录微信公众平台（https://mp.weixin.qq.com）→ 左侧菜单「设置与开发 → 基本配置」→「公众号开发信息」区域 → 复制「开发者ID(AppID)」（以 wx 开头）。"
                    : tab === "wechat" && key === "app_secret"
                      ? "AppSecret 寻找位置：登录微信公众平台（https://mp.weixin.qq.com）→ 左侧菜单「设置与开发 → 基本配置」→「公众号开发信息」→「开发者密码(AppSecret)」点击「启用 / 重置」并管理员扫码验证后复制保存（仅生成时明文展示一次）；同时记得在同一页「IP白名单」添加本系统服务器出口 IP。"
                      : "";
                const control = type === "auth_mode" ? <select name={key} defaultValue={settings[tab]?.auth_mode||'app'}><option value="app">应用 App ID / App Secret</option><option value="cli">本机已授权飞书 CLI（无需复制密钥）</option></select> : type === "director_reasoning_effort" ? <select id={`sys-setting-${effectiveSection}-${key}`} name={key} defaultValue={settings[effectiveSection]?.[key] || "auto"}><option value="auto">自动分级（推荐 · 标准编排用中思考，深度定制与校准用高思考）</option><option value="high">高思考（high · 创意规划与复杂动画最强，耗时略增）</option><option value="medium">中思考（medium · 兼顾分镜质量与生成速度）</option><option value="low">低思考（low · 快速响应，仅基础分镜推理）</option></select> : type === "oss_provider" ? <select id={`sys-setting-${tab}-${key}`} name={key} defaultValue={settings.oss?.provider || "auto"}><option value="auto">自动识别（按 Endpoint 自动匹配阿里云 OSS / 腾讯云 COS / S3）</option><option value="aliyun_oss">阿里云 OSS（原生 V1 签名）</option><option value="tencent_cos">腾讯云 COS（AWS SigV4 兼容）</option><option value="s3_compatible">通用 S3 兼容（华为云 OBS / 火山 TOS / MinIO / R2）</option></select> : type === "tikhub_base_url" ? <select name={key} defaultValue={settings[tab]?.base_url || "https://api.tikhub.dev"}><option value="https://api.tikhub.dev">https://api.tikhub.dev（中国大陆加速线路，推荐）</option><option value="https://api.tikhub.io">https://api.tikhub.io（国际主线路）</option></select> : type === "backup_provider" ? <select name={key} defaultValue={settings[tab]?.backup_provider || "none"}><option value="none">不启用备源（仅使用 TikHub 双线路）</option><option value="justoneapi">JustOneAPI（极致数据 · 支持抖音/小红书）</option><option value="302ai">302.ai 工具 API（支持抖音/小红书）</option></select> : type === "minimax_model" ? <select name={key} defaultValue={settings[tab]?.model || "speech-2.8-hd"}><option value="speech-2.8-hd">高拟真标准版（推荐）</option><option value="speech-2.8-turbo">极速低延迟版</option><option value="speech-02-hd">经典高拟真版</option><option value="speech-02-turbo">经典极速版</option><option value="speech-2.6-hd">标准版 2.6</option><option value="speech-2.6-turbo">极速版 2.6</option></select> : type === "textarea" ? <textarea name={key} rows={5} defaultValue={settings[tab]?.[key] || ''} placeholder={'{"works":{"likes":"点赞数","author_id":"博主关联"}}'} /> : <input
                    id={`sys-setting-${effectiveSection}-${key}`}
                    name={key}
                    type={type === "int" || type === "float" ? "number" : (type || "text")}
                    step={tab === "discovery" || key === "overlap_max" || type === "float" ? "any" : type === "int" ? "1" : undefined}
                    min={key === "overlap_min" ? 2 : key === "overlap_max" ? 0 : key === "draft_retry_interval_minutes" ? 1 : key === "account_active_probe_interval_minutes" ? 30 : type === "int" ? 0 : undefined}
                    max={tab === "rules" ? 100 : key === "draft_retry_max" ? 20 : key === "draft_retry_interval_minutes" ? 120 : type === "int" ? 1440 : undefined}
                    required={tab === "rules"}
                    autoComplete={type === "password" ? "new-password" : "off"}
                    defaultValue={
                      key === "overlap_max" ? Number(((settings.rules?.overlap_max ?? .08) * 100).toPrecision(15))
                      : key === "overlap_min" ? (settings.rules?.overlap_min ?? 8)
                      : type === "password" ? "" : ((isChanjing && key === "app_id" ? (settings.framevideo?.app_id || settings.chanjing_agent?.app_id || "") : settings[effectiveSection]?.[key]) ?? (key === "base_url" && tab === "collection" ? "https://api.tikhub.dev" : key === "base_url" && tab === "minimax_tts" ? "https://api.minimaxi.com/v1" : key === "prefix" && tab === "oss" ? "acq" : key === "daily_budget" ? 100 : key === "prepublish_lead_minutes" ? 120 : key === "catchup_minutes" || key === "preflight_minutes" ? 30 : key === "draft_retry_max" ? 3 : key === "draft_retry_interval_minutes" ? 10 : key === "account_active_probe_interval_minutes" ? 60 : ""))
                    }
                    placeholder={
                      type === "password"
                        ? "留空保留原值，输入新值替换"
                        : isAiModelTab && key === "model"
                          ? activeAiSpec.modelPlaceholder
                          : isAiModelTab && key === "stage2_model"
                            ? "例如 claude-sonnet-5-6（推荐去 AI 味脱稿成文模型）"
                            : isAiModelTab && (key === "base_url" || key === "stage2_base_url")
                              ? "例如 https://api.apikey.fan/v1"
                            : key === "backup_base_url"
                              ? "例如 https://api.justoneapi.com 或 https://api.302.ai（留空自动填充）"
                              : tab === "oss" && key === "bucket"
                                ? "例如 acq-media-prod（腾讯云 COS 请带 APPID 后缀如 acq-1250000000）"
                                : tab === "oss" && key === "endpoint"
                                  ? "例如 oss-cn-beijing.aliyuncs.com 或 cos.ap-shanghai.myqcloud.com"
                                  : tab === "oss" && key === "internal_endpoint"
                                    ? "同云同地域可填内网域名如 oss-cn-beijing-internal.aliyuncs.com，跨云请留空"
                                    : tab === "oss" && key === "public_domain"
                                      ? "已绑定 CNAME/CDN 时填写（如 https://cdn.example.com），未绑定请留空"
                                      : undefined
                    }
                  />;
                if (wechatTip) {
                  return (
                    <div className="field" key={key}>
                      <div className="topic-field-label-row">
                        <label htmlFor={`sys-setting-${tab}-${key}`}>{fullLabel}</label>
                        <span
                          className="topic-field-tip-wrap"
                          tabIndex={0}
                          data-tip-for={`sys-wechat-${key}`}
                          aria-label={`查看${label}获取位置`}
                        >
                          <HelpCircle size={14} className="topic-field-tip-icon" />
                          <span className="topic-field-tip-pop tip-align-left tip-wide" role="tooltip">
                            {wechatTip}
                          </span>
                        </span>
                      </div>
                      {control}
                    </div>
                  );
                }
                return (
                  <Field key={key} label={fullLabel}>
                    {control}
                  </Field>
                );
              })}
              {isAiModelTab && (
                <>
                  <label className="check-row">
                    <input
                      name="enabled"
                      type="checkbox"
                      defaultChecked={Boolean(settings[effectiveSection]?.enabled)}
                    />
                    {activeAiSpec.enableLabel}
                  </label>
                  {effectiveSection === "copywriting" && (
                    <label className="check-row">
                      <input
                        name="stage2_enabled"
                        type="checkbox"
                        defaultChecked={Boolean(settings.copywriting?.stage2_enabled)}
                      />
                      启用两阶段混搭降本方案（阶段 1 拆骨架用上方模型，阶段 2 脱稿成文自动切换为阶段 2 模型如 claude-sonnet-5-6）
                    </label>
                  )}
                </>
              )}
              {['collection','feishu'].includes(tab) && <label className="check-row"><input name="enabled" type="checkbox" defaultChecked={settings[tab]?.enabled}/>{tab==='collection'?'启用采集服务（主源 TikHub）':'启用飞书同步（采集完成后自动同步三表）'}</label>}
              {tab === "collection" && (
                <>
                  <label className="check-row">
                    <input name="backup_enabled" type="checkbox" defaultChecked={Boolean(settings.collection?.backup_enabled)} />
                    启用备用源自动容灾（仅在 TikHub 超时或异常时自动切备源，平时不产生额外调用）
                  </label>
                  <div
                    data-testid="low-fan-rules-settings"
                    style={{
                      display: "grid",
                      gap: 10,
                      padding: "12px 14px",
                      borderRadius: 10,
                      border: "1px solid var(--border, #e2e8f0)",
                      background: "#f8fafc",
                    }}
                  >
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 8, flexWrap: "wrap" }}>
                      <div>
                        <strong style={{ fontSize: 13 }}>低粉爆款筛选配置（按平台体量差异化生效）</strong>
                        <div className="muted" style={{ fontSize: 12, marginTop: 2 }}>
                          选题库勾选「优先筛选小号高赞爆款」后按抖音、小红书、视频号各自阈值在入库前拦截（填 0 不限）；默认开启 20% 阶梯轮循降级（首轮未命中时每轮降低 20% 指标、粉丝上限同步放宽 20%，最多放宽至 20% 质量底线：抖音最低 100 赞/3 评、小红书最低 30 赞/2 评、视频号最低 20 赞/1 评），低互动内容不再零门槛放行。
                        </div>
                      </div>
                      <div style={{ display: "inline-flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
                        <button
                          type="button"
                          className="text-button"
                          style={{ fontSize: 12 }}
                          onClick={() => {
                            for (const [plat] of LOW_FAN_PLATFORMS) {
                              const defs = DEFAULT_LOW_FAN_RULES[plat];
                              const setVal = (id: string, val: number) => {
                                const el = document.getElementById(id) as HTMLInputElement | null;
                                if (el) el.value = String(val);
                              };
                              setVal(`sys-low-fan-${plat}-min-likes`, defs.min_likes);
                              setVal(`sys-low-fan-${plat}-min-comments`, defs.min_comments);
                              setVal(`sys-low-fan-${plat}-max-followers`, defs.max_followers);
                              setVal(`sys-low-fan-${plat}-min-ratio`, defs.min_like_fan_ratio);
                            }
                            c.notify("已填入三平台推荐默认值，请点击「保存设置」生效");
                          }}
                        >
                          填入平台推荐值
                        </button>
                        <button
                          type="button"
                          className="text-button"
                          style={{ fontSize: 12 }}
                          onClick={() => setTab("discovery")}
                        >
                          作品推荐规则（已入库低粉高赞打标）→
                        </button>
                      </div>
                    </div>
                    <div
                      style={{
                        display: "grid",
                        gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))",
                        gap: 10,
                      }}
                    >
                      {LOW_FAN_PLATFORMS.map(([plat, label]) => {
                        const defs = DEFAULT_LOW_FAN_RULES[plat];
                        const rule = settings.collection?.low_fan_rules?.[plat] || defs;
                        return (
                          <div
                            key={plat}
                            data-testid={`low-fan-rule-${plat}`}
                            style={{
                              display: "grid",
                              gap: 8,
                              padding: "10px 12px",
                              borderRadius: 8,
                              border: "1px solid #e2e8f0",
                              background: "#fff",
                            }}
                          >
                            <div>
                              <strong style={{ fontSize: 13, color: "#0f172a", display: "block" }}>{label}</strong>
                              <span className="muted" style={{ fontSize: 11 }}>{defs.hint}</span>
                            </div>
                            <Field label="最低点赞数">
                              <input
                                id={`sys-low-fan-${plat}-min-likes`}
                                name={`low_fan_${plat}_min_likes`}
                                type="number"
                                min={0}
                                max={10000000}
                                step="1"
                                defaultValue={rule.min_likes ?? defs.min_likes}
                              />
                            </Field>
                            <Field label="最低评论数">
                              <input
                                id={`sys-low-fan-${plat}-min-comments`}
                                name={`low_fan_${plat}_min_comments`}
                                type="number"
                                min={0}
                                max={1000000}
                                step="1"
                                defaultValue={rule.min_comments ?? defs.min_comments}
                              />
                            </Field>
                            <Field label="博主粉丝上限">
                              <input
                                id={`sys-low-fan-${plat}-max-followers`}
                                name={`low_fan_${plat}_max_followers`}
                                type="number"
                                min={0}
                                max={100000000}
                                step="1"
                                defaultValue={rule.max_followers ?? defs.max_followers}
                              />
                            </Field>
                            <Field label="最低赞/粉比（0 不限）">
                              <input
                                id={`sys-low-fan-${plat}-min-ratio`}
                                name={`low_fan_${plat}_min_like_fan_ratio`}
                                type="number"
                                min={0}
                                max={1000}
                                step="any"
                                defaultValue={rule.min_like_fan_ratio ?? defs.min_like_fan_ratio}
                              />
                            </Field>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                </>
              )}
              {tab === "minimax_tts" && <label className="check-row">
                <input name="enabled" type="checkbox" defaultChecked={Boolean(settings.minimax_tts?.enabled)} />启用统一音频服务（用于全站视频配音与声音克隆）
              </label>}
              {tab === "wechat" && <>
                <label className="check-row">
                  <input name="enabled" type="checkbox" defaultChecked={Boolean(settings.wechat?.enabled ?? true)} />启用系统默认微信公众号官方 API 配置
                </label>
                <label className="check-row">
                  <input name="enable_freepublish" type="checkbox" defaultChecked={Boolean(settings.wechat?.enable_freepublish)} />默认公众号已通过微信认证，允许自动正式发表（freepublish）
                </label>
                <label className="check-row">
                  <input name="need_open_comment" type="checkbox" defaultChecked={Boolean(settings.wechat?.need_open_comment)} />推送草稿时默认开启文章留言功能
                </label>
                <p className="muted" style={{ fontSize: 12, lineHeight: 1.6 }}>
                  使用前请在微信公众平台「设置与开发 → 基本配置」获取 AppID 与 AppSecret，并将本系统服务器出口 IP 加入「IP 白名单」。
                  未认证订阅号可正常自动推草稿箱（含封面与正文插图）；已认证公众号勾选上方开关后支持定时自动正式发表与自动回填文章链接。
                </p>
              </>}
              {tab === "oss" && <>
                <label className="check-row">
                  <input name="enabled" type="checkbox" defaultChecked={Boolean(settings.oss?.enabled)} />
                  启用对象存储 OSS（新上传与生成的媒体、知识库原件、客户附件自动写入数据桶；历史本地文件自动双读兼容）
                </label>
                <label className="check-row">
                  <input name="direct_upload" type="checkbox" defaultChecked={Boolean(settings.oss?.direct_upload)} />
                  开启浏览器大文件直传 OSS（需在数据桶跨域设置 CORS 放行 PUT；未配置 CORS 时自动无感回退服务端中转）
                </label>
                <label className="check-row">
                  <input name="path_style" type="checkbox" defaultChecked={Boolean(settings.oss?.path_style)} />
                  使用 Path-Style 路径访问（仅自建 MinIO 使用，阿里云 OSS / 腾讯云 COS 请保持不勾选）
                </label>
                <p className="muted" style={{ fontSize: 12, lineHeight: 1.6 }}>
                  推荐将数据桶读写权限设为<strong>私有（Private）</strong>：系统会在核验成员权限后自动签发 15 分钟短期访问地址（302 跳转直出），图片预览、视频拖拽播放与本机执行端拉取素材均不占用业务服务器带宽，且无需配置 CORS 即可预览下载。
                </p>
              </>}
              {isChanjing && <>
                <label className="check-row"><input name="enabled" type="checkbox"
                  defaultChecked={Boolean(settings.framevideo?.enabled || settings.chanjing_agent?.enabled)} />启用数字人</label>
                <p role="status" className="muted">
                  {videoRuntime === "ready" && agentRuntime === "ready"
                    ? "运行主机已就绪，启用后可在待发布任务中选择「数字人」。"
                    : videoRuntime === "missing" || agentRuntime === "missing"
                      ? "运行主机尚未就绪。请检查数字人凭据和渲染环境。"
                      : videoRuntime === "error" || agentRuntime === "error"
                        ? "暂时无法读取运行环境状态，请刷新后重试。"
                        : "正在检查运行主机…"}
                </p>
              </>}
              {tab === 'executor' && <>
                <label className="check-row"><input name="allow_client_local" type="checkbox" defaultChecked={settings.executor?.allow_client_local ?? true}/>允许操作者在个人电脑运行 1:1 本机执行端</label>
                <label className="check-row"><input name="allow_interaction_write" type="checkbox" defaultChecked={Boolean(settings.executor?.allow_interaction_write)}/>允许在运营页外发评论回复与私信（默认关闭，仅受控人工确认触发）</label>
                <label className="check-row"><input name="allow_account_hard_delete" type="checkbox" defaultChecked={Boolean(settings.executor?.allow_account_hard_delete)}/>测试期间允许物理删除业务账号（默认关闭，开启后仅管理员可用，将永久删除账号及关联测试记录）</label>
                <label className="check-row"><input name="account_active_probe_enabled" type="checkbox" defaultChecked={Boolean(settings.executor?.account_active_probe_enabled)}/>启用业务账号空闲低频主动探活（节点在线空闲时按间隔检查平台真实登录态，防静默假在线）</label>
              </>}
              <div className="form-actions start">
                <button className="primary" disabled={busy}>
                  保存设置
                </button>
                {isChanjing && (
                  <button type="button" disabled={busy} onClick={checkFramevideoConnection}>
                    测试连接
                  </button>
                )}
                {tab === "wechat" && (
                  <button type="button" disabled={busy} onClick={checkWechatConnection}>
                    测试微信连通性
                  </button>
                )}
                {tab === "oss" && (
                  <button type="button" data-testid="btn-test-oss" disabled={busy} onClick={checkOssConnection}>
                    测试 OSS 读写连接
                  </button>
                )}
                {tab === "discovery" && (
                  <button
                    type="button"
                    data-testid="btn-verify-discovery-rules"
                    disabled={busy || verifyingDiscovery}
                    onClick={verifyDiscoveryRulesLive}
                  >
                    {verifyingDiscovery ? "正在连通验证…" : "测试规则连通生效"}
                  </button>
                )}
                {activeFields.some(
                  (f) =>
                    f[2] === "password" &&
                    (settings[effectiveSection]?.[f[0] + "_configured"] || (isChanjing && settings.chanjing_agent?.[f[0] + "_configured"])),
                ) && (
                  <button
                    type="button"
                    className="danger action-push"
                    disabled={busy}
                    onClick={clearCredentials}
                  >
                    清除该组凭证
                  </button>
                )}
              </div>
              {isChanjing && (
                <p role={connectionCheck[tab]?.error ? "alert" : "status"}
                  className={connectionCheck[tab]?.error ? "error-text" : "muted"}>
                  {connectionCheck[tab]?.message ?? "测试连接使用已保存的统一凭据，同时验证数字人开放平台直连与 Agent MCP。"}
                </p>
              )}
              {tab === "wechat" && connectionCheck.wechat && (
                <p role={connectionCheck.wechat.error ? "alert" : "status"}
                  className={connectionCheck.wechat.error ? "error-text" : "muted"}>
                  {connectionCheck.wechat.message}
                </p>
              )}
              {tab === "oss" && connectionCheck.oss && (
                <p role={connectionCheck.oss.error ? "alert" : "status"}
                  className={connectionCheck.oss.error ? "error-text" : "muted"}>
                  {connectionCheck.oss.message}
                </p>
              )}
              {tab === "discovery" && discoveryVerify && (
                <div
                  data-testid="discovery-verify-result"
                  style={{
                    display: "grid",
                    gap: 10,
                    padding: "12px 14px",
                    borderRadius: 10,
                    border: `1px solid ${discoveryVerify.ok ? "#86efac" : "#fca5a5"}`,
                    background: discoveryVerify.ok ? "#f0fdf4" : "#fef2f2",
                  }}
                >
                  <div style={{ fontSize: 13, fontWeight: 600, color: discoveryVerify.ok ? "#166534" : "#991b1b" }}>
                    {discoveryVerify.ok ? "✓ " : "✗ "}
                    {discoveryVerify.summary}
                  </div>
                  <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(210px, 1fr))", gap: 10 }}>
                    {LOW_FAN_PLATFORMS.map(([plat, label]) => {
                      const item = discoveryVerify.platforms?.[plat];
                      if (!item) return null;
                      const dr = item.active_discovery_rules || {};
                      const stats = item.db_stats || {};
                      return (
                        <div
                          key={plat}
                          data-testid={`discovery-verify-card-${plat}`}
                          style={{
                            padding: "10px 12px",
                            borderRadius: 8,
                            background: "#fff",
                            border: "1px solid #e2e8f0",
                            fontSize: 12,
                            lineHeight: 1.6,
                          }}
                        >
                          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 4 }}>
                            <strong style={{ color: "#0f172a" }}>{label}</strong>
                            <span style={{ color: item.ok ? "#15803d" : "#b91c1c", fontWeight: 600 }}>
                              {item.ok ? "已连通生效" : "待核查"}
                            </span>
                          </div>
                          <div className="muted">
                            高赞 &gt;{dr.likes_high} · 低粉 &gt;{dr.low_fan_min_likes}/赞粉&gt;{dr.low_fan_ratio} · 评赞 ≥{((dr.traffic_high || 0) * 100).toFixed(1)}%（≥{dr.min_comments}评）· 起量 {dr.rise_hours}h/≥{dr.rise_new_likes}赞 · 保鲜 {dr.stale_days}天
                          </div>
                          <div style={{ marginTop: 4, color: "#334155" }}>
                            探针：推荐命中 {item.discovery_hit_ok ? "✓" : "✗"} · 低质拦截 {item.discovery_miss_ok ? "✓" : "✗"} · 采集过滤 {item.prefilter_pass_ok && item.prefilter_block_ok ? "✓" : "✗"}
                          </div>
                          <div className="muted" style={{ marginTop: 2 }}>
                            当前库内实算：共 {stats.total ?? 0} 条 · 推荐 {stats.recommended ?? 0} · 低粉高赞 {stats.low_fan_hits ?? 0} · 高赞 {stats.high_likes ?? 0} · 高评赞 {stats.high_comment_ratio ?? 0}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </div>
              )}
              {CONFIG[tab].fields.some(([, , type]) => type === "password") && <p className="muted">
                密钥不会回传到浏览器或记录在审计日志中。备份时请保留本机主密钥文件。
              </p>}
            </form>
          ) : (
            <CartoonLoading text="正在加载管理员设置，请稍等…" />
          )}
          {tab === "framevideo" && settings && (
            <>
              <ChanjingPersonSettings revision={c.version} />
              <ChanjingAudioSettings
                framevideoConfig={settings.framevideo}
                run={c.run}
                onSettingsUpdated={setSettings}
              />
            </>
          )}
          {tab === "minimax_tts" && settings && (
            <MiniMaxVoiceSettings
              config={settings.minimax_tts}
              run={c.run}
              onSettingsUpdated={setSettings}
            />
          )}
          {tab === "oss" && settings && (
            <div className="schema-preview" style={{ marginTop: 18, display: "grid", gap: 12 }}>
              <h3 style={{ margin: 0, fontSize: 15 }}>存量媒体迁移与数据库异地备份</h3>
              <p className="muted" style={{ margin: 0, fontSize: 13 }}>
                保存并测试通过数据桶后，可一键扫描并迁移服务器本地历史媒体（视频、封面、配图、知识库原件、客户附件）至 OSS，支持断点续传与幂等跳过；同时可随时将主数据库在线快照压缩归档至数据桶 <code>backups/</code> 目录。
              </p>
              <div className="button-row" style={{ alignItems: "center", flexWrap: "wrap", gap: 10 }}>
                <button
                  type="button"
                  disabled={busy || ossActionBusy}
                  onClick={() => scanOrRunOssMigration(false)}
                >
                  扫描本地待迁移文件
                </button>
                <button
                  type="button"
                  className="primary"
                  disabled={busy || ossActionBusy || !settings.oss?.is_configured}
                  onClick={() => scanOrRunOssMigration(true)}
                >
                  一键迁移存量媒体至 OSS
                </button>
                <button
                  type="button"
                  disabled={busy || ossActionBusy || !settings.oss?.is_configured}
                  onClick={runOssDatabaseBackup}
                >
                  立即备份数据库快照至 OSS
                </button>
              </div>
              <label className="check-row" style={{ fontSize: 13 }}>
                <input
                  type="checkbox"
                  checked={ossCleanupLocal}
                  onChange={(ev) => setOssCleanupLocal(ev.target.checked)}
                />
                存量迁移远端大小校验通过后，同步清理服务器本地旧副本以释放磁盘（默认不勾选，保留双副本过渡）
              </label>
              {ossMigrateInfo && (
                <div
                  style={{
                    padding: "10px 14px",
                    borderRadius: 8,
                    border: "1px solid #cbd5e1",
                    background: "#f8fafc",
                    fontSize: 13,
                    lineHeight: 1.7,
                  }}
                >
                  {ossMigrateInfo.apply ? (
                    <div>
                      <strong>存量迁移完成：</strong>本次成功上传 <strong>{ossMigrateInfo.migrated_count}</strong> 个文件（
                      {((Number(ossMigrateInfo.migrated_bytes || 0)) / 1024 / 1024).toFixed(2)} MB），累计已在 OSS 托管{" "}
                      <strong>{ossMigrateInfo.already_oss_count}</strong> 个文件
                      {ossMigrateInfo.cleaned_local_count ? `，已清理本地副本 ${ossMigrateInfo.cleaned_local_count} 个` : ""}。
                    </div>
                  ) : (
                    <div>
                      <strong>本地扫描结果：</strong>待迁移 <strong>{ossMigrateInfo.pending_count}</strong> 个文件（共{" "}
                      {((Number(ossMigrateInfo.pending_bytes || 0)) / 1024 / 1024).toFixed(2)} MB）· 已在 OSS 托管{" "}
                      <strong>{ossMigrateInfo.already_oss_count}</strong> 个。
                      {ossMigrateInfo.categories && (
                        <div className="muted" style={{ fontSize: 12 }}>
                          明细：媒体资产 {ossMigrateInfo.categories.assets?.pending ?? 0} 个 · 知识图库{" "}
                          {ossMigrateInfo.categories.kb_images?.pending ?? 0} 个 · 知识库原件{" "}
                          {ossMigrateInfo.categories.knowledge_files?.pending ?? 0} 个 · 客户附件{" "}
                          {ossMigrateInfo.categories.crm_files?.pending ?? 0} 个
                        </div>
                      )}
                    </div>
                  )}
                </div>
              )}
              {ossBackupResult && (
                <div
                  style={{
                    padding: "10px 14px",
                    borderRadius: 8,
                    border: "1px solid #86efac",
                    background: "#f0fdf4",
                    fontSize: 13,
                    lineHeight: 1.6,
                    color: "#166534",
                  }}
                >
                  <strong>✓ 云端数据库快照归档成功：</strong>
                  <code>{ossBackupResult.object_key}</code>（
                  {((Number(ossBackupResult.bytes || 0)) / 1024 / 1024).toFixed(2)} MB · SHA-256 前缀{" "}
                  <code>{String(ossBackupResult.sha256 || "").slice(0, 12)}</code>）
                </div>
              )}
            </div>
          )}
          {tab === "rules" && <div className="schema-preview">
            <h3>自动阻塞项</h3>
            <ul>
              <li>如填写了对标逐字稿，系统会去除空格和标点后统计新稿正文中符合连续匹配要求的字符（每个位置只计一次）。重合度为命中字数除以处理后的新稿正文总字数，等于上限可以通过。</li>
              <li>复刻口播的标题与已关联作品的原标题、正文首句与对标逐字稿首句分别比较。去除空格和标点后完全相同，须改写。</li>
              <li>正文和标题均须填写。口播标题最多 16 字，正文按写手设置检查并限制在 2500 字以内。</li>
              <li>涉及数字、政策、产品条款等事实，须核对来源和有效日期。无法核实的具体表述应删除；确认稿件事实状态后再批准。</li>
              <li>口播命中「加微信」「私信领」「扣 1」「关注就送」等导流话术须删除。</li>
            </ul>
            <h3>改稿提示与人工复核</h3>
            <ul>
              <li>系统提示破折号、「评论区」字样和结尾资料钩子。可在结尾说明真实可提供的资料及其用途。</li>
              <li>借鉴标题公式、开场结构和段落作用时，换成可核实的自有案例、经历和表达。人工核对节奏、口播篇幅及未命中的导流变体。</li>
            </ul>
            <a href="https://vcntpxdvgs9d.feishu.cn/docx/M4hxdZV1yoZ1ztxoQtWcXChHnaf" target="_blank" rel="noreferrer">查看飞书讲师原文 ↗</a>
          </div>}
          {tab === "discovery" && <p className="muted">样本不足或缺失数据时不计算对应指标；本人/停用账号不进入对标推荐。所有成员可在素材和使用说明中查看规则，只有管理员可修改。</p>}
          {tab === 'collection' && <div className="schema-preview"><a href="https://docs.tikhub.io/doc-4579297" target="_blank" rel="noreferrer">查看 TikHub 官方说明 ↗</a><p className="muted">当前接入抖音、小红书与视频号。搜索任务自动读取范围内作品评论；不会因错误自动反复请求。每日调用预算是本系统的请求上限，实际计费以服务商账单为准。</p></div>}
          {tab === 'executor' && <div className="schema-preview">
            <ExecutorNodesPanel
              ctx={c}
              nodesInfo={nodesInfo}
              onChanged={(next) => {
                setNodesInfo(next);
                api("/settings").then(setSettings).catch(() => {});
              }}
              embedded
            />
            <div className="button-row" style={{ marginTop: 16 }}>
              <input
                aria-label="自定义执行端名称"
                value={nodeLabel}
                onChange={(e) => setNodeLabel(e.target.value)}
                placeholder="自定义本机执行端名称（如：运营工作电脑）"
                style={{ maxWidth: 260 }}
              />
              <button type="button" onClick={() => c.run(async () => setPairCmd(await post('/ops/nodes/pair-code', { label: nodeLabel.trim() || '本机执行端' })), '已生成本机执行端配对命令')}>生成本机执行端配对命令</button>
            </div>
            {pairCmd && <pre>{pairCmd.command_hint}</pre>}
            <div className="deploy-urls-config">
              <strong>各操作系统 Agent 默认下载地址（留空即使用当前服务内置打包地址）</strong>
              <div className="deploy-urls-grid">
                {Object.entries(deployConfig?.supported_os || {
                  macos_arm64: { label: 'macOS (Apple Silicon / M系列)' },
                  macos_x64: { label: 'macOS (Intel x64)' },
                  windows_x64: { label: 'Windows 10/11 (x64)' },
                  linux_x64: { label: 'Linux (x64)' },
                }).map(([osKey, meta]: [string, any]) => (
                  <Field key={osKey} label={`${meta.label} Agent 下载地址`}>
                    <input
                      aria-label={`Agent下载地址-${osKey}`}
                      value={customUrls[osKey] || ''}
                      onChange={(e) => setCustomUrls((prev) => ({ ...prev, [osKey]: e.target.value }))}
                      placeholder={deployConfig?.default_urls?.[osKey] || ''}
                    />
                  </Field>
                ))}
              </div>
              <div className="form-actions start">
                <button
                  type="button"
                  className="primary"
                  onClick={() =>
                    c.run(async () => {
                      const next = await api('/settings', {
                        method: 'PUT',
                        body: JSON.stringify({ executor: { agent_download_urls: customUrls } }),
                      });
                      setSettings(next);
                      loadDeployConfig();
                    }, '各系统 Agent 下载地址已保存')
                  }
                >
                  保存下载地址
                </button>
                <button
                  type="button"
                  onClick={() =>
                    c.run(async () => {
                      const next = await api('/settings', {
                        method: 'PUT',
                        body: JSON.stringify({ executor: { agent_download_urls: {} } }),
                      });
                      setSettings(next);
                      setCustomUrls({});
                      loadDeployConfig();
                    }, '已清除自定义覆盖，恢复默认打包地址')
                  }
                >
                  恢复默认地址
                </button>
              </div>
            </div>
          </div>}
          {tab === 'feishu' && <div className="schema-preview"><p>当前目标：<a href={settings?.feishu?.url} target="_blank" rel="noreferrer">打开飞书模板 ↗</a></p><div className="button-row"><button disabled={busy} onClick={async()=>{setBusy(true);await c.run(async()=>setSyncPreview(await post('/integrations/feishu/preview',{all_scopes:true,include_library:true})));setBusy(false)}}>预览全部现有数据</button><button disabled={busy||!schema?.ready||!syncPreview||!settings?.feishu?.enabled} onClick={async()=>{setBusy(true);await c.run(()=>post('/integrations/feishu/sync',{all_scopes:true}),'已提交全部范围三表同步，请在选题库任务中查看结果');setBusy(false)}}>同步全部博主、作品和评论</button></div>{syncPreview&&<Notice>三表数据：博主 {syncPreview.counts.authors}、作品 {syncPreview.counts.works}、平台评论 {syncPreview.counts.comments} 条。{syncPreview.library_counts&&<>材料：知识 {syncPreview.library_counts.knowledge}、专属写手 {syncPreview.library_counts.writers}、系统写手 {syncPreview.library_counts.builtin_writers}、稿件 {syncPreview.library_counts.drafts} 条。</>}{syncPreview.notice}</Notice>}<div className="button-row"><button disabled={busy} onClick={async()=>{setBusy(true);await c.run(async()=>{setLibrarySchema(await post('/integrations/feishu/library/prepare',{}));setSchema(await api('/integrations/feishu/schema'))},'材料同步表已检查；保留模板字段和公式');setBusy(false)}}>准备材料同步表</button><button disabled={busy||!schema?.ready||!librarySchema?.ready||!syncPreview||!settings?.feishu?.enabled} onClick={async()=>{setBusy(true);await c.run(()=>post('/integrations/feishu/sync',{all_scopes:true,include_library:true}),'已提交全部数据与材料同步，请在选题库任务中查看结果');setBusy(false)}}>同步全部数据与材料</button></div><p className="muted">材料同步将稿件对应到原有表，并为知识库和写手SKILL补齐专表。包含8个系统写手，保留末级目录、问答、规则与版本；不设置发布、采集或审核触发开关。</p>{librarySchema?.warnings?.map((w:string)=><p className="error-text" key={w}>{w}</p>)}<div className="button-row"><button disabled={busy} onClick={async()=>{setBusy(true);await c.run(async()=>setSchema(await api('/integrations/feishu/schema')));setBusy(false)}}>读取三表与字段</button><button disabled={busy} onClick={async()=>{setBusy(true);await c.run(async()=>setSchema(await post('/integrations/feishu/prepare',{})),'已检查同步字段');setBusy(false)}}>检查并准备同步字段</button></div><p className="muted">先保存授权方式与目标链接，再读取字段。更换目标链接会清除原表ID和字段映射，请重新读取后配置。本机 CLI 使用现有登录凭证；应用模式使用下方密钥。准备操作会为三表补齐缺失的文本列“获客空间ID”“内容结构”；保留已有字段和公式。请为应用开通多维表格读写权限，并授权访问此Base。</p><p className="muted">映射分组：authors（博主）、works（作品）、comments（评论）。字段键可用 title、body、likes、followers、source、author_id、material_id 等；值填写飞书字段名或字段ID。关系字段仅在类型与目标表匹配时写入。</p>{schema&&<><BadgeSchema ready={schema.ready}/>{schema.warnings?.map((w:string)=><p className="error-text" key={w}>{w}</p>)}{Object.entries(schema.tables||{}).map(([k,t]:[string,any])=><div key={k}><strong>{t.name}</strong><p className="muted">{t.fields.length} 个字段 · 已映射 {Object.keys(t.mapping).length} 项</p><pre>{Object.entries(t.mapping).map(([local,field]:[string,any])=>`${local} → ${field.field_name}（类型${field.type}）`).join('\n')}</pre></div>)}</>}</div>}
        </Card>
      </div>
    </>
  );
}

function BadgeSchema({ready}:{ready:boolean}) {return <p className={ready?"badge good":"badge"}>{ready?"三表结构可同步":"请完成目标表与字段配置"}</p>}
