import { useEffect, useState } from "react";
import { Compass, Layers, Sparkles } from "lucide-react";
import { api, post, type Row } from "../api";
import { Field } from "./ui";

export interface WritingStrategyValue {
  koubo_route: string;
  world_name: string;
  primary_style: string;
  secondary_style: string;
}

type KouboRouteOption = {
  id: string;
  name: string;
  short_label: string;
  audience_question: string;
  skeleton: string;
  uses_worldview: boolean;
  description: string;
};

type StylePackOption = {
  id: string;
  name: string;
  fit: string;
  tagline: string;
  opening: string;
  rhetoric: string;
  taboo: string;
  crystal_count: number;
};

type SkillsMetaPayload = {
  koubo_skill: {
    id: string;
    installed: boolean;
    routes: KouboRouteOption[];
    default_world_name: string;
  };
  style_pack_skill: {
    id: string;
    installed: boolean;
    packs: StylePackOption[];
    mix_matrix: Record<string, Record<string, string>>;
  };
};

let cachedMeta: SkillsMetaPayload | null = null;

export function invalidateWritingSkillsMetaCache() {
  cachedMeta = null;
}

const ORAL_SKILLS = new Set(["original-video-writer", "viral-rewrite-writer"]);
const ARTICLE_SKILLS = new Set(["gzh-writer", "tietu-writer", "moments-writer"]);

export function emptyWritingStrategy(skill?: string): WritingStrategyValue {
  return {
    koubo_route: skill && ORAL_SKILLS.has(skill) ? "auto" : "",
    world_name: "",
    primary_style: "",
    secondary_style: "",
  };
}

export default function WritingStrategyPicker({
  skill,
  topic,
  reference = "",
  value,
  disabled = false,
  onChange,
}: {
  skill: string;
  topic: string;
  reference?: string;
  value: WritingStrategyValue;
  disabled?: boolean;
  onChange: (next: WritingStrategyValue) => void;
}) {
  const isOral = ORAL_SKILLS.has(skill);
  const isArticle = ARTICLE_SKILLS.has(skill);
  const [meta, setMeta] = useState<SkillsMetaPayload | null>(cachedMeta);
  const [detected, setDetected] = useState<Row | null>(null);

  useEffect(() => {
    if (!isOral && !isArticle) return;
    if (cachedMeta) {
      setMeta(cachedMeta);
      return;
    }
    let active = true;
    api<SkillsMetaPayload>("/writing/skills-meta")
      .then((res) => {
        cachedMeta = res;
        if (active) setMeta(res);
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, [isOral, isArticle]);

  // Live auto-route classification preview for oral scripts
  useEffect(() => {
    if (!isOral || (value.koubo_route && value.koubo_route !== "auto")) {
      setDetected(null);
      return;
    }
    const cleanTopic = (topic || "").trim();
    const cleanRef = (reference || "").trim().slice(0, 600);
    if (!cleanTopic && !cleanRef) {
      setDetected(null);
      return;
    }
    let active = true;
    const timer = window.setTimeout(() => {
      post("/writing/classify-route", { topic: cleanTopic, reference: cleanRef })
        .then((res) => {
          if (active) setDetected(res);
        })
        .catch(() => {});
    }, 260);
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [isOral, value.koubo_route, topic, reference]);

  if (!isOral && !isArticle) return null;
  if (!meta) return null;

  if (isOral && meta.koubo_skill?.installed) {
    const routes = meta.koubo_skill.routes || [];
    const selectedId = value.koubo_route || "auto";
    const activeRoute = routes.find((r) => r.id === selectedId) || routes[0];
    const effectiveId = selectedId === "auto" ? String(detected?.route || "") : selectedId;
    const needsWorld = effectiveId === "A" || effectiveId === "E";

    return (
      <div
        className="writing-strategy-box"
        aria-label="科普口播题材分流配置"
        style={{
          padding: "12px 14px",
          borderRadius: 10,
          border: "1px solid var(--border, #e2e8f0)",
          background: "var(--surface-soft, #f8fafc)",
          display: "grid",
          gap: 10,
        }}
      >
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
          <strong style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 13 }}>
            <Compass size={14} /> 口播题材五分法分流（gameworld-science-koubo）
          </strong>
          {selectedId === "auto" && detected?.short_label && (
            <span className="badge good">
              自动判定：{detected.short_label}
            </span>
          )}
        </div>
        <div className="form-grid">
          <Field label="口播骨架分型">
            <select
              aria-label="口播骨架分型"
              disabled={disabled}
              value={selectedId}
              onChange={(e) => onChange({ ...value, koubo_route: e.target.value })}
            >
              {routes.map((r) => (
                <option key={r.id} value={r.id}>{r.name}</option>
              ))}
            </select>
          </Field>
          {needsWorld && (
            <Field label="专属类比世界名（仅解释/混合型）">
              <input
                aria-label="专属类比世界名"
                disabled={disabled}
                maxLength={40}
                value={value.world_name}
                placeholder={`留空默认「${meta.koubo_skill.default_world_name || "守夜镇"}」，禁用他人品牌词`}
                onChange={(e) => onChange({ ...value, world_name: e.target.value })}
              />
            </Field>
          )}
        </div>
        <p className="muted" style={{ margin: 0, fontSize: 12, lineHeight: 1.5 }}>
          {selectedId === "auto" && detected?.reason
            ? String(detected.reason)
            : activeRoute?.description}
          {" "}自动遵守：正文 0 分号、避用「核」字、价格给量级+摊月，并在审稿页附《待核实数据清单》与《配音易错词表》。
        </p>
      </div>
    );
  }

  if (isArticle && meta.style_pack_skill?.installed) {
    const packs = meta.style_pack_skill.packs || [];
    const matrix = meta.style_pack_skill.mix_matrix || {};
    const primary = value.primary_style || "";
    const secondary = value.secondary_style || "";
    const primaryObj = packs.find((p) => p.id === primary);
    const secondaryStatus = primary && secondary ? matrix[primary]?.[secondary] || "caution" : "";

    function handlePrimaryChange(nextPrimary: string) {
      let nextSecondary = secondary;
      if (!nextPrimary || nextSecondary === nextPrimary) {
        nextSecondary = "";
      } else if (nextSecondary && matrix[nextPrimary]?.[nextSecondary] === "forbidden") {
        nextSecondary = "";
      }
      onChange({ ...value, primary_style: nextPrimary, secondary_style: nextSecondary });
    }

    return (
      <div
        className="writing-strategy-box"
        aria-label="写作风格包与混搭配置"
        style={{
          padding: "12px 14px",
          borderRadius: 10,
          border: "1px solid var(--border, #e2e8f0)",
          background: "var(--surface-soft, #f8fafc)",
          display: "grid",
          gap: 10,
        }}
      >
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
          <strong style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 13 }}>
            <Layers size={14} /> 匿名风格包与主辅混搭（writing-agent-pro · 7 套保险/理财风格）
          </strong>
          {primaryObj && (
            <span className="badge good">
              <Sparkles size={11} style={{ marginRight: 3 }} />
              {secondary ? `${primary} + ${secondary}` : `${primary} · ${primaryObj.crystal_count} 条晶体`}
            </span>
          )}
        </div>
        <div className="form-grid">
          <Field label="主风格包（≥70% 管结构与禁忌）">
            <select
              aria-label="主风格包"
              disabled={disabled}
              value={primary}
              onChange={(e) => handlePrimaryChange(e.target.value)}
            >
              <option value="">默认（按老板人设与文体通用结构）</option>
              {packs.map((p) => (
                <option key={p.id} value={p.id}>
                  {(p as Row).is_custom ? `★ ${p.name}（个人专属）` : `${p.name}（${p.fit.slice(0, 14)}）`}
                </option>
              ))}
            </select>
          </Field>
          <Field label="辅助风格包（选填，≤30% 借钩子/修辞）">
            <select
              aria-label="辅助风格包"
              disabled={disabled || !primary}
              value={secondary}
              onChange={(e) => onChange({ ...value, secondary_style: e.target.value })}
            >
              <option value="">不混搭（纯主风格）</option>
              {packs
                .filter((p) => p.id !== primary)
                .map((p) => {
                  const st = primary ? matrix[primary]?.[p.id] || "caution" : "ok";
                  const tag = st === "ok" ? "✅ 可混" : st === "caution" ? "⚠️ 慎混" : "❌ 禁混冲突";
                  return (
                    <option key={p.id} value={p.id} disabled={st === "forbidden"}>
                      {p.name}（{tag}）
                    </option>
                  );
                })}
            </select>
          </Field>
        </div>
        {primaryObj ? (
          <p className="muted" style={{ margin: 0, fontSize: 12, lineHeight: 1.5 }}>
            <strong>定位：</strong>{primaryObj.tagline}；<strong>核心修辞：</strong>{primaryObj.rhetoric}；<strong>禁忌：</strong>{primaryObj.taboo}。
            {secondary && secondaryStatus === "caution" && "（当前为谨慎混搭：仅借 1 句钩子或收束，不改变主风格骨架）"}
          </p>
        ) : (
          <p className="muted" style={{ margin: 0, fontSize: 12, lineHeight: 1.5 }}>
            可任选 1 套保险/理财匿名风格包决定全文结构与节奏，并按兼容矩阵叠加强度 ≤30% 的辅助修辞风格（冲突组合自动置灰防踩坑）。
          </p>
        )}
      </div>
    );
  }

  return null;
}
