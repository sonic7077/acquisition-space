import { useEffect, useState, type FormEvent } from "react";
import { ChevronRight, ShieldCheck, Send } from "lucide-react";
import { api, post, type Row } from "../api";
import { Badge, Card, Field, Notice, getError } from "../components/ui";
import CartoonLoading from "../components/CartoonLoading";
import AccountNameWithLogin from "../components/AccountNameWithLogin";
import type { Ctx } from "../context";

export default function PersonalSettingsPage(c: Ctx) {
  const [cfg, setCfg] = useState<Row | null>(null);
  const [busy, setBusy] = useState(false);
  const [checkMsg, setCheckMsg] = useState<{ text: string; error?: boolean } | null>(null);
  const [loadError, setLoadError] = useState("");

  function load() {
    api<Row>("/my/wechat-settings")
      .then((res) => {
        setCfg(res);
        setLoadError("");
      })
      .catch((err) => setLoadError(getError(err)));
  }

  useEffect(() => {
    load();
  }, [c.version]);

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setBusy(true);
    setCheckMsg(null);
    const form = e.currentTarget;
    const f = new FormData(form);
    const payload: Row = {
      nickname: String(f.get("nickname") || "").trim(),
      app_id: String(f.get("app_id") || "").trim(),
      author: String(f.get("author") || "").trim(),
      enabled: f.get("enabled") === "on",
      enable_freepublish: f.get("enable_freepublish") === "on",
      need_open_comment: f.get("need_open_comment") === "on",
    };
    const secret = String(f.get("app_secret") || "").trim();
    if (secret) payload.app_secret = secret;

    try {
      const saved = await c.run(async () => {
        const res = await api<Row>("/my/wechat-settings", {
          method: "PUT",
          body: JSON.stringify(payload),
        });
        setCfg(res);
        return res;
      }, "个人微信公众号配置已保存，已自动同步为你的专属发布账号");
      if (saved) form.reset();
    } finally {
      setBusy(false);
    }
  }

  async function checkConnection() {
    setBusy(true);
    setCheckMsg({ text: "正在测试你的个人微信公众号 AppID / AppSecret 与草稿箱权限…" });
    try {
      const res = await post("/my/wechat-settings/check", {});
      setCheckMsg({
        text: `微信公众号接口连通正常（当前草稿箱已有 ${res?.draft_count ?? 0} 篇草稿）`,
      });
      load();
    } catch (err) {
      setCheckMsg({ text: getError(err), error: true });
      load();
    } finally {
      setBusy(false);
    }
  }

  async function clearSecret() {
    setBusy(true);
    setCheckMsg(null);
    try {
      await c.run(async () => {
        const res = await api<Row>("/my/wechat-settings/secret", { method: "DELETE" });
        setCfg(res);
        return res;
      }, "个人微信公众号密钥已清除");
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <Notice>
        当前配置仅对你的登录账号（<strong>{c.me.name}</strong>）有效，与管理员及其他成员完全隔离；AppSecret 加密存储，页面仅展示是否已配置，留空保留原密钥。
      </Notice>
      <div className="settings-layout">
        <div className="settings-nav">
          <button type="button" className="active">
            微信公众号
            <ChevronRight size={14} />
          </button>
        </div>
        <Card
          title="个人微信公众号配置"
          subtitle="服务端直连微信官方 REST API，无需本机桌面执行端在线；保存后自动为你绑定专属公众号发布账号，仅本人可见与使用。"
        >
          {loadError && <p className="error-text" role="alert">{loadError}</p>}
          {cfg ? (
            <form
              key={JSON.stringify([
                cfg.nickname,
                cfg.app_id,
                cfg.app_secret_configured,
                cfg.author,
                cfg.enabled,
                cfg.enable_freepublish,
                cfg.need_open_comment,
              ])}
              onSubmit={submit}
              className="settings-form"
            >
              <div
                className="schema-preview"
                style={{
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "space-between",
                  gap: 10,
                  flexWrap: "wrap",
                  marginBottom: 14,
                }}
              >
                <div>
                  <strong>当前专属公众号状态：</strong>
                  <Badge value={cfg.login_status || "待配置密钥"} />
                  {cfg.account_id && (
                    <span className="muted" style={{ marginLeft: 8, fontSize: 12, display: "inline-flex", alignItems: "center", gap: 4 }}>
                      已绑定专属发布账号
                      <AccountNameWithLogin
                        accountId={cfg.account_id}
                        nickname={cfg.account_nickname || cfg.nickname}
                        platform="GongZhongHao"
                        platformName="公众号"
                        variant="inline"
                      />
                      {cfg.enable_freepublish ? " · 已认证可正式发表" : " · 推草稿箱模式"}
                    </span>
                  )}
                </div>
                {cfg.account_id && c.can("ops-tasks") && (
                  <button type="button" className="text-button" onClick={() => c.go("ops-tasks")}>
                    <Send size={13} />
                    前往发布任务
                  </button>
                )}
              </div>

              <Field label="公众号名称（必填）">
                <input
                  name="nickname"
                  required
                  maxLength={80}
                  defaultValue={cfg.nickname || ""}
                  placeholder="例如：张伟保险规划笔记"
                />
              </Field>
              <Field label="公众号 AppID">
                <input
                  name="app_id"
                  maxLength={64}
                  autoComplete="off"
                  defaultValue={cfg.app_id || ""}
                  placeholder="在微信公众平台「设置与开发 → 基本配置」获取，如 wx..."
                />
              </Field>
              <Field label={`公众号 AppSecret · ${cfg.app_secret_configured ? "已配置" : "未配置"}`}>
                <input
                  name="app_secret"
                  type="password"
                  maxLength={128}
                  autoComplete="new-password"
                  defaultValue=""
                  placeholder="留空保留原值，输入新值替换"
                />
              </Field>
              <Field label="默认作者名（最多 8 字，可选）">
                <input
                  name="author"
                  maxLength={8}
                  autoComplete="off"
                  defaultValue={cfg.author || ""}
                  placeholder="留空则推送时不填作者"
                />
              </Field>

              <label className="check-row">
                <input name="enabled" type="checkbox" defaultChecked={cfg.enabled ?? true} />
                启用我的个人微信公众号官方 API 配置
              </label>
              <label className="check-row">
                <input name="enable_freepublish" type="checkbox" defaultChecked={Boolean(cfg.enable_freepublish)} />
                我的公众号已通过微信认证，允许自动正式发表（freepublish）
              </label>
              <label className="check-row">
                <input name="need_open_comment" type="checkbox" defaultChecked={Boolean(cfg.need_open_comment)} />
                推送草稿时默认开启文章留言功能
              </label>

              <p className="muted" style={{ fontSize: 12, lineHeight: 1.6 }}>
                使用前请在微信公众平台「设置与开发 → 基本配置」获取你的 AppID 与 AppSecret，并将本系统服务器出口 IP 加入「IP 白名单」。
                未认证订阅号可正常自动推草稿箱（含封面与正文插图）；已认证公众号勾选上方开关后支持定时自动正式发表与自动回填文章链接。
              </p>

              <div className="form-actions start">
                <button className="primary" disabled={busy}>
                  {busy ? "处理中…" : "保存个人配置"}
                </button>
                <button type="button" disabled={busy || !cfg.configured} onClick={checkConnection}>
                  <ShieldCheck size={14} />
                  测试微信连通性
                </button>
                {cfg.app_secret_configured && (
                  <button
                    type="button"
                    className="danger action-push"
                    disabled={busy}
                    onClick={clearSecret}
                  >
                    清除我的密钥
                  </button>
                )}
              </div>

              {checkMsg && (
                <p role={checkMsg.error ? "alert" : "status"} className={checkMsg.error ? "error-text" : "muted"}>
                  {checkMsg.text}
                </p>
              )}
              <p className="muted">密钥仅加密保存于服务端且仅绑定当前账号，不会回传浏览器或泄露给其他成员。</p>
            </form>
          ) : (
            <CartoonLoading compact text="正在读取个人微信公众号配置，请稍等…" />
          )}
        </Card>
      </div>
    </>
  );
}
