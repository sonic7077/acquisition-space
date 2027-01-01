import { useEffect, useMemo, useState } from "react";
import { createPortal } from "react-dom";
import { CheckCircle2, Maximize2, RotateCcw, Search, Sparkles, Trash2, X } from "lucide-react";
import type { Row } from "../api";
import "../pages/WorkshopCreate.css";

const CHANNEL_LABELS: Record<string, string> = {
  xiaohongshu: "小红书",
  douyin: "抖音",
  wechat_mp: "公众号",
  wechat_channels: "视频号",
  channels: "视频号",
  moments: "朋友圈",
  universal: "通用",
};

const STUDIO_STATUS_LABEL: Record<string, string> = {
  draft: "待审查改造",
  audited: "已改造待试跑",
  verified: "试跑通过",
  lab_published: "已上架统一工作台",
  disabled: "已停用",
};

function cleanDisplayName(raw: unknown, stripCopyLabel: boolean): string {
  const s = String(raw || "").trim();
  if (!stripCopyLabel) return s;
  return s
    .replace(/[（(]副本[^）)]*[）)]/g, "")
    .replace(/\s*[·•]\s*(本机\s*FFmpeg|本机无头渲染|本机执行|试跑验收样片|视觉解析\s*\+\s*本机高保真渲染)/g, "")
    .trim();
}

function cleanDisplaySummary(tpl: Row, demo: Row | null, stripSkillWord: boolean): string {
  const demoSummary = String(demo?.summary || "").trim();
  const desc = String(tpl.description || "").trim();
  if (!stripSkillWord) {
    return demoSummary || desc || "已隔离至独立副本目录，可安全试跑、打标、管理 Demo 与发布上架。";
  }
  const pick =
    demoSummary && !/Skill\s*准入中心|本机试跑验收/.test(demoSummary)
      ? demoSummary
      : desc || demoSummary;
  return (
    pick
      .replace(/Skill\s*准入中心/gi, "模板库")
      .replace(/\bSkills?\b/gi, "模板")
      .trim() || "输入业务要点后自动排版并生成适配多平台发布的高质量内容。"
  );
}

function matchesInputType(tpl: Row, inputFilter: string): boolean {
  if (inputFilter === "all") return true;
  const mods = (tpl.tags?.input_modalities || []).map((m: string) => String(m || "").toLowerCase());
  if (mods.length === 0) return inputFilter === "text";
  if (inputFilter === "video") {
    return mods.some((m: string) => m.includes("video") || m.includes("audio"));
  }
  if (inputFilter === "image") {
    return mods.some((m: string) => m.includes("image") || m.includes("photo"));
  }
  return mods.some((m: string) => m.includes("text") || m.includes("copy") || m.includes("script"));
}

function matchesOutputType(tpl: Row, outputFilter: string): boolean {
  if (outputFilter === "all") return true;
  const mods = (tpl.tags?.output_modalities || []).map((m: string) => String(m || "").toLowerCase());
  if (outputFilter === "text") {
    return mods.some((m: string) => m.includes("text") || m.includes("copy") || m.includes("script") || m.includes("transcript"));
  }
  if (outputFilter === "image") {
    return mods.some((m: string) => m.includes("image") || m.includes("card") || m.includes("cover") || m.includes("poster"));
  }
  if (outputFilter === "video") {
    return mods.some((m: string) => m.includes("video"));
  }
  return true;
}

function primaryOutputLabel(tpl: Row): string {
  const mods = (tpl.tags?.output_modalities || []).map((m: string) => String(m || "").toLowerCase());
  if (mods.some((m: string) => m.includes("video"))) return "视频";
  if (mods.some((m: string) => m.includes("image") || m.includes("card") || m.includes("cover"))) return "图片";
  return "文字";
}

function inputLabels(tpl: Row): string[] {
  const mods = (tpl.tags?.input_modalities || []).map((m: string) => String(m || "").toLowerCase());
  const out = new Set<string>();
  for (const m of mods) {
    if (m.includes("text") || m.includes("copy")) out.add("文字");
    else if (m.includes("image")) out.add("图片");
    else if (m.includes("video")) out.add("视频");
    else if (m.includes("audio")) out.add("音频");
  }
  return out.size > 0 ? Array.from(out) : ["文字"];
}

function getDemoCover(tpl: Row, stripCopyLabel: boolean): { kind: "image" | "video" | "text"; url: string; isVideo: boolean; title: string; text: string } {
  const demo = tpl.default_demo || (Array.isArray(tpl.demos) && tpl.demos[0]) || null;
  const outs: Row[] = Array.isArray(demo?.outputs) ? demo.outputs : [];
  const isVideoTpl = primaryOutputLabel(tpl) === "视频";
  const vid = outs.find((o) => o.modality === "video" && o.asset_url);
  const img = outs.find((o) => o.modality === "image" && o.asset_url);
  if (isVideoTpl && vid) {
    const posterUrl = String(vid.poster_url || vid.thumb_url || "").trim();
    if (posterUrl) {
      return { kind: "image", url: posterUrl, isVideo: true, title: String(demo?.title || cleanDisplayName(tpl.name, stripCopyLabel)), text: "" };
    }
    if (img) {
      return { kind: "image", url: String(img.asset_url), isVideo: true, title: String(demo?.title || cleanDisplayName(tpl.name, stripCopyLabel)), text: "" };
    }
    return { kind: "video", url: String(vid.asset_url), isVideo: true, title: String(demo?.title || cleanDisplayName(tpl.name, stripCopyLabel)), text: "" };
  }
  if (img) return { kind: "image", url: String(img.asset_url), isVideo: false, title: String(demo?.title || cleanDisplayName(tpl.name, stripCopyLabel)), text: "" };
  if (vid) {
    const posterUrl = String(vid.poster_url || vid.thumb_url || "").trim();
    if (posterUrl) {
      return { kind: "image", url: posterUrl, isVideo: true, title: String(demo?.title || cleanDisplayName(tpl.name, stripCopyLabel)), text: "" };
    }
    return { kind: "video", url: String(vid.asset_url), isVideo: true, title: String(demo?.title || cleanDisplayName(tpl.name, stripCopyLabel)), text: "" };
  }
  const txt = outs.find((o) => o.text);
  return {
    kind: "text",
    url: "",
    isVideo: false,
    title: String(demo?.title || cleanDisplayName(tpl.name, stripCopyLabel)),
    text: String(txt?.text || demo?.summary || tpl.description || "生成专业业务内容"),
  };
}

export interface WorkshopTemplatePickerModalProps {
  open: boolean;
  mode: "creator" | "studio";
  theme?: "light" | "dark";
  items: Row[];
  selectedId: string;
  initialInspectId?: string;
  initialInputFilter?: string;
  customerCount?: number;
  onClose: () => void;
  onConfirm: (item: Row) => void;
  onRollbackCustomerTemplate?: (id: string) => void;
  onDeleteCustomerTemplate?: (id: string) => void;
}

export default function WorkshopTemplatePickerModal({
  open,
  mode,
  theme = "light",
  items,
  selectedId,
  initialInspectId,
  initialInputFilter = "all",
  customerCount = 0,
  onClose,
  onConfirm,
  onRollbackCustomerTemplate,
  onDeleteCustomerTemplate,
}: WorkshopTemplatePickerModalProps) {
  const isStudio = mode === "studio";
  const [query, setQuery] = useState("");
  const [inputFilter, setInputFilter] = useState(initialInputFilter);
  const [outputFilter, setOutputFilter] = useState("all");
  const [sourceTab, setSourceTab] = useState<"all" | "mine">("all");
  const [groupTab, setGroupTab] = useState<string>("all");
  const [studioStatusTab, setStudioStatusTab] = useState<"all" | "published" | "pending">("all");
  const [inspectId, setInspectId] = useState(initialInspectId || selectedId || "");
  const [detailSlideIdx, setDetailSlideIdx] = useState(0);
  const [lightbox, setLightbox] = useState<{ url: string; title: string } | null>(null);

  useEffect(() => {
    if (!open) return;
    setInputFilter(initialInputFilter || "all");
    setOutputFilter("all");
    setSourceTab("all");
    setGroupTab("all");
    setStudioStatusTab("all");
    setQuery("");
    setInspectId(initialInspectId || selectedId || String(items[0]?.id || ""));
    setDetailSlideIdx(0);
    setLightbox(null);
  }, [open, initialInputFilter, initialInspectId, selectedId, items]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        if (lightbox) setLightbox(null);
        else onClose();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, lightbox, onClose]);

  const effectGroups = useMemo(() => {
    if (isStudio) return [] as Array<{ name: string; count: number }>;
    const counts = new Map<string, number>();
    for (const t of items) {
      const g = String(t.template_group || "").trim();
      if (!g) continue;
      counts.set(g, (counts.get(g) || 0) + 1);
    }
    return Array.from(counts.entries()).map(([name, count]) => ({ name, count }));
  }, [items, isStudio]);

  const filteredItems: Row[] = useMemo(() => {
    const q = query.trim().toLowerCase();
    return items.filter((t) => {
      if (!isStudio && sourceTab === "mine" && !t.is_customer_skill) return false;
      if (!isStudio && groupTab !== "all" && String(t.template_group || "") !== groupTab) return false;
      if (isStudio && studioStatusTab === "published" && t.status !== "lab_published") return false;
      if (isStudio && studioStatusTab === "pending" && t.status === "lab_published") return false;
      if (!matchesInputType(t, inputFilter)) return false;
      if (!matchesOutputType(t, outputFilter)) return false;
      if (q) {
        const hay = `${cleanDisplayName(t.name, !isStudio)} ${t.id || ""} ${t.template_group || ""} ${t.summary || ""} ${t.description || ""} ${(t.required_packs || []).join(" ")} ${(t.tags?.target_channels || []).map((c: string) => CHANNEL_LABELS[c] || c).join(" ")}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [items, isStudio, sourceTab, groupTab, studioStatusTab, inputFilter, outputFilter, query]);

  const inspectedItem: Row | null = useMemo(() => {
    return (
      filteredItems.find((t) => String(t.id) === inspectId) ||
      filteredItems[0] ||
      items.find((t) => String(t.id) === inspectId) ||
      items.find((t) => String(t.id) === selectedId) ||
      null
    );
  }, [filteredItems, items, inspectId, selectedId]);

  if (!open) return null;

  const inspectedDemo = inspectedItem?.default_demo || (Array.isArray(inspectedItem?.demos) && inspectedItem.demos[0]) || null;
  const inspectedOutputs: Row[] = Array.isArray(inspectedDemo?.outputs) ? inspectedDemo.outputs : [];
  const activeDetailOut: Row | null = inspectedOutputs[detailSlideIdx] || inspectedOutputs[0] || null;
  const titleText = isStudio ? "选择 Skill 副本" : "选择创作模板";
  const unitText = isStudio ? "个" : "款";

  return createPortal(
    <>
      <div
        className={`wc-modal-backdrop${theme === "light" ? " wc-modal-light" : ""}`}
        onClick={(e) => {
          if (e.target === e.currentTarget) onClose();
        }}
      >
        <div className="wc-modal" role="dialog" aria-modal="true" aria-label={titleText}>
          <div className="wc-modal-head">
            <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
              <Sparkles size={18} color={theme === "light" ? "#2563eb" : "#22d3ee"} />
              <strong className="wc-modal-title" style={{ fontSize: 17 }}>{titleText}</strong>
              <span className="wc-chip cyan">
                符合条件 {filteredItems.length} / {items.length} {unitText}
              </span>
            </div>
            <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
              <div style={{ position: "relative" }}>
                <Search size={14} style={{ position: "absolute", left: 11, top: "50%", transform: "translateY(-50%)", color: "#64748b" }} />
                <input
                  type="text"
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  placeholder={isStudio ? "按 Skill 名称、ID 或插件包搜索..." : "按模板名称或渠道搜索..."}
                  style={{ paddingLeft: 32, width: 250 }}
                />
              </div>
              <button type="button" className="wc-btn-ghost" onClick={onClose}>
                <X size={15} /> 关闭
              </button>
            </div>
          </div>

          {/* Filter Bar: Input Format + Output Format + Source/Status */}
          <div className="wc-modal-filters">
            <div className="wc-filter-group">
              <span className="wc-filter-label">输入内容：</span>
              {[
                { id: "all", label: "全部" },
                { id: "text", label: "文字" },
                { id: "image", label: "图片" },
                { id: "video", label: "视频 / 音频" },
              ].map((opt) => (
                <button
                  key={opt.id}
                  type="button"
                  className={`wc-filter-pill ${inputFilter === opt.id ? "active" : ""}`}
                  onClick={() => {
                    setInputFilter(opt.id);
                    setDetailSlideIdx(0);
                  }}
                >
                  {opt.label}
                </button>
              ))}
            </div>

            <div className="wc-filter-group">
              <span className="wc-filter-label">生成成品：</span>
              {[
                { id: "all", label: "全部" },
                { id: "image", label: "图片" },
                { id: "video", label: "视频" },
                { id: "text", label: "文字" },
              ].map((opt) => (
                <button
                  key={opt.id}
                  type="button"
                  className={`wc-filter-pill ${outputFilter === opt.id ? "active" : ""}`}
                  onClick={() => {
                    setOutputFilter(opt.id);
                    setDetailSlideIdx(0);
                  }}
                >
                  {opt.label}
                </button>
              ))}
            </div>

            <div className="wc-filter-group" style={{ marginLeft: "auto" }}>
              {isStudio ? (
                <>
                  <button
                    type="button"
                    className={`wc-filter-pill ${studioStatusTab === "all" ? "active" : ""}`}
                    onClick={() => setStudioStatusTab("all")}
                  >
                    全部副本 ({items.length})
                  </button>
                  <button
                    type="button"
                    className={`wc-filter-pill ${studioStatusTab === "published" ? "active" : ""}`}
                    onClick={() => setStudioStatusTab("published")}
                  >
                    已上架 ({items.filter((x) => x.status === "lab_published").length})
                  </button>
                  <button
                    type="button"
                    className={`wc-filter-pill ${studioStatusTab === "pending" ? "active" : ""}`}
                    onClick={() => setStudioStatusTab("pending")}
                  >
                    待上架 ({items.filter((x) => x.status !== "lab_published").length})
                  </button>
                </>
              ) : (
                <>
                  <button
                    type="button"
                    className={`wc-filter-pill ${sourceTab === "all" ? "active" : ""}`}
                    onClick={() => setSourceTab("all")}
                  >
                    全部模板
                  </button>
                  <button
                    type="button"
                    className={`wc-filter-pill ${sourceTab === "mine" ? "active" : ""}`}
                    onClick={() => setSourceTab("mine")}
                  >
                    我的常用模板 ({customerCount})
                  </button>
                </>
              )}
            </div>
          </div>

          {/* Effect Group Tabs (1-to-1 legacy scheme/style categories: 像素风(3) / 信息图(10) / 平涂矢量 / 思维导图 / 数字人口播) */}
          {!isStudio && effectGroups.length > 1 && (
            <div className="wc-modal-filters" style={{ paddingTop: 0, borderTop: "none" }}>
              <div className="wc-filter-group" style={{ flexWrap: "wrap" }}>
                <span className="wc-filter-label">效果分类：</span>
                <button
                  type="button"
                  className={`wc-filter-pill ${groupTab === "all" ? "active" : ""}`}
                  onClick={() => {
                    setGroupTab("all");
                    setDetailSlideIdx(0);
                  }}
                >
                  全部 ({items.length})
                </button>
                {effectGroups.map((g) => (
                  <button
                    key={g.name}
                    type="button"
                    className={`wc-filter-pill ${groupTab === g.name ? "active" : ""}`}
                    onClick={() => {
                      setGroupTab(g.name);
                      setDetailSlideIdx(0);
                    }}
                  >
                    {g.name} ({g.count})
                  </button>
                ))}
              </div>
            </div>
          )}

          {/* Split Body: Left Demo-Photo Gallery | Right Large Detail & Demo Viewer */}
          <div className="wc-modal-body">
            <div className="wc-gallery-col">
              {filteredItems.length === 0 ? (
                <div style={{ gridColumn: "1 / -1", padding: 36, textAlign: "center", color: "#94a3b8", fontSize: 13.5 }}>
                  当前筛选条件下暂无匹配项，试试切换「全部」或更换关键词。
                </div>
              ) : (
                filteredItems.map((tpl) => {
                  const cover = getDemoCover(tpl, !isStudio);
                  const isInspecting = String(inspectedItem?.id || "") === String(tpl.id);
                  const outLabel = primaryOutputLabel(tpl);
                  const displayName = cleanDisplayName(tpl.name, !isStudio);
                  return (
                    <button
                      key={String(tpl.id)}
                      type="button"
                      className={`wc-tpl-card ${isInspecting ? "inspecting" : ""}`}
                      onClick={() => {
                        setInspectId(String(tpl.id));
                        setDetailSlideIdx(0);
                      }}
                      onDoubleClick={() => {
                        onConfirm(tpl);
                      }}
                    >
                      <div className="wc-tpl-card-cover">
                        {cover.kind === "image" && cover.url ? (
                          <>
                            <img src={cover.url} alt={displayName} loading="lazy" decoding="async" />
                            {cover.isVideo && (
                              <span
                                style={{
                                  position: "absolute",
                                  right: 8,
                                  bottom: 8,
                                  padding: "2px 7px",
                                  borderRadius: 999,
                                  background: "rgba(15, 23, 42, 0.72)",
                                  color: "#fff",
                                  fontSize: 10.5,
                                  fontWeight: 700,
                                  pointerEvents: "none",
                                }}
                              >
                                ▶ 样片
                              </span>
                            )}
                          </>
                        ) : cover.kind === "video" && cover.url ? (
                          <>
                            <video
                              src={cover.url.includes("#") ? cover.url : `${cover.url}#t=0.5`}
                              muted
                              playsInline
                              preload="metadata"
                            />
                            <span
                              style={{
                                position: "absolute",
                                right: 8,
                                bottom: 8,
                                padding: "2px 7px",
                                borderRadius: 999,
                                background: "rgba(15, 23, 42, 0.72)",
                                color: "#fff",
                                fontSize: 10.5,
                                fontWeight: 700,
                                pointerEvents: "none",
                              }}
                            >
                              ▶ 样片
                            </span>
                          </>
                        ) : (
                          <div className="wc-text-cover">
                            <span className="wc-text-cover-title">{cover.title}</span>
                            <span className="wc-text-cover-body">{cover.text}</span>
                          </div>
                        )}
                        <div className="wc-tpl-card-badge">
                          {isStudio ? (
                            <span className={`wc-chip ${tpl.status === "lab_published" || tpl.status === "verified" ? "green" : "amber"}`}>
                              {STUDIO_STATUS_LABEL[String(tpl.status)] || String(tpl.status)}
                            </span>
                          ) : (
                            tpl.is_customer_skill && <span className="wc-chip amber">我的模板</span>
                          )}
                          <span className={`wc-chip ${outLabel === "视频" ? "cyan" : outLabel === "图片" ? "green" : "indigo"}`}>
                            出{outLabel}
                          </span>
                        </div>
                      </div>
                      <div className="wc-tpl-card-info">
                        <span className="wc-tpl-card-name">{displayName}</span>
                        <div style={{ display: "flex", gap: 4, flexWrap: "wrap" }}>
                          {isStudio && (
                            <span className={`wc-chip ${tpl.execution_mode === "cloud_only" ? "indigo" : "cyan"}`} style={{ fontSize: 10.5 }}>
                              {tpl.execution_mode === "cloud_only" ? "纯云端" : "端云协同"}
                            </span>
                          )}
                          {!isStudio &&
                            Array.isArray(tpl.input_schema?.required_badges) &&
                            (tpl.input_schema.required_badges as string[]).slice(0, 2).map((b: string) => (
                              <span key={b} className="wc-chip amber" style={{ fontSize: 10.5 }}>
                                {b}
                              </span>
                            ))}
                          {(tpl.tags?.target_channels || []).slice(0, 2).map((ch: string) => (
                            <span key={ch} className="wc-chip" style={{ fontSize: 10.5 }}>
                              {CHANNEL_LABELS[ch] || ch}
                            </span>
                          ))}
                        </div>
                      </div>
                    </button>
                  );
                })
              )}
            </div>

            {/* Right Column: Inspected Item Details + Oversized Demo Stage */}
            <div className="wc-detail-col">
              {inspectedItem ? (
                <>
                  <div className="wc-detail-scroll">
                    <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, flexWrap: "wrap" }}>
                      <h3 className="wc-detail-title" style={{ margin: 0, fontSize: 18, fontWeight: 800 }}>
                        {cleanDisplayName(inspectedItem.name, !isStudio)}
                      </h3>
                      {activeDetailOut?.modality === "image" && activeDetailOut.asset_url && (
                        <button
                          type="button"
                          className="wc-btn-ghost"
                          onClick={() =>
                            setLightbox({
                              url: String(activeDetailOut.asset_url),
                              title: `${cleanDisplayName(inspectedItem.name, !isStudio)} · 效果示例大图`,
                            })
                          }
                        >
                          <Maximize2 size={13} /> 全屏查看大图
                        </button>
                      )}
                    </div>

                    <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                      {isStudio && (
                        <>
                          <span className={`wc-chip ${inspectedItem.status === "lab_published" || inspectedItem.status === "verified" ? "green" : "amber"}`}>
                            {STUDIO_STATUS_LABEL[String(inspectedItem.status)] || String(inspectedItem.status)}
                          </span>
                          <span className={`wc-chip ${inspectedItem.execution_mode === "cloud_only" ? "indigo" : "cyan"}`}>
                            {inspectedItem.execution_mode === "cloud_only" ? "纯云端" : "端云协同"}
                          </span>
                        </>
                      )}
                      {!isStudio && inspectedItem.is_customer_skill && <span className="wc-chip amber">我的常用模板</span>}
                      {!isStudio &&
                        Array.isArray(inspectedItem.input_schema?.required_badges) &&
                        (inspectedItem.input_schema.required_badges as string[]).map((b: string) => (
                          <span key={b} className="wc-chip amber">
                            入参：{b}
                          </span>
                        ))}
                      <span className="wc-chip cyan">输入：{inputLabels(inspectedItem).join(" / ")}</span>
                      <span className="wc-chip green">输出：{primaryOutputLabel(inspectedItem)}</span>
                      {(inspectedItem.tags?.target_channels || []).map((ch: string) => (
                        <span key={ch} className="wc-chip">
                          适合：{CHANNEL_LABELS[ch] || ch}
                        </span>
                      ))}
                    </div>

                    {/* Large Demo Visual Stage */}
                    <div className="wc-detail-stage">
                      {activeDetailOut?.modality === "image" && activeDetailOut.asset_url ? (
                        <img
                          src={String(activeDetailOut.asset_url)}
                          alt={String(activeDetailOut.title || "效果示例")}
                          style={{ cursor: "zoom-in" }}
                          onClick={() =>
                            setLightbox({
                              url: String(activeDetailOut.asset_url),
                              title: `${cleanDisplayName(inspectedItem.name, !isStudio)} · 效果示例大图`,
                            })
                          }
                        />
                      ) : activeDetailOut?.modality === "video" && activeDetailOut.asset_url ? (
                        <video
                          key={String(activeDetailOut.asset_url)}
                          src={String(activeDetailOut.asset_url)}
                          poster={activeDetailOut.poster_url ? String(activeDetailOut.poster_url) : undefined}
                          controls
                          autoPlay
                          muted
                          loop
                          playsInline
                          style={{ width: "100%", maxHeight: 360, borderRadius: 10, background: "#0f172a" }}
                        />
                      ) : (
                        <div
                          className="wc-detail-text-preview"
                          style={{
                            width: "100%",
                            padding: 18,
                            fontSize: 13.5,
                            lineHeight: 1.7,
                            whiteSpace: "pre-wrap",
                            maxHeight: 380,
                            overflowY: "auto",
                          }}
                        >
                          {String(activeDetailOut?.text || inspectedDemo?.summary || inspectedItem.description || "暂无示例内容")}
                        </div>
                      )}
                    </div>

                    {/* Multi-slide thumbnails */}
                    {inspectedOutputs.filter((o) => o.modality === "image" && o.asset_url).length > 1 && (
                      <div className="wc-detail-thumbs">
                        {inspectedOutputs.map((o, idx) =>
                          o.modality === "image" && o.asset_url ? (
                            <button
                              key={idx}
                              type="button"
                              className={`wc-detail-thumb-btn ${idx === detailSlideIdx ? "active" : ""}`}
                              onClick={() => setDetailSlideIdx(idx)}
                            >
                              <img src={String(o.asset_url)} alt={`第${idx + 1}页`} />
                            </button>
                          ) : null,
                        )}
                      </div>
                    )}

                    {/* Description & Input Sample */}
                    <div className="wc-detail-desc-box">
                      <strong className="wc-detail-desc-head" style={{ fontSize: 13 }}>
                        {isStudio ? "Skill 副本说明与依赖" : "模板说明"}
                      </strong>
                      {isStudio && (
                        <div className="wc-detail-desc-meta" style={{ fontSize: 12 }}>
                          副本 ID：{String(inspectedItem.id)} · 编译器：{String(inspectedItem.compiler_kind || "cloud_writer")} · 插件依赖：
                          {(inspectedItem.required_packs || []).join(", ") || "免插件"}
                        </div>
                      )}
                      <p className="wc-detail-desc-body" style={{ margin: 0, fontSize: 12.5, lineHeight: 1.6 }}>
                        {cleanDisplaySummary(inspectedItem, inspectedDemo, !isStudio)}
                      </p>
                      {inspectedDemo?.input_sample?.text && (
                        <>
                          <strong className="wc-detail-sample-head" style={{ fontSize: 12.5, marginTop: 4 }}>
                            参考输入示例
                          </strong>
                          <div className="wc-detail-desc-meta" style={{ fontSize: 12, lineHeight: 1.55, whiteSpace: "pre-wrap" }}>
                            {String(inspectedDemo.input_sample.text).slice(0, 220)}
                          </div>
                        </>
                      )}
                    </div>
                  </div>

                  <div className="wc-detail-footer">
                    <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                      {!isStudio && inspectedItem.is_customer_skill ? (
                        <>
                          {Number(inspectedItem.version || 1) > 1 && onRollbackCustomerTemplate && (
                            <button
                              type="button"
                              className="wc-btn-ghost"
                              onClick={() => onRollbackCustomerTemplate(String(inspectedItem.id))}
                            >
                              <RotateCcw size={13} /> 回滚上一版
                            </button>
                          )}
                          {onDeleteCustomerTemplate && (
                            <button
                              type="button"
                              className="wc-btn-ghost"
                              onClick={() => onDeleteCustomerTemplate(String(inspectedItem.id))}
                            >
                              <Trash2 size={13} /> 删除模板
                            </button>
                          )}
                        </>
                      ) : (
                        <span style={{ fontSize: 12.5, color: "#94a3b8" }}>
                          {selectedId === String(inspectedItem.id)
                            ? isStudio
                              ? "当前正在调试此 Skill 副本"
                              : "当前正在使用此模板"
                            : "点击右侧按钮立即应用"}
                        </span>
                      )}
                    </div>
                    <button type="button" className="wc-btn-primary" onClick={() => onConfirm(inspectedItem)}>
                      <CheckCircle2 size={16} /> {isStudio ? "进入此 Skill 调试与管理" : "使用这个模板"}
                    </button>
                  </div>
                </>
              ) : (
                <div style={{ padding: 36, color: "#94a3b8", textAlign: "center" }}>请从左侧点击任意项查看详情</div>
              )}
            </div>
          </div>
        </div>
      </div>

      {/* Fullscreen Image Lightbox */}
      {lightbox && (
        <div className="wc-lightbox" onClick={() => setLightbox(null)} role="dialog" aria-modal="true">
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", width: "min(92vw, 1100px)", color: "#fff" }}>
            <strong style={{ fontSize: 14.5 }}>{lightbox.title}</strong>
            <button type="button" className="wc-btn-ghost" onClick={() => setLightbox(null)}>
              <X size={15} /> 关闭 (ESC)
            </button>
          </div>
          <img src={lightbox.url} alt={lightbox.title} onClick={(e) => e.stopPropagation()} />
        </div>
      )}
    </>,
    document.body,
  );
}
