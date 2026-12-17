import { useEffect, useMemo, useRef, useState } from "react";
import {
  CalendarClock,
  CheckCircle2,
  Download,
  FolderInput,
  Image as ImageIcon,
  Play,
  RefreshCw,
  Search,
  Sparkles,
  Trash2,
  Upload,
  X,
  ZoomIn,
} from "lucide-react";
import { api, patch, post, type Row } from "../api";
import { Badge, Card, Empty, Field, Notice, getError } from "../components/ui";
import CartoonLoading from "../components/CartoonLoading";
import type { Ctx } from "../context";
import type { CategoryInfo } from "./KnowledgeDirectories";

const STRUCTURE_OPTIONS = [
  "人设场景图",
  "行业实拍图",
  "封面主图",
  "封面对",
  "干货组图",
  "对比清单卡",
  "金句观点卡",
  "正文信息卡",
  "背景素材图",
  "通用配图",
];

const SOURCE_LABELS: Record<string, string> = {
  scheduled_boss_search: "定时老板采图",
  manual_boss_search: "手动老板采图",
  guizang_draft_search: "文案实时搜图",
  guizang_card: "归藏卡片生成",
  manual_upload: "本地上传",
};

const INTERVAL_OPTIONS = [
  { value: 6, label: "每 6 小时" },
  { value: 12, label: "每 12 小时" },
  { value: 24, label: "每天一次（24 小时）" },
  { value: 72, label: "每 3 天一次" },
  { value: 168, label: "每周一次（7 天）" },
];

function fmtTime(iso?: string | null): string {
  if (!iso) return "—";
  try {
    return new Intl.DateTimeFormat("zh-CN", {
      timeZone: "Asia/Shanghai",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
    }).format(new Date(iso));
  } catch {
    return String(iso).slice(0, 16);
  }
}

export default function KnowledgeImageLibrary({
  ctx,
  categories,
  selectedCategoryId,
  selectedPath,
  images,
  loading,
  skillInfo,
  onChanged,
}: {
  ctx: Ctx;
  categories: CategoryInfo[];
  selectedCategoryId: string;
  selectedPath: string;
  images: Row[];
  loading: boolean;
  skillInfo: Row | null;
  onChanged: () => void;
}) {
  const imageLeaves = useMemo(
    () => categories.filter((c) => c.is_image_dir && c.leaf),
    [categories],
  );
  const defaultLeafId = useMemo(() => {
    const cur = imageLeaves.find((c) => c.id === selectedCategoryId);
    return cur?.id || imageLeaves[0]?.id || "production-images-boss";
  }, [imageLeaves, selectedCategoryId]);

  const [q, setQ] = useState("");
  const [structureFilter, setStructureFilter] = useState("all");
  const [sourceFilter, setSourceFilter] = useState("all");
  const [uploadCatId, setUploadCatId] = useState(defaultLeafId);
  const [uploadStruct, setUploadStruct] = useState("行业实拍图");
  const [uploading, setUploading] = useState(false);
  const [zoomItem, setZoomItem] = useState<Row | null>(null);
  const [busyId, setBusyId] = useState("");
  const fileInputRef = useRef<HTMLInputElement>(null);

  // Scheduled boss-manual image collection state
  const [sched, setSched] = useState<Row | null>(null);
  const [schedLoading, setSchedLoading] = useState(true);
  const [enabled, setEnabled] = useState(false);
  const [intervalHours, setIntervalHours] = useState(24);
  const [maxPerRun, setMaxPerRun] = useState(8);
  const [targetCatId, setTargetCatId] = useState("");
  const [customKwText, setCustomKwText] = useState("");
  const [savingSched, setSavingSched] = useState(false);
  const [collecting, setCollecting] = useState(false);
  const [showRuns, setShowRuns] = useState(false);
  const [schedError, setSchedError] = useState("");
  const [schedNotice, setSchedNotice] = useState("");

  useEffect(() => {
    setUploadCatId(defaultLeafId);
  }, [defaultLeafId]);

  function applySchedulePayload(d: Row) {
    setSched(d);
    setEnabled(Boolean(d.enabled));
    setIntervalHours(Number(d.interval_hours || 24));
    setMaxPerRun(Number(d.max_images_per_run || 8));
    setTargetCatId(String(d.target_category_id || ""));
    setCustomKwText(((d.custom_keywords as string[]) || []).join("，"));
  }

  function loadSchedule(silent = false) {
    if (!silent) setSchedLoading(true);
    return api<Row>("/knowledge/images/schedule", { cache: "no-store" })
      .then((d) => {
        applySchedulePayload(d);
        setSchedError("");
      })
      .catch((err) => setSchedError(getError(err)))
      .finally(() => {
        if (!silent) setSchedLoading(false);
      });
  }

  useEffect(() => {
    void loadSchedule();
  }, [ctx.version]);

  const isSchedRunning = sched?.status === "running" || collecting;

  useEffect(() => {
    if (sched?.status !== "running") return;
    let active = true;
    const timer = window.setInterval(() => {
      api<Row>("/knowledge/images/schedule", { cache: "no-store" })
        .then((d) => {
          if (!active) return;
          setSched(d);
          if (d.status !== "running") {
            setCollecting(false);
            if (d.last_summary) setSchedNotice(String(d.last_summary));
            onChanged();
          }
        })
        .catch(() => {});
    }, 1400);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [sched?.status, onChanged]);

  async function saveSchedule() {
    if (savingSched) return;
    setSavingSched(true);
    setSchedError("");
    setSchedNotice("");
    try {
      const kws = customKwText
        .split(/[,，、\n;；]+/)
        .map((s) => s.trim())
        .filter(Boolean)
        .slice(0, 12);
      const res = await api<Row>("/knowledge/images/schedule", {
        method: "PUT",
        body: JSON.stringify({
          enabled,
          interval_hours: intervalHours,
          max_images_per_run: maxPerRun,
          target_category_id: targetCatId || null,
          custom_keywords: kws,
        }),
      });
      applySchedulePayload(res);
      const msg = enabled
        ? `定时采图已开启（每 ${intervalHours} 小时按老板说明书自动收集，下次执行：${fmtTime(res.next_run_at)}）`
        : "定时采图已暂停保存";
      setSchedNotice(msg);
      ctx.notify(msg);
    } catch (err) {
      setSchedError(getError(err));
    } finally {
      setSavingSched(false);
    }
  }

  async function collectNow() {
    if (isSchedRunning) return;
    setCollecting(true);
    setSchedError("");
    setSchedNotice("");
    try {
      const kws = customKwText
        .split(/[,，、\n;；]+/)
        .map((s) => s.trim())
        .filter(Boolean)
        .slice(0, 12);
      const res = await post("/knowledge/images/collect-now", {
        max_images: maxPerRun,
        target_category_id: targetCatId || null,
        custom_keywords: kws.length ? kws : null,
      });
      if (res?.schedule) setSched(res.schedule);
      setSchedNotice(res?.message || "已开始按老板说明书检索网络图片，请稍候…");
    } catch (err) {
      setSchedError(getError(err));
      setCollecting(false);
    }
  }

  async function handleUpload(files: FileList | null) {
    if (!files?.length || uploading) return;
    setUploading(true);
    try {
      const form = new FormData();
      form.append("category_id", uploadCatId || defaultLeafId);
      form.append("structure_type", uploadStruct);
      Array.from(files).forEach((f) => form.append("files", f));
      const res = await ctx.run(() =>
        api<Row>("/knowledge/images/upload", { method: "POST", body: form }),
      );
      if (res) {
        ctx.notify(
          res.duplicates > 0
            ? `已入库 ${res.uploaded} 张图片（自动跳过 ${res.duplicates} 张重复图）`
            : `已成功入库 ${res.uploaded} 张图片至知识库存储图库`,
        );
        onChanged();
      }
    } finally {
      setUploading(false);
      if (fileInputRef.current) fileInputRef.current.value = "";
    }
  }

  async function moveImage(img: Row, nextCatId: string) {
    if (!nextCatId || nextCatId === img.category_id || busyId) return;
    setBusyId(img.id);
    try {
      const res = await ctx.run(
        () => patch(`/knowledge/images/${img.id}`, { category_id: nextCatId }),
        "已调整图片归档目录",
      );
      if (res) onChanged();
    } finally {
      setBusyId("");
    }
  }

  async function removeImage(img: Row) {
    if (busyId) return;
    if (!window.confirm(`确定从知识库存储图库删除「${img.title}」吗？`)) return;
    setBusyId(img.id);
    try {
      const res = await ctx.run(
        () => api(`/knowledge/images/${img.id}`, { method: "DELETE" }),
        "已从存储图库删除图片",
      );
      if (res) {
        if (zoomItem?.id === img.id) setZoomItem(null);
        onChanged();
      }
    } finally {
      setBusyId("");
    }
  }

  const shown = useMemo(() => {
    const query = q.trim().toLowerCase();
    return images.filter((item) => {
      if (selectedPath && selectedCategoryId !== "production-images") {
        if (item.category_path !== selectedPath && !String(item.category_path || "").startsWith(selectedPath + "/")) {
          return false;
        }
      }
      if (structureFilter !== "all" && item.structure_type !== structureFilter) return false;
      if (sourceFilter !== "all" && item.source_type !== sourceFilter) return false;
      if (query) {
        const hay = `${item.title} ${item.category_path} ${item.structure_type} ${item.media_channel_label} ${item.search_query} ${(item.tags || []).join(" ")}`.toLowerCase();
        if (!hay.includes(query)) return false;
      }
      return true;
    });
  }, [images, selectedCategoryId, selectedPath, structureFilter, sourceFilter, q]);

  const bossCtx = sched?.boss_context || {};
  const plannedQueries: Row[] = bossCtx.planned_queries || [];
  const gzRuntime = (skillInfo?.runtime || {}) as Row;
  const sourcesMdUrl =
    selectedCategoryId && selectedCategoryId !== "production-images"
      ? `/api/knowledge/images/sources-md?category_id=${encodeURIComponent(selectedCategoryId)}`
      : "/api/knowledge/images/sources-md";

  return (
    <div style={{ display: "grid", gap: 14, minWidth: 0 }}>
      <Card
        title="存储图库 · 归藏社交卡片 Skill"
        subtitle={`当前位置：${selectedPath || "6-内容生产/图片"} · 共 ${images.length} 张入库图片`}
        action={
          <span className="badge good">
            <Sparkles size={12} style={{ marginRight: 4 }} />
            {gzRuntime.full_ready
              ? `完全体 · Chromium WebGL + R1–R9 质检（${skillInfo?.theme_count ?? 10} 主题 / ${skillInfo?.recipe_count ?? 28} 配方）`
              : gzRuntime.provisioning
                ? "正在初始化 Chromium WebGL 引擎…"
                : `guizang-social-card-skill ${skillInfo?.installed ? `已安装 · ${skillInfo.theme_count} 主题 / ${skillInfo.recipe_count} 配方` : "已就绪"}`}
          </span>
        }
      >
        <div className="kb-img-sched-box">
          <div className="kb-img-sched-head">
            <div>
              <strong>
                <CalendarClock size={15} style={{ verticalAlign: "-2px", marginRight: 6 }} />
                定时任务 · 按老板说明书定期收集网络配图
              </strong>
              <p className="muted" style={{ margin: "4px 0 0", fontSize: 12 }}>
                自动读取「1-老板说明书」真实人设定位、目标客户与高频问题，智能提炼具象摄影场景词，按精选版权安全瀑布流（Pexels → Unsplash → StockSnap CC0 精选摄影 → Openverse 相关性严选）定期搜图并按媒体名称与构图结构归档，支持一键导出 SOURCES.md 来源归属清单。
              </p>
            </div>
            <div className="kb-img-sched-badges">
              <Badge value={enabled ? "active" : "paused"} />
              {Number(sched?.total_collected || 0) > 0 && <span className="badge">{`累计采集 ${sched?.total_collected} 张`}</span>}
            </div>
          </div>

          {schedLoading ? (
            <CartoonLoading compact text="正在读取老板说明书与定时采图配置…" />
          ) : (
            <>
              <div className="kb-img-boss-meta">
                <span>
                  <CheckCircle2 size={13} style={{ verticalAlign: "-2px", marginRight: 4 }} />
                  参考说明书：<strong>{bossCtx.manual_title || "未配置"}</strong>
                  {bossCtx.industry ? `（${bossCtx.industry}）` : ""}
                </span>
                {bossCtx.excluded_terms?.length > 0 && (
                  <small className="muted">自动排除：{bossCtx.excluded_terms.slice(0, 5).join("、")}</small>
                )}
              </div>

              {plannedQueries.length > 0 && (
                <div className="kb-img-query-pills" aria-label="按老板说明书自动提炼的采图场景">
                  {plannedQueries.map((pq, i) => (
                    <span key={i} className="kb-img-query-pill" title={pq.reason}>
                      <strong>{pq.structure_type}</strong>
                      <span>{pq.query}</span>
                    </span>
                  ))}
                </div>
              )}

              <div className="kb-img-sched-grid">
                <label className="check-row" style={{ margin: 0, alignSelf: "end", paddingBottom: 8 }}>
                  <input
                    type="checkbox"
                    checked={enabled}
                    disabled={savingSched}
                    onChange={(e) => setEnabled(e.target.checked)}
                  />
                  <span>启用定时自动采集</span>
                </label>
                <Field label="采集频率">
                  <select
                    aria-label="采集频率"
                    value={intervalHours}
                    disabled={savingSched}
                    onChange={(e) => setIntervalHours(Number(e.target.value))}
                  >
                    {INTERVAL_OPTIONS.map((opt) => (
                      <option key={opt.value} value={opt.value}>{opt.label}</option>
                    ))}
                  </select>
                </Field>
                <Field label="每次最多采集张数">
                  <select
                    aria-label="每次最多采集张数"
                    value={maxPerRun}
                    disabled={savingSched}
                    onChange={(e) => setMaxPerRun(Number(e.target.value))}
                  >
                    {[4, 8, 12, 16].map((n) => (
                      <option key={n} value={n}>{n} 张</option>
                    ))}
                  </select>
                </Field>
                <Field label="归档目录策略">
                  <select
                    aria-label="归档目录策略"
                    value={targetCatId}
                    disabled={savingSched}
                    onChange={(e) => setTargetCatId(e.target.value)}
                  >
                    <option value="">自动按媒体名称与结构分类保存（推荐）</option>
                    {imageLeaves.map((leaf) => (
                      <option key={leaf.id} value={leaf.id}>统一归入：{leaf.path.replace(/^6-内容生产\/图片\//, "")}</option>
                    ))}
                  </select>
                </Field>
              </div>

              <div className="kb-img-sched-footer">
                <Field label="补充采图关键词（选填，逗号分隔，将与老板说明书一并检索）">
                  <input
                    aria-label="补充采图关键词"
                    value={customKwText}
                    disabled={savingSched}
                    placeholder="如：家庭保单沟通，高端医疗体检，商务办公咖啡厅"
                    onChange={(e) => setCustomKwText(e.target.value)}
                  />
                </Field>
                <div className="button-row" style={{ alignSelf: "end" }}>
                  <button type="button" disabled={savingSched} onClick={() => void saveSchedule()}>
                    {savingSched ? "保存中…" : "保存定时配置"}
                  </button>
                  <button
                    type="button"
                    className="primary"
                    disabled={isSchedRunning}
                    onClick={() => void collectNow()}
                  >
                    {isSchedRunning ? <RefreshCw size={14} className="spin" /> : <Play size={14} />}
                    {isSchedRunning ? "正在检索采集…" : "立即按老板说明书采集"}
                  </button>
                </div>
              </div>

              {isSchedRunning && (
                <CartoonLoading compact text={sched?.progress_note || "正在按老板说明书搜索并下载清晰网络配图…"} />
              )}
              {schedError && <p className="error-text" style={{ margin: 0 }}>{schedError}</p>}
              {schedNotice && <Notice>{schedNotice}</Notice>}

              <div className="kb-img-sched-meta">
                <span>上次执行：{fmtTime(sched?.last_run_at)}</span>
                <span>下次计划：{enabled ? fmtTime(sched?.next_run_at) : "未开启"}</span>
                {sched?.last_summary && <span className="muted">{sched.last_summary}</span>}
                {(sched?.recent_runs?.length ?? 0) > 0 && (
                  <button type="button" className="text-button" onClick={() => setShowRuns((v) => !v)}>
                    {showRuns ? "收起执行记录" : `查看最近 ${sched?.recent_runs?.length ?? 0} 次执行记录`}
                  </button>
                )}
              </div>

              {showRuns && (sched?.recent_runs?.length ?? 0) > 0 && (
                <div className="kb-img-run-list">
                  {(sched?.recent_runs || []).map((runItem: Row, idx: number) => (
                    <div key={idx} className="kb-img-run-row">
                      <span>{fmtTime(runItem.at)}</span>
                      <span className="badge">{runItem.source}</span>
                      <strong>+{runItem.collected} 张</strong>
                      <span className="muted">{runItem.summary}</span>
                    </div>
                  ))}
                </div>
              )}
            </>
          )}
        </div>
      </Card>

      <Card
        title="图库素材管理"
        subtitle={`${selectedPath || "6-内容生产/图片"} · 当前筛选 ${shown.length} 张`}
        action={
          <div className="search-box">
            <Search size={16} />
            <input
              aria-label="搜索图库图片"
              placeholder="搜标题、结构或关键词"
              value={q}
              onChange={(e) => setQ(e.target.value)}
            />
          </div>
        }
      >
        <div className="kb-img-toolbar">
          <div className="kb-img-filters">
            <select aria-label="按结构筛选" value={structureFilter} onChange={(e) => setStructureFilter(e.target.value)}>
              <option value="all">全部构图结构</option>
              {STRUCTURE_OPTIONS.map((opt) => (
                <option key={opt} value={opt}>{opt}</option>
              ))}
            </select>
            <select aria-label="按来源筛选" value={sourceFilter} onChange={(e) => setSourceFilter(e.target.value)}>
              <option value="all">全部图片来源</option>
              {Object.entries(SOURCE_LABELS).map(([k, v]) => (
                <option key={k} value={k}>{v}</option>
              ))}
            </select>
          </div>
          <div className="kb-img-upload-bar">
            <select aria-label="上传目标子目录" value={uploadCatId} onChange={(e) => setUploadCatId(e.target.value)}>
              {imageLeaves.map((leaf) => (
                <option key={leaf.id} value={leaf.id}>{leaf.name}</option>
              ))}
            </select>
            <select aria-label="上传图片结构类型" value={uploadStruct} onChange={(e) => setUploadStruct(e.target.value)}>
              {STRUCTURE_OPTIONS.map((opt) => (
                <option key={opt} value={opt}>{opt}</option>
              ))}
            </select>
            <a
              className="button-link"
              href={sourcesMdUrl}
              download="SOURCES.md"
              title="按归藏规范导出当前图库所有图片的来源、作者与授权许可（SOURCES.md）"
            >
              <Download size={14} />
              导出 SOURCES.md
            </a>
            <button
              type="button"
              className="primary"
              disabled={uploading}
              onClick={() => fileInputRef.current?.click()}
            >
              <Upload size={14} />
              {uploading ? "上传中…" : "上传本地图片"}
            </button>
            <input
              ref={fileInputRef}
              hidden
              multiple
              type="file"
              accept=".png,.jpg,.jpeg,.webp"
              onChange={(e) => void handleUpload(e.target.files)}
            />
          </div>
        </div>

        {loading && !images.length ? (
          <CartoonLoading text="正在加载知识库存储图库…" />
        ) : shown.length ? (
          <div className="kb-img-grid">
            {shown.map((item) => (
              <article key={item.id} className="kb-img-card">
                <button
                  type="button"
                  className="kb-img-thumb"
                  aria-label={`放大预览 ${item.title}`}
                  onClick={() => setZoomItem(item)}
                >
                  <img src={item.file_url} alt={item.title} loading="lazy" />
                  <span className="kb-img-ratio">{item.ratio}</span>
                  <span className="kb-img-zoom-hint"><ZoomIn size={14} /></span>
                </button>
                <div className="kb-img-body">
                  <strong title={item.title}>{item.title}</strong>
                  <div className="kb-img-tags">
                    <span className="badge">{item.media_channel_label}</span>
                    <span className="badge">{item.structure_type}</span>
                    <span className="badge">{SOURCE_LABELS[item.source_type] || item.source_type}</span>
                  </div>
                  <small className="muted">
                    {item.width && item.height ? `${item.width}×${item.height}` : ""} · {String(item.category_path || "").replace(/^6-内容生产\/图片\//, "")}
                  </small>
                  <div className="kb-img-actions">
                    <label className="kb-img-move" title="转移到其他图库子目录">
                      <FolderInput size={12} />
                      <select
                        aria-label={`移动 ${item.title} 所属目录`}
                        value={item.category_id}
                        disabled={busyId === item.id}
                        onChange={(e) => void moveImage(item, e.target.value)}
                      >
                        {imageLeaves.map((leaf) => (
                          <option key={leaf.id} value={leaf.id}>{leaf.name}</option>
                        ))}
                      </select>
                    </label>
                    <a className="icon-mini-btn" href={item.file_url} download={`${item.title}.png`} title="下载图片">
                      <Download size={13} />
                    </a>
                    <button
                      type="button"
                      className="icon-mini-btn danger"
                      aria-label={`删除图片 ${item.title}`}
                      title="删除图片"
                      disabled={busyId === item.id}
                      onClick={() => void removeImage(item)}
                    >
                      <Trash2 size={13} />
                    </button>
                  </div>
                </div>
              </article>
            ))}
          </div>
        ) : (
          <Empty
            title="当前图库目录暂无图片"
            body="点击上方「立即按老板说明书采集」自动收集网络配图，或在「待发布任务 → 归藏卡片 Skill」生成卡片时自动归档至此，也可以直接上传本地图片。"
          />
        )}
      </Card>

      {zoomItem && (
        <div className="social-lightbox" role="dialog" aria-modal="true" aria-label="图库大图预览" onClick={() => setZoomItem(null)}>
          <div className="social-lightbox-inner" onClick={(e) => e.stopPropagation()}>
            <div className="social-lightbox-head">
              <strong>
                <ImageIcon size={15} style={{ verticalAlign: "-2px", marginRight: 6 }} />
                {zoomItem.title}
              </strong>
              <button type="button" className="icon-button" aria-label="关闭大图预览" onClick={() => setZoomItem(null)}>
                <X size={18} />
              </button>
            </div>
            <img src={zoomItem.file_url} alt={zoomItem.title} />
            <div className="muted" style={{ fontSize: 12, marginTop: 8, display: "flex", gap: 12, flexWrap: "wrap" }}>
              <span>归档：{zoomItem.category_path}</span>
              <span>媒体：{zoomItem.media_channel_label}</span>
              <span>结构：{zoomItem.structure_type}</span>
              {zoomItem.width > 0 && <span>尺寸：{zoomItem.width}×{zoomItem.height}（{zoomItem.ratio}）</span>}
              {zoomItem.search_query && <span>检索词：{zoomItem.search_query}</span>}
              {zoomItem.license && <span>来源说明：{zoomItem.license}</span>}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
