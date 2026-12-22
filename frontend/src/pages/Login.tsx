import { useState, type FormEvent } from "react";
import { AlertCircle, ArrowRight, Check } from "lucide-react";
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
  const [stageRequired, setStageRequired] = useState(false);

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setBusy(true);
    setError("");
    const form = new FormData(e.currentTarget);
    try {
      const payload: Record<string, unknown> = {
        username: form.get("username"),
        password: form.get("password"),
        enforce_career_stage: true,
      };
      if (selectedStage) {
        payload.career_stage = selectedStage;
      }
      const user = await post("/auth/login", payload);
      setStageRequired(false);
      onLogin(user, selectedStage);
    } catch (err) {
      const typed = err as Error & { code?: string; status?: number };
      if (typed?.code === "CAREER_STAGE_REQUIRED" || typed?.status === 428) {
        setStageRequired(true);
      } else {
        setStageRequired(false);
      }
      setError(getError(err));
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
            <input
              name="username"
              autoComplete="username"
              placeholder="请输入用户名"
              required
              onChange={() => {
                if (stageRequired) {
                  setStageRequired(false);
                  setError("");
                }
              }}
            />
          </Field>
          <Field label="密码">
            <input name="password" type="password" autoComplete="current-password" placeholder="请输入密码" required />
          </Field>

          <div className={`login-stage-section${stageRequired ? " is-required" : ""}`}>
            <div className="login-stage-head">
              <span>
                当前职业资历阶段
                {stageRequired ? <strong className="login-stage-req-tag">请先选择</strong> : "（匹配专属老板人设）"}
              </span>
              <small className={stageRequired ? "login-stage-req-hint" : "muted"}>
                {stageRequired ? (
                  <>
                    <AlertCircle size={13} /> 该账号尚未设定老板人设，请选择 1 个资历阶段后再进入工作台
                  </>
                ) : selectedStage ? (
                  "已选定本次登录资历；再次点击可取消"
                ) : (
                  "已有老板设定可直接登录（系统自动评估资历）；未设定账号需先选择"
                )}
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
                    onClick={() => {
                      setSelectedStage((cur) => (cur === stage.id ? null : stage.id));
                      setStageRequired(false);
                      setError("");
                    }}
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
