import { useEffect, useState } from "react";
import { Check, Loader2, Palette, Pencil, Star, Trash2 } from "lucide-react";
import { api, patch, type Row } from "../api";
import { Card, Notice, getError } from "../components/ui";
import CartoonLoading from "../components/CartoonLoading";
import type { Ctx } from "../context";

export default function PersonalBrandVisualSection({ ctx }: { ctx: Ctx }) {
  const [loading, setLoading] = useState(true);
  const [data, setData] = useState<Row | null>(null);
  const [enabled, setEnabled] = useState(true);
  const [primaryColor, setPrimaryColor] = useState("#226448");
  const [surfaceMode, setSurfaceMode] = useState<"light" | "dark" | "auto">("light");
  const [layoutArchetype, setLayoutArchetype] = useState("editorial_framed");
  const [saving, setSaving] = useState(false);
  const [msg, setMsg] = useState<{ text: string; error?: boolean } | null>(null);

  const [renamingId, setRenamingId] = useState("");
  const [renameText, setRenameText] = useState("");
  const [tplBusyId, setTplBusyId] = useState("");

  async function load(silent = false) {
    if (!silent) setLoading(true);
    try {
      const res = await api<Row>("/me/brand-visual", { cache: "no-store" });
      setData(res);
      setEnabled(Boolean(res.enabled ?? true));
      setPrimaryColor(String(res.primary_color || "#226448"));
      setSurfaceMode((res.surface_mode as "light" | "dark" | "auto") || "light");
      setLayoutArchetype(String(res.layout_archetype || "editorial_framed"));
    } catch (err) {
      setMsg({ text: getError(err), error: true });
    } finally {
      if (!silent) setLoading(false);
    }
  }

  useEffect(() => {
    void load(false);
  }, [ctx.version]);

  async function saveBrandVisual() {
    if (saving) return;
    setSaving(true);
    setMsg(null);
    try {
      const updated = await api<Row>("/me/brand-visual", {
        method: "PUT",
        body: JSON.stringify({
          enabled,
          primary_color: primaryColor,
          surface_mode: surfaceMode,
          layout_archetype: layoutArchetype,
        }),
      });
      setData((prev) => (prev ? { ...prev, ...updated } : updated));
      setMsg({ text: "默认品牌视觉已保存，将自动带入公众号排版、图文卡片、短视频与 AI 封面。" });
      ctx.notify("默认品牌视觉配置已保存");
    } catch (err) {
      setMsg({ text: getError(err), error: true });
    } finally {
      setSaving(false);
    }
  }

  async function confirmRename(tplId: string) {
    if (!renameText.trim() || tplBusyId) return;
    setTplBusyId(tplId);
    try {
      await patch(`/me/templates/${encodeURIComponent(tplId)}`, { name: renameText.trim() });
      setRenamingId("");
      setRenameText("");
      await load(true);
      ctx.notify("常用模板名称已更新");
    } catch (err) {
      setMsg({ text: getError(err), error: true });
    } finally {
      setTplBusyId("");
    }
  }

  async function removeTemplate(tplId: string, name: string) {
    if (tplBusyId) return;
    if (!window.confirm(`确定删除常用模板「${name}」吗？（不会影响原平台模板与历史已生成内容）`)) return;
    setTplBusyId(tplId);
    try {
      await api(`/me/templates/${encodeURIComponent(tplId)}`, { method: "DELETE" });
      await load(true);
      ctx.notify(`已删除常用模板「${name}」`);
    } catch (err) {
      setMsg({ text: getError(err), error: true });
    } finally {
      setTplBusyId("");
    }
  }

  if (loading && !data) {
    return <CartoonLoading compact text="正在加载个人品牌视觉与常用模板…" />;
  }

  const colorPresets: Row[] = Array.isArray(data?.color_presets) ? data.color_presets : [];
  const layouts: Row[] = Array.isArray(data?.layout_archetypes) ? data.layout_archetypes : [];
  const palette: Row = data?.palette || {};
  const templates: Row[] = Array.isArray(data?.my_templates) ? data.my_templates : [];

  return (
    <div style={{ display: "grid", gap: 16 }}>
      <Card
        title="默认品牌视觉（个人配置 · 全角色可用）"
        subtitle="配置一次主色调与深/浅底倾向，自动继承到公众号排版、图文卡片、短视频与 AI 封面；生成后仍可 0 AI 随时单次换肤。"
      >
        {msg && (
          <p className={msg.error ? "error-text" : "muted"} style={{ margin: "0 0 10px", fontWeight: 600, color: msg.error ? undefined : "#047857" }}>
            {msg.text}
          </p>
        )}

        <div style={{ display: "grid", gap: 14 }}>
          <label style={{ display: "inline-flex", alignItems: "center", gap: 8, fontSize: 13, fontWeight: 600 }}>
            <input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} />
            启用个人默认品牌主色自动继承（后续各媒体制作面板打开时默认带入）
          </label>

          <div style={{ display: "grid", gap: 8 }}>
            <strong style={{ fontSize: 13, display: "inline-flex", alignItems: "center", gap: 6 }}>
              <Palette size={15} /> 选择品牌主色调
            </strong>
            <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 10 }}>
              {colorPresets.map((cp: Row) => {
                const hex = String(cp.primary_color || cp.primary || cp.hex || "#226448");
                const active = primaryColor.toLowerCase() === hex.toLowerCase();
                return (
                  <button
                    key={String(cp.id || hex)}
                    type="button"
                    onClick={() => setPrimaryColor(hex)}
                    style={{
                      display: "inline-flex",
                      alignItems: "center",
                      gap: 6,
                      padding: "6px 10px",
                      borderRadius: 999,
                      border: active ? "2px solid #2563eb" : "1px solid #cbd5e1",
                      background: active ? "#eff6ff" : "#fff",
                      fontSize: 12,
                      cursor: "pointer",
                    }}
                  >
                    <span
                      style={{
                        width: 16,
                        height: 16,
                        borderRadius: "50%",
                        background: hex,
                        border: "1px solid rgba(0,0,0,0.18)",
                      }}
                    />
                    {cp.name || hex}
                  </button>
                );
              })}
              <label
                style={{
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 6,
                  padding: "4px 10px",
                  borderRadius: 999,
                  border: "1px dashed #94a3b8",
                  fontSize: 12,
                }}
              >
                自定义取色
                <input
                  type="color"
                  value={primaryColor}
                  onChange={(e) => setPrimaryColor(e.target.value)}
                  style={{ width: 24, height: 24, border: "none", padding: 0, background: "transparent", cursor: "pointer" }}
                />
                <code>{primaryColor}</code>
              </label>
            </div>
          </div>

          <div style={{ display: "flex", flexWrap: "wrap", gap: 16 }}>
            <div style={{ display: "grid", gap: 6 }}>
              <strong style={{ fontSize: 12 }}>默认底色倾向</strong>
              <div className="ums-seg-group" role="group">
                {[
                  { id: "light", label: "浅色底（杂志纸感）" },
                  { id: "dark", label: "深色底（暗夜高对比）" },
                  { id: "auto", label: "自动适配" },
                ].map((opt) => (
                  <button
                    key={opt.id}
                    type="button"
                    className={`ums-seg-btn${surfaceMode === opt.id ? " is-active" : ""}`}
                    onClick={() => setSurfaceMode(opt.id as "light" | "dark" | "auto")}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>
            </div>

            {layouts.length > 0 && (
              <div style={{ display: "grid", gap: 6 }}>
                <strong style={{ fontSize: 12 }}>默认排版骨架</strong>
                <div className="ums-seg-group" role="group">
                  {layouts.slice(0, 3).map((la: Row) => (
                    <button
                      key={String(la.id)}
                      type="button"
                      className={`ums-seg-btn${layoutArchetype === String(la.id) ? " is-active" : ""}`}
                      onClick={() => setLayoutArchetype(String(la.id))}
                    >
                      {la.label}
                    </button>
                  ))}
                </div>
              </div>
            )}
          </div>

          {/* Live 6-role WCAG Safe Palette Preview */}
          {palette?.bg && (
            <div
              style={{
                padding: 12,
                borderRadius: 10,
                background: String(palette.bg),
                border: `1px solid ${String(palette.line || "#cbd5e1")}`,
                color: String(palette.ink || "#111827"),
                display: "flex",
                flexWrap: "wrap",
                alignItems: "center",
                justifyContent: "space-between",
                gap: 10,
              }}
            >
              <div style={{ display: "grid", gap: 3 }}>
                <span
                  style={{
                    display: "inline-block",
                    width: "fit-content",
                    padding: "2px 8px",
                    borderRadius: 999,
                    background: String(palette.accent || primaryColor),
                    color: "#fff",
                    fontSize: 11,
                    fontWeight: 700,
                  }}
                >
                  WCAG 安全对比度色板实时预览
                </span>
                <strong style={{ fontSize: 14 }}>主标题文字效果 · 自动确保对比度清晰可读</strong>
                <small style={{ color: String(palette.muted || "#64748b") }}>
                  辅助说明文字 · 0 AI 确定性派生 6 角色色卡
                </small>
              </div>
              <div style={{ display: "flex", gap: 6 }}>
                {(["bg", "surface", "accent", "ink", "muted", "line"] as const).map((k) =>
                  palette[k] ? (
                    <span
                      key={k}
                      title={`${k}: ${palette[k]}`}
                      style={{
                        width: 24,
                        height: 24,
                        borderRadius: 6,
                        background: String(palette[k]),
                        border: "1px solid rgba(15,23,42,0.2)",
                      }}
                    />
                  ) : null,
                )}
              </div>
            </div>
          )}

          <div>
            <button type="button" className="primary" disabled={saving} onClick={() => void saveBrandVisual()}>
              {saving ? <Loader2 size={14} className="spin" /> : <Check size={14} />}
              保存默认品牌视觉
            </button>
          </div>
        </div>
      </Card>

      <Card
        title={`我的常用模板（${templates.length} 款）`}
        subtitle="在「待发布任务」统一媒体制作工作台中点击「⭐ 收藏模板」沉淀的专属风格，重命名或删除不影响平台官方模板。"
      >
        {templates.length === 0 ? (
          <Notice>
            暂未收藏个人常用模板。前往「待发布任务」打开任意稿件的短视频或图文贴生成，调出满意配色/风格后点击左栏「⭐ 收藏模板」即可出现在这里。
          </Notice>
        ) : (
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(260px, 1fr))", gap: 12 }}>
            {templates.map((tpl: Row) => {
              const tid = String(tpl.id);
              const demoOuts: Row[] = Array.isArray(tpl.default_demo?.outputs) ? tpl.default_demo.outputs : [];
              const imgUrl = String(demoOuts.find((o) => o.modality === "image" && o.asset_url)?.asset_url || "");
              const isRenaming = renamingId === tid;
              const isBusy = tplBusyId === tid;
              return (
                <div
                  key={tid}
                  style={{
                    display: "grid",
                    gap: 8,
                    padding: 12,
                    borderRadius: 12,
                    border: "1px solid #e2e8f0",
                    background: "#fff",
                  }}
                >
                  {imgUrl ? (
                    <img
                      src={imgUrl}
                      alt={String(tpl.name)}
                      style={{ width: "100%", height: 140, objectFit: "cover", borderRadius: 8, background: "#0f172a" }}
                    />
                  ) : (
                    <div
                      style={{
                        width: "100%",
                        height: 84,
                        borderRadius: 8,
                        background: String(tpl.palette?.bg || "#f1f5f9"),
                        border: `2px solid ${String(tpl.palette?.accent || "#cbd5e1")}`,
                        display: "grid",
                        placeItems: "center",
                        color: String(tpl.palette?.ink || "#334155"),
                        fontSize: 12,
                        fontWeight: 700,
                      }}
                    >
                      <Star size={16} /> 专属视觉样式模板
                    </div>
                  )}

                  {isRenaming ? (
                    <div style={{ display: "flex", gap: 6 }}>
                      <input
                        type="text"
                        value={renameText}
                        onChange={(e) => setRenameText(e.target.value)}
                        style={{ flex: 1 }}
                      />
                      <button type="button" className="primary" disabled={isBusy} onClick={() => void confirmRename(tid)}>
                        保存
                      </button>
                      <button type="button" className="secondary" onClick={() => setRenamingId("")}>
                        取消
                      </button>
                    </div>
                  ) : (
                    <strong style={{ fontSize: 14 }}>{tpl.name}</strong>
                  )}

                  <p className="muted" style={{ margin: 0, fontSize: 12, lineHeight: 1.5 }}>
                    {tpl.summary || "个人定制视觉风格模板"}
                  </p>

                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6 }}>
                    <span className="badge">{tpl.modality === "video" ? "视频模板" : "图文模板"}</span>
                    <div style={{ display: "flex", gap: 6 }}>
                      <button
                        type="button"
                        className="text-button"
                        disabled={isBusy}
                        onClick={() => {
                          setRenamingId(tid);
                          setRenameText(String(tpl.name || ""));
                        }}
                      >
                        <Pencil size={13} /> 重命名
                      </button>
                      <button
                        type="button"
                        className="text-button danger"
                        disabled={isBusy}
                        onClick={() => void removeTemplate(tid, String(tpl.name || ""))}
                      >
                        <Trash2 size={13} /> 删除
                      </button>
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </Card>
    </div>
  );
}
