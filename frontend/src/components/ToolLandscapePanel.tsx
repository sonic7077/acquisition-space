import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Cloud,
  Copy,
  Database,
  HardDrive,
  RefreshCw,
  Search,
  Wrench,
  Zap,
} from "lucide-react";
import { api, post, put, type Row } from "../api";

const INPUT_LABELS: Record<string, string> = {
  text: "文本",
  image: "图片",
  video: "视频",
  audio: "音频",
};

const OUTPUT_LABELS: Record<string, string> = {
  copywriting: "文案",
  card_images: "图文卡片",
  cover_image: "封面图",
  video_portrait: "竖屏视频",
  video_landscape: "横屏视频",
};

const CHANNEL_LABELS: Record<string, string> = {
  xiaohongshu: "小红书",
  douyin: "抖音",
  channels: "视频号",
  wechat_mp: "公众号",
  moments: "朋友圈",
  universal: "全渠道",
};

const SCENARIO_LABELS: Record<string, string> = {
  knowledge_explainer: "科普讲解",
  storytelling: "故事口播",
  comparison: "对比拆解",
  talking_head: "数字人/口播",
  case_review: "案例复盘",
  quote_card: "金句卡片",
};

const DOMAIN_LABELS: Record<string, string> = {
  media_processing: "音视频处理",
  browser_rendering: "网页/矢量渲染",
  speech_asr: "语音识别对齐",
  typography: "中文字体",
  image_composition: "图像合成",
  audio_assets: "音频素材",
  pixel_art_engine: "像素动画引擎",
};

const PLATFORM_LABELS: Record<string, string> = {
  macos_arm64: "macOS (Apple Silicon · arm64)",
  macos_x64: "macOS (Intel · x64)",
  windows_x64: "Windows (64位 · x64)",
  linux_x64: "Linux (x64)",
  linux_arm64: "Linux (arm64)",
  noarch: "全平台通用 (noarch)",
};

const COS_STATUS_BADGE: Record<string, { label: string; bg: string; color: string; border: string }> = {
  ready: { label: "COS 已就绪", bg: "#ecfdf5", color: "#047857", border: "#a7f3d0" },
  outdated: { label: "版本待升级", bg: "#fffbeb", color: "#b45309", border: "#fde68a" },
  local_only: { label: "仅本地未上传", bg: "#eff6ff", color: "#1d4ed8", border: "#bfdbfe" },
  missing: { label: "待补齐 COS", bg: "#fef2f2", color: "#b91c1c", border: "#fecaca" },
};

interface Props {
  notify: (msg: string) => void;
}

export default function ToolLandscapePanel({ notify }: Props) {
  const [data, setData] = useState<Row | null>(null);
  const [loading, setLoading] = useState(true);
  const [syncing, setSyncing] = useState(false);
  const [error, setError] = useState("");

  // Table 1 filters
  const [skillQuery, setSkillQuery] = useState("");
  const [clientFilter, setClientFilter] = useState<"all" | "client" | "cloud">("all");

  // Table 2 expanded tool row
  const [expandedToolId, setExpandedToolId] = useState<string>("");
  const toolsSectionRef = useRef<HTMLDivElement | null>(null);

  // Runtime policy hot-config state
  const [policySaving, setPolicySaving] = useState(false);
  const [autoHotUpgrade, setAutoHotUpgrade] = useState(true);
  const [idleUpgradeSeconds, setIdleUpgradeSeconds] = useState(60);
  const [presenterEnhancedDefault, setPresenterEnhancedDefault] = useState(true);
  const [segmentedDirectorEnabled, setSegmentedDirectorEnabled] = useState(true);
  const [segmentedDirectorMaxWorkers, setSegmentedDirectorMaxWorkers] = useState(3);
  const [extraBrowserPathsText, setExtraBrowserPathsText] = useState("");

  const loadData = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const res = await api<Row>("/admin/local-workshop/tool-landscape");
      setData(res);
      const rp = (res?.runtime_policy as Row) || {};
      if (typeof rp.auto_hot_upgrade === "boolean") setAutoHotUpgrade(rp.auto_hot_upgrade);
      if (typeof rp.idle_upgrade_seconds === "number") setIdleUpgradeSeconds(rp.idle_upgrade_seconds);
      if (typeof rp.presenter_enhanced_default === "boolean") setPresenterEnhancedDefault(rp.presenter_enhanced_default);
      if (typeof rp.segmented_director_enabled === "boolean") setSegmentedDirectorEnabled(rp.segmented_director_enabled);
      if (typeof rp.segmented_director_max_workers === "number") setSegmentedDirectorMaxWorkers(rp.segmented_director_max_workers);
      if (Array.isArray(rp.extra_browser_paths)) setExtraBrowserPathsText(rp.extra_browser_paths.join("\n"));
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "加载 Skills 与工具台账失败");
    } finally {
      setLoading(false);
    }
  }, []);

  const handleSaveRuntimePolicy = async () => {
    setPolicySaving(true);
    setError("");
    try {
      const paths = extraBrowserPathsText
        .split(/\r?\n/)
        .map((s) => s.trim())
        .filter(Boolean);
      const saved = (await put("/admin/local-workshop/runtime-policy", {
        auto_hot_upgrade: autoHotUpgrade,
        idle_upgrade_seconds: Math.max(10, Number(idleUpgradeSeconds) || 60),
        presenter_enhanced_default: presenterEnhancedDefault,
        segmented_director_enabled: segmentedDirectorEnabled,
        segmented_director_max_workers: Math.max(1, Math.min(5, Number(segmentedDirectorMaxWorkers) || 3)),
        extra_browser_paths: paths,
      })) as Row;
      notify(`客户端热配置已生效（版本 ${String(saved?.policy_version || "")}），在线节点将在下次心跳自动同步`);
      await loadData();
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "保存客户端热配置失败");
    } finally {
      setPolicySaving(false);
    }
  };

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const handleSyncCos = async () => {
    setSyncing(true);
    setError("");
    try {
      const res = await post("/admin/local-workshop/tool-landscape/cos-artifacts/sync", {});
      notify(`COS 工具台账已同步：${res?.ready_count ?? 0} 个制品已就绪`);
      await loadData();
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "同步 COS 台账失败");
    } finally {
      setSyncing(false);
    }
  };

  const handleCopy = async (text: string, label: string) => {
    try {
      await navigator.clipboard.writeText(text);
      notify(`已复制${label}`);
    } catch {
      notify(`复制失败，请手动复制：${text}`);
    }
  };

  const jumpToTool = (toolId: string) => {
    setExpandedToolId(toolId);
    window.setTimeout(() => {
      toolsSectionRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
    }, 60);
  };

  const skills: Row[] = useMemo(() => (Array.isArray(data?.skill_demands) ? data.skill_demands : []), [data]);
  const tools: Row[] = useMemo(() => (Array.isArray(data?.client_tools) ? data.client_tools : []), [data]);
  const stats: Row = (data?.stats as Row) || {};

  const filteredSkills = useMemo(() => {
    const q = skillQuery.trim().toLowerCase();
    return skills.filter((sk) => {
      const isClient = Boolean(sk.supports_thick_client ?? sk.execution_mode === "client_hybrid");
      if (clientFilter === "client" && !isClient) return false;
      if (clientFilter === "cloud" && isClient) return false;
      if (!q) return true;
      const hay = [
        sk.skill_name,
        sk.skill_id,
        ...(Array.isArray(sk.target_channels) ? sk.target_channels : []),
        ...(Array.isArray(sk.content_scenarios) ? sk.content_scenarios : []),
        ...(Array.isArray(sk.required_tools) ? sk.required_tools.map((t: Row) => `${t.tool_id} ${t.tool_name || ""}`) : []),
      ]
        .join(" ")
        .toLowerCase();
      return hay.includes(q);
    });
  }, [skills, skillQuery, clientFilter]);

  if (loading && !data) {
    return (
      <div style={{ padding: 28, textAlign: "center", color: "#64748b", fontSize: 13 }}>
        正在加载 Skills 与厚客户端工具台账…
      </div>
    );
  }

  return (
    <div style={{ display: "grid", gap: 18 }}>
      {error && (
        <div
          role="alert"
          style={{
            padding: "10px 14px",
            borderRadius: 10,
            background: "#fef2f2",
            border: "1px solid #fecaca",
            color: "#b91c1c",
            fontSize: 13,
          }}
        >
          {error}
        </div>
      )}

      {/* Top KPI Summary Bar */}
      <div
        style={{
          display: "grid",
          gridTemplateColumns: "repeat(auto-fit, minmax(175px, 1fr))",
          gap: 12,
        }}
      >
        <div style={cardTileStyle}>
          <span style={tileLabelStyle}>已纳管 Skills 总数</span>
          <strong style={tileValStyle}>{stats.total_skill_count ?? skills.length}</strong>
          <span style={tileSubStyle}>
            厚客户端 {stats.client_hybrid_skill_count ?? 0} · 纯云端 {stats.cloud_only_skill_count ?? 0}
          </span>
        </div>
        <div style={cardTileStyle}>
          <span style={tileLabelStyle}>厚客户端标准工具</span>
          <strong style={tileValStyle}>{stats.active_client_tool_count ?? tools.length}</strong>
          <span style={tileSubStyle}>按领域标准化复用</span>
        </div>
        <div style={cardTileStyle}>
          <span style={tileLabelStyle}>COS 多平台制品就绪</span>
          <strong style={{ ...tileValStyle, color: "#047857" }}>
            {stats.cos_artifacts_ready ?? 0} / {stats.cos_artifacts_total ?? 0}
          </strong>
          <span style={tileSubStyle}>
            必选缺失 {stats.cos_required_missing ?? 0}（零运行态现打）
          </span>
        </div>
      </div>

      {/* ==================== Table 1: Skills List ==================== */}
      <div style={panelStyle}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
          <div>
            <h3 style={{ margin: 0, fontSize: 16, color: "#0f172a", display: "flex", alignItems: "center", gap: 8 }}>
              <Database size={16} color="#2563eb" />
              表 1：全站 Skills 列表与工具依赖 ({filteredSkills.length})
            </h3>
            <p style={{ margin: "4px 0 0", fontSize: 12.5, color: "#64748b" }}>
              展示每个 Skill 的名称、标签、输入/输出、所需工具（支持多个，点击任意工具徽章可直达下方查看其各系统 COS 详情）以及是否支持厚客户端执行。
            </p>
          </div>
          <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
            <div style={{ position: "relative" }}>
              <Search size={13} style={{ position: "absolute", left: 10, top: "50%", transform: "translateY(-50%)", color: "#94a3b8" }} />
              <input
                type="text"
                value={skillQuery}
                onChange={(e) => setSkillQuery(e.target.value)}
                placeholder="搜索 Skill 名称 / 标签 / 工具…"
                style={{
                  padding: "6px 10px 6px 28px",
                  borderRadius: 8,
                  border: "1px solid #cbd5e1",
                  fontSize: 12.5,
                  width: 220,
                  background: "#fff",
                  color: "#0f172a",
                }}
              />
            </div>
            {(
              [
                ["all", "全部"],
                ["client", "厚客户端支持"],
                ["cloud", "仅云端"],
              ] as const
            ).map(([key, label]) => (
              <button
                key={key}
                type="button"
                onClick={() => setClientFilter(key)}
                style={{
                  padding: "5px 11px",
                  borderRadius: 8,
                  border: clientFilter === key ? "1px solid #2563eb" : "1px solid #cbd5e1",
                  background: clientFilter === key ? "#eff6ff" : "#fff",
                  color: clientFilter === key ? "#1d4ed8" : "#334155",
                  fontSize: 12,
                  fontWeight: clientFilter === key ? 600 : 500,
                  cursor: "pointer",
                }}
              >
                {label}
              </button>
            ))}
            <button
              type="button"
              className="text-button"
              disabled={loading}
              onClick={() => void loadData()}
              style={{ fontSize: 12 }}
            >
              <RefreshCw size={13} /> 刷新
            </button>
          </div>
        </div>

        <div style={{ overflowX: "auto" }}>
          <table style={tableStyle}>
            <thead>
              <tr>
                <th style={{ ...thStyle, minWidth: 200 }}>Skill 名称</th>
                <th style={{ ...thStyle, minWidth: 160 }}>标签（渠道 / 场景）</th>
                <th style={{ ...thStyle, minWidth: 96 }}>输入</th>
                <th style={{ ...thStyle, minWidth: 120 }}>输出</th>
                <th style={{ ...thStyle, minWidth: 240 }}>对应工具（多选 · 点击查 COS）</th>
                <th style={{ ...thStyle, minWidth: 118 }}>厚客户端支持</th>
              </tr>
            </thead>
            <tbody>
              {filteredSkills.length === 0 ? (
                <tr>
                  <td colSpan={6} style={{ ...tdStyle, textAlign: "center", color: "#94a3b8", padding: 24 }}>
                    未找到匹配的 Skill
                  </td>
                </tr>
              ) : (
                filteredSkills.map((sk) => {
                  const isClient = Boolean(sk.supports_thick_client ?? sk.execution_mode === "client_hybrid");
                  const channels: string[] = Array.isArray(sk.target_channels) ? sk.target_channels : [];
                  const scenarios: string[] = Array.isArray(sk.content_scenarios) ? sk.content_scenarios : [];
                  const inputs: string[] = Array.isArray(sk.input_modalities) ? sk.input_modalities : [];
                  const outputs: string[] = Array.isArray(sk.output_modalities) ? sk.output_modalities : [];
                  const reqTools: Row[] = Array.isArray(sk.required_tools) ? sk.required_tools : [];
                  return (
                    <tr key={String(sk.skill_id)} style={{ borderBottom: "1px solid #f1f5f9" }}>
                      <td style={tdStyle}>
                        <div style={{ fontWeight: 600, color: "#0f172a", fontSize: 13 }}>
                          {String(sk.skill_name || sk.skill_id)}
                        </div>
                        <div style={{ fontSize: 11, color: "#64748b", fontFamily: "ui-monospace, monospace", marginTop: 2 }}>
                          {String(sk.skill_id)}
                        </div>
                      </td>
                      <td style={tdStyle}>
                        <div style={{ display: "flex", gap: 4, flexWrap: "wrap" }}>
                          {channels.map((ch) => (
                            <span key={`ch-${ch}`} style={chipBlueStyle}>
                              {CHANNEL_LABELS[ch] || ch}
                            </span>
                          ))}
                          {scenarios.map((sc) => (
                            <span key={`sc-${sc}`} style={chipGrayStyle}>
                              {SCENARIO_LABELS[sc] || sc}
                            </span>
                          ))}
                          {channels.length === 0 && scenarios.length === 0 && (
                            <span style={{ color: "#94a3b8", fontSize: 12 }}>—</span>
                          )}
                        </div>
                      </td>
                      <td style={tdStyle}>
                        <div style={{ display: "flex", gap: 4, flexWrap: "wrap" }}>
                          {inputs.length > 0 ? (
                            inputs.map((m) => (
                              <span key={m} style={chipNeutralStyle}>
                                {INPUT_LABELS[m] || m}
                              </span>
                            ))
                          ) : (
                            <span style={{ color: "#94a3b8", fontSize: 12 }}>—</span>
                          )}
                        </div>
                      </td>
                      <td style={tdStyle}>
                        <div style={{ display: "flex", gap: 4, flexWrap: "wrap" }}>
                          {outputs.length > 0 ? (
                            outputs.map((m) => (
                              <span key={m} style={chipPurpleStyle}>
                                {OUTPUT_LABELS[m] || m}
                              </span>
                            ))
                          ) : (
                            <span style={{ color: "#94a3b8", fontSize: 12 }}>—</span>
                          )}
                        </div>
                      </td>
                      <td style={tdStyle}>
                        {reqTools.length === 0 ? (
                          <span style={{ color: "#94a3b8", fontSize: 12 }}>无本地工具（零客户端依赖）</span>
                        ) : (
                          <div style={{ display: "flex", gap: 5, flexWrap: "wrap" }}>
                            {reqTools.map((rt) => {
                              const mandatory = rt.mandatory !== false;
                              return (
                                <button
                                  key={String(rt.tool_id)}
                                  type="button"
                                  title={`${rt.tool_name || rt.tool_id}${rt.purpose ? `：${rt.purpose}` : ""}（${mandatory ? "必选" : "可选"}，点击查看 COS 详情）`}
                                  onClick={() => jumpToTool(String(rt.tool_id))}
                                  style={{
                                    display: "inline-flex",
                                    alignItems: "center",
                                    gap: 4,
                                    padding: "2px 8px",
                                    borderRadius: 999,
                                    fontSize: 11.5,
                                    fontFamily: "ui-monospace, monospace",
                                    cursor: "pointer",
                                    background: mandatory ? "#eef2ff" : "#f8fafc",
                                    color: mandatory ? "#3730a3" : "#475569",
                                    border: mandatory ? "1px solid #c7d2fe" : "1px dashed #cbd5e1",
                                  }}
                                >
                                  <Wrench size={10} />
                                  {String(rt.tool_id)}
                                  {!mandatory && <span style={{ fontSize: 10, opacity: 0.75 }}>可选</span>}
                                </button>
                              );
                            })}
                          </div>
                        )}
                      </td>
                      <td style={tdStyle}>
                        {isClient ? (
                          <span
                            style={{
                              display: "inline-flex",
                              alignItems: "center",
                              gap: 4,
                              padding: "3px 9px",
                              borderRadius: 999,
                              background: "#ecfdf5",
                              border: "1px solid #a7f3d0",
                              color: "#047857",
                              fontSize: 12,
                              fontWeight: 600,
                              whiteSpace: "nowrap",
                            }}
                          >
                            <Zap size={12} /> 支持（厚客户端）
                          </span>
                        ) : (
                          <span
                            style={{
                              display: "inline-flex",
                              alignItems: "center",
                              gap: 4,
                              padding: "3px 9px",
                              borderRadius: 999,
                              background: "#f1f5f9",
                              border: "1px solid #e2e8f0",
                              color: "#475569",
                              fontSize: 12,
                              whiteSpace: "nowrap",
                            }}
                          >
                            <Cloud size={12} /> 否（纯云端）
                          </span>
                        )}
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* ==================== Table 2: Thick-Client Supported Tools & COS Artifacts ==================== */}
      <div ref={toolsSectionRef} style={panelStyle}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
          <div>
            <h3 style={{ margin: 0, fontSize: 16, color: "#0f172a", display: "flex", alignItems: "center", gap: 8 }}>
              <HardDrive size={16} color="#059669" />
              表 2：厚客户端当前支持工具 ({tools.length})
            </h3>
            <p style={{ margin: "4px 0 0", fontSize: 12.5, color: "#64748b" }}>
              点击任意工具行，展开查看该工具在各操作系统/平台下的版本号、包体积、腾讯云 COS 地址及 SHA-256 校验信息。
            </p>
          </div>
          <button
            type="button"
            className="primary"
            disabled={syncing}
            onClick={() => void handleSyncCos()}
            style={{ fontSize: 12.5 }}
          >
            <RefreshCw size={13} /> {syncing ? "正在同步 COS 台账…" : "同步 COS 制品台账"}
          </button>
        </div>

        <div style={{ overflowX: "auto" }}>
          <table style={tableStyle}>
            <thead>
              <tr>
                <th style={{ ...thStyle, width: 32 }}></th>
                <th style={{ ...thStyle, minWidth: 210 }}>工具名称 / ID</th>
                <th style={{ ...thStyle, minWidth: 110 }}>所属领域</th>
                <th style={{ ...thStyle, minWidth: 140 }}>对应插件包</th>
                <th style={{ ...thStyle, minWidth: 96 }}>最低 Agent</th>
                <th style={{ ...thStyle, minWidth: 150 }}>COS 多平台就绪</th>
                <th style={{ ...thStyle, minWidth: 96 }}>关联 Skills</th>
              </tr>
            </thead>
            <tbody>
              {tools.map((t) => {
                const tid = String(t.tool_id || "");
                const isExpanded = expandedToolId === tid;
                const artifacts: Row[] = Array.isArray(t.cos_artifacts) ? t.cos_artifacts : [];
                const usedBy: Row[] = Array.isArray(t.used_by_skills) ? t.used_by_skills : [];
                const isBuiltin = String(t.pack_id || "") === "builtin-desktop";
                const readyCnt = Number(t.cos_ready_count || 0);
                const totalCnt = Number(t.cos_total_count || 0);
                const totalMb = artifacts
                  .filter((a) => a.status === "ready")
                  .reduce((acc, a) => acc + Number(a.size_mb || 0), 0);

                return (
                  <Fragment key={tid}>
                    <tr
                      onClick={() => setExpandedToolId(isExpanded ? "" : tid)}
                      style={{
                        borderBottom: isExpanded ? "none" : "1px solid #f1f5f9",
                        background: isExpanded ? "#f8fafc" : "#fff",
                        cursor: "pointer",
                      }}
                    >
                      <td style={{ ...tdStyle, textAlign: "center", color: "#475569" }}>
                        {isExpanded ? <ChevronDown size={15} /> : <ChevronRight size={15} />}
                      </td>
                      <td style={tdStyle}>
                        <div style={{ fontWeight: 600, color: "#0f172a", fontSize: 13 }}>{String(t.name || tid)}</div>
                        <div style={{ fontSize: 11, color: "#64748b", fontFamily: "ui-monospace, monospace", marginTop: 2 }}>
                          {tid}
                        </div>
                      </td>
                      <td style={tdStyle}>
                        <span style={chipGrayStyle}>{DOMAIN_LABELS[String(t.domain || "")] || String(t.domain || "—")}</span>
                      </td>
                      <td style={tdStyle}>
                        <code style={{ fontSize: 11.5, color: "#334155", background: "#f1f5f9", padding: "2px 6px", borderRadius: 4 }}>
                          {String(t.pack_id || "—")}
                        </code>
                      </td>
                      <td style={tdStyle}>
                        <span style={{ fontSize: 12, color: "#334155" }}>v{String(t.min_agent_version || "3.1.0")}</span>
                      </td>
                      <td style={tdStyle}>
                        {isBuiltin ? (
                          <span style={{ ...chipGreenStyle }}>桌面端内置（0 MB）</span>
                        ) : totalCnt === 0 ? (
                          <span style={{ color: "#94a3b8", fontSize: 12 }}>未配置 COS 制品</span>
                        ) : (
                          <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                            <span style={readyCnt === totalCnt ? chipGreenStyle : readyCnt > 0 ? chipAmberStyle : chipRedStyle}>
                              {readyCnt}/{totalCnt} 平台已就绪
                            </span>
                            {totalMb > 0 && <span style={{ fontSize: 11.5, color: "#64748b" }}>{totalMb.toFixed(1)} MB</span>}
                          </div>
                        )}
                      </td>
                      <td style={tdStyle}>
                        <span style={{ fontWeight: 600, color: "#1e293b", fontSize: 12.5 }}>{usedBy.length} 个</span>
                      </td>
                    </tr>

                    {isExpanded && (
                      <tr style={{ background: "#f8fafc", borderBottom: "1px solid #e2e8f0" }}>
                        <td colSpan={7} style={{ padding: "4px 16px 16px 40px" }}>
                          <div style={{ display: "grid", gap: 12 }}>
                            {t.notes && (
                              <div style={{ fontSize: 12, color: "#475569", lineHeight: 1.5 }}>
                                <strong>能力说明：</strong>
                                {String(t.notes)}
                                {Array.isArray(t.replaces_aliases) && t.replaces_aliases.length > 0 && (
                                  <span style={{ marginLeft: 10, color: "#64748b" }}>
                                    （可替代同类工具：{t.replaces_aliases.join(" / ")}）
                                  </span>
                                )}
                              </div>
                            )}

                            {/* Sub-table: Per-OS Versions, Sizes & COS URLs */}
                            {isBuiltin ? (
                              <div
                                style={{
                                  padding: "10px 12px",
                                  borderRadius: 8,
                                  background: "#ecfdf5",
                                  border: "1px solid #a7f3d0",
                                  color: "#065f46",
                                  fontSize: 12.5,
                                  display: "flex",
                                  alignItems: "center",
                                  gap: 8,
                                }}
                              >
                                <CheckCircle2 size={14} />
                                该工具已内置于厚客户端桌面安装包中（支持 {(Array.isArray(t.supported_os) ? t.supported_os : []).join(" / ")}），无需额外从 COS 下载。
                              </div>
                            ) : (
                              <div style={{ background: "#fff", border: "1px solid #e2e8f0", borderRadius: 10, overflowX: "auto" }}>
                                <table style={{ ...tableStyle, fontSize: 12 }}>
                                  <thead>
                                    <tr>
                                      <th style={{ ...subThStyle, minWidth: 190 }}>操作系统 / 平台</th>
                                      <th style={{ ...subThStyle, minWidth: 130 }}>插件包</th>
                                      <th style={{ ...subThStyle, minWidth: 72 }}>版本</th>
                                      <th style={{ ...subThStyle, minWidth: 82 }}>体积</th>
                                      <th style={{ ...subThStyle, minWidth: 280 }}>COS 地址 / Object Key</th>
                                      <th style={{ ...subThStyle, minWidth: 105 }}>SHA-256</th>
                                      <th style={{ ...subThStyle, minWidth: 96 }}>状态</th>
                                    </tr>
                                  </thead>
                                  <tbody>
                                    {artifacts.map((art) => {
                                      const stKey = String(art.status || "missing");
                                      const stBadge = COS_STATUS_BADGE[stKey] || COS_STATUS_BADGE.missing;
                                      const cosUrl = String(art.cos_url || "");
                                      const cosKey = String(art.cos_object_key || "");
                                      const copyTarget = cosUrl || cosKey;
                                      return (
                                        <tr key={String(art.artifact_key)} style={{ borderTop: "1px solid #f1f5f9" }}>
                                          <td style={subTdStyle}>
                                            <strong style={{ color: "#0f172a" }}>
                                              {PLATFORM_LABELS[String(art.platform || "")] || String(art.platform || "—")}
                                            </strong>
                                          </td>
                                          <td style={subTdStyle}>
                                            <code style={{ fontSize: 11, color: "#334155" }}>{String(art.pack_id || "")}</code>
                                            {art.optional_only && (
                                              <span style={{ marginLeft: 4, fontSize: 10, color: "#64748b" }}>(可选)</span>
                                            )}
                                          </td>
                                          <td style={subTdStyle}>
                                            {art.version ? `v${art.version}` : `期望 v${art.expected_version || "1.0.0"}`}
                                          </td>
                                          <td style={subTdStyle}>
                                            {Number(art.size_bytes || 0) > 0 ? `${Number(art.size_mb || 0).toFixed(2)} MB` : "—"}
                                          </td>
                                          <td style={subTdStyle}>
                                            {copyTarget ? (
                                              <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                                                <code
                                                  title={copyTarget}
                                                  style={{
                                                    fontSize: 11,
                                                    color: stKey === "ready" ? "#0369a1" : "#64748b",
                                                    wordBreak: "break-all",
                                                    maxWidth: 360,
                                                  }}
                                                >
                                                  {cosUrl || cosKey}
                                                </code>
                                                <button
                                                  type="button"
                                                  title="复制 COS 地址"
                                                  onClick={(e) => {
                                                    e.stopPropagation();
                                                    void handleCopy(copyTarget, " COS 地址");
                                                  }}
                                                  style={{
                                                    border: "1px solid #cbd5e1",
                                                    background: "#fff",
                                                    borderRadius: 6,
                                                    padding: "2px 6px",
                                                    cursor: "pointer",
                                                    color: "#334155",
                                                    display: "inline-flex",
                                                    alignItems: "center",
                                                    gap: 3,
                                                    fontSize: 11,
                                                    flexShrink: 0,
                                                  }}
                                                >
                                                  <Copy size={11} /> 复制
                                                </button>
                                              </div>
                                            ) : (
                                              <span style={{ color: "#94a3b8" }}>—</span>
                                            )}
                                          </td>
                                          <td style={subTdStyle}>
                                            {art.sha256 ? (
                                              <code title={String(art.sha256)} style={{ fontSize: 11, color: "#475569" }}>
                                                {String(art.sha256).slice(0, 12)}
                                              </code>
                                            ) : (
                                              "—"
                                            )}
                                          </td>
                                          <td style={subTdStyle}>
                                            <span
                                              style={{
                                                display: "inline-block",
                                                padding: "2px 8px",
                                                borderRadius: 999,
                                                fontSize: 11,
                                                fontWeight: 600,
                                                background: stBadge.bg,
                                                color: stBadge.color,
                                                border: `1px solid ${stBadge.border}`,
                                                whiteSpace: "nowrap",
                                              }}
                                            >
                                              {stBadge.label}
                                            </span>
                                          </td>
                                        </tr>
                                      );
                                    })}
                                  </tbody>
                                </table>
                              </div>
                            )}

                            {/* Reverse-lookup: Which Skills use this tool */}
                            {usedBy.length > 0 && (
                              <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap", fontSize: 12 }}>
                                <span style={{ color: "#64748b", fontWeight: 600 }}>依赖此工具的 Skills：</span>
                                {usedBy.map((u) => (
                                  <span
                                    key={String(u.skill_id)}
                                    title={String(u.purpose || "")}
                                    style={{
                                      padding: "2px 8px",
                                      borderRadius: 999,
                                      background: "#fff",
                                      border: "1px solid #cbd5e1",
                                      color: "#1e293b",
                                      fontSize: 11.5,
                                    }}
                                  >
                                    {String(u.skill_name)}
                                    {!u.mandatory && <span style={{ color: "#64748b" }}>（可选）</span>}
                                  </span>
                                ))}
                              </div>
                            )}
                          </div>
                        </td>
                      </tr>
                    )}
                  </Fragment>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>
      {/* ==================== Runtime Policy Hot-Config ==================== */}
      <div style={panelStyle}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
          <div>
            <h3 style={{ margin: 0, fontSize: 16, color: "#0f172a", display: "flex", alignItems: "center", gap: 8 }}>
              <Database size={16} color="#2563eb" />
              客户端运行时热配置（<code>runtime_policy</code> · 0 发版秒级下发）
            </h3>
            <p style={{ margin: "4px 0 0", fontSize: 12.5, color: "#64748b" }}>
              修改后写入数据库并自动计算策略版本哈希，所有在线厚客户端在下次心跳（≤30s）自动增量生效，无需重新发布客户端。
              {Boolean((data?.runtime_policy as Row)?.policy_version) && (
                <> 当前版本：<code>{String((data?.runtime_policy as Row)?.policy_version)}</code></>
              )}
            </p>
          </div>
          <button
            type="button"
            className="primary"
            disabled={policySaving}
            onClick={() => void handleSaveRuntimePolicy()}
            style={{ fontSize: 12.5 }}
          >
            {policySaving ? "保存中…" : "保存并推送热配置"}
          </button>
        </div>

        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(240px, 1fr))", gap: 12, fontSize: 12.5 }}>
          <label style={{ display: "flex", alignItems: "center", gap: 8, padding: "10px 12px", borderRadius: 10, border: "1px solid #e2e8f0", background: "#f8fafc" }}>
            <input
              type="checkbox"
              checked={autoHotUpgrade}
              onChange={(e) => setAutoHotUpgrade(e.target.checked)}
            />
            <span>
              <strong>启用空闲窗口静默 Python 热更新</strong>
              <span style={{ display: "block", fontSize: 11.5, color: "#64748b" }}>节点无运行任务且空闲达标时自动切换新版本（失败看门狗秒回退）</span>
            </span>
          </label>

          <label style={{ display: "flex", flexDirection: "column", gap: 4, padding: "10px 12px", borderRadius: 10, border: "1px solid #e2e8f0", background: "#f8fafc" }}>
            <strong style={{ color: "#0f172a" }}>静默热更新空闲门禁（秒）</strong>
            <input
              type="number"
              min={10}
              max={3600}
              value={idleUpgradeSeconds}
              onChange={(e) => setIdleUpgradeSeconds(Number(e.target.value) || 60)}
              style={{ padding: "5px 8px", borderRadius: 6, border: "1px solid #cbd5e1", width: 120 }}
            />
          </label>

          <label style={{ display: "flex", alignItems: "center", gap: 8, padding: "10px 12px", borderRadius: 10, border: "1px solid #e2e8f0", background: "#f8fafc" }}>
            <input
              type="checkbox"
              checked={presenterEnhancedDefault}
              onChange={(e) => setPresenterEnhancedDefault(e.target.checked)}
            />
            <span>
              <strong>数字人默认开启增强包装模式</strong>
              <span style={{ display: "block", fontSize: 11.5, color: "#64748b" }}>默认启用重点贴片动效、-16 LUFS 响度归一与 9 格质检拼图</span>
            </span>
          </label>

          <label style={{ display: "flex", alignItems: "center", gap: 8, padding: "10px 12px", borderRadius: 10, border: "1px solid #e2e8f0", background: "#f8fafc" }}>
            <input
              type="checkbox"
              checked={segmentedDirectorEnabled}
              onChange={(e) => setSegmentedDirectorEnabled(e.target.checked)}
            />
            <span>
              <strong>长稿分段并发 AI 导演（&gt;60s 自动提速）</strong>
              <span style={{ display: "block", fontSize: 11.5, color: "#64748b" }}>
                最大并发窗口：
                <input
                  type="number"
                  min={1}
                  max={5}
                  value={segmentedDirectorMaxWorkers}
                  onChange={(e) => setSegmentedDirectorMaxWorkers(Number(e.target.value) || 3)}
                  style={{ padding: "2px 6px", borderRadius: 6, border: "1px solid #cbd5e1", width: 54, marginLeft: 4 }}
                />
              </span>
            </span>
          </label>
        </div>

        <label style={{ display: "grid", gap: 4, fontSize: 12.5 }}>
          <strong style={{ color: "#0f172a" }}>扩展本机浏览器探测路径（每行一条，热补丁新增国产 Chromium / Edge 路径）</strong>
          <textarea
            rows={2}
            value={extraBrowserPathsText}
            onChange={(e) => setExtraBrowserPathsText(e.target.value)}
            placeholder="例如：C:\Program Files\CustomBrowser\chrome.exe"
            style={{ padding: "8px 10px", borderRadius: 8, border: "1px solid #cbd5e1", fontFamily: "ui-monospace, monospace", fontSize: 12 }}
          />
        </label>
      </div>
    </div>
  );
}

const cardTileStyle: React.CSSProperties = {
  background: "#fff",
  border: "1px solid #e2e8f0",
  borderRadius: 12,
  padding: "12px 14px",
  display: "grid",
  gap: 3,
};

const tileLabelStyle: React.CSSProperties = { fontSize: 12, color: "#64748b" };
const tileValStyle: React.CSSProperties = { fontSize: 22, color: "#0f172a", lineHeight: 1.2 };
const tileSubStyle: React.CSSProperties = { fontSize: 11.5, color: "#64748b" };

const panelStyle: React.CSSProperties = {
  background: "#fff",
  border: "1px solid #e2e8f0",
  borderRadius: 14,
  padding: 18,
  display: "grid",
  gap: 14,
};

const tableStyle: React.CSSProperties = {
  width: "100%",
  borderCollapse: "collapse",
  fontSize: 12.5,
};

const thStyle: React.CSSProperties = {
  textAlign: "left",
  padding: "10px 10px",
  background: "#f8fafc",
  color: "#475569",
  fontWeight: 600,
  fontSize: 12,
  borderBottom: "1px solid #e2e8f0",
  whiteSpace: "nowrap",
};

const tdStyle: React.CSSProperties = {
  padding: "10px 10px",
  verticalAlign: "top",
  color: "#1e293b",
};

const subThStyle: React.CSSProperties = {
  textAlign: "left",
  padding: "8px 10px",
  background: "#f1f5f9",
  color: "#475569",
  fontWeight: 600,
  fontSize: 11.5,
  whiteSpace: "nowrap",
};

const subTdStyle: React.CSSProperties = {
  padding: "8px 10px",
  verticalAlign: "middle",
  color: "#1e293b",
};

const chipBlueStyle: React.CSSProperties = {
  padding: "2px 7px",
  borderRadius: 999,
  background: "#eff6ff",
  border: "1px solid #bfdbfe",
  color: "#1d4ed8",
  fontSize: 11,
};

const chipGrayStyle: React.CSSProperties = {
  padding: "2px 7px",
  borderRadius: 999,
  background: "#f1f5f9",
  border: "1px solid #e2e8f0",
  color: "#475569",
  fontSize: 11,
};

const chipNeutralStyle: React.CSSProperties = {
  padding: "2px 7px",
  borderRadius: 6,
  background: "#f8fafc",
  border: "1px solid #cbd5e1",
  color: "#334155",
  fontSize: 11,
};

const chipPurpleStyle: React.CSSProperties = {
  padding: "2px 7px",
  borderRadius: 6,
  background: "#f5f3ff",
  border: "1px solid #ddd6fe",
  color: "#6d28d9",
  fontSize: 11,
};

const chipGreenStyle: React.CSSProperties = {
  display: "inline-block",
  padding: "2px 8px",
  borderRadius: 999,
  background: "#ecfdf5",
  border: "1px solid #a7f3d0",
  color: "#047857",
  fontSize: 11.5,
  fontWeight: 600,
};

const chipAmberStyle: React.CSSProperties = {
  display: "inline-block",
  padding: "2px 8px",
  borderRadius: 999,
  background: "#fffbeb",
  border: "1px solid #fde68a",
  color: "#b45309",
  fontSize: 11.5,
  fontWeight: 600,
};

const chipRedStyle: React.CSSProperties = {
  display: "inline-block",
  padding: "2px 8px",
  borderRadius: 999,
  background: "#fef2f2",
  border: "1px solid #fecaca",
  color: "#b91c1c",
  fontSize: 11.5,
  fontWeight: 600,
};
