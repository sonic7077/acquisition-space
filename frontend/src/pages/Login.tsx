import { useState, type FormEvent } from "react";
import { ArrowRight } from "lucide-react";
import { post, type Row } from "../api";
import { Field, getError } from "../components/ui";

export default function Login({
  onLogin,
  notice = "",
}: {
  onLogin: (u: Row) => void;
  notice?: string;
}) {
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [dismissNotice, setDismissNotice] = useState(false);

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setBusy(true);
    setError("");
    const form = new FormData(e.currentTarget);
    try {
      const user = await post("/auth/login", {
        username: form.get("username"),
        password: form.get("password"),
      });
      onLogin(user);
    } catch (err) {
      setError(getError(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="simple-login">
      <section className="login-panel">
        <div className="login-brand">
          <span className="brand-icon">获</span>
          <h1>获客空间</h1>
        </div>
        <h2>账号登录</h2>
        {notice && !dismissNotice && !error && (
          <p
            role="status"
            style={{
              margin: "0 0 14px",
              padding: "10px 12px",
              borderRadius: 10,
              fontSize: 13,
              lineHeight: 1.5,
              color: "#92400e",
              background: "#fffbeb",
              border: "1px solid #fde68a",
            }}
          >
            {notice}
          </p>
        )}
        <form onSubmit={submit} data-no-draft-cache="true">
          <Field label="用户名">
            <input
              name="username"
              autoComplete="username"
              placeholder="请输入用户名"
              required
              onChange={() => {
                if (error) setError("");
                if (!dismissNotice) setDismissNotice(true);
              }}
            />
          </Field>
          <Field label="密码">
            <input
              name="password"
              type="password"
              autoComplete="current-password"
              placeholder="请输入密码"
              required
            />
          </Field>

          {error && (
            <p className="error-text" role="alert">
              {error}
            </p>
          )}
          <button type="submit" className="primary full" disabled={busy}>
            {busy ? "正在登录…" : "进入工作台"}
            <ArrowRight size={17} />
          </button>
        </form>
      </section>
    </div>
  );
}
