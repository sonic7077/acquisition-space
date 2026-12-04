import { Fragment, useEffect, useState } from "react";
import {
  LayoutDashboard,
  Lightbulb,
  Users,
  FileCheck,
  Clapperboard,
  CalendarDays,
  ChartNoAxesCombined,
  MessageSquare,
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
} from "lucide-react";
import { api, post, type Row } from "./api";

import { ROLE, Empty, Card, Badge } from "./components/ui";
import ExecutorNodesPanel, {
  EXECUTOR_MODES,
  channelLabel,
  formatHeartbeatAge,
} from "./components/ExecutorNodesPanel";
import AgentDeployModal from "./components/AgentDeployModal";
import Login from "./pages/Login";
import { canUseFeature } from "./context";
import Dashboard from "./pages/Dashboard";
import Knowledge from "./pages/Knowledge";
import Writers from "./pages/Writers";
import { type WriterPreference } from "./pages/MaterialWriterDialog";
import SettingsPage from "./pages/SettingsPage";
import UsersPage from "./pages/UsersPage";
import Leads from "./pages/Leads";
import Topics from "./pages/Topics";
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
      ["leads", "客户线索", MessageSquare],
    ],
  },
  {
    name: "内容基础",
    items: [
      ["knowledge", "知识库", BookOpen],
      ["writers", "IP与写手", BrainCircuit],
      ["help", "使用说明", BookOpen],
    ],
  },
  {
    name: "管理",
    items: [
      ["users", "用户管理", Users],
      ["settings", "系统设置", Settings],
    ],
  },
];
const ALL = GROUPS.flatMap((g) => g.items);
const getError = (e: unknown) => (e instanceof Error ? e.message : "操作失败");
function currentPage() {
  const hash = location.hash.slice(1);
  if (hash === "needs") return "leads";
  if (hash === "schedules") return "ops-tasks";
  return ALL.some(([id]) => id === hash) ? hash : "dashboard";
}
export default function App() {
  const [me, setMe] = useState<Row | null>(null),
    [ready, setReady] = useState(false),
    [page, setPage] = useState(currentPage),
    [ips, setIps] = useState<Row[]>([]),
    [ip, setIp] = useState(""),
    [preferredWriter, setPreferredWriter] = useState<WriterPreference | null>(null),
    [selectedDraftId, setSelectedDraftId] = useState<string>(),
    [selectedScheduleId, setSelectedScheduleId] = useState<string>(),
    [publishDraftId, setPublishDraftId] = useState<string>(),
    [selectedSettingsTab, setSelectedSettingsTab] = useState<string>(),
    [version, setVersion] = useState(0),
    [error, setError] = useState(""),
    [toast, setToast] = useState(""),
    [collapsed, setCollapsed] = useState(false),
    [execInfo, setExecInfo] = useState<Row | null>(null),
    [execOpen, setExecOpen] = useState(false),
    [deployOpen, setDeployOpen] = useState(false);
  const can = (feature: string) =>
    canUseFeature(me, feature) || (feature === "ops-calendar" && canUseFeature(me, "ops-tasks"));
  const canManageAccounts = can("ops-accounts");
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
      .then(setMe)
      .catch(() => {})
      .finally(() => setReady(true));
  }, []);
  useEffect(() => {
    if (!sessionId) return;
    let active = true;
    const refreshPermissions = () => {
      if (document.visibilityState !== "visible") return;
      api<Row>("/auth/me").then(user => {
        if (!active) return;
        setMe(current => current && current.id === user.id &&
          current.role === user.role && current.data_revision === user.data_revision &&
          JSON.stringify(current.features) === JSON.stringify(user.features) ? current : user);
      }).catch(() => {});
    };
    refreshPermissions();
    const timer = window.setInterval(refreshPermissions, 15000);
    document.addEventListener("visibilitychange", refreshPermissions);
    return () => {
      active = false;
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", refreshPermissions);
    };
  }, [sessionId, version]);
  useEffect(() => {
    if (!me) return;
    let active = true;
    api<Row[]>("/ips").then(items => {
      if (!active) return;
      setIps(items);
      setIp(selected => items.some(item => item.id === selected) ? selected : "");
    }).catch(error => {
      if (active) setError(getError(error));
    });
    return () => { active = false; };
  }, [me, version]);
  useEffect(() => {
    if (!canManageAccounts) {
      setExecInfo(null);
      setExecOpen(false);
      return;
    }
    const fetchExec = () => {
      api<Row>("/ops/nodes").then(setExecInfo).catch(() => {});
    };
    fetchExec();
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") {
        fetchExec();
      }
    }, 4000);
    return () => window.clearInterval(timer);
  }, [canManageAccounts, version]);
  useEffect(() => {
    const cb = () => {
      if (["#needs", "#schedules"].includes(location.hash)) history.replaceState(null, "", "#" + currentPage());
      setPage(currentPage());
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
    if ((next === "drafts" || next === "assets" || next === "ops-tasks/new" || next === "ops-tasks") && selectedId) setIp("");
    const destination = next === "ops-tasks/new" ? "ops-tasks" : next;
    location.hash = destination;
    setPage(destination);
    setError("");
  };
  if (!ready)
    return (
      <div className="login-wrap">
        <p>正在连接本地工作台…</p>
      </div>
    );
  if (!me)
    return (
      <Login
        onLogin={(u) => {
          if (!location.hash && !canUseFeature(u, "dashboard")) {
            const first = ALL.find(([id]) => canUseFeature(u, id as string));
            if (first) location.hash = first[0] as string;
          }
          setMe(u);
        }}
      />
    );
  const title = page === "users" && me.role === "leader" ? "数据分享" : (ALL.find((r) => r[0] === page)?.[1] as string) || "工作台";
  const pageHeading = page === "assets" ? "待发布内容" : title;
  const group = GROUPS.find((g) => g.items.some((i) => i[0] === page))?.name;
  const ctx = { me, ips, ip, version, run, go, notify, can };
  return (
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
          {GROUPS.filter(g => g.items.some(([id]) => can(id as string))).map((g) => (
            <div className="nav-group" key={g.name}>
              {g.name && <div className="nav-label">{g.name}</div>}
              {g.items
                .filter(([id]) => can(id as string))
                .map(([id, label, Icon]) => (
                  <button
                    className={page === id ? "active" : ""}
                    key={id as string}
                    aria-label={id === "users" && me.role === "leader" ? "数据分享" : label as string}
                    title={id === "users" && me.role === "leader" ? "数据分享" : label as string}
                    onClick={() => go(id as string)}
                  >
                    <Icon size={18} />
                    <span>{id === "users" && me.role === "leader" ? "数据分享" : label as string}</span>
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
            {canManageAccounts && (() => {
              const execNodes: Row[] = execInfo?.nodes || [];
              const onlineCount = execNodes.filter((n) => n.status === "online").length;
              const runningCount = execNodes.reduce(
                (sum, n) => sum + Number(n.queued_commands || 0) + Number(n.running_commands || 0),
                0,
              );
              const modeKey = execInfo?.mode || "manual";
              const dotTone =
                onlineCount > 0 ? "online" : modeKey === "manual" ? "idle" : "offline";
              return (
                <div className="exec-status-wrap">
                  <button
                    type="button"
                    className="exec-pill"
                    aria-label="执行器实时状态"
                    aria-expanded={execOpen}
                    onClick={() => setExecOpen((v) => !v)}
                  >
                    <span className={`exec-dot ${dotTone}`} />
                    <span>{EXECUTOR_MODES[modeKey] || modeKey}</span>
                    <small>
                      在线 {onlineCount}/{execNodes.length}
                    </small>
                    {runningCount > 0 && <small className="exec-busy-tag">执行中 {runningCount}</small>}
                  </button>
                  {execOpen && (
                    <div className="exec-popover" role="dialog" aria-label="执行器实时状态面板">
                      <div className="exec-popover-head">
                        <div>
                          <strong>渠道推广器执行器实时状态</strong>
                          <small className="muted">
                            当前模式：{EXECUTOR_MODES[modeKey] || modeKey}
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
                      {(execInfo?.pending_promoter_activations || []).length > 0 && (
                        <div className="ops-pending-banner" style={{ marginBottom: 10, padding: "8px 10px" }}>
                          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                            <small>
                              发现 {(execInfo?.pending_promoter_activations || []).length} 个未激活渠道推广器账号
                            </small>
                            <button
                              type="button"
                              className="text-button primary-text"
                              onClick={() => {
                                setExecOpen(false);
                                go("ops-accounts");
                              }}
                            >
                              去节点管理激活
                            </button>
                          </div>
                        </div>
                      )}
                      {me.role === "admin" && (
                        <div className="mode-switcher exec-popover-modes">
                          {["server_direct", "server_relay", "client_local", "hybrid", "manual"].map(
                            (m) => (
                              <button
                                key={m}
                                type="button"
                                className={
                                  "mode-pill" +
                                  (modeKey === m ? " active" : "") +
                                  (m === "server_direct" ? " fallback" : "")
                                }
                                onClick={() =>
                                  run(async () => {
                                    setExecInfo(await post("/ops/executor/switch", { mode: m }));
                                  }, `执行模式已切换为「${EXECUTOR_MODES[m]}」`)
                                }
                              >
                                {EXECUTOR_MODES[m]}
                              </button>
                            ),
                          )}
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
                                    {n.is_default && <span className="badge good">默认</span>}
                                  </div>
                                  <small className="muted">
                                    {channelLabel(n.channel)} ·{" "}
                                    {n.active_poll
                                      ? "长轮询连线中"
                                      : formatHeartbeatAge(n.heartbeat_age_sec)}{" "}
                                    · 队列 {(n.queued_commands || 0) + (n.running_commands || 0)}
                                  </small>
                                </div>
                              </div>
                              <div className="exec-popover-node-actions">
                                <span className={`badge ${n.agent_online ? "good" : "bad"}`}>
                                  {n.agent_online ? "Agent在线" : "Agent离线"}
                                </span>
                                <span className={`badge ${n.mcp_online ? "good" : n.agent_online ? "warn" : "bad"}`}>
                                  {n.mcp_online ? "MCP在线" : "MCP离线"}
                                </span>
                                {me.role === "admin" && n.status !== "revoked" && !n.is_default && (
                                  <button
                                    type="button"
                                    className="text-button"
                                    onClick={() =>
                                      run(async () => {
                                        setExecInfo(
                                          await post("/ops/executor/switch", {
                                            default_node_id: n.id,
                                          }),
                                        );
                                      }, `已将「${n.name}」设为默认执行节点`)
                                    }
                                  >
                                    设为默认
                                  </button>
                                )}
                              </div>
                            </div>
                          ))
                        ) : (
                          <p className="muted">暂无执行节点</p>
                        )}
                      </div>
                      <div className="exec-popover-foot">
                        <button
                          type="button"
                          className="text-button"
                          onClick={() => {
                            setExecOpen(false);
                            setDeployOpen(true);
                          }}
                        >
                          部署 / 启动 Agent
                        </button>
                        <button
                          type="button"
                          className="text-button"
                          onClick={() => {
                            setExecOpen(false);
                            go("ops-accounts");
                          }}
                        >
                          账号与节点管理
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
            {page !== "writers" && <select
              aria-label="筛选IP"
              value={ip}
              onChange={(e) => { setIp(e.target.value); setPreferredWriter(null); }}
            >
              <option value="">全部授权IP</option>
              {ips.map((i) => (
                <option key={i.id} value={i.id}>
                  {i.name}
                </option>
              ))}
            </select>}
            <button
              className="icon-button"
              onClick={refresh}
              title="刷新本地数据"
              aria-label="刷新"
            >
              <RefreshCw size={17} />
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
                  setMe(null);
                  setIps([]);
                  setIp("");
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
                    writers: "结合写手资料和知识库，生成可用于素材改写的专属 Skill。",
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
            <Topics {...ctx} preferredWriter={preferredWriter} />
          ) : page === "authors" ? (
            <Authors {...ctx} />
          ) : page === "help" ? (
            <Help {...ctx} />
          ) : page === "leads" ? (
            <Leads {...ctx} />
          ) : page === "knowledge" ? (
            <Knowledge {...ctx} />
          ) : page === "writers" ? (
            <Writers {...ctx} onRewrite={(ipId, writerId) => {
              setIp("");
              setPreferredWriter({ipId, writerId});
              go("materials");
            }} />
          ) : page === "settings" ? (
            <SettingsPage {...ctx} initialTab={selectedSettingsTab} />
          ) : page === "users" ? (
            <UsersPage {...ctx} />
          ) : page === "drafts" ? (
            <Drafts key={selectedDraftId || "drafts"} {...ctx} initialDraftId={selectedDraftId} />
          ) : page === "assets" ? (
            <Assets key={selectedDraftId || ip || "assets"} {...ctx} initialDraftId={selectedDraftId} />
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
            <OpsInteractions {...ctx} />
          ) : page === "ops-monitors" ? (
            <OpsMonitors {...ctx} />
          ) : page === "reports" ? (
            <Reports {...ctx} />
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
            api<Row>("/ops/nodes").then(setExecInfo).catch(() => {});
            refresh();
          }}
        />
      )}
      {toast && (
        <div className="toast" role="status">
          <Check size={18} />
          {toast}
        </div>
      )}
    </div>
  );
}
