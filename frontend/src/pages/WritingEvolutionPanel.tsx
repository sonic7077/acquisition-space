import { useEffect, useState } from "react";
import {
  ArrowUpCircle,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Loader2,
  Pencil,
  Plus,
  RotateCcw,
  Save,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";
import { api, post, type Row } from "../api";
import { Card, Empty, Notice, getError } from "../components/ui";
import type { Ctx } from "../context";

type RuleFieldKey =
  | "writing_norms"
  | "structure_rules"
  | "stable_preferences"
  | "kept_expressions"
  | "removed_or_softened"
  | "forbidden_or_caution";

type WriterRuleDraft = Record<RuleFieldKey, string[]>;

const WRITER_RULE_GROUPS: Array<{
  field: RuleFieldKey;
  label: string;
  tone: string;
  placeholder: string;
}> = [
  { field: "writing_norms", label: "写手表达规范", tone: "#1d4ed8", placeholder: "输入一条写手表达规范…" },
  { field: "structure_rules", label: "结构编排规范", tone: "#0f766e", placeholder: "输入一条开头/中段/结尾结构规范…" },
  { field: "stable_preferences", label: "稳定表达偏好", tone: "#2563eb", placeholder: "输入一条稳定表达偏好…" },
  { field: "kept_expressions", label: "常保留表达", tone: "#15803d", placeholder: "输入一条常保留的表达或句式…" },
  { field: "removed_or_softened", label: "常删改 / 弱化", tone: "#b45309", placeholder: "输入一条需要删改或弱化的写法…" },
  { field: "forbidden_or_caution", label: "禁用 / 慎用红线", tone: "#b91c1c", placeholder: "输入一条禁用或慎用红线…" },
];

function extractRuleDraft(ov: Row): WriterRuleDraft {
  return {
    writing_norms: [...((ov.writing_norms as string[]) || [])],
    structure_rules: [...((ov.structure_rules as string[]) || [])],
    stable_preferences: [...((ov.stable_preferences as string[]) || [])],
    kept_expressions: [...((ov.kept_expressions as string[]) || [])],
    removed_or_softened: [...((ov.removed_or_softened as string[]) || [])],
    forbidden_or_caution: [...((ov.forbidden_or_caution as string[]) || [])],
  };
}

function countDraftNonEmpty(draft: WriterRuleDraft): number {
  return WRITER_RULE_GROUPS.reduce(
    (sum, g) => sum + (draft[g.field] || []).filter((x) => x.trim().length > 0).length,
    0,
  );
}

export default function WritingEvolutionPanel(c: Ctx) {
  const [prefData, setPrefData] = useState<Row | null>(null);
  const [prefBusy, setPrefBusy] = useState("");
  const [forceDistill, setForceDistill] = useState(false);

  const [writerOverlays, setWriterOverlays] = useState<Row[]>([]);
  const [expandedPrefIds, setExpandedPrefIds] = useState<Record<string, boolean>>({});
  const [expandedRuleSkills, setExpandedRuleSkills] = useState<Record<string, boolean>>({});
  const [editingRuleDrafts, setEditingRuleDrafts] = useState<Record<string, WriterRuleDraft>>({});
  const [focusRuleTarget, setFocusRuleTarget] = useState("");
  const [overlayBusySkill, setOverlayBusySkill] = useState("");
  const [evolveHubData, setEvolveHubData] = useState<Row | null>(null);
  const [schedEnabled, setSchedEnabled] = useState(true);
  const [schedHour, setSchedHour] = useState(3);
  const [evolveBusy, setEvolveBusy] = useState(false);
  const [schedSaving, setSchedSaving] = useState(false);
  const [panelError, setPanelError] = useState("");
  const [panelNotice, setPanelNotice] = useState("");

  function loadAll() {
    api<Row>("/writing/preferences/status", { cache: "no-store" })
      .then(setPrefData)
      .catch(() => {});
    api<{ items: Row[] }>("/writing/writer-overlays", { cache: "no-store" })
      .then((res) => {
        setWriterOverlays(res.items || []);
      })
      .catch(() => {});
    api<Row>("/writing/evolve-hub", { cache: "no-store" })
      .then((res) => {
        setEvolveHubData(res);
        if (res?.schedule) {
          setSchedEnabled(Boolean(res.schedule.enabled ?? true));
          setSchedHour(Number(res.schedule.daily_hour ?? 3));
        }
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
      const syncedNames = (res.evolve_sync?.target_writer_names || []).join("、");
      setPanelNotice(
        `已完成「${styleKey}」个人偏好蒸馏（消耗 ${res.batch?.draft_count ?? 0} 篇定稿），并已自动同步至「写手进化 Skill」`
        + (syncedNames ? `（对应写手：${syncedNames}，等待每日定时进化或立即执行）。` : "。"),
      );
      loadAll();
    } catch (err) {
      setPanelError(getError(err));
    } finally {
      setPrefBusy("");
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
      setEditingRuleDrafts((prev) => {
        if (!(skill in prev)) return prev;
        const next = { ...prev };
        delete next[skill];
        return next;
      });
      setPanelNotice(`已将「${res.writer_name}」的个人进化回滚至 v${res.version}。`);
      loadAll();
    } catch (err) {
      setPanelError(getError(err));
    } finally {
      setOverlayBusySkill("");
    }
  }

  function startEditWriterRules(ov: Row, focusKey = "") {
    const skill = String(ov.skill || "");
    setExpandedRuleSkills((prev) => ({ ...prev, [skill]: true }));
    setEditingRuleDrafts((prev) => ({
      ...prev,
      [skill]: prev[skill] || extractRuleDraft(ov),
    }));
    setFocusRuleTarget(focusKey);
  }

  function quickDeleteWriterRule(ov: Row, field: RuleFieldKey, idx: number) {
    const skill = String(ov.skill || "");
    setExpandedRuleSkills((prev) => ({ ...prev, [skill]: true }));
    setEditingRuleDrafts((prev) => {
      const base = prev[skill] || extractRuleDraft(ov);
      return {
        ...prev,
        [skill]: {
          ...base,
          [field]: (base[field] || []).filter((_, i) => i !== idx),
        },
      };
    });
    setFocusRuleTarget("");
  }

  function updateDraftRuleItem(skill: string, field: RuleFieldKey, idx: number, value: string) {
    setEditingRuleDrafts((prev) => {
      const cur = prev[skill];
      if (!cur) return prev;
      const nextList = [...(cur[field] || [])];
      nextList[idx] = value;
      return { ...prev, [skill]: { ...cur, [field]: nextList } };
    });
  }

  function removeDraftRuleItem(skill: string, field: RuleFieldKey, idx: number) {
    setEditingRuleDrafts((prev) => {
      const cur = prev[skill];
      if (!cur) return prev;
      return {
        ...prev,
        [skill]: { ...cur, [field]: (cur[field] || []).filter((_, i) => i !== idx) },
      };
    });
  }

  function addDraftRuleItem(skill: string, field: RuleFieldKey) {
    const nextIdx = editingRuleDrafts[skill]?.[field]?.length ?? 0;
    setEditingRuleDrafts((prev) => {
      const cur = prev[skill];
      if (!cur) return prev;
      return { ...prev, [skill]: { ...cur, [field]: [...(cur[field] || []), ""] } };
    });
    setFocusRuleTarget(`${skill}:${field}:${nextIdx}`);
  }

  function cancelEditWriterRules(skill: string) {
    setEditingRuleDrafts((prev) => {
      const next = { ...prev };
      delete next[skill];
      return next;
    });
    setFocusRuleTarget("");
  }

  async function saveWriterRules(ov: Row) {
    const skill = String(ov.skill || "");
    const draft = editingRuleDrafts[skill];
    if (!draft) return;
    setOverlayBusySkill(skill);
    setPanelError("");
    setPanelNotice("");
    const cleanedPayload: Record<RuleFieldKey, string[]> = {
      writing_norms: [],
      structure_rules: [],
      stable_preferences: [],
      kept_expressions: [],
      removed_or_softened: [],
      forbidden_or_caution: [],
    };
    for (const g of WRITER_RULE_GROUPS) {
      cleanedPayload[g.field] = (draft[g.field] || []).map((x) => x.trim()).filter(Boolean);
    }
    try {
      const res = await api<Row>(`/writing/writer-overlays/${skill}`, {
        method: "PUT",
        body: JSON.stringify(cleanedPayload),
      });
      const savedTotal = WRITER_RULE_GROUPS.reduce(
        (sum, g) => sum + ((res[g.field] as string[] | undefined)?.length || 0),
        0,
      );
      setWriterOverlays((prev) =>
        prev.map((item) => (item.skill === skill ? { ...item, ...res } : item)),
      );
      cancelEditWriterRules(skill);
      setPanelNotice(
        `已保存「${res.writer_name}」的规范条目（当前共 ${savedTotal} 条，个人进化 v${res.version}），写稿与一键衍生将自动生效；如需撤销可点击「回滚上一版」。`,
      );
      loadAll();
    } catch (err) {
      setPanelError(getError(err));
    } finally {
      setOverlayBusySkill("");
    }
  }

  async function saveEvolveSchedule() {
    if (schedSaving) return;
    setSchedSaving(true);
    setPanelError("");
    setPanelNotice("");
    try {
      const res = await api<Row>("/writing/evolve-hub/schedule", {
        method: "PUT",
        body: JSON.stringify({ enabled: schedEnabled, daily_hour: schedHour, daily_minute: 0 }),
      });
      setPanelNotice(
        res.enabled
          ? `已开启写手进化每日定时任务（每天 ${String(res.daily_hour).padStart(2, "0")}:00 自动吸收蒸馏结果并完善对应写手规范）。`
          : "已暂停写手进化每日定时任务（仍可随时点击「立即执行一次写手进化」手动触发）。",
      );
      loadAll();
    } catch (err) {
      setPanelError(getError(err));
    } finally {
      setSchedSaving(false);
    }
  }

  async function runEvolveNow() {
    if (evolveBusy) return;
    setEvolveBusy(true);
    setPanelError("");
    setPanelNotice("");
    try {
      const res = await post("/writing/evolve-hub/run", { force: true });
      setPanelNotice(res.summary || "已完成写手进化执行。");
      loadAll();
    } catch (err) {
      setPanelError(getError(err));
    } finally {
      setEvolveBusy(false);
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

  return (
    <Card
      title="写手进化中心"
      subtitle="审稿定稿满 5 篇自动提醒蒸馏个人偏好，自动同步至写手进化中枢并每日定时完善各默认写手规范"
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
      {panelError && <p className="error-text" role="alert">{panelError}</p>}
      {panelNotice && <Notice>{panelNotice}</Notice>}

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

        {savedPrefs.length > 0 && (() => {
          const allPrefsExpanded = savedPrefs.every((p) => Boolean(expandedPrefIds[p.id]));
          return (
            <div style={{ display: "grid", gap: 10 }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                <h4 style={{ margin: "4px 0 0", fontSize: 13 }}>当前生效的个人偏好（写文时自动注入）</h4>
                <button
                  type="button"
                  className="text-button"
                  onClick={() => {
                    const next: Record<string, boolean> = {};
                    for (const p of savedPrefs) next[p.id] = !allPrefsExpanded;
                    setExpandedPrefIds(next);
                  }}
                  style={{ minHeight: 0, padding: "2px 6px", fontSize: 12 }}
                >
                  {allPrefsExpanded ? <ChevronUp size={13} /> : <ChevronDown size={13} />}
                  {allPrefsExpanded ? "全部收起" : "全部展开"}
                </button>
              </div>
              {savedPrefs.map((pref) => {
                const isOpen = Boolean(expandedPrefIds[pref.id]);
                const prefRuleCount =
                  (pref.stable_preferences?.length || 0) +
                  (pref.kept_expressions?.length || 0) +
                  (pref.removed_or_softened?.length || 0) +
                  (pref.forbidden_or_caution?.length || 0);
                return (
                  <div
                    key={pref.id}
                    data-testid={`saved-pref-card-${pref.id}`}
                    style={{
                      padding: "10px 14px",
                      borderRadius: 10,
                      border: "1px solid var(--border, #e2e8f0)",
                      background: "#fff",
                      display: "grid",
                      gap: isOpen ? 8 : 0,
                      fontSize: 13,
                    }}
                  >
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8 }}>
                      <button
                        type="button"
                        className="text-button"
                        aria-expanded={isOpen}
                        data-testid={`saved-pref-toggle-${pref.id}`}
                        onClick={() =>
                          setExpandedPrefIds((prev) => ({ ...prev, [pref.id]: !prev[pref.id] }))
                        }
                        style={{
                          minHeight: 0,
                          padding: "2px 6px",
                          marginLeft: -6,
                          color: "#0f172a",
                          fontWeight: 600,
                          gap: 6,
                        }}
                      >
                        <CheckCircle2 size={14} style={{ color: "#15803d" }} />
                        <span>{pref.style_key}</span>
                        <span
                          style={{
                            display: "inline-flex",
                            alignItems: "center",
                            gap: 2,
                            padding: "1px 7px",
                            borderRadius: 999,
                            background: isOpen ? "#dbeafe" : "#f1f5f9",
                            color: isOpen ? "#1d4ed8" : "#475569",
                            fontSize: 11.5,
                            fontWeight: 500,
                          }}
                        >
                          {isOpen ? "收起文案" : `展开文案${prefRuleCount > 0 ? `（${prefRuleCount} 条）` : ""}`}
                          {isOpen ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
                        </span>
                      </button>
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
                    {isOpen && (
                      <div
                        data-testid={`saved-pref-body-${pref.id}`}
                        style={{
                          display: "grid",
                          gap: 6,
                          paddingTop: 8,
                          borderTop: "1px dashed #e2e8f0",
                          lineHeight: 1.7,
                        }}
                      >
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
                    )}
                  </div>
                );
              })}
            </div>
          );
        })()}

        {evolveHubData && (
          <div
            data-testid="writer-evolve-hub-card"
            style={{
              padding: "12px 14px",
              borderRadius: 10,
              border: "1px solid #93c5fd",
              background: "linear-gradient(135deg, #eff6ff 0%, #f8fafc 100%)",
              display: "grid",
              gap: 10,
              fontSize: 13,
            }}
          >
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8 }}>
              <div>
                <strong style={{ fontSize: 13 }}>
                  写手进化 Skill 中枢（writer-self-evolve · 蒸馏自动同步 + 每日定时完善写手规范）
                </strong>
                <div className="muted" style={{ fontSize: 12, marginTop: 2 }}>
                  已同步蒸馏 <strong>{evolveHubData.hub?.total_synced_drafts ?? 0}</strong> 篇 · 待消化写手{" "}
                  <strong>{(evolveHubData.pending_writers || []).length}</strong> 个 · 累计进化{" "}
                  <strong>{evolveHubData.hub?.total_evolve_runs ?? 0}</strong> 次
                </div>
              </div>
              <div className="button-row">
                <button
                  type="button"
                  className="primary"
                  disabled={evolveBusy}
                  onClick={() => void runEvolveNow()}
                >
                  {evolveBusy ? <Loader2 size={13} className="spin" /> : <Sparkles size={13} />}
                  {evolveBusy ? "进化总结中…" : "立即执行一次写手进化"}
                </button>
              </div>
            </div>
            <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap", fontSize: 12 }}>
              <label className="check-row" style={{ margin: 0 }}>
                <input
                  type="checkbox"
                  checked={schedEnabled}
                  onChange={(e) => setSchedEnabled(e.target.checked)}
                />
                <span>每日定时自动完善各写手规范</span>
              </label>
              <label style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                <span className="muted">执行时间：每天</span>
                <select
                  aria-label="写手进化每日执行时间"
                  value={schedHour}
                  onChange={(e) => setSchedHour(Number(e.target.value))}
                  style={{ width: "auto", padding: "3px 6px", fontSize: 12 }}
                >
                  {Array.from({ length: 24 }, (_, h) => (
                    <option key={h} value={h}>{String(h).padStart(2, "0")}:00</option>
                  ))}
                </select>
              </label>
              <button
                type="button"
                disabled={schedSaving}
                onClick={() => void saveEvolveSchedule()}
              >
                {schedSaving ? "保存中…" : "保存定时设置"}
              </button>
              {evolveHubData.schedule?.last_summary && (
                <span className="muted">最近记录：{evolveHubData.schedule.last_summary}</span>
              )}
            </div>
            <div
              style={{
                display: "flex",
                flexWrap: "wrap",
                gap: 6,
                paddingTop: 6,
                borderTop: "1px dashed #bfdbfe",
                fontSize: 11,
                color: "#334155",
              }}
            >
              <span className="badge">① 爆款素材采集</span>
              <span>→</span>
              <span className="badge">② 初始化写手 + 老板说明书初改</span>
              <span>→</span>
              <span className="badge">③ 客户需求挖掘联动高亮</span>
              <span>→</span>
              <span className="badge good">④ 公众号/贴图/朋友圈风格skill</span>
              <span>→</span>
              <span className="badge">⑤ 审稿定稿→蒸馏同步写手进化</span>
              <span>→</span>
              <span className="badge">⑥ 每日定时完善各写手规范</span>
            </div>
          </div>
        )}

        {writerOverlays.length > 0 && (
          <div style={{ display: "grid", gap: 10, marginTop: 4 }}>
            <div>
              <h4 style={{ margin: "0 0 2px", fontSize: 13 }}>我的默认写手个人进化（仅当前账号生效 · 全链路自动注入）</h4>
              <small className="muted">
                按当前账号独立沉淀各写手规范与偏好，写稿与一键衍生时自动注入；点击「已沉淀规范与偏好」可展开查看、编辑或删减条目。
              </small>
            </div>
            <div style={{ display: "grid", gap: 8 }}>
              {writerOverlays.map((ov) => {
                const skill = String(ov.skill || "");
                const busy = overlayBusySkill === skill;
                const ruleTotal = WRITER_RULE_GROUPS.reduce(
                  (sum, g) => sum + ((ov[g.field] as string[] | undefined)?.length || 0),
                  0,
                );
                const draft = editingRuleDrafts[skill];
                const isEditing = Boolean(draft);
                const draftCount = draft ? countDraftNonEmpty(draft) : ruleTotal;
                const isRulesOpen = Boolean(expandedRuleSkills[skill]) || isEditing;
                const hasDistilledForDefault = (ov.available_style_keys || []).includes(ov.default_style_key);
                const viewGroups = WRITER_RULE_GROUPS.map((g) => ({
                  ...g,
                  items: ((ov[g.field] as string[] | undefined) || []),
                })).filter((g) => g.items.length > 0);
                const editVisibleGroups = draft
                  ? WRITER_RULE_GROUPS.map((g) => ({ ...g, items: draft[g.field] || [] })).filter((g) => g.items.length > 0)
                  : [];
                const editEmptyGroups = draft
                  ? WRITER_RULE_GROUPS.filter((g) => (draft[g.field] || []).length === 0)
                  : [];
                const canOpenDrawer = ruleTotal > 0 || Number(ov.version || 0) > 0 || isEditing;
                const diffDelta = draftCount - ruleTotal;
                return (
                  <div
                    key={skill}
                    data-testid={`writer-overlay-${skill}`}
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
                        {canOpenDrawer && (
                          <button
                            type="button"
                            className="text-button"
                            aria-expanded={isRulesOpen}
                            data-testid={`writer-rules-toggle-${skill}`}
                            onClick={() => {
                              if (isEditing) return;
                              setExpandedRuleSkills((prev) => ({ ...prev, [skill]: !prev[skill] }));
                            }}
                            style={{
                              minHeight: 0,
                              padding: "2px 8px",
                              borderRadius: 999,
                              background: isRulesOpen ? "#dbeafe" : "#eff6ff",
                              color: "#1d4ed8",
                              fontSize: 12,
                              fontWeight: 500,
                              gap: 4,
                            }}
                          >
                            <span>已沉淀 {ruleTotal} 条规范与偏好</span>
                            {isRulesOpen ? <ChevronUp size={13} /> : <ChevronDown size={13} />}
                          </button>
                        )}
                      </div>
                      <div className="button-row">
                        {ov.default_style_pack && (
                          <button
                            type="button"
                            className="text-button"
                            disabled={busy}
                            onClick={() => void bindWriterDefaultPack(skill, "")}
                          >
                            解绑历史风格「{ov.default_style_pack}」
                          </button>
                        )}
                        {hasDistilledForDefault && (
                          <button
                            type="button"
                            className="text-button"
                            disabled={busy}
                            onClick={() => void adoptToWriter(skill, ov.default_style_key)}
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
                            onClick={() => void rollbackWriter(skill)}
                          >
                            <RotateCcw size={13} />
                            回滚上一版
                          </button>
                        )}
                      </div>
                    </div>
                    {isRulesOpen && canOpenDrawer && (
                      <div
                        data-testid={`writer-rules-drawer-${skill}`}
                        style={{
                          padding: "10px 12px",
                          borderRadius: 8,
                          background: "#ffffff",
                          border: isEditing ? "1px solid #60a5fa" : "1px solid #dbeafe",
                          display: "grid",
                          gap: 10,
                          fontSize: 12,
                          lineHeight: 1.65,
                        }}
                      >
                        <div
                          style={{
                            display: "flex",
                            justifyContent: "space-between",
                            alignItems: "center",
                            flexWrap: "wrap",
                            gap: 8,
                            borderBottom: "1px dashed #e2e8f0",
                            paddingBottom: 8,
                          }}
                        >
                          <div className="muted" style={{ fontSize: 11.5, display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                            {isEditing ? (
                              <>
                                <span
                                  style={{
                                    padding: "1px 7px",
                                    borderRadius: 999,
                                    background: "#fef3c7",
                                    color: "#92400e",
                                    fontWeight: 600,
                                  }}
                                >
                                  编辑中 · 共 {draftCount} 条
                                  {diffDelta < 0 ? `（删减 ${Math.abs(diffDelta)} 条）` : diffDelta > 0 ? `（新增 ${diffDelta} 条）` : ""}
                                </span>
                                <span>可直接修改文字、删除多余条目或新增规则，完成后点击「保存修改」</span>
                              </>
                            ) : (
                              <>
                                {ov.adopted_style_keys?.length > 0 && (
                                  <span>已采纳来源：{ov.adopted_style_keys.join("、")}</span>
                                )}
                                {ov.adopted_style_keys?.length > 0 && ov.evolve_summary ? " · " : ""}
                                {ov.evolve_summary && <span>{ov.evolve_summary}</span>}
                                {!ov.adopted_style_keys?.length && !ov.evolve_summary && (
                                  <span>支持按条编辑、删减或补充规范，保存后立即对当前账号生效</span>
                                )}
                              </>
                            )}
                          </div>
                          <div className="button-row" style={{ flexShrink: 0 }}>
                            {!isEditing ? (
                              <button
                                type="button"
                                className="text-button"
                                data-testid={`writer-rules-edit-${skill}`}
                                disabled={busy}
                                onClick={() => startEditWriterRules(ov)}
                                style={{
                                  minHeight: 0,
                                  padding: "3px 10px",
                                  borderRadius: 6,
                                  background: "#eff6ff",
                                  color: "#1d4ed8",
                                  fontSize: 12,
                                  fontWeight: 500,
                                  gap: 4,
                                }}
                              >
                                <Pencil size={12} />
                                编辑 / 删减规范
                              </button>
                            ) : (
                              <>
                                <button
                                  type="button"
                                  data-testid={`writer-rules-cancel-${skill}`}
                                  disabled={busy}
                                  onClick={() => cancelEditWriterRules(skill)}
                                  style={{ minHeight: 0, padding: "4px 10px", fontSize: 12, gap: 4 }}
                                >
                                  <X size={12} />
                                  取消
                                </button>
                                <button
                                  type="button"
                                  className="primary"
                                  data-testid={`writer-rules-save-${skill}`}
                                  disabled={busy}
                                  onClick={() => void saveWriterRules(ov)}
                                  style={{ minHeight: 0, padding: "4px 12px", fontSize: 12, gap: 4 }}
                                >
                                  {busy ? <Loader2 size={12} className="spin" /> : <Save size={12} />}
                                  {busy ? "保存中…" : "保存修改"}
                                </button>
                              </>
                            )}
                          </div>
                        </div>

                        {!isEditing ? (
                          viewGroups.length > 0 ? (
                            viewGroups.map((group) => (
                              <div key={group.field} style={{ display: "grid", gap: 4 }}>
                                <div style={{ fontWeight: 600, color: group.tone, fontSize: 12 }}>
                                  {group.label}（{group.items.length} 条）
                                </div>
                                <div style={{ display: "grid", gap: 4 }}>
                                  {group.items.map((item, idx) => (
                                    <div
                                      key={`${group.field}-${idx}`}
                                      data-testid={`writer-rule-item-${skill}-${group.field}-${idx}`}
                                      style={{
                                        display: "flex",
                                        alignItems: "flex-start",
                                        justifyContent: "space-between",
                                        gap: 10,
                                        padding: "4px 8px",
                                        borderRadius: 6,
                                        background: "#f8fafc",
                                        color: "#334155",
                                      }}
                                    >
                                      <div style={{ display: "flex", alignItems: "flex-start", gap: 6, flex: 1, minWidth: 0 }}>
                                        <span style={{ color: group.tone, fontWeight: 700, lineHeight: 1.65 }}>•</span>
                                        <span style={{ flex: 1, wordBreak: "break-word" }}>{item}</span>
                                      </div>
                                      <div style={{ display: "inline-flex", alignItems: "center", gap: 4, flexShrink: 0 }}>
                                        <button
                                          type="button"
                                          className="text-button"
                                          title="编辑此条规范"
                                          data-testid={`writer-rule-quick-edit-${skill}-${group.field}-${idx}`}
                                          disabled={busy}
                                          onClick={() => startEditWriterRules(ov, `${skill}:${group.field}:${idx}`)}
                                          style={{ minHeight: 0, padding: "1px 6px", fontSize: 11.5, color: "#2563eb", gap: 3 }}
                                        >
                                          <Pencil size={11} />
                                          编辑
                                        </button>
                                        <button
                                          type="button"
                                          className="text-button"
                                          title="删除此条规范"
                                          data-testid={`writer-rule-quick-del-${skill}-${group.field}-${idx}`}
                                          disabled={busy}
                                          onClick={() => quickDeleteWriterRule(ov, group.field, idx)}
                                          style={{ minHeight: 0, padding: "1px 6px", fontSize: 11.5, color: "#dc2626", gap: 3 }}
                                        >
                                          <Trash2 size={11} />
                                          删除
                                        </button>
                                      </div>
                                    </div>
                                  ))}
                                </div>
                              </div>
                            ))
                          ) : (
                            <div className="muted" style={{ fontSize: 12, padding: "4px 0" }}>
                              当前暂无规范条目，可点击右上角「编辑 / 删减规范」手动补充，或点击「采纳」重新导入蒸馏偏好。
                            </div>
                          )
                        ) : (
                          <div style={{ display: "grid", gap: 12 }}>
                            {editVisibleGroups.length === 0 && (
                              <div className="muted" style={{ fontSize: 12, padding: "4px 0" }}>
                                已清空全部条目（点击下方分组按钮可新增，或直接点「保存修改」清空当前规范）。
                              </div>
                            )}
                            {editVisibleGroups.map((group) => (
                              <div key={group.field} style={{ display: "grid", gap: 6 }}>
                                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                                  <span style={{ fontWeight: 600, color: group.tone, fontSize: 12 }}>
                                    {group.label}（{group.items.length} 条）
                                  </span>
                                  <button
                                    type="button"
                                    className="text-button"
                                    data-testid={`writer-rule-add-${skill}-${group.field}`}
                                    disabled={busy || group.items.length >= 20}
                                    onClick={() => addDraftRuleItem(skill, group.field)}
                                    style={{ minHeight: 0, padding: "1px 6px", fontSize: 11.5, color: group.tone, gap: 3 }}
                                  >
                                    <Plus size={12} />
                                    新增一条
                                  </button>
                                </div>
                                <div style={{ display: "grid", gap: 6 }}>
                                  {group.items.map((item, idx) => {
                                    const rowKey = `${skill}:${group.field}:${idx}`;
                                    return (
                                      <div
                                        key={`${group.field}-edit-${idx}`}
                                        style={{ display: "flex", alignItems: "flex-start", gap: 6 }}
                                      >
                                        <textarea
                                          rows={2}
                                          value={item}
                                          autoFocus={focusRuleTarget === rowKey}
                                          placeholder={group.placeholder}
                                          data-testid={`writer-rule-input-${skill}-${group.field}-${idx}`}
                                          onChange={(e) => updateDraftRuleItem(skill, group.field, idx, e.target.value)}
                                          style={{
                                            flex: 1,
                                            minWidth: 0,
                                            resize: "vertical",
                                            padding: "6px 8px",
                                            fontSize: 12,
                                            lineHeight: 1.55,
                                            borderRadius: 6,
                                            border: "1px solid #cbd5e1",
                                            background: "#fff",
                                            color: "#0f172a",
                                          }}
                                        />
                                        <button
                                          type="button"
                                          className="text-button"
                                          title="删除此条"
                                          data-testid={`writer-rule-del-${skill}-${group.field}-${idx}`}
                                          disabled={busy}
                                          onClick={() => removeDraftRuleItem(skill, group.field, idx)}
                                          style={{
                                            minHeight: 0,
                                            padding: "5px 8px",
                                            borderRadius: 6,
                                            background: "#fef2f2",
                                            color: "#dc2626",
                                            fontSize: 12,
                                            gap: 3,
                                            flexShrink: 0,
                                          }}
                                        >
                                          <Trash2 size={12} />
                                          删除
                                        </button>
                                      </div>
                                    );
                                  })}
                                </div>
                              </div>
                            ))}

                            {editEmptyGroups.length > 0 && (
                              <div
                                style={{
                                  display: "flex",
                                  alignItems: "center",
                                  flexWrap: "wrap",
                                  gap: 6,
                                  paddingTop: 6,
                                  borderTop: "1px dashed #e2e8f0",
                                }}
                              >
                                <span className="muted" style={{ fontSize: 11.5 }}>新增到其他分组：</span>
                                {editEmptyGroups.map((g) => (
                                  <button
                                    key={g.field}
                                    type="button"
                                    className="text-button"
                                    data-testid={`writer-rule-add-group-${skill}-${g.field}`}
                                    disabled={busy}
                                    onClick={() => addDraftRuleItem(skill, g.field)}
                                    style={{
                                      minHeight: 0,
                                      padding: "2px 8px",
                                      borderRadius: 999,
                                      background: "#f1f5f9",
                                      color: g.tone,
                                      fontSize: 11.5,
                                      gap: 3,
                                    }}
                                  >
                                    <Plus size={11} />
                                    {g.label}
                                  </button>
                                ))}
                              </div>
                            )}

                            <div
                              style={{
                                display: "flex",
                                justifyContent: "space-between",
                                alignItems: "center",
                                flexWrap: "wrap",
                                gap: 8,
                                paddingTop: 8,
                                borderTop: "1px solid #e2e8f0",
                              }}
                            >
                              <small className="muted">
                                保存后会生成新的个人进化版本，随时可通过「回滚上一版」恢复。
                              </small>
                              <div className="button-row">
                                <button
                                  type="button"
                                  disabled={busy}
                                  onClick={() => cancelEditWriterRules(skill)}
                                  style={{ minHeight: 0, padding: "4px 10px", fontSize: 12, gap: 4 }}
                                >
                                  <X size={12} />
                                  取消
                                </button>
                                <button
                                  type="button"
                                  className="primary"
                                  disabled={busy}
                                  onClick={() => void saveWriterRules(ov)}
                                  style={{ minHeight: 0, padding: "4px 12px", fontSize: 12, gap: 4 }}
                                >
                                  {busy ? <Loader2 size={12} className="spin" /> : <Save size={12} />}
                                  {busy ? "保存中…" : "保存修改"}
                                </button>
                              </div>
                            </div>
                          </div>
                        )}
                      </div>
                    )}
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
    </Card>
  );
}
