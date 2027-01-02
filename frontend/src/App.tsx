import { Fragment, useCallback, useEffect, useRef, useState } from "react";
import {
  LayoutDashboard,
  Lightbulb,
  ListTodo,
  Users,
  FileCheck,
  Clapperboard,
  CalendarDays,
  ChartNoAxesCombined,
  BookOpen,
  BrainCircuit,
  Settings,
  LogOut,
  Check,
  ChevronRight,
  RefreshCw,
  PanelLeftClose,
  UserCheck,
  ShieldAlert,
  Send,
  Video,
  MessagesSquare,
  Activity,
  Coins,
  Gauge,
  MessageSquareText,
  FolderHeart,
  Briefcase,
  Rocket,
  Compass,
  Sparkles,
  ClipboardPen,
  ArrowUpCircle,
} from "lucide-react";
import {
  AUTH_REQUIRED_EVENT,
  api,
  getLastAuthVerifiedAt,
  markAuthVerified,
  post,
  type Row,
} from "./api";

import { Empty, Card, Badge, Modal, Notice } from "./components/ui";
import CartoonLoading from "./components/CartoonLoading";
import NotificationBell, { type TranscriptQueue } from "./components/NotificationBell";
import {
  AccountHealthProvider,
  EMPTY_ACCOUNT_HEALTH,
  type AccountHealthSummary,
} from "./components/AccountHealthContext";
import ExpiredAccountsHeaderPill from "./components/ExpiredAccountsHeaderPill";
import {
  channelLabel,
  formatHeartbeatAge,
} from "./components/ExecutorNodesPanel";
import AgentDeployModal from "./components/AgentDeployModal";
import AgentUpgradeModal from "./components/AgentUpgradeModal";
import NodeCommandsModal from "./components/NodeCommandsModal";
import { useLocalNodeStatus } from "./components/LocalNodeDeployBanner";
import OnboardingTour, { isTourCompleted } from "./components/OnboardingTour";
import {
  useGlobalDatePickerAutoOpen,
  useGlobalInputDraftCache,
} from "./utils/globalFormEnhancements";
import {
  isDifferentServerOrigin,
  notifyExecutorNodesUpdated,
  probeLocalAgentHealth,
  subscribeExecutorNodesUpdated,
} from "./api";
import Login from "./pages/Login";
import { canUseFeature, clearRowsCache } from "./context";
import Dashboard from "./pages/Dashboard";
import Knowledge from "./pages/Knowledge";
import Writers from "./pages/Writers";
import { type WriterPreference } from "./pages/MaterialWriterDialog";
import SettingsPage from "./pages/SettingsPage";
import PersonalSettingsPage from "./pages/PersonalSettingsPage";
import CreditsAdminPage from "./pages/CreditsAdminPage";
import AiUsagePage from "./pages/AiUsagePage";
import SkillStudioPage from "./pages/SkillStudioPage";
import MyCreditsPage from "./pages/MyCreditsPage";
import UsersPage from "./pages/UsersPage";
import Topics, { type TopicSearchRequest } from "./pages/Topics";
import PendingMaterials from "./pages/PendingMaterials";
import Drafts from "./pages/Drafts";
import Assets from "./pages/Assets";
import Reports from "./pages/Reports";
import Authors from "./pages/Authors";
import Help from "./pages/Help";
import OpsAccounts from "./pages/ops/OpsAccounts";
import OpsChallenges from "./pages/ops/OpsChallenges";
import OpsCalendar from "./pages/ops/OpsCalendar";
import OpsTasks from "./pages/ops/OpsTasks";
import OpsPosts from "./pages/ops/OpsPosts";
import OpsInteractions from "./pages/ops/OpsInteractions";
import OpsMonitors from "./pages/ops/OpsMonitors";
import OpsCorrections from "./pages/ops/OpsCorrections";
import CrmOverview from "./pages/crm/CrmOverview";
import CrmAnalytics from "./pages/crm/CrmAnalytics";
import CrmCustomers from "./pages/crm/CrmCustomers";
import CrmWechatSync from "./pages/crm/CrmWechatSync";
import CrmResources from "./pages/crm/CrmResources";

type SystemKey = "acquisition" | "crm";

const SHARED_TOP_GROUPS = [
  { name: "", items: [["dashboard", "工作台", LayoutDashboard]] },
];
const ACQUISITION_GROUPS = [
  {
    name: "内容生产",
    items: [
      ["materials", "选题库", Lightbulb],
      ["pending-materials", "待处理素材", ListTodo],
      ["drafts", "审稿", FileCheck],
      ["assets", "待发布任务", Clapperboard],
      ["ops-tasks", "发布任务", Send],
      ["ops-calendar", "发布日历", CalendarDays],
      ["ops-posts", "作品与数据", Video],
      ["ops-interactions", "评论与私信", MessagesSquare],
      ["authors", "对标博主", Users],
    ],
  },
  {
    name: "运营",
    items: [
      ["ops-accounts", "账号与授权", UserCheck],
      ["ops-challenges", "授权中心", ShieldAlert],
      ["ops-monitors", "监控与告警", Activity],
      ["ops-corrections", "客户纠错", ClipboardPen],
    ],
  },
  {
    name: "结果",
    items: [
      ["reports", "数据复盘", ChartNoAxesCombined],
    ],
  },
  {
    name: "内容基础",
    items: [
      ["knowledge", "知识库", BookOpen],
      ["writers", "规则管理", BrainCircuit],
      ["help", "使用说明", BookOpen],
    ],
  },
];
const CRM_GROUPS = [
  {
    name: "客户经营",
    items: [
      ["crm-customers", "客户档案与跟进", Users],
      ["crm-overview", "客户看板", Briefcase],
      ["crm-analytics", "经营看板", ChartNoAxesCombined],
    ],
  },
  {
    name: "微信自动化与资料",
    items: [
      ["crm-wechat-sync", "微信与 WorkBuddy 同步", MessageSquareText],
      ["crm-resources", "客户常用资料", FolderHeart],
    ],
  },
  {
    name: "共享基础",
    items: [
      ["knowledge", "知识库", BookOpen],
    ],
  },
];
const MANAGEMENT_GROUPS = [
  {
    name: "管理",
    items: [
      ["users", "用户管理", Users],
      ["credits", "积分管理", Coins],
      ["ai-usage", "功能消耗面板", Gauge],
      ["settings", "系统设置", Settings],
      ["my-credits", "个人积分", Coins],
      ["my-settings", "个人配置", Settings],
    ],
  },
];
// Planned deprecation entries: hidden from sidebar navigation without deleting underlying code/routes
const HIDDEN_ROUTE_ITEMS = [
  ["skill-studio", "Skill 准入中心", BrainCircuit],
];
const ALL = [
  ...SHARED_TOP_GROUPS,
  ...ACQUISITION_GROUPS,
  ...CRM_GROUPS,
  ...MANAGEMENT_GROUPS,
].flatMap((g) => g.items).concat(HIDDEN_ROUTE_ITEMS);

const CRM_PAGE_IDS = new Set([
  "crm-overview",
  "crm-analytics",
  "crm-customers",
  "crm-wechat-sync",
  "crm-resources",
]);
const ACQUISITION_ONLY_PAGE_IDS = new Set([
  "materials",
  "pending-materials",
  "authors",
  "drafts",
  "assets",
  "ops-accounts",
  "ops-challenges",
  "ops-calendar",
  "ops-tasks",
  "ops-posts",
  "ops-interactions",
  "ops-monitors",
  "ops-corrections",
  "reports",
  "writers",
  "help",
]);
const getError = (e: unknown) => (e instanceof Error ? e.message : "操作失败");
function formatClockHms(ms: number): string {
  const d = new Date(ms);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}
function formatQueueTimestamp(ms: number, nowMs: number): string {
  const d = new Date(ms);
  const ref = new Date(nowMs);
  const pad = (n: number) => String(n).padStart(2, "0");
  const hms = `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  const sameDay =
    d.getFullYear() === ref.getFullYear() &&
    d.getMonth() === ref.getMonth() &&
    d.getDate() === ref.getDate();
  return sameDay ? hms : `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${hms}`;
}
function formatElapsedZh(totalSec: number): string {
  const safe = Math.max(0, Math.floor(totalSec));
  if (safe < 60) return `${safe}秒`;
  const mins = Math.floor(safe / 60);
  const remSec = safe % 60;
  if (mins < 60) return `${mins}分${remSec}秒`;
  const hrs = Math.floor(mins / 60);
  const remMin = mins % 60;
  return `${hrs}小时${remMin}分${remSec}秒`;
}
function currentPage() {
  const hash = location.hash.slice(1).split("?")[0];
  if (hash === "needs" || hash === "leads") return "materials";
  if (hash === "schedules") return "ops-tasks";
  if (hash === "crm") return "crm-customers";
  if (hash === "crm-inbox") return "crm-customers";
  if (hash === "local-workshop" || hash === "workshop-create") return "assets";
  return ALL.some(([id]) => id === hash) ? hash : "dashboard";
}
function hashParam(param: string, targetPage: string) {
  return currentPage() === targetPage
    ? new URLSearchParams(location.hash.split("?")[1]).get(param) || undefined
    : undefined;
}
function reportSelection() {
  return hashParam("material", "reports");
}
function materialSelection() {
  const p = currentPage();
  return p === "materials" || p === "pending-materials"
    ? new URLSearchParams(location.hash.split("?")[1]).get("material") || undefined
    : undefined;
}
function knowledgeDirSelection() {
  return hashParam("dir", "knowledge");
}
function crmCustomerSelection() {
  return hashParam("customer", "crm-customers");
}
function crmLevelSelection() {
  return hashParam("level", "crm-customers");
}

export default function App() {
  const [me, setMe] = useState<Row | null>(null),
    [ready, setReady] = useState(false),
    [page, setPage] = useState(currentPage),
    [activeSystem, setActiveSystem] = useState<SystemKey>(() =>
      CRM_PAGE_IDS.has(currentPage()) ? "crm" : "acquisition",
    ),
    [reportMaterialId, setReportMaterialId] = useState(() => reportSelection()),
    [selectedMaterialId, setSelectedMaterialId] = useState(() => materialSelection()),
    [selectedKnowledgeDirId, setSelectedKnowledgeDirId] = useState(() => knowledgeDirSelection()),
    [selectedCrmCustomerId, setSelectedCrmCustomerId] = useState(() => crmCustomerSelection()),
    [selectedCrmLevel, setSelectedCrmLevel] = useState(() => crmLevelSelection()),
    [preferredWriter, setPreferredWriter] = useState<WriterPreference | null>(null),
    [selectedDraftId, setSelectedDraftId] = useState<string>(),
    [selectedScheduleId, setSelectedScheduleId] = useState<string>(),
    [publishDraftId, setPublishDraftId] = useState<string>(),
    [selectedSettingsTab, setSelectedSettingsTab] = useState<string>(),
    [selectedInteractionAccountId, setSelectedInteractionAccountId] = useState<string>(),
    [selectedCorrectionId, setSelectedCorrectionId] = useState<string>(),
    [version, setVersion] = useState(0),
    [error, setError] = useState(""),
    [toast, setToast] = useState(""),
    [collapsed, setCollapsed] = useState(false),
    [execInfo, setExecInfo] = useState<Row | null>(null),
    [execOpen, setExecOpen] = useState(false),
    [execViewScope, setExecViewScope] = useState<"mine" | "all">("mine"),
    [showStaleOfflineNodes, setShowStaleOfflineNodes] = useState(false),
    [removingNodeId, setRemovingNodeId] = useState<string | null>(null),
    [queueStatusFilter, setQueueStatusFilter] = useState<"all" | "unfinished" | "done">("all"),
    [queueTierFilter, setQueueTierFilter] = useState<"all" | "demo" | "final">("all"),
    [localRenderQueue, setLocalRenderQueue] = useState<Row | null>(null),
    [queueNowMs, setQueueNowMs] = useState<number>(() => Date.now()),
    queueServerOffsetMsRef = useRef<number>(0),
    [cancellingRenderId, setCancellingRenderId] = useState(""),
    [deployOpen, setDeployOpen] = useState(false),
    [tourOpen, setTourOpen] = useState(false),
    tourOpenRef = useRef(false),
    prevPageRef = useRef<string | null>(null),
    tourInitUserRef = useRef<string>(""),
    [commandsModalNode, setCommandsModalNode] = useState<{ id: string; name: string } | null>(null),
    [upgradingNodeId, setUpgradingNodeId] = useState<string | null>(null),
    [execUpgradeModal, setExecUpgradeModal] = useState<{ node: Row; plan: Row } | null>(null),
    [notifItems, setNotifItems] = useState<Row[]>([]),
    [notifUnread, setNotifUnread] = useState(0),
    [pendingPublishCount, setPendingPublishCount] = useState(0),
    [pendingMaterialsCount, setPendingMaterialsCount] = useState(0),
    [unreadCorrectionsCount, setUnreadCorrectionsCount] = useState(0),
    [unreadDmCount, setUnreadDmCount] = useState(0),
    [accountHealth, setAccountHealth] = useState<AccountHealthSummary>(EMPTY_ACCOUNT_HEALTH),
    [unreadCommentCount, setUnreadCommentCount] = useState(0),
    [transcriptQueue, setTranscriptQueue] = useState<TranscriptQueue>({
      active_count: 0,
      running_count: 0,
      queued_count: 0,
      syncing_count: 0,
      items: [],
    }),
    [topicSearchReq, setTopicSearchReq] = useState<TopicSearchRequest | null>(null),
    [notifPulse, setNotifPulse] = useState(0),
    [refreshing, setRefreshing] = useState(false),
    [creditBalance, setCreditBalance] = useState<Row | null>(null),
    [creditAlert, setCreditAlert] = useState<Row | null>(null),
    [authNotice, setAuthNotice] = useState(""),
    verifyAuthInflightRef = useRef(false);
  const can = (feature: string) =>
    canUseFeature(me, feature) ||
    (feature === "ops-calendar" && canUseFeature(me, "ops-tasks")) ||
    (feature === "crm-analytics" && canUseFeature(me, "crm-overview"));
  const canManageAccounts = can("ops-accounts") || can("crm-wechat-sync");
  const canAnyCrm =
    can("crm-overview") ||
    can("crm-analytics") ||
    can("crm-customers") ||
    can("crm-wechat-sync") ||
    can("crm-resources");
  const unreadInteractionsCount = unreadDmCount + unreadCommentCount;
  const unreadInteractionsTitle = (() => {
    const parts: string[] = [];
    if (unreadCommentCount > 0) parts.push(`${unreadCommentCount} 条未读评论`);
    if (unreadDmCount > 0) parts.push(`${unreadDmCount} 条未读私信`);
    return parts.length ? `评论与私信（${parts.join(" · ")}）` : "评论与私信";
  })();
  const sessionId = me?.id;
  const triggerRelogin = useCallback((message?: string) => {
    clearRowsCache();
    setMe((prev) => {
      if (prev) {
        setAuthNotice(message || "登录状态已失效，请重新登录");
      }
      return null;
    });
    setError("");
    setCreditAlert(null);
    setExecOpen(false);
    setDeployOpen(false);
    setTourOpen(false);
    setPreferredWriter(null);
  }, []);
  const verifySessionQuietly = useCallback(() => {
    if (verifyAuthInflightRef.current) return;
    if (Date.now() - getLastAuthVerifiedAt() < 2500) return;
    verifyAuthInflightRef.current = true;
    api<Row>("/auth/me", { cache: "no-store", retries: 0 })
      .then((user) => {
        markAuthVerified();
        setMe((current) =>
          current &&
          current.id === user.id &&
          current.role === user.role &&
          current.data_revision === user.data_revision &&
          JSON.stringify(current.features) === JSON.stringify(user.features) &&
          JSON.stringify(current.career) === JSON.stringify(user.career)
            ? current
            : user,
        );
      })
      .catch(() => {
        // 401 is automatically intercepted by api() -> AUTH_REQUIRED_EVENT -> triggerRelogin
      })
      .finally(() => {
        verifyAuthInflightRef.current = false;
      });
  }, []);
  useEffect(() => {
    const onAuthRequired = (evt: Event) => {
      const ce = evt as CustomEvent<{ message?: string }>;
      triggerRelogin(ce.detail?.message);
    };
    window.addEventListener(AUTH_REQUIRED_EVENT, onAuthRequired);
    return () => window.removeEventListener(AUTH_REQUIRED_EVENT, onAuthRequired);
  }, [triggerRelogin]);
  useEffect(() => {
    if (!sessionId) return;
    const onAnyButtonClick = (evt: MouseEvent) => {
      const target = evt.target as Element | null;
      if (!target || target.closest(".simple-login")) return;
      if (target.closest("button, [role='button'], a, input[type='submit'], input[type='button']")) {
        verifySessionQuietly();
      }
    };
    document.addEventListener("click", onAnyButtonClick, true);
    return () => document.removeEventListener("click", onAnyButtonClick, true);
  }, [sessionId, verifySessionQuietly]);
  useGlobalDatePickerAutoOpen();
  useGlobalInputDraftCache(sessionId ? String(sessionId) : "", page);
  const refresh = () => setVersion((v) => v + 1);
  const notify = (s: string) => {
    setToast(s);
    setTimeout(() => setToast(""), 4500);
  };
  const run = async (action: () => Promise<any>, success?: string) => {
    setError("");
    try {
      const result = await action();
      if (success) notify(success);
      refresh();
      return result;
    } catch (e) {
      setError(getError(e));
      return null;
    }
  };
  const triggerExecNodeUpgrade = (node: Row, osKey?: string) =>
    run(async () => {
      const nid = String(node.id || "");
      if (!nid) return;
      setUpgradingNodeId(nid);
      try {
        const res = (await post(`/ops/nodes/${nid}/upgrade`, {
          ...(osKey ? { os_key: osKey } : {}),
          server_url: window.location.origin,
        })) as Row;
        if (res.mode === "gui_installer" || res.mode === "in_place_script") {
          setExecOpen(false);
          setExecUpgradeModal({ node, plan: res });
        } else {
          setExecUpgradeModal(null);
          setExecOpen(false);
          notify(res.message || `本机执行端「${node.name || "本机"}」已完成远程自升级`);
          api<Row>("/ops/nodes")
            .then((next) => {
              setExecInfo(next);
              notifyExecutorNodesUpdated(next);
            })
            .catch(() => {});
          window.setTimeout(() => {
            void probeLocalAgentHealth(true);
            api<Row>("/ops/nodes")
              .then((next) => {
                setExecInfo(next);
                notifyExecutorNodesUpdated(next);
              })
              .catch(() => {});
          }, 4500);
        }
      } finally {
        setUpgradingNodeId(null);
      }
    });
  useEffect(() => {
    api("/auth/me")
      .then((u: Row) => {
        if (!location.hash && u?.role !== "admin" && canUseFeature(u, "help")) {
          history.replaceState(null, "", "#help");
          setPage("help");
        } else if (!location.hash && !canUseFeature(u, "dashboard")) {
          const first = ALL.find(([id]) => canUseFeature(u, id as string));
          if (first) {
            history.replaceState(null, "", "#" + first[0]);
            setPage(first[0] as string);
          }
        }
        setMe(u);
      })
      .catch(() => {})
      .finally(() => setReady(true));
  }, []);
  useEffect(() => {
    if (!sessionId) return;
    let active = true;
    let inFlight = false;
    let controller: AbortController | null = null;
    const refreshPermissions = () => {
      if (document.visibilityState !== "visible" || inFlight) return;
      inFlight = true;
      controller?.abort();
      controller = new AbortController();
      api<Row>("/auth/me", { signal: controller.signal, retries: 1 }).then(user => {
        if (!active) return;
        setMe(current => current && current.id === user.id &&
          current.role === user.role && current.data_revision === user.data_revision &&
          JSON.stringify(current.features) === JSON.stringify(user.features) &&
          JSON.stringify(current.career) === JSON.stringify(user.career) ? current : user);
      }).catch(() => {}).finally(() => {
        inFlight = false;
      });
    };
    refreshPermissions();
    const timer = window.setInterval(refreshPermissions, 15000);
    document.addEventListener("visibilitychange", refreshPermissions);
    return () => {
      active = false;
      controller?.abort();
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", refreshPermissions);
    };
  }, [sessionId, version]);
  useEffect(() => {
    if (!sessionId || me?.role === "admin") {
      setCreditBalance(null);
      return;
    }
    let active = true;
    const fetchBal = () => {
      api<Row>("/credits/my/balance", { cache: "no-store", retries: 0 })
        .then((res) => { if (active && res) setCreditBalance(res); })
        .catch(() => {});
    };
    fetchBal();
    const onUpdated = () => fetchBal();
    window.addEventListener("acq-credits-updated", onUpdated);
    const timer =
      Number(creditBalance?.inflight || 0) > 0
        ? window.setInterval(fetchBal, 3000)
        : undefined;
    return () => {
      active = false;
      window.removeEventListener("acq-credits-updated", onUpdated);
      if (timer !== undefined) window.clearInterval(timer);
    };
  }, [sessionId, me?.role, version, page, creditBalance?.inflight]);
  useEffect(() => {
    const onInsufficient = (evt: Event) => {
      const ce = evt as CustomEvent<Row>;
      if (ce.detail) setCreditAlert(ce.detail);
    };
    window.addEventListener("acq-insufficient-credits", onInsufficient);
    return () => window.removeEventListener("acq-insufficient-credits", onInsufficient);
  }, []);
  useEffect(() => {
    clearRowsCache();
    if (!sessionId) {
      setNotifItems([]);
      setNotifUnread(0);
      setPendingPublishCount(0);
      setPendingMaterialsCount(0);
      setUnreadCorrectionsCount(0);
      setUnreadDmCount(0);
      setAccountHealth(EMPTY_ACCOUNT_HEALTH);
      setTranscriptQueue({ active_count: 0, running_count: 0, queued_count: 0, syncing_count: 0, items: [] });
      return;
    }
    let active = true;
    let inFlight = false;
    let controller: AbortController | null = null;
    let timer: number | undefined;
    let queueActive = false;

    const scheduleNext = () => {
      if (!active) return;
      window.clearTimeout(timer);
      timer = window.setTimeout(fetchNotifications, queueActive ? 4000 : 15000);
    };

    const fetchNotifications = () => {
      if (!active) return;
      if (document.visibilityState === "hidden") {
        scheduleNext();
        return;
      }
      if (inFlight) return;
      inFlight = true;
      controller?.abort();
      controller = new AbortController();
      api<Row>("/notifications?limit=40", { cache: "no-store", signal: controller.signal, retries: 1 })
        .then((res) => {
          if (!active || !res) return;
          setNotifItems(Array.isArray(res.items) ? res.items : []);
          setNotifUnread(Number(res.unread_count || 0));
          setPendingPublishCount(Number(res.pending_publish?.count || 0));
          setPendingMaterialsCount(Number(res.pending_materials?.count || 0));
          setUnreadCorrectionsCount(Number(res.unread_corrections?.count || 0));
          if (res.unread_interactions && typeof res.unread_interactions === "object") {
            setUnreadDmCount(Number(res.unread_interactions.dm_count || 0));
            setUnreadCommentCount(Number(res.unread_interactions.comment_count || 0));
          } else {
            setUnreadDmCount(Number(res.unread_dm?.count || 0));
            setUnreadCommentCount(Number(res.unread_comments?.count || 0));
          }
          const ah = res.account_health;
          if (ah && typeof ah === "object") {
            setAccountHealth({
              revision: String(ah.revision || ""),
              expired_operable_count: Number(ah.expired_operable_count || 0),
              expired_readonly_count: Number(ah.expired_readonly_count || 0),
              node_offline_count: Number(ah.node_offline_count || 0),
              accounts: Array.isArray(ah.accounts) ? ah.accounts : [],
            });
          } else {
            setAccountHealth(EMPTY_ACCOUNT_HEALTH);
          }
          const tq = res.transcript_queue;
          const nextQueue: TranscriptQueue = tq && typeof tq === "object"
            ? {
                active_count: Number(tq.active_count || 0),
                running_count: Number(tq.running_count || 0),
                queued_count: Number(tq.queued_count || 0),
                syncing_count: Number(tq.syncing_count || 0),
                items: Array.isArray(tq.items) ? tq.items : [],
              }
            : { active_count: 0, running_count: 0, queued_count: 0, syncing_count: 0, items: [] };
          queueActive = nextQueue.active_count > 0;
          setTranscriptQueue(nextQueue);
        })
        .catch(() => {})
        .finally(() => {
          inFlight = false;
          scheduleNext();
        });
    };
    const onVisibility = () => {
      if (document.visibilityState === "visible") fetchNotifications();
    };
    fetchNotifications();
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      active = false;
      controller?.abort();
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [sessionId, version, notifPulse]);
  useEffect(() => {
    if (!canManageAccounts) {
      setExecInfo(null);
      setExecOpen(false);
      return;
    }
    let active = true;
    let inFlight = false;
    let controller: AbortController | null = null;
    const fetchExec = () => {
      if (inFlight) return;
      inFlight = true;
      controller?.abort();
      controller = new AbortController();
      api<Row>("/ops/nodes", { signal: controller.signal, retries: 1 })
        .then((res) => {
          if (active) setExecInfo(res);
        })
        .catch(() => {})
        .finally(() => {
          inFlight = false;
        });
    };
    fetchExec();
    const unsubNodes = subscribeExecutorNodesUpdated((next) => {
      if (active) setExecInfo(next);
    });
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") {
        fetchExec();
      }
    }, 60000);
    return () => {
      active = false;
      unsubNodes();
      controller?.abort();
      window.clearInterval(timer);
    };
  }, [canManageAccounts, version]);
  const localNodeState = useLocalNodeStatus(execInfo, me?.id, canManageAccounts ? 30000 : 0);
  const lastUnmatchedProbeNodeIdRef = useRef<string | null>(null);
  useEffect(() => {
    if (!canManageAccounts || !execInfo) return;
    const probe = localNodeState.localProbe;
    const probeId = probe?.reachable && probe.paired && !isDifferentServerOrigin(probe.server_url) ? probe.node_id : null;
    if (!probeId) {
      lastUnmatchedProbeNodeIdRef.current = null;
      return;
    }
    const knownNodes: Row[] = Array.isArray(execInfo.nodes) ? execInfo.nodes : [];
    const matched = knownNodes.some((n) => n.id === probeId && n.status !== "revoked");
    if (matched) {
      lastUnmatchedProbeNodeIdRef.current = null;
      return;
    }
    if (lastUnmatchedProbeNodeIdRef.current === probeId) return;
    lastUnmatchedProbeNodeIdRef.current = probeId;
    api<Row>("/ops/nodes", { retries: 1 })
      .then((res) => {
        setExecInfo(res);
        notifyExecutorNodesUpdated(res);
      })
      .catch(() => {});
  }, [
    canManageAccounts,
    execInfo,
    localNodeState.localProbe?.reachable,
    localNodeState.localProbe?.paired,
    localNodeState.localProbe?.node_id,
    localNodeState.localProbe?.server_url,
  ]);
  useEffect(() => {
    const onOpenDeploy = () => {
      setExecOpen(false);
      setDeployOpen(true);
    };
    window.addEventListener("acq:open-agent-deploy", onOpenDeploy);
    return () => window.removeEventListener("acq:open-agent-deploy", onOpenDeploy);
  }, []);
  const handleManualRefresh = async () => {
    if (refreshing) return;
    setRefreshing(true);
    setError("");
    clearRowsCache();
    setVersion((v) => v + 1);
    setNotifPulse((n) => n + 1);
    try {
      const checkNewBuild = (async () => {
        try {
          const loadedSrc = document
            .querySelector('script[type="module"][src*="/assets/index-"]')
            ?.getAttribute("src");
          if (!loadedSrc) return false;
          const res = await fetch("/?_r=" + Date.now(), { cache: "no-store" });
          if (!res.ok) return false;
          const html = await res.text();
          const remoteSrc = html.match(/\/assets\/index-[^"']+\.js/)?.[0];
          if (remoteSrc && !loadedSrc.endsWith(remoteSrc)) {
            return true;
          }
        } catch {
          // ignore version check failures
        }
        return false;
      })();

      const [meRes, hasNewBuild] = await Promise.all([
        api<Row>("/auth/me", { cache: "no-store", retries: 0 }).then(
          (user) => ({ ok: true as const, user }),
          (err) => ({ ok: false as const, err }),
        ),
        checkNewBuild,
        canManageAccounts ? localNodeState.recheck().catch(() => {}) : Promise.resolve(),
        new Promise((resolve) => window.setTimeout(resolve, 450)),
      ]);

      if (hasNewBuild) {
        notify("检测到系统已更新，正在加载最新版本…");
        window.setTimeout(() => window.location.reload(), 300);
        return;
      }
      if (meRes.ok) {
        setMe(meRes.user);
        notify("已刷新当前页面与通知数据");
      } else if ((meRes.err as any)?.status === 401) {
        triggerRelogin("登录状态已失效，请重新登录");
      } else {
        notify("刷新失败：" + getError(meRes.err));
      }
    } finally {
      setRefreshing(false);
    }
  };
  useEffect(() => {
    const cb = () => {
      if (["#needs", "#schedules"].includes(location.hash)) history.replaceState(null, "", "#" + currentPage());
      const next = currentPage();
      setPage(next);
      if (CRM_PAGE_IDS.has(next)) setActiveSystem("crm");
      else if (ACQUISITION_ONLY_PAGE_IDS.has(next)) setActiveSystem("acquisition");
      setReportMaterialId(reportSelection());
      setSelectedMaterialId(materialSelection());
      setSelectedKnowledgeDirId(knowledgeDirSelection());
      setSelectedCrmCustomerId(crmCustomerSelection());
      setSelectedCrmLevel(crmLevelSelection());
    };
    cb();
    window.addEventListener("hashchange", cb);
    return () => window.removeEventListener("hashchange", cb);
  }, []);
  useEffect(() => {
    if (page !== "materials") setPreferredWriter(null);
  }, [page]);
  const go = (next: string, selectedId?: string) => {
    const isCrmLevelArg = next === "crm-customers" && Boolean(selectedId && selectedId.startsWith("level:"));
    const crmLevelVal = isCrmLevelArg ? selectedId!.slice("level:".length) : undefined;
    const crmCustVal = next === "crm-customers" && !isCrmLevelArg ? selectedId : undefined;
    setSelectedDraftId(next === "drafts" || next === "assets" ? selectedId : undefined);
    setSelectedScheduleId(next === "ops-tasks" ? selectedId : undefined);
    setPublishDraftId(next === "ops-tasks/new" ? selectedId : undefined);
    setSelectedSettingsTab(next === "settings" ? selectedId : undefined);
    setSelectedInteractionAccountId(next === "ops-interactions" ? selectedId : undefined);
    setSelectedCorrectionId(next === "ops-corrections" ? selectedId : undefined);
    setReportMaterialId(next === "reports" ? selectedId : undefined);
    setSelectedMaterialId(next === "materials" || next === "pending-materials" ? selectedId : undefined);
    setSelectedKnowledgeDirId(next === "knowledge" ? selectedId : undefined);
    setSelectedCrmCustomerId(crmCustVal);
    setSelectedCrmLevel(crmLevelVal);
    const destination = next === "ops-tasks/new" ? "ops-tasks" : next === "crm-inbox" ? "crm-customers" : next;
    if (CRM_PAGE_IDS.has(destination)) setActiveSystem("crm");
    else if (ACQUISITION_ONLY_PAGE_IDS.has(destination)) setActiveSystem("acquisition");
    const hasMaterialQuery = (next === "reports" || next === "materials" || next === "pending-materials") && selectedId;
    const hasKbDirQuery = next === "knowledge" && selectedId;
    const hasCrmCustomerQuery = Boolean(crmCustVal);
    const hasCrmLevelQuery = Boolean(crmLevelVal);
    location.hash = hasMaterialQuery
      ? destination + "?material=" + encodeURIComponent(selectedId!)
      : hasKbDirQuery
        ? destination + "?dir=" + encodeURIComponent(selectedId!)
        : hasCrmCustomerQuery
          ? destination + "?customer=" + encodeURIComponent(crmCustVal!)
          : hasCrmLevelQuery
            ? destination + "?level=" + encodeURIComponent(crmLevelVal!)
            : destination;
    if (destination !== page && !hasMaterialQuery && !hasKbDirQuery && !hasCrmCustomerQuery && !hasCrmLevelQuery) {
      window.scrollTo({ top: 0, behavior: "auto" });
    }
    setPage(destination);
    setError("");
    if (sessionId) verifySessionQuietly();
  };
  const switchSystem = (target: SystemKey) => {
    setActiveSystem(target);
    if (target === "crm") {
      if (!CRM_PAGE_IDS.has(page) && page !== "dashboard" && page !== "knowledge") {
        go(can("crm-customers") ? "crm-customers" : "crm-overview");
      } else if (page === "dashboard") {
        go(can("crm-customers") ? "crm-customers" : "crm-overview");
      }
    } else {
      if (CRM_PAGE_IDS.has(page)) {
        go(can("materials") ? "materials" : "dashboard");
      }
    }
  };
  useEffect(() => {
    tourOpenRef.current = tourOpen;
  }, [tourOpen]);

  const loadLocalRenderQueue = useCallback(async () => {
    if (!me) return;
    try {
      const q = await api<Row>("/admin/local-workshop/queue?limit=50", { cache: "no-store", retries: 0 });
      if (q?.server_now) {
        const srvMs = Date.parse(String(q.server_now));
        if (Number.isFinite(srvMs)) {
          queueServerOffsetMsRef.current = srvMs - Date.now();
        }
      }
      setLocalRenderQueue(q);
      setQueueNowMs(Date.now());
    } catch {
      /* ignore when queue endpoint unavailable */
    }
  }, [me]);

  useEffect(() => {
    if (!me) return;
    void loadLocalRenderQueue();
    const activeTotal = Number(localRenderQueue?.summary?.active_total || 0);
    const intervalMs = execOpen || activeTotal > 0 ? 4000 : 25000;
    const timer = window.setInterval(() => {
      void loadLocalRenderQueue();
    }, intervalMs);
    return () => window.clearInterval(timer);
  }, [me, execOpen, localRenderQueue?.summary?.active_total, loadLocalRenderQueue]);

  useEffect(() => {
    const runningCount = Number(localRenderQueue?.summary?.running_count || 0);
    if (!execOpen || runningCount <= 0) return;
    setQueueNowMs(Date.now());
    const tick = window.setInterval(() => {
      setQueueNowMs(Date.now());
    }, 1000);
    return () => window.clearInterval(tick);
  }, [execOpen, localRenderQueue?.summary?.running_count]);

  async function cancelLocalRenderJob(jobId: string) {
    if (cancellingRenderId) return;
    setCancellingRenderId(jobId);
    try {
      await post(`/admin/local-workshop/jobs/${encodeURIComponent(jobId)}/cancel`, {});
      notify("已取消本机渲染任务");
      await loadLocalRenderQueue();
    } catch (err) {
      notify(`取消失败：${getError(err)}`);
    } finally {
      setCancellingRenderId("");
    }
  }

  async function retryLocalRenderJob(jobId: string, ignoreCache = false) {
    if (cancellingRenderId) return;
    setCancellingRenderId(jobId);
    try {
      await post(`/admin/local-workshop/jobs/${encodeURIComponent(jobId)}/retry`, { ignore_cache: ignoreCache });
      notify(ignoreCache ? "已发起强制从头重做" : "已发起断点续跑（复用已完成阶段）");
      await loadLocalRenderQueue();
    } catch (err) {
      notify(`重试失败：${getError(err)}`);
    } finally {
      setCancellingRenderId("");
    }
  }

  async function removeOfflineExecNode(node: Row) {
    const nid = String(node?.id || "");
    if (!nid || removingNodeId) return;
    const confirmed = window.confirm(
      `确认移除历史离线设备「${node.name || nid}」？\n\n仅清理该旧设备的登记记录，不会删除您的业务账号或历史稿件。`,
    );
    if (!confirmed) return;
    setRemovingNodeId(nid);
    try {
      await api(`/ops/nodes/${encodeURIComponent(nid)}`, { method: "DELETE" });
      notify(`已移除离线设备「${node.name || nid}」`);
      const next = await api<Row>("/ops/nodes", { cache: "no-store", retries: 1 });
      setExecInfo(next);
      notifyExecutorNodesUpdated(next);
    } catch (err) {
      notify(`移除失败：${getError(err)}`);
    } finally {
      setRemovingNodeId(null);
    }
  }

  useEffect(() => {
    if (!me?.id) {
      setTourOpen(false);
      tourInitUserRef.current = "";
      prevPageRef.current = null;
      return;
    }
    const uid = String(me.id);
    if (tourInitUserRef.current === uid) return;
    tourInitUserRef.current = uid;
    // Item 13: Only auto-open the onboarding tour on the customer's very first use of the system
    if (isTourCompleted(uid, Boolean(me.onboarding_seen))) return;
    const timer = window.setTimeout(() => setTourOpen(true), 420);
    return () => window.clearTimeout(timer);
  }, [me?.id, me?.onboarding_seen]);

  if (!ready)
    return (
      <div className="login-wrap">
        <CartoonLoading text="正在连接工作台，请稍等…" />
      </div>
    );
  if (!me)
    return (
      <Login
        notice={authNotice}
        onLogin={(u) => {
          setAuthNotice("");
          markAuthVerified();
          const rawHash = location.hash.slice(1).split("?")[0];
          const requested = rawHash ? currentPage() : "";
          const canKeepRequested = Boolean(requested && canUseFeature(u, requested));
          if (u.role !== "admin" && (!rawHash || rawHash === "dashboard" || !canKeepRequested)) {
            const landing = canUseFeature(u, "help")
              ? "help"
              : (ALL.find(([id]) => canUseFeature(u, id as string))?.[0] as string | undefined);
            if (landing) {
              location.hash = landing;
              setPage(landing);
            }
          } else if (!rawHash && !canUseFeature(u, "dashboard")) {
            const first = ALL.find(([id]) => canUseFeature(u, id as string));
            if (first) {
              location.hash = first[0] as string;
              setPage(first[0] as string);
            }
          }
          setMe(u);
        }}
      />
    );
  const ACTIVE_GROUPS = [
    ...SHARED_TOP_GROUPS,
    ...(activeSystem === "crm" ? CRM_GROUPS : ACQUISITION_GROUPS),
    ...MANAGEMENT_GROUPS,
  ];
  const title = page === "users" && me.role === "leader" ? "数据分享" : (ALL.find((r) => r[0] === page)?.[1] as string) || "工作台";
  const pageHeading = page === "assets" ? "待发布内容" : title;
  const group = ACTIVE_GROUPS.find((g) => g.items.some((i) => i[0] === page))?.name;
  const ctx = { me, version, run, go, notify, can, refresh };
  const expiredAccountsCount = Number(accountHealth.expired_operable_count || 0);
  const localNodeReadyForScan =
    localNodeState.status === "local_ready" ||
    Boolean(localNodeState.localNode && localNodeState.localNode.status === "online") ||
    Boolean(execInfo?.my_node && execInfo.my_node.status === "online");
  return (
    <AccountHealthProvider
      summary={accountHealth}
      localNodeId={localNodeState.localNode?.id || execInfo?.my_node?.id || null}
      localNodeReady={localNodeReadyForScan}
      meRole={me.role}
      onNotify={notify}
      onRefresh={() => {
        setNotifPulse((n) => n + 1);
        refresh();
      }}
      onNavigate={go}
      onOpenDeploy={() => setDeployOpen(true)}
    >
    <div className={"shell " + (collapsed ? "collapsed" : "")}>
      <aside className={activeSystem === "crm" ? "is-crm" : ""}>
        <a className="brand" href="#dashboard" onClick={(e) => { e.preventDefault(); go("dashboard"); }}>
          <span className={"brand-icon " + (activeSystem === "crm" ? "crm" : "")}>
            {activeSystem === "crm" ? "客" : "获"}
          </span>
          <div>
            {activeSystem === "crm" ? "客户关系管理" : "获客空间"}
            <span>{activeSystem === "crm" ? "私域沉淀 · 智能跟进" : "内容驱动 · 持续获客"}</span>
          </div>
        </a>
        <div className="workspace-label">
          {activeSystem === "crm" ? "共享知识库 · 平行系统" : "团队工作空间"} <span>LOCAL</span>
        </div>
        <nav>
          {ACTIVE_GROUPS.filter(g => g.items.some(([id]) => can(id as string) && !(id === "users" && me.role === "leader"))).map((g) => (
            <div className="nav-group" key={g.name}>
              {g.name && <div className="nav-label">{g.name}</div>}
              {g.items
                .filter(([id]) => can(id as string) && !(id === "users" && me.role === "leader"))
                .map(([id, label, Icon]) => (
                  <button
                    className={page === id ? "active" : ""}
                    key={id as string}
                    data-tour={`nav-${id as string}`}
                    aria-label={id === "users" && me.role === "leader" ? "数据分享" : label as string}
                    title={
                      id === "assets" && pendingPublishCount > 0
                        ? `待发布任务（${pendingPublishCount} 条已审核稿件待上传或生成媒体）`
                        : id === "pending-materials" && pendingMaterialsCount > 0
                          ? `待处理素材（${pendingMaterialsCount} 条待复写素材）`
                          : id === "ops-interactions" && unreadInteractionsCount > 0
                            ? unreadInteractionsTitle
                            : id === "ops-accounts" && expiredAccountsCount > 0
                              ? `账号与授权（${expiredAccountsCount} 个业务账号未登录）`
                              : id === "users" && me.role === "leader"
                              ? "数据分享"
                              : label as string
                    }
                    onClick={() => go(id as string)}
                  >
                    <Icon size={18} />
                    <span>{id === "users" && me.role === "leader" ? "数据分享" : label as string}</span>
                    {id === "pending-materials" && pendingMaterialsCount > 0 && (
                      <span
                        className="nav-alert-badge"
                        data-testid="pending-materials-badge"
                        aria-hidden="true"
                      >
                        {pendingMaterialsCount > 99 ? "99+" : pendingMaterialsCount}
                      </span>
                    )}
                    {id === "assets" && pendingPublishCount > 0 && (
                      <span
                        className="nav-alert-badge"
                        data-testid="pending-publish-badge"
                        aria-hidden="true"
                      >
                        {pendingPublishCount > 99 ? "99+" : pendingPublishCount}
                      </span>
                    )}
                    {id === "ops-corrections" && unreadCorrectionsCount > 0 && (
                      <span
                        className="nav-alert-badge"
                        data-testid="ops-corrections-badge"
                        aria-hidden="true"
                      >
                        {unreadCorrectionsCount > 99 ? "99+" : unreadCorrectionsCount}
                      </span>
                    )}
                    {id === "ops-accounts" && expiredAccountsCount > 0 && (
                      <span
                        className="nav-alert-badge"
                        data-testid="expired-accounts-nav-badge"
                        aria-hidden="true"
                      >
                        {expiredAccountsCount > 99 ? "99+" : expiredAccountsCount}
                      </span>
                    )}
                    {id === "ops-interactions" && unreadInteractionsCount > 0 && (
                      <span
                        className="nav-alert-badge"
                        data-testid="unread-dm-badge"
                        aria-hidden="true"
                      >
                        {unreadInteractionsCount > 99 ? "99+" : unreadInteractionsCount}
                      </span>
                    )}
                    {page === id && <ChevronRight size={14} />}
                  </button>
                ))}
            </div>
          ))}
        </nav>
        <div className="sidebar-bottom">
          <span className="dot" /> 本地数据已持久保存
          <small>自动化状态请查看工作台</small>
        </div>
      </aside>
      <div className="main-wrap">
        <header>
          <div className="breadcrumb">
            <button
              className="icon-button"
              onClick={() => setCollapsed(!collapsed)}
              aria-label="折叠导航"
            >
              <PanelLeftClose size={18} />
            </button>
            <span>{group || "总览"}</span>
            <ChevronRight size={14} />
            <strong>{title}</strong>
            {canAnyCrm && (
              <div className="header-system-switch" aria-label="顶部平行系统切换">
                <button
                  type="button"
                  className={activeSystem === "acquisition" ? "active" : ""}
                  onClick={() => switchSystem("acquisition")}
                >
                  获客空间
                </button>
                <button
                  type="button"
                  className={activeSystem === "crm" ? "active crm" : ""}
                  onClick={() => switchSystem("crm")}
                >
                  客户关系 CRM
                </button>
              </div>
            )}
          </div>
          <div className="header-right">
            <ExpiredAccountsHeaderPill onGoAccounts={() => go("ops-accounts")} />
            {canManageAccounts && (() => {
              const execNodes: Row[] = execInfo?.nodes || [];
              const localMatched = localNodeState.localNode;
              const matchedViaRelay = localNodeState.matchedViaServerRelay;
              const localNodeId = localMatched?.id || localNodeState.localProbe?.node_id || null;
              const ownExecNodes = execNodes.filter(
                (n) => n.owner_user_id === me.id || (localNodeId && n.id === localNodeId),
              );
              const hasOtherTeamNodes = me.role === "admin" && execNodes.length > ownExecNodes.length;
              const scopedExecNodes =
                hasOtherTeamNodes && execViewScope === "mine" ? ownExecNodes : execNodes;
              const sortedPopoverNodes = [...scopedExecNodes].sort((a, b) => {
                const aLocal = localNodeId && a.id === localNodeId ? 0 : 1;
                const bLocal = localNodeId && b.id === localNodeId ? 0 : 1;
                if (aLocal !== bLocal) return aLocal - bLocal;
                const aMine = a.owner_user_id === me.id ? 0 : 1;
                const bMine = b.owner_user_id === me.id ? 0 : 1;
                if (aMine !== bMine) return aMine - bMine;
                const aOn = a.status === "online" || a.status === "mcp_error" ? 0 : 1;
                const bOn = b.status === "online" || b.status === "mcp_error" ? 0 : 1;
                if (aOn !== bOn) return aOn - bOn;
                return (a.is_default ? 0 : 1) - (b.is_default ? 0 : 1);
              });
              const scopedOnlineCount = scopedExecNodes.filter((n) => n.status === "online").length;
              const runningSourceNodes = localMatched ? [localMatched] : ownExecNodes;
              const nodeCmdCount = runningSourceNodes.reduce(
                (sum, n) => sum + Number(n.queued_commands || 0) + Number(n.running_commands || 0),
                0,
              );
              const queueActiveTotal = Number(localRenderQueue?.summary?.active_total || 0);
              const runningCount = Math.max(nodeCmdCount, queueActiveTotal);
              const isLocalReady = localNodeState.status === "local_ready";
              const isLocalMcpErr = localNodeState.status === "local_mcp_error";
              const isLocalUnpaired = localNodeState.status === "local_unpaired";
              const isInstalledStopped = localNodeState.status === "local_installed_stopped";
              const isPortConflict = localNodeState.status === "local_port_conflict";
              const isNoLocal = localNodeState.status === "no_local_node";
              const pillName = isLocalReady
                ? matchedViaRelay
                  ? "在线"
                  : "本机在线"
                : localMatched
                  ? "本机执行端"
                  : isPortConflict
                    ? `端口 ${localNodeState.localProbe?.local_port || 18899} 被占用`
                    : isInstalledStopped
                      ? "本机服务未启动"
                      : isNoLocal
                        ? "本机未部署节点"
                        : isLocalUnpaired
                          ? "本机待配对"
                          : "本机执行端";
              const pillSub = isLocalReady
                ? ""
                : isPortConflict
                  ? "点击启动 / 改端口"
                  : isInstalledStopped
                    ? "点击启动服务"
                    : isLocalMcpErr
                      ? "发布端异常"
                      : isLocalUnpaired
                        ? "点击配对"
                        : isNoLocal
                          ? localNodeState.otherOnlineNodesCount > 0
                            ? `其他电脑 ${localNodeState.otherOnlineNodesCount} 台在线`
                            : "立即部署"
                          : "检测中";
              const dotTone = isLocalReady
                ? "online"
                : isLocalMcpErr || isLocalUnpaired || isPortConflict || isInstalledStopped
                  ? "offline"
                  : "idle";
              // Only prompt topbar upgrade when THIS matched local node actually needs an upgrade.
              // Never hijack the topbar CTA with another teammate's or offline legacy machine.
              const upgradeTargetNode: Row | null =
                localMatched && localMatched.upgrade_available ? localMatched : null;
              const hasUpgrade = Boolean(upgradeTargetNode);
              const latestAgentVer = String(
                execInfo?.latest_agent_version || upgradeTargetNode?.latest_agent_version || "",
              );
              const isUpgradingTopbar = Boolean(
                upgradingNodeId && upgradeTargetNode && upgradingNodeId === String(upgradeTargetNode.id),
              );
              return (
                <div className="exec-status-wrap">
                  {hasUpgrade && upgradeTargetNode ? (
                    <div className="exec-pill-group has-upgrade" data-testid="topbar-agent-pill-upgrade">
                      <button
                        type="button"
                        className="exec-pill-main"
                        aria-label="本机执行端状态"
                        aria-expanded={execOpen}
                        onClick={() => setExecOpen((v) => !v)}
                      >
                        <span className={`exec-dot ${dotTone}`} />
                        <span>{pillName}</span>
                        {pillSub && <small>{pillSub}</small>}
                        {runningCount > 0 && <small className="exec-busy-tag">执行中 {runningCount}</small>}
                      </button>
                      <button
                        type="button"
                        className="exec-upgrade-cta"
                        disabled={isUpgradingTopbar}
                        data-testid="topbar-agent-upgrade-btn"
                        title={`发现新版 Agent${latestAgentVer ? ` v${latestAgentVer}` : ""}，点击立即升级`}
                        onClick={() => void triggerExecNodeUpgrade(upgradeTargetNode)}
                      >
                        <ArrowUpCircle size={12} />
                        <span>
                          {isUpgradingTopbar
                            ? "升级中…"
                            : latestAgentVer
                              ? `点击升级 v${latestAgentVer}`
                              : "点击升级"}
                        </span>
                      </button>
                    </div>
                  ) : (
                    <button
                      type="button"
                      className="exec-pill"
                      aria-label="本机执行端状态"
                      aria-expanded={execOpen}
                      onClick={() => setExecOpen((v) => !v)}
                    >
                      <span className={`exec-dot ${dotTone}`} />
                      <span>{pillName}</span>
                      {pillSub && <small>{pillSub}</small>}
                      {runningCount > 0 && <small className="exec-busy-tag">执行中 {runningCount}</small>}
                    </button>
                  )}
                  {execOpen && (
                    <div className="exec-popover" role="dialog" aria-label="本机执行端状态面板">
                      <div className="exec-popover-head">
                        <div>
                          <strong>本机发布执行端状态</strong>
                          <small className="muted">
                            {isLocalReady
                              ? matchedViaRelay
                                ? "已通过服务端心跳确认在线"
                                : "当前本机已就绪"
                              : isPortConflict
                                ? "本机端口被占用"
                                : isInstalledStopped
                                  ? "已安装但服务未启动"
                                  : isNoLocal
                                    ? "当前电脑未部署"
                                    : isLocalUnpaired
                                      ? "当前电脑待配对"
                                      : "本机发布端异常"}{" "}
                            · {hasOtherTeamNodes && execViewScope === "all"
                              ? `团队在线 ${scopedOnlineCount}/${scopedExecNodes.length}`
                              : localNodeId
                                ? isLocalReady
                                  ? "当前本机在线"
                                  : "当前本机异常"
                                : `我的设备在线 ${scopedOnlineCount}/${scopedExecNodes.length}`}
                          </small>
                        </div>
                        <button
                          type="button"
                          className="text-button"
                          onClick={() => setExecOpen(false)}
                        >
                          关闭
                        </button>
                      </div>
                      {hasOtherTeamNodes && (
                        <div style={{ padding: "6px 12px 2px", display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                          <div className="mode-switcher" role="group" aria-label="顶栏设备筛选">
                            <button
                              type="button"
                              className={"mode-pill" + (execViewScope === "mine" ? " active" : "")}
                              style={{ fontSize: 11.5, padding: "3px 8px" }}
                              onClick={() => setExecViewScope("mine")}
                            >
                              我的设备 ({ownExecNodes.length})
                            </button>
                            <button
                              type="button"
                              className={"mode-pill" + (execViewScope === "all" ? " active" : "")}
                              style={{ fontSize: 11.5, padding: "3px 8px" }}
                              onClick={() => setExecViewScope("all")}
                            >
                              全部团队 ({execNodes.length})
                            </button>
                          </div>
                        </div>
                      )}
                      {hasUpgrade && upgradeTargetNode && (
                        <div className="exec-popover-upgrade-banner">
                          <div style={{ minWidth: 0 }}>
                            <strong>
                              发现新版执行端{latestAgentVer ? ` v${latestAgentVer}` : ""}
                            </strong>
                            <small>
                              当前「{upgradeTargetNode.name}」版本为{" "}
                              {upgradeTargetNode.agent_version ? `v${upgradeTargetNode.agent_version}` : "旧版"}，点击即可一键升级
                            </small>
                          </div>
                          <button
                            type="button"
                            className="primary"
                            style={{ fontSize: 12, padding: "5px 10px", flexShrink: 0 }}
                            disabled={upgradingNodeId === String(upgradeTargetNode.id)}
                            onClick={() => void triggerExecNodeUpgrade(upgradeTargetNode)}
                          >
                            <ArrowUpCircle size={13} />
                            {upgradingNodeId === String(upgradeTargetNode.id) ? "升级中…" : "一键升级"}
                          </button>
                        </div>
                      )}
                      {!isLocalReady && (
                        <div
                          style={{
                            margin: "8px 12px 0",
                            padding: "8px 10px",
                            borderRadius: 8,
                            border: "1px solid #f59e0b",
                            background: "#fffbeb",
                            color: "#92400e",
                            fontSize: 12,
                            lineHeight: 1.45,
                          }}
                        >
                          {isPortConflict
                            ? `本机端口 ${localNodeState.localProbe?.local_port || 18899} 正被其他环境（${localNodeState.localProbe?.server_url || "其他服务"}）占用，请前往「账号与授权」尝试启动或修改服务端口。`
                            : isInstalledStopped
                              ? `检测到本机已安装执行端，但服务（端口 ${localNodeState.preferredPort}）尚未启动，请前往「账号与授权」一键启动或修改端口。`
                              : isNoLocal
                                ? "当前电脑未检测到本机执行端。自有视频上传、发布、定时发布与草稿箱需通过本机执行端完成，原有账号与历史数据可正常查看。"
                                : isLocalUnpaired
                                  ? "当前电脑已启动执行端但尚未配对到您的账号，点击下方按钮即可一键配对。"
                                  : "当前本机执行端在线，但发布端服务异常，请前往「账号与授权」检查并修复。"}
                        </div>
                      )}
                      {isLocalReady && matchedViaRelay && (
                        <div
                          style={{
                            margin: "8px 12px 0",
                            padding: "7px 10px",
                            borderRadius: 8,
                            border: "1px solid #bfdbfe",
                            background: "#eff6ff",
                            color: "#1e40af",
                            fontSize: 11.5,
                            lineHeight: 1.45,
                          }}
                        >
                          已通过服务端心跳确认本机执行端在线。若本地视频预览无法直接播放，请在浏览器地址栏站点设置中允许访问「本地网络 / 不安全内容」。
                        </div>
                      )}
                      {(() => {
                        const isCurrentLocal = (n: Row) => Boolean(localNodeId && n.id === localNodeId);
                        const isStaleOffline = (n: Row) => {
                          if (isCurrentLocal(n)) return false;
                          if (n.status === "online" || n.agent_online === true) return false;
                          const age = Number(n.heartbeat_age_sec);
                          return Number.isFinite(age) && age >= 86400;
                        };
                        const onlyShowCurrentLocal = Boolean(
                          localNodeId &&
                          (!hasOtherTeamNodes || execViewScope === "mine") &&
                          sortedPopoverNodes.some((n) => isCurrentLocal(n))
                        );
                        let primaryList: Row[];
                        let collapsedExtra: Row[];
                        let collapsedLabel: string;
                        if (onlyShowCurrentLocal) {
                          primaryList = sortedPopoverNodes.filter((n) => isCurrentLocal(n));
                          collapsedExtra = sortedPopoverNodes.filter((n) => !isCurrentLocal(n));
                          collapsedLabel = `同账号其他电脑（${collapsedExtra.length} 台）`;
                        } else {
                          const activeNodes = sortedPopoverNodes.filter((n) => !isStaleOffline(n));
                          const staleOfflineNodes = sortedPopoverNodes.filter((n) => isStaleOffline(n));
                          primaryList = activeNodes.length > 0 ? activeNodes : sortedPopoverNodes;
                          collapsedExtra = activeNodes.length > 0 ? staleOfflineNodes : [];
                          collapsedLabel = `历史离线设备（${collapsedExtra.length} 台 · 离线超过 24 小时）`;
                        }

                        const renderNodeRow = (n: Row, allowRemove = false) => {
                          const nodeIsOnline = n.status === "online" || n.agent_online === true;
                          const rowIsLocal = isCurrentLocal(n);
                          return (
                            <div className="exec-popover-node" key={n.id}>
                              <div className="exec-popover-node-main">
                                <span
                                  className={`exec-dot ${
                                    n.status === "online" ? "online" : "offline"
                                  }`}
                                />
                                <div>
                                  <div className="exec-node-name">
                                    <strong>{n.name}</strong>
                                    {rowIsLocal && (
                                      <span className="badge good">当前本机</span>
                                    )}
                                    {n.is_default && <span className="badge">默认定时</span>}
                                    {n.owner_user_id === me.id && !rowIsLocal && (
                                      <span className="badge">其他电脑</span>
                                    )}
                                    {n.owner_user_id !== me.id && n.owner_name && (
                                      <span className="badge">{n.owner_name}</span>
                                    )}
                                    {n.upgrade_available && nodeIsOnline && <span className="badge warn">可升级</span>}
                                  </div>
                                  <small className="muted">
                                    Agent {n.agent_version ? `v${n.agent_version}` : "旧版"} ·{" "}
                                    {channelLabel(n.channel)}
                                    {rowIsLocal ? ` · 127.0.0.1:${n.local_port || 18899}` : ""} ·{" "}
                                    {n.active_poll
                                      ? `长轮询连线中 · ${formatHeartbeatAge(n.heartbeat_age_sec)}`
                                      : formatHeartbeatAge(n.heartbeat_age_sec)}{" "}
                                    · 队列 {(n.queued_commands || 0) + (n.running_commands || 0)}
                                    {n.status === "mcp_error" && n.mcp_error ? ` · ${n.mcp_error}` : ""}
                                  </small>
                                </div>
                              </div>
                              <div className="exec-popover-node-actions" style={{ display: "flex", gap: 6, alignItems: "center" }}>
                                {n.upgrade_available && nodeIsOnline && (
                                  <button
                                    type="button"
                                    className="primary"
                                    style={{ fontSize: 11.5, padding: "3px 8px" }}
                                    disabled={upgradingNodeId === String(n.id)}
                                    onClick={() => void triggerExecNodeUpgrade(n)}
                                  >
                                    {upgradingNodeId === String(n.id) ? "升级中…" : "一键升级"}
                                  </button>
                                )}
                                {allowRemove && !nodeIsOnline && (n.can_manage || n.owner_user_id === me.id) && (
                                  <button
                                    type="button"
                                    className="text-button danger"
                                    style={{ fontSize: 11.5, padding: "2px 6px" }}
                                    disabled={removingNodeId === String(n.id)}
                                    onClick={() => void removeOfflineExecNode(n)}
                                  >
                                    {removingNodeId === String(n.id) ? "移除中…" : "移除"}
                                  </button>
                                )}
                                <button
                                  type="button"
                                  className="text-button"
                                  style={{ fontSize: 12, padding: "2px 6px" }}
                                  onClick={() => {
                                    setExecOpen(false);
                                    setCommandsModalNode({ id: String(n.id), name: String(n.name || "本机执行端") });
                                  }}
                                >
                                  队列明细
                                </button>
                                <Badge value={n.status} />
                              </div>
                            </div>
                          );
                        };

                        return (
                          <div className="exec-popover-list">
                            {primaryList.length > 0 ? (
                              primaryList.map((n: Row) => renderNodeRow(n, false))
                            ) : (
                              <p className="muted">尚未在任何电脑部署本机执行端</p>
                            )}
                            {collapsedExtra.length > 0 && (
                              <div
                                style={{
                                  marginTop: 6,
                                  paddingTop: 6,
                                  borderTop: "1px dashed #e2e8f0",
                                  display: "grid",
                                  gap: 6,
                                }}
                              >
                                <button
                                  type="button"
                                  className="text-button"
                                  style={{
                                    justifyContent: "space-between",
                                    fontSize: 11.5,
                                    color: "#64748b",
                                    padding: "2px 4px",
                                  }}
                                  onClick={() => setShowStaleOfflineNodes((v) => !v)}
                                >
                                  <span>{collapsedLabel}</span>
                                  <span>{showStaleOfflineNodes ? "收起 ▴" : "展开 / 管理 ▾"}</span>
                                </button>
                                {showStaleOfflineNodes &&
                                  collapsedExtra.map((n: Row) => renderNodeRow(n, true))}
                              </div>
                            )}
                          </div>
                        );
                      })()}
                      {/* Global Cross-Page Local Async Render Queue */}
                      {(() => {
                        const qRun: Row[] = Array.isArray(localRenderQueue?.running) ? localRenderQueue.running : [];
                        const qWait: Row[] = Array.isArray(localRenderQueue?.queued) ? localRenderQueue.queued : [];
                        const qDone: Row[] = Array.isArray(localRenderQueue?.recent_done) ? localRenderQueue.recent_done : [];
                        const qSummary = localRenderQueue?.summary || {};
                        const unfinishedItems = [...qRun, ...qWait];
                        const allItems = [...unfinishedItems, ...qDone];

                        const matchTier = (job: Row) => {
                          if (queueTierFilter === "all") return true;
                          const isDemo = String(job.render_tier || "final") === "demo";
                          return queueTierFilter === "demo" ? isDemo : !isDemo;
                        };
                        const statusPool =
                          queueStatusFilter === "unfinished"
                            ? unfinishedItems
                            : queueStatusFilter === "done"
                              ? qDone
                              : allItems;
                        const visibleItems = statusPool.filter(matchTier);

                        const unfinishedCount = unfinishedItems.length;
                        const doneCount = qDone.length;
                        const demoCount = allItems.filter((j) => String(j.render_tier || "final") === "demo").length;
                        const finalCount = allItems.length - demoCount;
                        const serverNowMs = queueNowMs + queueServerOffsetMsRef.current;

                        const renderTierTag = (job: Row) => {
                          const isDemo = String(job.render_tier || "final") === "demo";
                          const isFast = String(job.queue_lane || (isDemo ? "fast" : "slow")) === "fast";
                          return (
                            <span style={{ display: "inline-flex", alignItems: "center", gap: 4, flexShrink: 0 }}>
                              <span
                                style={{
                                  fontSize: 10,
                                  fontWeight: 700,
                                  padding: "1px 5px",
                                  borderRadius: 999,
                                  background: isFast ? "#ecfdf5" : "#fff7ed",
                                  color: isFast ? "#047857" : "#c2410c",
                                  border: isFast ? "1px solid #a7f3d0" : "1px solid #fed7aa",
                                }}
                                title={isFast ? "快队列（交互优先）" : "慢队列（后台视频正片）"}
                              >
                                {isFast ? "快" : "慢"}
                              </span>
                              <span
                                style={{
                                  fontSize: 10,
                                  fontWeight: 700,
                                  padding: "1px 5px",
                                  borderRadius: 999,
                                  background: isDemo ? "#e0f2fe" : "#ede9fe",
                                  color: isDemo ? "#0369a1" : "#6d28d9",
                                  border: isDemo ? "1px solid #bae6fd" : "1px solid #ddd6fe",
                                }}
                              >
                                {isDemo ? "Demo" : "正式"}
                              </span>
                            </span>
                          );
                        };

                        return (
                          <div
                            style={{
                              margin: "8px 12px 4px",
                              padding: "10px 12px",
                              borderRadius: 10,
                              background: "#f8fafc",
                              border: "1px solid #e2e8f0",
                              display: "grid",
                              gap: 8,
                            }}
                          >
                            {/* Header + 2 Filter Groups on ONE compact row */}
                            <div className="exec-queue-toolbar">
                              <div style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 0 }}>
                                <strong style={{ fontSize: 12.5, whiteSpace: "nowrap" }}>全局本机任务队列</strong>
                                <span className="muted" style={{ fontSize: 11, whiteSpace: "nowrap" }}>
                                  快队列 {qSummary.fast_active_count ?? 0} · 慢队列 {qSummary.slow_active_count ?? 0} · 进行中{" "}
                                  {qSummary.running_count ?? qRun.length} · 排队 {qSummary.queued_count ?? qWait.length}
                                </span>
                              </div>
                              <div className="exec-queue-filters-row">
                                <div className="mode-switcher" role="group" aria-label="任务状态筛选">
                                  {(
                                    [
                                      { id: "all", label: `全部 (${allItems.length})` },
                                      { id: "unfinished", label: `未完成 (${unfinishedCount})` },
                                      { id: "done", label: `已完成 (${doneCount})` },
                                    ] as const
                                  ).map((opt) => (
                                    <button
                                      key={opt.id}
                                      type="button"
                                      className={"mode-pill" + (queueStatusFilter === opt.id ? " active" : "")}
                                      style={{ fontSize: 11, padding: "2px 7px", whiteSpace: "nowrap" }}
                                      onClick={() => setQueueStatusFilter(opt.id)}
                                    >
                                      {opt.label}
                                    </button>
                                  ))}
                                </div>
                                <span className="exec-queue-filter-sep" aria-hidden="true" />
                                <div className="mode-switcher" role="group" aria-label="产物类型筛选">
                                  {(
                                    [
                                      { id: "all", label: "全部类型" },
                                      { id: "demo", label: `Demo (${demoCount})` },
                                      { id: "final", label: `正式 (${finalCount})` },
                                    ] as const
                                  ).map((opt) => (
                                    <button
                                      key={opt.id}
                                      type="button"
                                      className={"mode-pill" + (queueTierFilter === opt.id ? " active" : "")}
                                      style={{ fontSize: 11, padding: "2px 7px", whiteSpace: "nowrap" }}
                                      onClick={() => setQueueTierFilter(opt.id)}
                                    >
                                      {opt.label}
                                    </button>
                                  ))}
                                </div>
                              </div>
                            </div>

                            {/* Compact Single-Line Scrollable Task List */}
                            <div
                              style={{
                                display: "grid",
                                gap: 4,
                                maxHeight: 340,
                                overflowY: "auto",
                                paddingRight: 2,
                              }}
                            >
                              {visibleItems.length === 0 ? (
                                <p className="muted" style={{ margin: "6px 0", fontSize: 11.5, textAlign: "center" }}>
                                  {allItems.length === 0
                                    ? "当前暂无本机任务记录；发起视频、图文制作或发布任务后可在此实时查看队列进度。"
                                    : "当前筛选条件下暂无匹配任务，可切换筛选条件查看。"}
                                </p>
                              ) : (
                                visibleItems.map((job: Row) => {
                                  const st = String(job.status || "");
                                  const isRunning = st === "running" || st === "preparing";
                                  const isQueued = st === "queued" || st === "paused_preempted";
                                  const isActive = isRunning || isQueued;
                                  const pct = Number(job.percent || 0);
                                  const rawStart = String(job.started_at || job.created_at || "");
                                  const startMs = rawStart ? Date.parse(rawStart) : NaN;
                                  const rawFinish = String(job.finished_at || "");
                                  const finishMs = rawFinish ? Date.parse(rawFinish) : NaN;
                                  const rawDeadline = String(job.publish_deadline_at || "");
                                  const deadlineMs = rawDeadline ? Date.parse(rawDeadline) : NaN;
                                  const elapsedSec = isRunning
                                    ? Number.isFinite(startMs)
                                      ? Math.max(0, Math.floor((serverNowMs - startMs) / 1000))
                                      : typeof job.elapsed_sec === "number"
                                        ? job.elapsed_sec
                                        : null
                                    : typeof job.elapsed_sec === "number"
                                      ? job.elapsed_sec
                                      : Number.isFinite(startMs) && Number.isFinite(finishMs)
                                        ? Math.max(0, Math.round((finishMs - startMs) / 1000))
                                        : null;

                                  let estFinishText = "";
                                  if (isRunning) {
                                    const rawEst = job.estimated_finish_at ? Date.parse(String(job.estimated_finish_at)) : NaN;
                                    if (Number.isFinite(rawEst)) {
                                      const displayEstMs = Math.max(queueNowMs + 1000, rawEst - queueServerOffsetMsRef.current);
                                      estFinishText = `约${formatClockHms(displayEstMs)}完`;
                                    } else if (elapsedSec !== null && elapsedSec >= 3 && pct >= 5 && pct < 100) {
                                      const remSec = Math.max(1, Math.round((elapsedSec * (100 - pct)) / pct));
                                      estFinishText = `约${formatClockHms(queueNowMs + remSec * 1000)}完`;
                                    } else if (typeof job.estimated_render_sec === "number" && job.estimated_render_sec > 0) {
                                      estFinishText = `预估${formatElapsedZh(job.estimated_render_sec)}`;
                                    } else {
                                      estFinishText = "计算中";
                                    }
                                  }

                                  const lanePos = job.lane_queue_position || job.queue_position || 1;
                                  const rowTitle = String(job.title || job.skill_name || "本机渲染任务");
                                  const rowTooltip = [
                                    rowTitle,
                                    job.preset_label ? `规格: ${job.preset_label}` : "",
                                    job.detail || job.stage_label || "",
                                    job.error_message ? `失败原因: ${job.error_message}` : "",
                                  ]
                                    .filter(Boolean)
                                    .join(" | ");

                                  const failTip =
                                    (st === "failed" || st === "expired") && job.error_message
                                      ? ` · 失败原因：${String(job.error_message)}`
                                      : "";
                                  return (
                                    <div
                                      key={String(job.job_id)}
                                      className={`exec-queue-row${isRunning ? " is-running" : st === "failed" || st === "expired" ? " is-failed" : ""}`}
                                      title={rowTooltip}
                                    >
                                      <div className="exec-queue-col-tags">
                                        {!isActive && (
                                          <span style={{ flexShrink: 0, fontSize: 11 }}>
                                            {st === "succeeded" ? "✅" : st === "cancelled" ? "⚪" : "⚠️"}
                                          </span>
                                        )}
                                        {renderTierTag(job)}
                                      </div>

                                      <div className="exec-queue-col-title">
                                        <strong>{rowTitle}</strong>
                                        {job.preset_label && <span className="exec-queue-spec">{job.preset_label}</span>}
                                      </div>

                                      <div className="exec-queue-col-progress">
                                        {isActive ? (
                                          <>
                                            <progress value={pct} max={100} style={{ width: 68, height: 5, flexShrink: 0 }} />
                                            <span className="exec-queue-pct">{pct}%</span>
                                            <span className="exec-queue-stage">
                                              {st === "paused_preempted"
                                                ? "已礼让暂停"
                                                : isQueued
                                                  ? `排队#${lanePos}`
                                                  : job.stage_label || "渲染中"}
                                            </span>
                                          </>
                                        ) : (
                                          <span
                                            className="exec-queue-stage"
                                            style={{ color: st === "failed" || st === "expired" ? "#b91c1c" : "#475569" }}
                                          >
                                            {st === "failed" || st === "expired"
                                              ? String(job.error_message || job.stage_label || "失败")
                                              : String(job.stage_label || "已完成")}
                                          </span>
                                        )}
                                      </div>

                                      <div className="exec-queue-col-time">
                                        {isRunning ? (
                                          <>
                                            <span>{elapsedSec !== null ? `已耗${formatElapsedZh(elapsedSec)}` : "运行中"}</span>
                                            <span style={{ color: "#0f766e", fontWeight: 600 }}>{estFinishText}</span>
                                          </>
                                        ) : isQueued ? (
                                          <span>
                                            {typeof job.estimated_render_sec === "number" && job.estimated_render_sec > 0
                                              ? `预估${formatElapsedZh(job.estimated_render_sec)}`
                                              : Number.isFinite(startMs)
                                                ? `提交 ${formatQueueTimestamp(startMs, queueNowMs)}`
                                                : "排队中"}
                                          </span>
                                        ) : (
                                          <span>
                                            {Number.isFinite(finishMs) ? formatQueueTimestamp(finishMs, queueNowMs) : ""}
                                            {elapsedSec !== null ? ` · ${formatElapsedZh(elapsedSec)}` : ""}
                                          </span>
                                        )}
                                        {Number.isFinite(deadlineMs) && (
                                          <span
                                            style={{
                                              fontSize: 10,
                                              fontWeight: 700,
                                              padding: "1px 5px",
                                              borderRadius: 999,
                                              background: job.deadline_at_risk ? "#fee2e2" : "#fef3c7",
                                              color: job.deadline_at_risk ? "#b91c1c" : "#92400e",
                                            }}
                                            title={job.deadline_at_risk ? "预计完工可能晚于发布前20分钟红线" : "已绑定定时发布截止时间"}
                                          >
                                            {job.deadline_at_risk ? "⚠ 临期" : "发"} {formatClockHms(deadlineMs).slice(0, 5)}
                                          </span>
                                        )}
                                      </div>

                                      <div className="exec-queue-col-actions">
                                        {job.can_retry && (
                                          <button
                                            type="button"
                                            className="text-button"
                                            style={{ fontSize: 11, padding: "1px 5px", color: "#0f766e" }}
                                            disabled={cancellingRenderId === String(job.job_id)}
                                            onClick={() => void retryLocalRenderJob(String(job.job_id), false)}
                                          >
                                            续跑
                                          </button>
                                        )}
                                        {job.draft_id && (
                                          <button
                                            type="button"
                                            className="text-button"
                                            style={{ fontSize: 11, padding: "1px 4px" }}
                                            onClick={() => {
                                              setExecOpen(false);
                                              go("assets", String(job.draft_id));
                                            }}
                                          >
                                            稿件 →
                                          </button>
                                        )}
                                        {job.can_cancel && (
                                          <button
                                            type="button"
                                            className="text-button danger"
                                            style={{ fontSize: 11, padding: "1px 4px" }}
                                            disabled={cancellingRenderId === String(job.job_id)}
                                            onClick={() => void cancelLocalRenderJob(String(job.job_id))}
                                          >
                                            取消
                                          </button>
                                        )}
                                      </div>
                                    </div>
                                  );
                                })
                              )}
                            </div>
                          </div>
                        );
                      })()}
                      <div className="exec-popover-foot">
                        <button
                          type="button"
                          className={!isLocalReady ? "primary" : "text-button"}
                          onClick={() => {
                            setExecOpen(false);
                            setDeployOpen(true);
                          }}
                        >
                          {isNoLocal ? "立即部署本机执行端" : isLocalUnpaired ? "立即配对本机" : "部署 / 新增本机节点"}
                        </button>
                        <button
                          type="button"
                          className="text-button"
                          onClick={() => {
                            setExecOpen(false);
                            go("ops-accounts");
                          }}
                        >
                          账号与授权
                        </button>
                        {me.role === "admin" && (
                          <button
                            type="button"
                            className="text-button"
                            onClick={() => {
                              setExecOpen(false);
                              go("settings", "executor");
                            }}
                          >
                            执行器设置
                          </button>
                        )}
                      </div>
                    </div>
                  )}
                </div>
              );
            })()}
            {me.role !== "admin" && creditBalance && (
              <button
                type="button"
                className="text-button"
                style={{
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 6,
                  padding: "4px 10px",
                  borderRadius: 999,
                  background: "rgba(37, 99, 235, 0.08)",
                  fontSize: 13,
                  fontWeight: 600,
                }}
                onClick={() => go("my-credits")}
                title="查看个人积分明细与外部操作消耗"
              >
                <Coins size={14} />
                <span>可用积分 {creditBalance.available}</span>
                {Number(creditBalance.inflight || 0) > 0 && (
                  <small style={{ color: "var(--muted)", fontWeight: 400 }}>(冻结 {creditBalance.inflight})</small>
                )}
              </button>
            )}
            <NotificationBell
              items={notifItems}
              unreadCount={notifUnread}
              transcriptQueue={transcriptQueue}
              onNavigate={go}
              onRefresh={() => setNotifPulse((n) => n + 1)}
            />
            <button
              type="button"
              className="icon-button"
              onClick={() => setTourOpen(true)}
              title="新手操作引导"
              aria-label="新手操作引导"
            >
              <Compass size={17} />
            </button>
            <button
              type="button"
              className="icon-button"
              onClick={() => void handleManualRefresh()}
              disabled={refreshing}
              title={refreshing ? "正在刷新…" : "刷新当前页面与通知数据"}
              aria-label="刷新"
            >
              <RefreshCw size={17} className={refreshing ? "spin" : undefined} />
            </button>
            <span className="header-divider" />
            <div className="avatar">{me.name.slice(0, 1)}</div>
            <div className="user-summary">
              {me.name}
            </div>
            <button
              className="icon-button"
              title="退出"
              onClick={() =>
                run(async () => {
                  await post("/auth/logout", {});
                  clearRowsCache();
                  setAuthNotice("");
                  history.replaceState(null, "", location.pathname + location.search);
                  setPage("dashboard");
                  setMe(null);
                  setPreferredWriter(null);
                })
              }
            >
              <LogOut size={17} />
            </button>
          </div>
        </header>
        <main>
          <div className="page-title">
            <div>
              <h1>{pageHeading}</h1>
              {page !== "crm-customers" && page !== "crm-wechat-sync" && page !== "crm-analytics" && (
                <p>
                  {(
                    {
                      dashboard: "双平行系统总工作台：公域内容获客与私域客户经营共用一套知识库。",
                      leads: "按来源查看评论和咨询，从有效需求直接创建选题。",
                      knowledge: "双系统共享知识库：获客内容与 CRM 客户档案统一沉淀、按权限协同。",
                      settings: "统一管理模型、密钥与外部服务。",
                      "my-settings": "个人品牌视觉与常用模板（全角色可用）、专属声音克隆、禅境数字人、登录密码修改与微信公众号接入，数据独立隔离。",
                      "my-credits": "查看当前可用积分、进行中冻结、消费与充值流水，以及个人凭证操作明细。",
                      credits: "全平台成员与操作项积分消耗统计、外部供应商只读余额对账与规则配置。",
                      "ai-usage": "系统内全部 AI 功能的模型分配、调用次数与 Token 消耗，仅管理员可见。",
                      writers: "完善老板档案并生成老板说明书存入知识库，统一管理默认写手表达规则。",
                      "crm-overview": "掌控私域客户来源分布、S/A级高意向客户、今日待跟进清单与30天续保预警。",
                      "crm-resources": "从共享知识库收藏高频发客资料，一键复制发送给客户。",
                      "ops-corrections": "追踪客户对默认文案、短视频、排版及封面 Skill 生成结果的手动修改与参数改造，助力默认 Skill 持续优化。",
                    } as Row
                  )[page] || "每一步有记录，让团队协作更清晰。"}
                </p>
              )}
            </div>
            {page !== "writers" && <div className="page-date">
              {new Date().toLocaleDateString("zh-CN", {
                month: "long",
                day: "numeric",
                weekday: "long",
              })}
            </div>}
          </div>
          {error && (
            <div role="alert" className="error-banner">
              {error}
              <button onClick={() => setError("")}>关闭</button>
            </div>
          )}
          <Fragment key={me.id + ":" + (me.data_revision || "")}>
          {!can(page) ? (
            <Card>
              <Empty
                title={page === "settings" || page === "users" ? "仅管理员可访问" : "当前角色未获授权"}
                body="请从导航选择已授权的功能。"
              />
            </Card>
          ) : page === "dashboard" ? (
            <Dashboard {...ctx} />
          ) : page === "materials" ? (
            <Topics
              {...ctx}
              preferredWriter={preferredWriter}
              initialSearch={topicSearchReq}
              onConsumeInitialSearch={() => setTopicSearchReq(null)}
              initialMaterialId={selectedMaterialId}
              onConsumeInitialMaterial={() => {
                setSelectedMaterialId(undefined);
                if (location.hash.includes("?material=")) history.replaceState(null, "", "#materials");
              }}
            />
          ) : page === "pending-materials" ? (
            <PendingMaterials
              {...ctx}
              preferredWriter={preferredWriter}
              initialMaterialId={selectedMaterialId}
              onConsumeInitialMaterial={() => {
                setSelectedMaterialId(undefined);
                if (location.hash.includes("?material=")) history.replaceState(null, "", "#pending-materials");
              }}
              onSearchFromTopic={(keywords, autoRun) => {
                setTopicSearchReq({ keywords, autoRun, nonce: Date.now() });
                go("materials");
              }}
            />
          ) : page === "authors" ? (
            <Authors {...ctx} />
          ) : page === "help" ? (
            <Help {...ctx} />
          ) : page === "knowledge" ? (
            <Knowledge
              {...ctx}
              initialCategoryId={selectedKnowledgeDirId}
              onConsumeInitialCategory={() => {
                setSelectedKnowledgeDirId(undefined);
                if (location.hash.includes("?dir=")) history.replaceState(null, "", "#knowledge");
              }}
            />
          ) : page === "crm-overview" ? (
            <CrmOverview {...ctx} />
          ) : page === "crm-analytics" ? (
            <CrmAnalytics {...ctx} />
          ) : page === "crm-customers" ? (
            <CrmCustomers
              {...ctx}
              initialCustomerId={selectedCrmCustomerId}
              onConsumeInitialCustomer={() => {
                setSelectedCrmCustomerId(undefined);
                if (location.hash.includes("?customer=")) history.replaceState(null, "", "#crm-customers");
              }}
              initialLevelFilter={selectedCrmLevel}
              onConsumeInitialLevel={() => {
                setSelectedCrmLevel(undefined);
                if (location.hash.includes("?level=")) history.replaceState(null, "", "#crm-customers");
              }}
            />
          ) : page === "crm-wechat-sync" ? (
            <CrmWechatSync {...ctx} onOpenDeploy={() => setDeployOpen(true)} />
          ) : page === "crm-resources" ? (
            <CrmResources {...ctx} />
          ) : page === "writers" ? (
            <Writers {...ctx} onRewrite={(writerId) => {
              setPreferredWriter({writerId});
              go("materials");
            }} />
          ) : page === "settings" ? (
            <SettingsPage {...ctx} initialTab={selectedSettingsTab} />
          ) : page === "credits" ? (
            <CreditsAdminPage {...ctx} />
          ) : page === "ai-usage" ? (
            <AiUsagePage {...ctx} />
          ) : page === "skill-studio" ? (
            <SkillStudioPage {...ctx} />
          ) : page === "my-credits" ? (
            <MyCreditsPage {...ctx} />
          ) : page === "my-settings" ? (
            <PersonalSettingsPage {...ctx} />
          ) : page === "users" ? (
            <UsersPage {...ctx} />
          ) : page === "drafts" ? (
            <Drafts key={selectedDraftId || "drafts"} {...ctx} initialDraftId={selectedDraftId} />
          ) : page === "assets" ? (
            <Assets key={selectedDraftId || "assets"} {...ctx} initialDraftId={selectedDraftId} />
          ) : page === "ops-accounts" ? (
            <OpsAccounts {...ctx} />
          ) : page === "ops-challenges" ? (
            <OpsChallenges {...ctx} />
          ) : page === "ops-calendar" ? (
            <OpsCalendar {...ctx} />
          ) : page === "ops-tasks" ? (
            <OpsTasks key={publishDraftId || selectedScheduleId || "ops-tasks"} {...ctx}
              initialDraftId={publishDraftId} initialScheduleId={selectedScheduleId} />
          ) : page === "ops-posts" ? (
            <OpsPosts {...ctx} />
          ) : page === "ops-interactions" ? (
            <OpsInteractions
              {...ctx}
              initialAccountId={selectedInteractionAccountId}
              onUnreadChange={(counts) => {
                if (counts) {
                  if (typeof counts.dm === "number") setUnreadDmCount(Math.max(0, counts.dm));
                  if (typeof counts.comments === "number") setUnreadCommentCount(Math.max(0, counts.comments));
                }
                setNotifPulse((n) => n + 1);
              }}
            />
          ) : page === "ops-monitors" ? (
            <OpsMonitors {...ctx} />
          ) : page === "ops-corrections" ? (
            <OpsCorrections
              {...ctx}
              initialCorrectionId={selectedCorrectionId}
              onConsumeInitialCorrection={() => setSelectedCorrectionId(undefined)}
              onReadChange={() => setNotifPulse((n) => n + 1)}
            />
          ) : page === "reports" ? (
            <Reports key={reportMaterialId || "reports"} {...ctx} materialId={reportMaterialId} />
          ) : (
            <Dashboard {...ctx} />
          )}
          </Fragment>
          <footer>
            <span>
              {activeSystem === "crm"
                ? ""
                : "获客空间 · 让知识持续转化为内容价值"}
            </span>
            <span>本地工作空间</span>
          </footer>
        </main>
      </div>
      {(canManageAccounts || can("crm-wechat-sync")) && deployOpen && (
        <AgentDeployModal
          ctx={ctx}
          onClose={() => setDeployOpen(false)}
          onDone={() => {
            void probeLocalAgentHealth(true);
            api<Row>("/ops/nodes").then(setExecInfo).catch(() => {});
            refresh();
          }}
        />
      )}
      {commandsModalNode && (
        <NodeCommandsModal
          nodeId={commandsModalNode.id}
          nodeName={commandsModalNode.name}
          notify={notify}
          onClose={() => setCommandsModalNode(null)}
          onChanged={() => {
            api<Row>("/ops/nodes").then(setExecInfo).catch(() => {});
          }}
        />
      )}
      {execUpgradeModal && (
        <AgentUpgradeModal
          node={execUpgradeModal.node}
          plan={execUpgradeModal.plan}
          currentUserId={me?.id ? String(me.id) : undefined}
          latestVersion={String(execInfo?.latest_agent_version || "")}
          switchingOs={upgradingNodeId === String(execUpgradeModal.node.id)}
          onChangeOs={(nextOs) => void triggerExecNodeUpgrade(execUpgradeModal.node, nextOs)}
          onClose={() => setExecUpgradeModal(null)}
          onNotify={notify}
          onUpgraded={(next) => {
            if (next) {
              setExecInfo(next);
            } else {
              api<Row>("/ops/nodes").then(setExecInfo).catch(() => {});
            }
          }}
        />
      )}
      {creditAlert && (
        <Modal title="积分不足，操作已拦截" onClose={() => setCreditAlert(null)}>
          <div style={{ display: "grid", gap: 12 }}>
            <p style={{ margin: 0, lineHeight: 1.6 }}>
              {String(creditAlert.message || "当前可用积分不足以发起该操作，请联系管理员重置或充值积分。")}
            </p>
            <div style={{ fontSize: 13, color: "var(--muted)" }}>
              当前可用积分：<strong>{creditAlert.available_credits ?? "—"}</strong> · 本操作需要：<strong>{creditAlert.required_credits ?? "—"}</strong>
            </div>
            <div className="modal-actions">
              <button
                type="button"
                className="text-button"
                onClick={() => {
                  setCreditAlert(null);
                  go("my-credits");
                }}
              >
                查看个人积分流水
              </button>
              <button type="button" className="primary" onClick={() => setCreditAlert(null)}>
                知道了
              </button>
            </div>
          </div>
        </Modal>
      )}
      {toast && (
        <div className="toast" role="status">
          <Check size={18} />
          {toast}
        </div>
      )}
      <OnboardingTour
        open={tourOpen}
        userId={String(me.id || "")}
        currentPage={page}
        can={can}
        go={(target) => {
          if (activeSystem !== "acquisition") setActiveSystem("acquisition");
          go(target);
        }}
        onClose={() => setTourOpen(false)}
      />
    </div>
    </AccountHealthProvider>
  );
}
