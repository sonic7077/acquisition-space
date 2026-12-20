import { Fragment, useEffect, useState } from "react";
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
} from "lucide-react";
import { api, post, type Row } from "./api";

import { ROLE, Empty, Card, Badge, Modal } from "./components/ui";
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
import NodeCommandsModal from "./components/NodeCommandsModal";
import { useLocalNodeStatus } from "./components/LocalNodeDeployBanner";
import { probeLocalAgentHealth } from "./api";
import Login from "./pages/Login";
import { canUseFeature, clearRowsCache } from "./context";
import Dashboard from "./pages/Dashboard";
import Knowledge from "./pages/Knowledge";
import Writers from "./pages/Writers";
import { type WriterPreference } from "./pages/MaterialWriterDialog";
import SettingsPage from "./pages/SettingsPage";
import PersonalSettingsPage from "./pages/PersonalSettingsPage";
import CreditsAdminPage from "./pages/CreditsAdminPage";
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
const GROUPS = [
  { name: "", items: [["dashboard", "工作台", LayoutDashboard]] },
  {
    name: "内容生产",
    items: [
      ["materials", "选题库", Lightbulb],
      ["pending-materials", "待处理素材", ListTodo],
      ["authors", "对标博主", Users],
      ["drafts", "审稿", FileCheck],
      ["assets", "待发布任务", Clapperboard],
    ],
  },
  {
    name: "运营",
    items: [
      ["ops-accounts", "账号与授权", UserCheck],
      ["ops-challenges", "授权中心", ShieldAlert],
      ["ops-calendar", "发布日历", CalendarDays],
      ["ops-tasks", "发布任务", Send],
      ["ops-posts", "作品与数据", Video],
      ["ops-interactions", "评论与私信", MessagesSquare],
      ["ops-monitors", "监控与告警", Activity],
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
  {
    name: "管理",
    items: [
      ["users", "用户管理", Users],
      ["credits", "积分管理", Coins],
      ["settings", "系统设置", Settings],
      ["my-credits", "个人积分", Coins],
      ["my-settings", "个人配置", Settings],
    ],
  },
];
const ALL = GROUPS.flatMap((g) => g.items);
const getError = (e: unknown) => (e instanceof Error ? e.message : "操作失败");
function currentPage() {
  const hash = location.hash.slice(1).split("?")[0];
  if (hash === "needs" || hash === "leads") return "materials";
  if (hash === "schedules") return "ops-tasks";
  return ALL.some(([id]) => id === hash) ? hash : "dashboard";
}
function reportSelection() {
  return currentPage() === "reports" ? new URLSearchParams(location.hash.split("?")[1]).get("material") || undefined : undefined;
}
function materialSelection() {
  const p = currentPage();
  return p === "materials" || p === "pending-materials"
    ? new URLSearchParams(location.hash.split("?")[1]).get("material") || undefined
    : undefined;
}

export default function App() {
  const [me, setMe] = useState<Row | null>(null),
    [ready, setReady] = useState(false),
    [page, setPage] = useState(currentPage),
    [reportMaterialId, setReportMaterialId] = useState(() => reportSelection()),
    [selectedMaterialId, setSelectedMaterialId] = useState(() => materialSelection()),
    [preferredWriter, setPreferredWriter] = useState<WriterPreference | null>(null),
    [selectedDraftId, setSelectedDraftId] = useState<string>(),
    [selectedScheduleId, setSelectedScheduleId] = useState<string>(),
    [publishDraftId, setPublishDraftId] = useState<string>(),
    [selectedSettingsTab, setSelectedSettingsTab] = useState<string>(),
    [selectedInteractionAccountId, setSelectedInteractionAccountId] = useState<string>(),
    [version, setVersion] = useState(0),
    [error, setError] = useState(""),
    [toast, setToast] = useState(""),
    [collapsed, setCollapsed] = useState(false),
    [execInfo, setExecInfo] = useState<Row | null>(null),
    [execOpen, setExecOpen] = useState(false),
    [deployOpen, setDeployOpen] = useState(false),
    [commandsModalNode, setCommandsModalNode] = useState<{ id: string; name: string } | null>(null),
    [notifItems, setNotifItems] = useState<Row[]>([]),
    [notifUnread, setNotifUnread] = useState(0),
    [pendingPublishCount, setPendingPublishCount] = useState(0),
    [pendingMaterialsCount, setPendingMaterialsCount] = useState(0),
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
    [creditAlert, setCreditAlert] = useState<Row | null>(null);
  const can = (feature: string) =>
    canUseFeature(me, feature) || (feature === "ops-calendar" && canUseFeature(me, "ops-tasks"));
  const canManageAccounts = can("ops-accounts");
  const unreadInteractionsCount = unreadDmCount + unreadCommentCount;
  const unreadInteractionsTitle = (() => {
    const parts: string[] = [];
    if (unreadCommentCount > 0) parts.push(`${unreadCommentCount} 条未读评论`);
    if (unreadDmCount > 0) parts.push(`${unreadDmCount} 条未读私信`);
    return parts.length ? `评论与私信（${parts.join(" · ")}）` : "评论与私信";
  })();
  const sessionId = me?.id;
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
          JSON.stringify(current.features) === JSON.stringify(user.features) ? current : user);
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
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") {
        fetchExec();
      }
    }, 60000);
    return () => {
      active = false;
      controller?.abort();
      window.clearInterval(timer);
    };
  }, [canManageAccounts, version]);
  const localNodeState = useLocalNodeStatus(execInfo, me?.id, canManageAccounts ? 30000 : 0);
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
      setPage(currentPage());
      setReportMaterialId(reportSelection());
      setSelectedMaterialId(materialSelection());
    };
    cb();
    window.addEventListener("hashchange", cb);
    return () => window.removeEventListener("hashchange", cb);
  }, []);
  useEffect(() => {
    if (page !== "materials") setPreferredWriter(null);
  }, [page]);
  const go = (next: string, selectedId?: string) => {
    setSelectedDraftId(next === "drafts" || next === "assets" ? selectedId : undefined);
    setSelectedScheduleId(next === "ops-tasks" ? selectedId : undefined);
    setPublishDraftId(next === "ops-tasks/new" ? selectedId : undefined);
    setSelectedSettingsTab(next === "settings" ? selectedId : undefined);
    setSelectedInteractionAccountId(next === "ops-interactions" ? selectedId : undefined);
    setReportMaterialId(next === "reports" ? selectedId : undefined);
    setSelectedMaterialId(next === "materials" || next === "pending-materials" ? selectedId : undefined);
    const destination = next === "ops-tasks/new" ? "ops-tasks" : next;
    const hasMaterialQuery = (next === "reports" || next === "materials" || next === "pending-materials") && selectedId;
    location.hash = hasMaterialQuery ? destination + "?material=" + encodeURIComponent(selectedId) : destination;
    if (destination !== page && !hasMaterialQuery) {
      window.scrollTo({ top: 0, behavior: "auto" });
    }
    setPage(destination);
    setError("");
  };
  if (!ready)
    return (
      <div className="login-wrap">
        <CartoonLoading text="正在连接工作台，请稍等…" />
      </div>
    );
  if (!me)
    return (
      <Login
        onLogin={(u) => {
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
  const title = page === "users" && me.role === "leader" ? "数据分享" : (ALL.find((r) => r[0] === page)?.[1] as string) || "工作台";
  const pageHeading = page === "assets" ? "待发布内容" : title;
  const group = GROUPS.find((g) => g.items.some((i) => i[0] === page))?.name;
  const ctx = { me, version, run, go, notify, can };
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
      <aside>
        <a className="brand" href="#dashboard">
          <span className="brand-icon">获</span>
          <div>
            获客空间<span>内容驱动 · 持续获客</span>
          </div>
        </a>
        <div className="workspace-label">
          团队工作空间 <span>LOCAL</span>
        </div>
        <nav>
          {GROUPS.filter(g => g.items.some(([id]) => can(id as string) && !(id === "users" && me.role === "leader"))).map((g) => (
            <div className="nav-group" key={g.name}>
              {g.name && <div className="nav-label">{g.name}</div>}
              {g.items
                .filter(([id]) => can(id as string) && !(id === "users" && me.role === "leader"))
                .map(([id, label, Icon]) => (
                  <button
                    className={page === id ? "active" : ""}
                    key={id as string}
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
          </div>
          <div className="header-right">
            <ExpiredAccountsHeaderPill onGoAccounts={() => go("ops-accounts")} />
            {canManageAccounts && (() => {
              const execNodes: Row[] = execInfo?.nodes || [];
              const localMatched = localNodeState.localNode;
              const localProbeId = localNodeState.localProbe?.node_id || null;
              const onlineCount = execNodes.filter((n) => n.status === "online").length;
              const runningCount = execNodes.reduce(
                (sum, n) => sum + Number(n.queued_commands || 0) + Number(n.running_commands || 0),
                0,
              );
              const isLocalReady = localNodeState.status === "local_ready";
              const isLocalMcpErr = localNodeState.status === "local_mcp_error";
              const isLocalUnpaired = localNodeState.status === "local_unpaired";
              const isInstalledStopped = localNodeState.status === "local_installed_stopped";
              const isPortConflict = localNodeState.status === "local_port_conflict";
              const isNoLocal = localNodeState.status === "no_local_node";
              const pillName = localMatched
                ? localMatched.name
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
                ? "本机在线"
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
              return (
                <div className="exec-status-wrap">
                  <button
                    type="button"
                    className="exec-pill"
                    aria-label="本机执行端状态"
                    aria-expanded={execOpen}
                    onClick={() => setExecOpen((v) => !v)}
                  >
                    <span className={`exec-dot ${dotTone}`} />
                    <span>{pillName}</span>
                    <small>{pillSub}</small>
                    {runningCount > 0 && <small className="exec-busy-tag">执行中 {runningCount}</small>}
                  </button>
                  {execOpen && (
                    <div className="exec-popover" role="dialog" aria-label="本机执行端状态面板">
                      <div className="exec-popover-head">
                        <div>
                          <strong>本机发布执行端状态</strong>
                          <small className="muted">
                            用户多节点 · {isLocalReady ? "当前本机已就绪" : isPortConflict ? "本机端口被占用" : isInstalledStopped ? "已安装但服务未启动" : isNoLocal ? "当前电脑未部署" : isLocalUnpaired ? "当前电脑待配对" : "本机发布端异常"} · 在线 {onlineCount}/{execNodes.length}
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
                      <div className="exec-popover-list">
                        {execNodes.length > 0 ? (
                          execNodes.map((n: Row) => (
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
                                    {localProbeId && n.id === localProbeId && (
                                      <span className="badge good">当前本机</span>
                                    )}
                                    {n.is_default && <span className="badge">默认定时</span>}
                                    {n.owner_user_id === me.id && (!localProbeId || n.id !== localProbeId) && (
                                      <span className="badge">我的设备</span>
                                    )}
                                    {n.upgrade_available && <span className="badge warn">可升级</span>}
                                  </div>
                                  <small className="muted">
                                    Agent {n.agent_version ? `v${n.agent_version}` : "旧版"} ·{" "}
                                    {channelLabel(n.channel)} · 127.0.0.1:{n.local_port || 18899} ·{" "}
                                    {n.active_poll
                                      ? `长轮询连线中 · ${formatHeartbeatAge(n.heartbeat_age_sec)}`
                                      : formatHeartbeatAge(n.heartbeat_age_sec)}{" "}
                                    · 队列 {(n.queued_commands || 0) + (n.running_commands || 0)}
                                    {n.status === "mcp_error" && n.mcp_error ? ` · ${n.mcp_error}` : ""}
                                  </small>
                                </div>
                              </div>
                              <div className="exec-popover-node-actions" style={{ display: "flex", gap: 6, alignItems: "center" }}>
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
                          ))
                        ) : (
                          <p className="muted">尚未在任何电脑部署本机执行端</p>
                        )}
                      </div>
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
              <small>{ROLE[me.role]}</small>
            </div>
            <button
              className="icon-button"
              title="退出"
              onClick={() =>
                run(async () => {
                  await post("/auth/logout", {});
                  clearRowsCache();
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
              {page !== "writers" && <p className="eyebrow">YOUR CONTENT GROWTH WORKSPACE</p>}
              <h1>{pageHeading}</h1>
              <p>
                {(
                  {
                    dashboard: "把灵感变成内容，把内容变成客户。",
                    leads: "按来源查看评论和咨询，从有效需求直接创建选题。",
                    knowledge: "让已有知识成为写手的可靠依据。",
                    settings: "统一管理模型、密钥与外部服务。",
                    "my-settings": "仅对当前账号有效的个人配置、专属声音克隆、禅境数字人、登录密码修改与微信公众号接入，数据独立隔离。",
                    "my-credits": "查看当前可用积分、进行中冻结、消费与充值流水，以及个人凭证操作明细。",
                    credits: "全平台成员与操作项积分消耗统计、外部供应商只读余额对账与规则配置。",
                    writers: "完善老板档案并生成老板说明书存入知识库，统一管理默认写手表达规则。",
                  } as Row
                )[page] || "每一步有记录，让团队协作更清晰。"}
              </p>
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
            <Knowledge {...ctx} />
          ) : page === "writers" ? (
            <Writers {...ctx} onRewrite={(writerId) => {
              setPreferredWriter({writerId});
              go("materials");
            }} />
          ) : page === "settings" ? (
            <SettingsPage {...ctx} initialTab={selectedSettingsTab} />
          ) : page === "credits" ? (
            <CreditsAdminPage {...ctx} />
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
          ) : page === "reports" ? (
            <Reports key={reportMaterialId || "reports"} {...ctx} materialId={reportMaterialId} />
          ) : (
            <Dashboard {...ctx} />
          )}
          </Fragment>
          <footer>
            获客空间 · 让知识持续转化为内容价值 <span>本地工作空间</span>
          </footer>
        </main>
      </div>
      {canManageAccounts && deployOpen && (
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
    </div>
    </AccountHealthProvider>
  );
}
