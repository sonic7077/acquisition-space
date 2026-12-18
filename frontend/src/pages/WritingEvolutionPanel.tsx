import { useEffect, useState } from "react";
import {
  ArrowUpCircle,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Loader2,
  RotateCcw,
  Sparkles,
} from "lucide-react";
import { api, post, type Row } from "../api";
import { Card, Empty, Notice, getError } from "../components/ui";
import type { Ctx } from "../context";

export default function WritingEvolutionPanel(c: Ctx) {
  const [prefData, setPrefData] = useState<Row | null>(null);
  const [prefBusy, setPrefBusy] = useState("");
  const [forceDistill, setForceDistill] = useState(false);

  const [writerOverlays, setWriterOverlays] = useState<Row[]>([]);
  const [expandedPrefIds, setExpandedPrefIds] = useState<Record<string, boolean>>({});
  const [expandedRuleSkills, setExpandedRuleSkills] = useState<Record<string, boolean>>({});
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
      setPanelNotice(`已将「${res.writer_name}」的个人进化回滚至 v${res.version}。`);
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
                按当前账号独立沉淀各写手规范与偏好，写稿与一键衍生时自动注入；点击「已沉淀规范与偏好」可展开查看明细。
              </small>
            </div>
            <div style={{ display: "grid", gap: 8 }}>
              {writerOverlays.map((ov) => {
                const busy = overlayBusySkill === ov.skill;
                const writingNorms: string[] = ov.writing_norms || [];
                const structureRules: string[] = ov.structure_rules || [];
                const stablePrefs: string[] = ov.stable_preferences || [];
                const keptExprs: string[] = ov.kept_expressions || [];
                const removedSoft: string[] = ov.removed_or_softened || [];
                const forbiddenRules: string[] = ov.forbidden_or_caution || [];
                const ruleTotal =
                  writingNorms.length +
                  structureRules.length +
                  stablePrefs.length +
                  keptExprs.length +
                  removedSoft.length +
                  forbiddenRules.length;
                const isRulesOpen = Boolean(expandedRuleSkills[ov.skill]);
                const hasDistilledForDefault = (ov.available_style_keys || []).includes(ov.default_style_key);
                const ruleGroups: Array<{ key: string; label: string; tone: string; items: string[] }> = [
                  { key: "norms", label: "写手表达规范", tone: "#1d4ed8", items: writingNorms },
                  { key: "struct", label: "结构编排规范", tone: "#0f766e", items: structureRules },
                  { key: "stable", label: "稳定表达偏好", tone: "#2563eb", items: stablePrefs },
                  { key: "kept", label: "常保留表达", tone: "#15803d", items: keptExprs },
                  { key: "removed", label: "常删改 / 弱化", tone: "#b45309", items: removedSoft },
                  { key: "forbidden", label: "禁用 / 慎用红线", tone: "#b91c1c", items: forbiddenRules },
                ].filter((g) => g.items.length > 0);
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
                        {ruleTotal > 0 && (
                          <button
                            type="button"
                            className="text-button"
                            aria-expanded={isRulesOpen}
                            data-testid={`writer-rules-toggle-${ov.skill}`}
                            onClick={() =>
                              setExpandedRuleSkills((prev) => ({ ...prev, [ov.skill]: !prev[ov.skill] }))
                            }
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
                            onClick={() => void bindWriterDefaultPack(ov.skill, "")}
                          >
                            解绑历史风格「{ov.default_style_pack}」
                          </button>
                        )}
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
                    {isRulesOpen && ruleTotal > 0 && (
                      <div
                        data-testid={`writer-rules-drawer-${ov.skill}`}
                        style={{
                          padding: "10px 12px",
                          borderRadius: 8,
                          background: "#ffffff",
                          border: "1px solid #dbeafe",
                          display: "grid",
                          gap: 10,
                          fontSize: 12,
                          lineHeight: 1.65,
                        }}
                      >
                        {(ov.adopted_style_keys?.length > 0 || ov.evolve_summary) && (
                          <div className="muted" style={{ fontSize: 11.5, borderBottom: "1px dashed #e2e8f0", paddingBottom: 6 }}>
                            {ov.adopted_style_keys?.length > 0 && (
                              <span>已采纳来源：{ov.adopted_style_keys.join("、")}</span>
                            )}
                            {ov.adopted_style_keys?.length > 0 && ov.evolve_summary ? " · " : ""}
                            {ov.evolve_summary && <span>{ov.evolve_summary}</span>}
                          </div>
                        )}
                        {ruleGroups.map((group) => (
                          <div key={group.key} style={{ display: "grid", gap: 4 }}>
                            <div style={{ fontWeight: 600, color: group.tone, fontSize: 12 }}>
                              {group.label}（{group.items.length} 条）
                            </div>
                            <ul style={{ margin: 0, paddingLeft: 18, display: "grid", gap: 3, color: "#334155" }}>
                              {group.items.map((item, idx) => (
                                <li key={`${group.key}-${idx}`}>{item}</li>
                              ))}
                            </ul>
                          </div>
                        ))}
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
