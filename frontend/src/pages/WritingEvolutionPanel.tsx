import { useEffect, useRef, useState } from "react";
import {
  Activity,
  ArrowUpCircle,
  BookOpen,
  CheckCircle2,
  Database,
  Loader2,
  Plus,
  RotateCcw,
  Sparkles,
  Trash2,
  Upload,
} from "lucide-react";
import { api, post, type Row } from "../api";
import { Badge, Card, Empty, Field, Notice, getError } from "../components/ui";
import { invalidateWritingSkillsMetaCache } from "../components/WritingStrategyPicker";
import type { Ctx } from "../context";

const STYLE_PACK_OPTIONS = [
  "家庭保险测评型",
  "保险小白教练型",
  "普通人理财陪伴型",
  "反共识短句拆解型",
  "行动清单教练型",
  "温柔案例陪伴型",
  "长期主义书信型",
];

const RADAR_AXES = ["真实性", "权力姿态", "情感浓度", "逻辑严密", "具体细节", "行动导向"] as const;

function StyleDnaRadarChart({ scores }: { scores: Record<string, number> }) {
  const size = 250;
  const cx = size / 2;
  const cy = size / 2;
  const maxR = 82;
  const levels = [2, 4, 6, 8, 10];

  function pointAt(idx: number, val: number): [number, number] {
    const angle = (-Math.PI / 2) + (idx * 2 * Math.PI) / RADAR_AXES.length;
    const r = (Math.max(0, Math.min(10, val)) / 10) * maxR;
    return [cx + r * Math.cos(angle), cy + r * Math.sin(angle)];
  }

  const dataPoints = RADAR_AXES.map((axis, idx) => pointAt(idx, Number(scores?.[axis] ?? 5)));
  const polyStr = dataPoints.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(" ");

  return (
    <svg
      width={size}
      height={size}
      viewBox={`0 0 ${size} ${size}`}
      role="img"
      aria-label="六维文风 DNA 雷达图"
      style={{ display: "block", margin: "0 auto", maxWidth: "100%" }}
    >
      {levels.map((lv) => {
        const pts = RADAR_AXES.map((_, idx) => pointAt(idx, lv))
          .map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`)
          .join(" ");
        return (
          <polygon
            key={lv}
            points={pts}
            fill="none"
            stroke="#cbd5e1"
            strokeWidth={lv === 10 ? 1.2 : 0.8}
            strokeDasharray={lv === 10 ? undefined : "2 2"}
          />
        );
      })}
      {RADAR_AXES.map((axis, idx) => {
        const [ex, ey] = pointAt(idx, 10);
        const [lx, ly] = pointAt(idx, 12.6);
        const val = Number(scores?.[axis] ?? 5);
        return (
          <g key={axis}>
            <line x1={cx} y1={cy} x2={ex} y2={ey} stroke="#cbd5e1" strokeWidth={0.9} />
            <text
              x={lx}
              y={ly}
              textAnchor="middle"
              dominantBaseline="middle"
              fontSize="11"
              fill="#334155"
              fontWeight={600}
            >
              {axis} {val}
            </text>
          </g>
        );
      })}
      <polygon points={polyStr} fill="rgba(37, 99, 235, 0.22)" stroke="#2563eb" strokeWidth={2} />
      {dataPoints.map(([x, y], idx) => (
        <circle key={idx} cx={x} cy={y} r={3.5} fill="#1d4ed8" stroke="#fff" strokeWidth={1.2} />
      ))}
    </svg>
  );
}

export default function WritingEvolutionPanel(c: Ctx) {
  const [tab, setTab] = useState<"prefs" | "corpus" | "dna">("prefs");

  // P1-1: Preference distillation state
  const [prefData, setPrefData] = useState<Row | null>(null);
  const [prefBusy, setPrefBusy] = useState("");
  const [forceDistill, setForceDistill] = useState(false);

  // P1-2: Corpus index & on-demand crystal distillation state
  const [corpusData, setCorpusData] = useState<Row | null>(null);
  const [crystalPack, setCrystalPack] = useState("家庭保险测评型");
  const [crystalTopic, setCrystalTopic] = useState("");
  const [crystalBusy, setCrystalBusy] = useState(false);
  const [uploadingCorpus, setUploadingCorpus] = useState(false);
  const corpusFileRef = useRef<HTMLInputElement>(null);

  // P2-1: 16-dim Style DNA & custom style packs
  const [dnaName, setDnaName] = useState("");
  const [dnaDomain, setDnaDomain] = useState("保险与家庭理财");
  const [dnaSamples, setDnaSamples] = useState("");
  const [dnaBusy, setDnaBusy] = useState(false);
  const [dnaReport, setDnaReport] = useState<Row | null>(null);
  const [savingPack, setSavingPack] = useState(false);
  const [customPacks, setCustomPacks] = useState<Row[]>([]);
  const [writerOverlays, setWriterOverlays] = useState<Row[]>([]);
  const [availPacks, setAvailPacks] = useState<Row[]>([]);
  const [overlayBusySkill, setOverlayBusySkill] = useState("");
  const [panelError, setPanelError] = useState("");
  const [panelNotice, setPanelNotice] = useState("");

  function loadAll() {
    api<Row>("/writing/preferences/status", { cache: "no-store" })
      .then(setPrefData)
      .catch(() => {});
    api<Row>("/writing/corpus/index", { cache: "no-store" })
      .then(setCorpusData)
      .catch(() => {});
    api<{ items: Row[] }>("/writing/style-packs/custom", { cache: "no-store" })
      .then((res) => setCustomPacks(res.items || []))
      .catch(() => {});
    api<{ items: Row[]; available_packs: Row[] }>("/writing/writer-overlays", { cache: "no-store" })
      .then((res) => {
        setWriterOverlays(res.items || []);
        setAvailPacks(res.available_packs || []);
      })
      .catch(() => {});
  }

  useEffect(() => {
    loadAll();
  }, [c.version]);

  async function runDistillPref(styleKey: string, allowForce: boolean) {
    if (prefBusy) return;
    setPrefBusy(styleKey);
    setPanelError("");
    setPanelNotice("");
    try {
      const res = await post("/writing/preferences/distill", {
        style_key: styleKey,
        max_drafts: 8,
        force: allowForce,
      });
      setPanelNotice(`已完成「${styleKey}」个人偏好蒸馏（本次消耗 ${res.batch?.draft_count ?? 0} 篇定稿，后续写作将自动生效且绝不重复蒸馏）。`);
      loadAll();
    } catch (err) {
      setPanelError(getError(err));
    } finally {
      setPrefBusy("");
    }
  }

  async function runDistillCrystal() {
    if (!crystalTopic.trim() || crystalBusy) return;
    setCrystalBusy(true);
    setPanelError("");
    setPanelNotice("");
    try {
      const res = await post("/writing/crystals/distill", {
        style_pack: crystalPack,
        topic: crystalTopic.trim(),
        max_sources: 2,
      });
      setPanelNotice(`已按主题「${crystalTopic.trim()}」为「${crystalPack}」补蒸馏 ${res.distilled} 条脱敏写法晶体，写文时自动匹配。`);
      setCrystalTopic("");
      loadAll();
    } catch (err) {
      setPanelError(getError(err));
    } finally {
      setCrystalBusy(false);
    }
  }

  async function handleCorpusUpload(files: FileList | null) {
    if (!files?.length || uploadingCorpus) return;
    setUploadingCorpus(true);
    setPanelError("");
    setPanelNotice("");
    try {
      const form = new FormData();
      form.append("style_pack", crystalPack);
      Array.from(files).forEach((f) => form.append("files", f));
      const res = await api<Row>("/writing/corpus/upload", { method: "POST", body: form });
      setPanelNotice(`已为「${crystalPack}」导入 ${res.saved} 篇授权只读语料（仅用于脱敏晶体补蒸馏，不混入客户知识库）。`);
      loadAll();
    } catch (err) {
      setPanelError(getError(err));
    } finally {
      setUploadingCorpus(false);
      if (corpusFileRef.current) corpusFileRef.current.value = "";
    }
  }

  async function deleteCrystal(id: string) {
    try {
      await api(`/writing/crystals/${id}`, { method: "DELETE" });
      loadAll();
    } catch (err) {
      setPanelError(getError(err));
    }
  }

  async function runStyleDna() {
    const blocks = dnaSamples
      .split(/\n\s*---+\s*\n|\n{3,}/)
      .map((s) => s.trim())
      .filter((s) => s.length >= 20);
    if (!blocks.length || dnaBusy) {
      setPanelError("请至少粘贴 1 段不少于 20 字的样稿正文（多篇可用 --- 分隔）。");
      return;
    }
    setDnaBusy(true);
    setPanelError("");
    setPanelNotice("");
    try {
      const res = await post("/writing/style-dna/analyze", {
        name: dnaName.trim(),
        domain: dnaDomain.trim() || "保险与家庭理财",
        samples: blocks.slice(0, 8),
      });
      setDnaReport(res);
      if (!dnaName.trim() && res.suggested_name) {
        setDnaName(String(res.suggested_name));
      }
    } catch (err) {
      setPanelError(getError(err));
    } finally {
      setDnaBusy(false);
    }
  }

  async function saveCustomPack() {
    if (!dnaReport || savingPack) return;
    const packName = (dnaName || dnaReport.suggested_name || "").trim();
    if (packName.length < 2) {
      setPanelError("请填写至少 2 字的个人专属风格包名称。");
      return;
    }
    setSavingPack(true);
    setPanelError("");
    setPanelNotice("");
    try {
      await post("/writing/style-packs/custom", {
        name: packName,
        domain: dnaDomain.trim() || "保险与家庭理财",
        tagline: dnaReport.suggested_recipe?.tagline || dnaReport.summary || "",
        opening: dnaReport.suggested_recipe?.opening || "",
        rhetoric: dnaReport.suggested_recipe?.rhetoric || "",
        taboo: dnaReport.suggested_recipe?.taboo || "",
        recipe: dnaReport.suggested_recipe?.recipe_markdown || dnaReport.summary || "",
        radar_scores: dnaReport.radar_scores || {},
      });
      invalidateWritingSkillsMetaCache();
      setPanelNotice(`已保存个人专属风格包「${packName}」，现在可在适配改写与写手面板中直接选用（严格账号隔离）。`);
      loadAll();
    } catch (err) {
      setPanelError(getError(err));
    } finally {
      setSavingPack(false);
    }
  }

  async function deleteCustomPack(packId: string) {
    try {
      await api(`/writing/style-packs/custom/${packId}`, { method: "DELETE" });
      invalidateWritingSkillsMetaCache();
      loadAll();
    } catch (err) {
      setPanelError(getError(err));
    }
  }

  async function adoptToWriter(skill: string, styleKey?: string) {
    setOverlayBusySkill(skill);
    setPanelError("");
    setPanelNotice("");
    try {
      const res = await post(`/writing/writer-overlays/${skill}/adopt`, { style_key: styleKey || undefined });
      setPanelNotice(`已将个人偏好采纳至「${res.writer_name}」，当前个人进化版本：v${res.version}（仅本人账号生效，所有写稿与一键衍生自动应用）。`);
      loadAll();
    } catch (err) {
      setPanelError(getError(err));
    } finally {
      setOverlayBusySkill("");
    }
  }

  async function bindWriterDefaultPack(skill: string, packName: string) {
    setOverlayBusySkill(skill);
    setPanelError("");
    setPanelNotice("");
    try {
      const res = await api<Row>(`/writing/writer-overlays/${skill}`, {
        method: "PUT",
        body: JSON.stringify({ default_style_pack: packName }),
      });
      setPanelNotice(
        packName
          ? `已将「${packName}」绑定为「${res.writer_name}」的个人默认风格包（个人进化 v${res.version}），转写与一键衍生均自动套用。`
          : `已清除「${res.writer_name}」的默认风格包绑定（个人进化 v${res.version}）。`,
      );
      loadAll();
    } catch (err) {
      setPanelError(getError(err));
    } finally {
      setOverlayBusySkill("");
    }
  }

  async function rollbackWriter(skill: string) {
    setOverlayBusySkill(skill);
    setPanelError("");
    setPanelNotice("");
    try {
      const res = await post(`/writing/writer-overlays/${skill}/rollback`, {});
      setPanelNotice(`已将「${res.writer_name}」的个人进化回滚至 v${res.version}。`);
      loadAll();
    } catch (err) {
      setPanelError(getError(err));
    } finally {
      setOverlayBusySkill("");
    }
  }

  function skillsForStyleKey(styleKey: string): Array<{ skill: string; label: string }> {
    if (styleKey === "短视频口播通用") {
      return [
        { skill: "original-video-writer", label: "短视频写手" },
        { skill: "viral-rewrite-writer", label: "爆款复刻写手" },
      ];
    }
    if (styleKey === "公众号通用") return [{ skill: "gzh-writer", label: "公众号写手" }];
    if (styleKey === "图文贴通用") return [{ skill: "tietu-writer", label: "图文贴写手" }];
    if (styleKey === "朋友圈通用") return [{ skill: "moments-writer", label: "朋友圈写手" }];
    return [
      { skill: "gzh-writer", label: "公众号写手" },
      { skill: "original-video-writer", label: "短视频写手" },
    ];
  }

  const readyStyles: string[] = prefData?.ready_styles || [];
  const prefStyles: Row[] = prefData?.styles || [];
  const savedPrefs: Row[] = prefData?.preferences || [];
  const batches: Row[] = prefData?.batches || [];
  const summary = corpusData?.summary || {};
  const userCrystals: Row[] = corpusData?.user_crystals || [];

  return (
    <Card
      title="文风进化与风格资产中心（第二期 · 账号隔离）"
      subtitle="审稿定稿满 5 篇自动提醒蒸馏个人偏好 · 12,170 篇保险/理财语料 38 主题索引与按需晶体补蒸馏 · 16 维文风 DNA 雷达图"
      action={
        <div className="button-row">
          {readyStyles.length > 0 && (
            <span className="badge good">
              <Sparkles size={12} style={{ marginRight: 3 }} />
              {readyStyles.length} 个风格已满 5 篇可蒸馏
            </span>
          )}
        </div>
      }
    >
      <div className="tabs" role="tablist" aria-label="文风进化模块切换" style={{ marginBottom: 14 }}>
        <button
          type="button"
          role="tab"
          aria-selected={tab === "prefs"}
          className={tab === "prefs" ? "active" : ""}
          onClick={() => setTab("prefs")}
        >
          <Sparkles size={14} /> 满 5 篇偏好蒸馏 {readyStyles.length > 0 ? `(${readyStyles.length})` : ""}
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === "corpus"}
          className={tab === "corpus" ? "active" : ""}
          onClick={() => setTab("corpus")}
        >
          <Database size={14} /> 38 主题语料与晶体补蒸馏
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === "dna"}
          className={tab === "dna" ? "active" : ""}
          onClick={() => setTab("dna")}
        >
          <Activity size={14} /> 16 维文风 DNA 与专属风格包 ({customPacks.length})
        </button>
      </div>

      {panelError && <p className="error-text" role="alert">{panelError}</p>}
      {panelNotice && <Notice>{panelNotice}</Notice>}

      {tab === "prefs" && (
        <div style={{ display: "grid", gap: 14 }}>
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 8 }}>
            <p className="muted" style={{ margin: 0, fontSize: 13 }}>
              每次在「审稿」点击批准通过后，系统自动将定稿记入当前账号的专属成稿池（累计 {prefData?.total_final_drafts ?? 0} 篇）。同一主风格未蒸馏满 5 篇即可一键蒸馏，仅更新个人偏好，绝不改动公共风格包。
            </p>
            <label className="check-row" style={{ margin: 0, fontSize: 12 }}>
              <input type="checkbox" checked={forceDistill} onChange={(e) => setForceDistill(e.target.checked)} />
              <span>允许不足 5 篇提前蒸馏</span>
            </label>
          </div>

          {prefStyles.length ? (
            <div style={{ display: "grid", gap: 10 }}>
              {prefStyles.map((st) => {
                const canRun = Boolean(st.undistilled_count > 0 && (st.ready || forceDistill));
                return (
                  <div
                    key={st.style_key}
                    style={{
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                      gap: 12,
                      flexWrap: "wrap",
                      padding: "10px 12px",
                      borderRadius: 10,
                      border: st.ready ? "1px solid #86efac" : "1px solid var(--border, #e2e8f0)",
                      background: st.ready ? "#f0fdf4" : "var(--surface-soft, #f8fafc)",
                    }}
                  >
                    <div>
                      <strong>{st.style_key}</strong>
                      <div className="muted" style={{ fontSize: 12, marginTop: 2 }}>
                        未蒸馏 <strong>{st.undistilled_count}</strong> / {prefData?.threshold ?? 5} 篇 · 已蒸馏 {st.distilled_count} 篇 · 累计 {st.total_count} 篇
                      </div>
                    </div>
                    <div className="button-row">
                      {st.ready && <span className="badge good">已满 5 篇</span>}
                      <button
                        type="button"
                        className={st.ready ? "primary" : ""}
                        disabled={!canRun || !!prefBusy}
                        onClick={() => void runDistillPref(st.style_key, forceDistill && !st.ready)}
                      >
                        {prefBusy === st.style_key ? <Loader2 size={13} className="spin" /> : <Sparkles size={13} />}
                        {prefBusy === st.style_key ? "蒸馏中…" : "一键蒸馏个人偏好"}
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          ) : (
            <Empty
              title="暂无已批准定稿记录"
              body="在「审稿」页面批准任意稿件后，将自动进入个人定稿池并开始计数，满 5 篇自动提示一键蒸馏。"
            />
          )}

          {savedPrefs.length > 0 && (
            <div style={{ display: "grid", gap: 10 }}>
              <h4 style={{ margin: "4px 0 0", fontSize: 13 }}>当前生效的个人偏好（写文时自动注入）</h4>
              {savedPrefs.map((pref) => (
                <div
                  key={pref.id}
                  style={{
                    padding: "12px 14px",
                    borderRadius: 10,
                    border: "1px solid var(--border, #e2e8f0)",
                    background: "#fff",
                    display: "grid",
                    gap: 6,
                    fontSize: 13,
                  }}
                >
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8 }}>
                    <strong><CheckCircle2 size={14} style={{ verticalAlign: "-2px", marginRight: 5 }} />{pref.style_key}</strong>
                    <div className="button-row">
                      <span className="badge">{`累计蒸馏 ${pref.distilled_count} 篇 · 批次 ${pref.last_batch_id || "—"}`}</span>
                      {skillsForStyleKey(String(pref.style_key || "")).map((target) => (
                        <button
                          key={target.skill}
                          type="button"
                          className="text-button"
                          disabled={overlayBusySkill === target.skill}
                          onClick={() => void adoptToWriter(target.skill, String(pref.style_key || ""))}
                        >
                          <ArrowUpCircle size={13} />
                          采纳到{target.label}
                        </button>
                      ))}
                    </div>
                  </div>
                  {pref.stable_preferences?.length > 0 && (
                    <div><strong>稳定偏好：</strong>{pref.stable_preferences.join("；")}</div>
                  )}
                  {pref.kept_expressions?.length > 0 && (
                    <div><strong>常保留表达：</strong>{pref.kept_expressions.join("；")}</div>
                  )}
                  {pref.removed_or_softened?.length > 0 && (
                    <div><strong>常删改弱化：</strong>{pref.removed_or_softened.join("；")}</div>
                  )}
                  {pref.forbidden_or_caution?.length > 0 && (
                    <div className="muted"><strong>禁用 / 慎用：</strong>{pref.forbidden_or_caution.join("；")}</div>
                  )}
                </div>
              ))}
            </div>
          )}

          {writerOverlays.length > 0 && (
            <div style={{ display: "grid", gap: 10, marginTop: 4 }}>
              <div>
                <h4 style={{ margin: "0 0 2px", fontSize: 13 }}>我的默认写手个人进化（仅当前账号生效 · 全链路自动注入）</h4>
                <small className="muted">
                  涵盖素材调用写手、客户线索写稿、适配改写及「一键生成 4 渠道衍生稿」，绝不修改团队公共写手底稿；支持一键回滚。
                </small>
              </div>
              <div style={{ display: "grid", gap: 8 }}>
                {writerOverlays.map((ov) => {
                  const busy = overlayBusySkill === ov.skill;
                  const ruleTotal =
                    (ov.stable_preferences?.length || 0) +
                    (ov.kept_expressions?.length || 0) +
                    (ov.removed_or_softened?.length || 0) +
                    (ov.forbidden_or_caution?.length || 0);
                  const hasDistilledForDefault = (ov.available_style_keys || []).includes(ov.default_style_key);
                  return (
                    <div
                      key={ov.skill}
                      data-testid={`writer-overlay-${ov.skill}`}
                      style={{
                        padding: "10px 12px",
                        borderRadius: 10,
                        border: ov.version > 0 ? "1px solid #bfdbfe" : "1px solid var(--border, #e2e8f0)",
                        background: ov.version > 0 ? "#f8fbff" : "#fff",
                        display: "grid",
                        gap: 8,
                        fontSize: 12,
                      }}
                    >
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8 }}>
                        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                          <strong style={{ fontSize: 13 }}>{ov.writer_name}</strong>
                          <span className={`badge ${ov.version > 0 ? "good" : ""}`}>
                            {ov.version > 0 ? `个人进化 v${ov.version}` : "待首次进化"}
                          </span>
                          {ruleTotal > 0 && <span className="muted">已采纳 {ruleTotal} 条偏好规则</span>}
                        </div>
                        <div className="button-row">
                          {hasDistilledForDefault && (
                            <button
                              type="button"
                              className="text-button"
                              disabled={busy}
                              onClick={() => void adoptToWriter(ov.skill, ov.default_style_key)}
                            >
                              <ArrowUpCircle size={13} />
                              采纳「{ov.default_style_key}」
                            </button>
                          )}
                          {ov.can_rollback && (
                            <button
                              type="button"
                              className="text-button"
                              disabled={busy}
                              onClick={() => void rollbackWriter(ov.skill)}
                            >
                              <RotateCcw size={13} />
                              回滚上一版
                            </button>
                          )}
                        </div>
                      </div>
                      <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                        <label htmlFor={`writer-pack-${ov.skill}`} className="muted" style={{ whiteSpace: "nowrap" }}>
                          默认绑定风格包（含 16 维专属风格）：
                        </label>
                        <select
                          id={`writer-pack-${ov.skill}`}
                          aria-label={`${ov.writer_name}默认绑定风格包`}
                          disabled={busy}
                          value={ov.default_style_pack || ""}
                          onChange={(e) => void bindWriterDefaultPack(ov.skill, e.target.value)}
                          style={{ maxWidth: 280, padding: "4px 8px", fontSize: 12 }}
                        >
                          <option value="">不绑定（按系统默认 + 自动 38 主题晶体）</option>
                          {availPacks.map((pk) => (
                            <option key={pk.id} value={pk.name}>
                              {pk.is_custom ? `★ 专属 · ${pk.name}` : pk.name}
                            </option>
                          ))}
                        </select>
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          {batches.length > 0 && (
            <details>
              <summary style={{ cursor: "pointer", fontSize: 12, fontWeight: 600 }}>
                历史蒸馏批次记录（共 {batches.length} 批，已蒸馏定稿永不重复参与）
              </summary>
              <ul style={{ margin: "8px 0 0", paddingLeft: 18, fontSize: 12 }}>
                {batches.map((b) => (
                  <li key={b.id}>
                    <code>{b.batch_code}</code> · {b.style_key} · 蒸馏 {b.draft_count} 篇
                  </li>
                ))}
              </ul>
            </details>
          )}
        </div>
      )}

      {tab === "corpus" && (
        <div style={{ display: "grid", gap: 14 }}>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
            <span className="badge good">
              38 主题索引已就绪 · 覆盖 {summary.total_articles || 12170} 篇保险/理财语料
            </span>
            <span className={`badge ${corpusData?.system_corpus_ready ? "good" : ""}`}>
              {corpusData?.system_corpus_ready ? "系统只读语料包在线可用" : "支持上传个人授权语料补蒸馏"}
            </span>
            <span className="badge">已沉淀个人脱敏晶体 {corpusData?.user_crystal_total ?? 0} 条</span>
          </div>

          {summary.by_style_pack && (
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              {Object.entries(summary.by_style_pack as Record<string, Row>).map(([pack, info]) => (
                <span key={pack} className="badge" title={`分类率 ${info.rate_pct}%`}>
                  {pack}：{info.total} 篇（{info.rate_pct}%）
                </span>
              ))}
            </div>
          )}

          <div className="form-grid" style={{ alignItems: "end" }}>
            <Field label="目标风格包">
              <select aria-label="补蒸馏风格包" value={crystalPack} onChange={(e) => setCrystalPack(e.target.value)}>
                {STYLE_PACK_OPTIONS.map((p) => (
                  <option key={p} value={p}>{p}</option>
                ))}
              </select>
            </Field>
            <Field label="按主题按需补蒸馏写法晶体（仅抽脱敏骨架，不抄原文）">
              <input
                aria-label="补蒸馏主题关键词"
                value={crystalTopic}
                placeholder="例如：高端医疗险、养老年金、甲状腺结节、家庭保单梳理"
                onChange={(e) => setCrystalTopic(e.target.value)}
              />
            </Field>
          </div>
          <div className="button-row">
            <button
              type="button"
              className="primary"
              disabled={!crystalTopic.trim() || crystalBusy}
              onClick={() => void runDistillCrystal()}
            >
              {crystalBusy ? <Loader2 size={14} className="spin" /> : <BookOpen size={14} />}
              {crystalBusy ? "正在脱敏补蒸馏…" : "按主题补蒸馏写法晶体"}
            </button>
            <button
              type="button"
              disabled={uploadingCorpus}
              onClick={() => corpusFileRef.current?.click()}
            >
              <Upload size={14} />
              {uploadingCorpus ? "导入中…" : "导入授权只读语料（.md/.txt/.zip）"}
            </button>
            <input
              ref={corpusFileRef}
              hidden
              multiple
              type="file"
              accept=".md,.txt,.zip"
              onChange={(e) => void handleCorpusUpload(e.target.files)}
            />
          </div>

          {userCrystals.length > 0 ? (
            <div style={{ display: "grid", gap: 10 }}>
              <h4 style={{ margin: "4px 0 0", fontSize: 13 }}>已补蒸馏的脱敏写法晶体（写文时自动检索注入）</h4>
              {userCrystals.map((cr) => (
                <div
                  key={cr.id}
                  style={{
                    padding: "10px 12px",
                    borderRadius: 10,
                    border: "1px solid var(--border, #e2e8f0)",
                    background: "var(--surface-soft, #f8fafc)",
                    display: "grid",
                    gap: 6,
                    fontSize: 12,
                  }}
                >
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                    <strong>{cr.style_pack} · {cr.title}</strong>
                    <button type="button" className="icon-mini-btn danger" aria-label={`删除晶体 ${cr.title}`} onClick={() => void deleteCrystal(cr.id)}>
                      <Trash2 size={13} />
                    </button>
                  </div>
                  <div className="muted">结构骨架：{cr.structure_type}</div>
                  {cr.templates?.length > 0 && (
                    <ul style={{ margin: 0, paddingLeft: 16 }}>
                      {cr.templates.map((t: string, idx: number) => <li key={idx}>{t}</li>)}
                    </ul>
                  )}
                </div>
              ))}
            </div>
          ) : (
            <p className="muted" style={{ margin: 0, fontSize: 12 }}>
              7 套风格包均已内置基础写法晶体；当某个细分险种或主题需要补充结构骨架时，可在此输入主题按需补蒸馏。
            </p>
          )}
        </div>
      )}

      {tab === "dna" && (
        <div style={{ display: "grid", gap: 14 }}>
          <div className="form-grid">
            <Field label="专属风格包名称（选填，解析后可修改）">
              <input
                aria-label="专属风格包名称"
                value={dnaName}
                maxLength={40}
                placeholder="例如：高客单医疗顾问型"
                onChange={(e) => setDnaName(e.target.value)}
              />
            </Field>
            <Field label="适用业务领域">
              <input
                aria-label="适用业务领域"
                value={dnaDomain}
                maxLength={60}
                onChange={(e) => setDnaDomain(e.target.value)}
              />
            </Field>
          </div>
          <Field label="粘贴 1–5 篇代表样稿（多篇之间用 --- 分隔）">
            <textarea
              aria-label="文风 DNA 样稿正文"
              rows={5}
              value={dnaSamples}
              placeholder="粘贴老板过往写得最顺手的文章或口播逐字稿，系统将从 16 个维度解析句长节奏、权力姿态与情感浓度，并绘制 6 维雷达图…"
              onChange={(e) => setDnaSamples(e.target.value)}
            />
          </Field>
          <div className="button-row">
            <button type="button" className="primary" disabled={dnaBusy || !dnaSamples.trim()} onClick={() => void runStyleDna()}>
              {dnaBusy ? <Loader2 size={14} className="spin" /> : <Activity size={14} />}
              {dnaBusy ? "正在解析 16 维文风 DNA…" : "解析 16 维文风 DNA 与 6 维雷达图"}
            </button>
          </div>

          {dnaReport && (
            <div
              style={{
                display: "grid",
                gridTemplateColumns: "minmax(240px, 280px) minmax(0, 1fr)",
                gap: 16,
                padding: 14,
                borderRadius: 12,
                border: "1px solid var(--border, #e2e8f0)",
                background: "#fff",
                alignItems: "center",
              }}
            >
              <div>
                <StyleDnaRadarChart scores={dnaReport.radar_scores || {}} />
                <div className="muted" style={{ textAlign: "center", fontSize: 12 }}>
                  平均句长 {dnaReport.sentence_stats?.avg_sentence_len} 字 · 短句 {dnaReport.sentence_stats?.short_pct}% / 中句 {dnaReport.sentence_stats?.medium_pct}% / 长句 {dnaReport.sentence_stats?.long_pct}%
                </div>
              </div>
              <div style={{ display: "grid", gap: 8, fontSize: 13 }}>
                <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                  {(dnaReport.keywords || []).map((kw: string, i: number) => (
                    <span key={i} className="badge good">{kw}</span>
                  ))}
                </div>
                <p style={{ margin: 0 }}><strong>核心画像：</strong>{dnaReport.summary}</p>
                <ul style={{ margin: 0, paddingLeft: 18, fontSize: 12 }}>
                  {(dnaReport.dimensions || []).map((d: Row, i: number) => (
                    <li key={i}><strong>{d.group}：</strong>{d.detail}</li>
                  ))}
                </ul>
                <div className="button-row" style={{ marginTop: 4 }}>
                  <button type="button" className="primary" disabled={savingPack} onClick={() => void saveCustomPack()}>
                    <Plus size={14} />
                    {savingPack ? "保存中…" : "保存为我的专属风格包"}
                  </button>
                </div>
              </div>
            </div>
          )}

          {customPacks.length > 0 && (
            <div style={{ display: "grid", gap: 8 }}>
              <h4 style={{ margin: "4px 0 0", fontSize: 13 }}>已保存的个人专属风格包（写手与适配改写中直接可选）</h4>
              {customPacks.map((cp) => (
                <div
                  key={cp.record_id || cp.id}
                  style={{
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: "center",
                    gap: 10,
                    padding: "10px 12px",
                    borderRadius: 10,
                    border: "1px solid var(--border, #e2e8f0)",
                    background: "var(--surface-soft, #f8fafc)",
                    fontSize: 13,
                  }}
                >
                  <div>
                    <strong>{cp.name}</strong> <Badge value="active" />
                    <div className="muted" style={{ fontSize: 12, marginTop: 2 }}>{cp.tagline || cp.fit}</div>
                  </div>
                  <button
                    type="button"
                    className="icon-mini-btn danger"
                    aria-label={`删除个人风格包 ${cp.name}`}
                    onClick={() => void deleteCustomPack(cp.record_id || cp.id)}
                  >
                    <Trash2 size={13} />
                  </button>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </Card>
  );
}
