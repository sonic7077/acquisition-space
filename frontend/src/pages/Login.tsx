import { useState, type FormEvent } from "react";
import { ArrowRight, Check } from "lucide-react";
import { post, type Row } from "../api";
import { Field, getError } from "../components/ui";
import {
  CAREER_STAGE_LIST,
  CareerStageIcon,
  type CareerStageId,
} from "../components/CareerStageKit";

export default function Login({
  onLogin,
}: {
  onLogin: (u: Row, selectedStage?: CareerStageId | null) => void;
}) {
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [selectedStage, setSelectedStage] = useState<CareerStageId | null>(null);

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setBusy(true);
    setError("");
    const form = new FormData(e.currentTarget);
    try {
      const payload: Record<string, unknown> = {
        username: form.get("username"),
        password: form.get("password"),
      };
      if (selectedStage) {
        payload.career_stage = selectedStage;
      }
      onLogin(await post("/auth/login", payload), selectedStage);
    } catch (e) {
      setError(getError(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="simple-login">
      <section className="login-panel login-panel-wide">
        <div className="login-brand">
          <span className="brand-icon">获</span>
          <h1>获客空间</h1>
        </div>
        <h2>账号登录</h2>
        <form onSubmit={submit}>
          <Field label="用户名">
            <input name="username" autoComplete="username" placeholder="请输入用户名" required />
          </Field>
          <Field label="密码">
            <input name="password" type="password" autoComplete="current-password" placeholder="请输入密码" required />
          </Field>

          <div className="login-stage-section">
            <div className="login-stage-head">
              <span>当前职业资历阶段（可选 · 匹配专属老板人设）</span>
              <small className="muted">
                {selectedStage ? "再次点击可取消，沿用账号历史设定" : "不选则沿用上次设定；后续随内容沉淀自动升级"}
              </small>
            </div>
            <div className="login-stage-grid" role="radiogroup" aria-label="选择职业资历阶段">
              {CAREER_STAGE_LIST.map((stage) => {
                const active = selectedStage === stage.id;
                return (
                  <button
                    key={stage.id}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    disabled={busy}
                    className={`login-stage-card tone-${stage.badgeTone}${active ? " is-selected" : ""}`}
                    onClick={() => setSelectedStage((cur) => (cur === stage.id ? null : stage.id))}
                  >
                    <div className="login-stage-card-top">
                      <span className="login-stage-icon">
                        <CareerStageIcon stage={stage.id} size={15} />
                      </span>
                      <strong>{stage.label}</strong>
                      <span className="login-stage-lv">Lv.{stage.level}</span>
                      {active && <Check size={14} className="login-stage-check" />}
                    </div>
                    <span className="login-stage-mode">{stage.personaMode}</span>
                    <small>{stage.tagline}</small>
                  </button>
                );
              })}
            </div>
          </div>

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
