import { useState, type FormEvent } from "react";
import {
  Edit3,
  HelpCircle,
  Plus,
  Send,
  ShieldCheck,
  Star,
  Trash2,
} from "lucide-react";
import { api, post, type Row } from "../api";
import { Badge, Card, Field, Modal, getError } from "../components/ui";
import CartoonLoading from "../components/CartoonLoading";
import type { Ctx } from "../context";

export type MiniProgramEntry = {
  app_id: string;
  nickname: string;
  default_path: string;
};

export type PersonalWechatItem = {
  id: string;
  is_default: boolean;
  enabled: boolean;
  nickname: string;
  app_id: string;
  app_secret_configured: boolean;
  configured: boolean;
  author: string;
  enable_freepublish: boolean;
  need_open_comment: boolean;
  miniprograms: MiniProgramEntry[];
  account_id: string | null;
  account_nickname: string;
  login_status: string;
  is_verified: boolean;
  last_verified_at?: string | null;
  verify_summary?: Row;
};

export type PersonalWechatResponse = Row & {
  items?: PersonalWechatItem[];
  default_id?: string | null;
  total_count?: number;
  enabled_count?: number;
};

function maskAppId(appId?: string): string {
  const s = String(appId || "").trim();
  if (!s) return "未填写";
  if (s.length <= 8) return s;
  return `${s.slice(0, 4)}****${s.slice(-4)}`;
}

export default function PersonalWechatSection({
  ctx,
  cfg,
  loadError,
  onUpdated,
  onReload,
}: {
  ctx: Ctx;
  cfg: PersonalWechatResponse | null;
  loadError: string;
  onUpdated: (next: PersonalWechatResponse) => void;
  onReload: () => void;
}) {
  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState<PersonalWechatItem | null>(null);
  const [nickname, setNickname] = useState("");
  const [appId, setAppId] = useState("");
  const [appSecret, setAppSecret] = useState("");
  const [author, setAuthor] = useState("");
  const [enabled, setEnabled] = useState(true);
  const [isDefault, setIsDefault] = useState(false);
  const [enableFreepublish, setEnableFreepublish] = useState(false);
  const [needOpenComment, setNeedOpenComment] = useState(true);
  const [miniprograms, setMiniprograms] = useState<MiniProgramEntry[]>([]);

  const [saving, setSaving] = useState(false);
  const [actionBusyId, setActionBusyId] = useState("");
  const [confirmDeleteId, setConfirmDeleteId] = useState("");
  const [checkFeedback, setCheckFeedback] = useState<Record<string, { text: string; error?: boolean }>>({});
  const [formError, setFormError] = useState("");

  const items: PersonalWechatItem[] = Array.isArray(cfg?.items) ? cfg.items : [];
  const enabledCount = items.filter((it) => it.enabled).length;

  function openCreate() {
    setEditing(null);
    setNickname("");
    setAppId("");
    setAppSecret("");
    setAuthor("");
    setEnabled(true);
    setIsDefault(items.length === 0);
    setEnableFreepublish(false);
    setNeedOpenComment(true);
    setMiniprograms([]);
    setFormError("");
    setModalOpen(true);
  }

  function openEdit(item: PersonalWechatItem) {
    setEditing(item);
    setNickname(item.nickname || "");
    setAppId(item.app_id || "");
    setAppSecret("");
    setAuthor(item.author || "");
    setEnabled(item.enabled);
    setIsDefault(item.is_default);
    setEnableFreepublish(Boolean(item.enable_freepublish));
    setNeedOpenComment(Boolean(item.need_open_comment));
    setMiniprograms(Array.isArray(item.miniprograms) ? item.miniprograms.map((m) => ({ ...m })) : []);
    setFormError("");
    setModalOpen(true);
  }

  function closeModal() {
    if (saving) return;
    setModalOpen(false);
    setEditing(null);
    setFormError("");
  }

  function addMiniProgramRow() {
    setMiniprograms((prev) => [...prev, { app_id: "", nickname: "", default_path: "pages/index/index" }]);
  }

  function updateMiniProgramRow(idx: number, patch: Partial<MiniProgramEntry>) {
    setMiniprograms((prev) => prev.map((row, i) => (i === idx ? { ...row, ...patch } : row)));
  }

  function removeMiniProgramRow(idx: number) {
    setMiniprograms((prev) => prev.filter((_, i) => i !== idx));
  }

  async function saveModal(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const cleanName = nickname.trim();
    if (!cleanName) {
      setFormError("请填写公众号名称");
      return;
    }
    setSaving(true);
    setFormError("");
    const payload: Row = {
      nickname: cleanName,
      app_id: appId.trim(),
      author: author.trim(),
      enabled,
      is_default: isDefault,
      enable_freepublish: enableFreepublish,
      need_open_comment: needOpenComment,
      miniprograms: miniprograms.filter((m) => m.app_id.trim()),
    };
    if (appSecret.trim()) {
      payload.app_secret = appSecret.trim();
    }
    try {
      const res = await ctx.run(async () => {
        try {
          if (editing) {
            return await api<PersonalWechatResponse>(`/my/wechat-settings/items/${editing.id}`, {
              method: "PUT",
              body: JSON.stringify(payload),
            });
          }
          return await api<PersonalWechatResponse>("/my/wechat-settings/items", {
            method: "POST",
            body: JSON.stringify(payload),
          });
        } catch (err) {
          setFormError(getError(err));
          throw err;
        }
      }, editing ? `已更新公众号「${cleanName}」并同步发布账号` : `已新增公众号「${cleanName}」并绑定专属发布账号`);
      if (res) {
        onUpdated(res);
        setModalOpen(false);
        setEditing(null);
      }
    } finally {
      setSaving(false);
    }
  }

  async function setAsDefault(item: PersonalWechatItem) {
    setActionBusyId(item.id);
    try {
      const res = await ctx.run(async () => {
        return await post(`/my/wechat-settings/items/${item.id}/default`, {}) as PersonalWechatResponse;
      }, `已将「${item.nickname}」设为默认公众号`);
      if (res) onUpdated(res);
    } finally {
      setActionBusyId("");
    }
  }

  async function toggleEnabled(item: PersonalWechatItem) {
    setActionBusyId(item.id);
    try {
      const nextEnabled = !item.enabled;
      const res = await ctx.run(async () => {
        return await api<PersonalWechatResponse>(`/my/wechat-settings/items/${item.id}`, {
          method: "PUT",
          body: JSON.stringify({ enabled: nextEnabled }),
        });
      }, nextEnabled ? `已启用公众号「${item.nickname}」` : `已停用公众号「${item.nickname}」`);
      if (res) onUpdated(res);
    } finally {
      setActionBusyId("");
    }
  }

  async function checkItem(item: PersonalWechatItem) {
    setActionBusyId(item.id);
    setCheckFeedback((prev) => ({
      ...prev,
      [item.id]: { text: "正在测试微信公众号 AppID / AppSecret 与草稿箱权限…" },
    }));
    try {
      const res = await post(`/my/wechat-settings/items/${item.id}/check`, {});
      setCheckFeedback((prev) => ({
        ...prev,
        [item.id]: { text: `微信公众号接口连通正常（当前草稿箱已有 ${res?.draft_count ?? 0} 篇草稿）` },
      }));
      onReload();
    } catch (err) {
      setCheckFeedback((prev) => ({
        ...prev,
        [item.id]: { text: getError(err), error: true },
      }));
      onReload();
    } finally {
      setActionBusyId("");
    }
  }

  async function clearItemSecret(item: PersonalWechatItem) {
    setSaving(true);
    try {
      const res = await ctx.run(async () => {
        return await api<PersonalWechatResponse>(`/my/wechat-settings/items/${item.id}/secret`, {
          method: "DELETE",
        });
      }, `已清除「${item.nickname}」的 AppSecret`);
      if (res) {
        onUpdated(res);
        const refreshed = (res.items || []).find((x: PersonalWechatItem) => x.id === item.id) || null;
        setEditing(refreshed);
        setAppSecret("");
      }
    } finally {
      setSaving(false);
    }
  }

  async function deleteItem(item: PersonalWechatItem) {
    setActionBusyId(item.id);
    try {
      const res = await ctx.run(async () => {
        return await api<PersonalWechatResponse>(`/my/wechat-settings/items/${item.id}`, {
          method: "DELETE",
        });
      }, `已删除公众号「${item.nickname}」并同步下线对应发布账号`);
      if (res) {
        onUpdated(res);
        setConfirmDeleteId("");
      }
    } finally {
      setActionBusyId("");
    }
  }

  return (
    <Card
      title="个人微信公众号配置"
      subtitle="支持绑定多个本人专属公众号，服务端直连微信官方 REST API；各账号独立加密存储并自动同步至「账号与授权」和「发布任务」。"
    >
      {loadError && <p className="error-text" role="alert">{loadError}</p>}
      {!cfg ? (
        <CartoonLoading compact text="正在读取个人微信公众号配置，请稍等…" />
      ) : (
        <div className="wx-multi-wrap">
          <div className="wx-multi-toolbar">
            <div className="wx-multi-summary">
              <span className="badge good">已启用 {enabledCount} / 共 {items.length} 个</span>
              <span className="muted" style={{ fontSize: 12 }}>
                新建公众号发布任务时将优先预选标记为「默认」的公众号
              </span>
            </div>
            <div className="button-row">
              <button type="button" className="primary" onClick={openCreate}>
                <Plus size={14} />
                新增公众号
              </button>
              {items.some((it) => it.account_id) && ctx.can("ops-tasks") && (
                <button type="button" onClick={() => ctx.go("ops-tasks")}>
                  <Send size={13} />
                  前往发布任务
                </button>
              )}
            </div>
          </div>

          {items.length === 0 ? (
            <div className="wx-multi-empty">
              <strong>还没有配置个人微信公众号</strong>
              <p className="muted" style={{ margin: "6px 0 12px", fontSize: 13, lineHeight: 1.6 }}>
                在微信公众平台「设置与开发 → 基本配置」获取 AppID 与 AppSecret，并将本系统服务器出口 IP 加入「IP 白名单」后即可绑定。
                支持同时管理多个个人公众号，且与其他成员数据完全隔离。
              </p>
              <button type="button" className="primary" onClick={openCreate}>
                <Plus size={14} />
                添加第一个公众号
              </button>
            </div>
          ) : (
            <div className="wx-multi-list">
              {items.map((item) => {
                const busyThis = actionBusyId === item.id;
                const fb = checkFeedback[item.id];
                return (
                  <div
                    key={item.id}
                    className={`wx-multi-card${item.is_default ? " is-default" : ""}${!item.enabled ? " is-disabled" : ""}`}
                    data-testid={`personal-wx-card-${item.id}`}
                  >
                    <div className="wx-multi-card-top">
                      <div className="wx-multi-card-info">
                        <div className="wx-multi-card-title-row">
                          <strong>{item.nickname || "未命名公众号"}</strong>
                          {item.is_default && <span className="wx-default-pill">默认</span>}
                          <Badge value={item.login_status || (item.configured ? "已配置待测" : "待配置密钥")} />
                          <span className="ops-chip">
                            {item.enable_freepublish ? "已认证 · 可正式发表" : "推草稿箱模式"}
                          </span>
                        </div>
                        <div className="wx-multi-meta-row">
                          <span>AppID：<code>{maskAppId(item.app_id)}</code></span>
                          <span>密钥：{item.app_secret_configured ? "已加密保存" : "未配置"}</span>
                          <span>默认作者：{item.author || "不填"}</span>
                          <span>留言：{item.need_open_comment ? "默认开启" : "关闭"}</span>
                          {item.miniprograms?.length > 0 && (
                            <span>关联小程序：{item.miniprograms.length} 个</span>
                          )}
                        </div>
                      </div>
                      <div className="button-row wx-multi-actions">
                        {!item.is_default && item.enabled && (
                          <button
                            type="button"
                            className="text-button"
                            disabled={busyThis}
                            onClick={() => void setAsDefault(item)}
                          >
                            <Star size={13} />
                            设为默认
                          </button>
                        )}
                        <button
                          type="button"
                          className="text-button"
                          disabled={busyThis || !item.configured}
                          onClick={() => void checkItem(item)}
                        >
                          <ShieldCheck size={13} />
                          测试连通
                        </button>
                        <button
                          type="button"
                          className="text-button"
                          disabled={busyThis}
                          onClick={() => openEdit(item)}
                        >
                          <Edit3 size={13} />
                          编辑
                        </button>
                        <button
                          type="button"
                          className="text-button"
                          disabled={busyThis}
                          onClick={() => void toggleEnabled(item)}
                        >
                          {item.enabled ? "停用" : "启用"}
                        </button>
                        {confirmDeleteId === item.id ? (
                          <>
                            <button
                              type="button"
                              className="text-button danger"
                              disabled={busyThis}
                              onClick={() => void deleteItem(item)}
                            >
                              确认删除
                            </button>
                            <button
                              type="button"
                              className="text-button"
                              disabled={busyThis}
                              onClick={() => setConfirmDeleteId("")}
                            >
                              取消
                            </button>
                          </>
                        ) : (
                          <button
                            type="button"
                            className="text-button danger"
                            disabled={busyThis}
                            onClick={() => setConfirmDeleteId(item.id)}
                          >
                            <Trash2 size={13} />
                            删除
                          </button>
                        )}
                      </div>
                    </div>
                    {fb && (
                      <p
                        role={fb.error ? "alert" : "status"}
                        className={fb.error ? "error-text wx-multi-fb" : "muted wx-multi-fb"}
                      >
                        {fb.text}
                      </p>
                    )}
                  </div>
                );
              })}
            </div>
          )}

          <p className="muted" style={{ fontSize: 12, margin: "4px 0 0" }}>
            密钥仅加密保存于服务端且仅绑定当前账号，不会回传浏览器或泄露给其他成员；停用或删除不会丢失历史发布记录。
          </p>
        </div>
      )}

      {modalOpen && (
        <Modal
          title={editing ? `编辑公众号 · ${editing.nickname}` : "新增个人微信公众号"}
          onClose={closeModal}
        >
          <form onSubmit={saveModal} className="settings-form">
            <Field label="公众号名称（必填）">
              <input
                required
                maxLength={80}
                value={nickname}
                onChange={(e) => setNickname(e.target.value)}
                placeholder="例如：森系奶爸"
              />
            </Field>
            <div className="field">
              <div className="topic-field-label-row">
                <label htmlFor="my-wechat-app-id">公众号 AppID</label>
                <span
                  className="topic-field-tip-wrap"
                  tabIndex={0}
                  data-tip-for="wechat_appid"
                  aria-label="查看公众号 AppID 获取位置"
                >
                  <HelpCircle size={14} className="topic-field-tip-icon" />
                  <span className="topic-field-tip-pop tip-align-left tip-wide" role="tooltip">
                    AppID 寻找位置：登录微信公众平台（https://mp.weixin.qq.com）→ 左侧菜单「设置与开发 → 基本配置」→「公众号开发信息」区域 → 复制「开发者ID(AppID)」（以 wx 开头）。
                  </span>
                </span>
              </div>
              <input
                id="my-wechat-app-id"
                maxLength={64}
                autoComplete="off"
                value={appId}
                onChange={(e) => setAppId(e.target.value)}
                placeholder="在微信公众平台「设置与开发 → 基本配置」获取，如 wx..."
              />
            </div>
            <div className="field">
              <div className="topic-field-label-row">
                <label htmlFor="my-wechat-app-secret">
                  {`公众号 AppSecret · ${editing?.app_secret_configured ? "已配置" : "未配置"}`}
                </label>
                <span
                  className="topic-field-tip-wrap"
                  tabIndex={0}
                  data-tip-for="wechat_appsecret"
                  aria-label="查看公众号 AppSecret 获取位置"
                >
                  <HelpCircle size={14} className="topic-field-tip-icon" />
                  <span className="topic-field-tip-pop tip-align-left tip-wide" role="tooltip">
                    AppSecret 寻找位置：登录微信公众平台（https://mp.weixin.qq.com）→ 左侧菜单「设置与开发 → 基本配置」→「公众号开发信息」→「开发者密码(AppSecret)」点击「启用 / 重置」并管理员扫码验证后复制保存；同时记得在同一页「IP白名单」添加本系统服务器出口 IP。
                  </span>
                </span>
              </div>
              <input
                id="my-wechat-app-secret"
                type="password"
                maxLength={128}
                autoComplete="new-password"
                value={appSecret}
                onChange={(e) => setAppSecret(e.target.value)}
                placeholder={editing?.app_secret_configured ? "留空保留原值，输入新值替换" : "填写开发者密码 AppSecret"}
              />
            </div>
            <Field label="默认作者名（最多 8 个汉字，可选）">
              <input
                maxLength={8}
                autoComplete="off"
                value={author}
                onChange={(e) => setAuthor(e.target.value)}
                placeholder="留空则推送时不填作者"
              />
            </Field>

            <label className="check-row">
              <input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} />
              启用此公众号官方 API 配置（同步到发布任务账号列表）
            </label>
            <label className="check-row">
              <input type="checkbox" checked={isDefault} onChange={(e) => setIsDefault(e.target.checked)} />
              设为我的默认公众号（新建发布任务时优先预选）
            </label>
            <label className="check-row">
              <input
                type="checkbox"
                checked={enableFreepublish}
                onChange={(e) => setEnableFreepublish(e.target.checked)}
              />
              此公众号已通过微信认证，允许自动正式发表（freepublish）
            </label>
            <label className="check-row">
              <input
                type="checkbox"
                checked={needOpenComment}
                onChange={(e) => setNeedOpenComment(e.target.checked)}
              />
              推送草稿时默认开启文章留言功能
            </label>

            <div className="wx-mp-section">
              <div className="wx-mp-head">
                <div>
                  <strong>已关联小程序（选填）</strong>
                  <small className="muted" style={{ display: "block" }}>
                    需先在微信公众平台与当前公众号完成关联；保存后可在「文章排版」积木编排中一键插入小程序卡片/文字链。
                  </small>
                </div>
                <button type="button" className="text-button" onClick={addMiniProgramRow}>
                  <Plus size={13} />
                  添加小程序
                </button>
              </div>
              {miniprograms.map((mp, idx) => (
                <div key={idx} className="wx-mp-row">
                  <input
                    maxLength={64}
                    placeholder="小程序 AppID（wx...）"
                    value={mp.app_id}
                    onChange={(e) => updateMiniProgramRow(idx, { app_id: e.target.value })}
                  />
                  <input
                    maxLength={60}
                    placeholder="小程序名称"
                    value={mp.nickname}
                    onChange={(e) => updateMiniProgramRow(idx, { nickname: e.target.value })}
                  />
                  <input
                    maxLength={200}
                    placeholder="默认路径，如 pages/index/index"
                    value={mp.default_path}
                    onChange={(e) => updateMiniProgramRow(idx, { default_path: e.target.value })}
                  />
                  <button
                    type="button"
                    className="text-button danger"
                    onClick={() => removeMiniProgramRow(idx)}
                    aria-label="移除小程序"
                  >
                    <Trash2 size={13} />
                  </button>
                </div>
              ))}
            </div>

            {formError && <p className="error-text" role="alert">{formError}</p>}

            <div className="modal-actions">
              {editing?.app_secret_configured && (
                <button
                  type="button"
                  className="text-button danger"
                  style={{ marginRight: "auto" }}
                  disabled={saving}
                  onClick={() => void clearItemSecret(editing)}
                >
                  清除此号密钥
                </button>
              )}
              <button type="button" disabled={saving} onClick={closeModal}>取消</button>
              <button type="submit" className="primary" disabled={saving}>
                {saving ? "保存中…" : "保存配置"}
              </button>
            </div>
          </form>
        </Modal>
      )}
    </Card>
  );
}
