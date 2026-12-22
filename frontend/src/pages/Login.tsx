import { useState, type FormEvent } from "react";
import { AlertCircle, ArrowRight } from "lucide-react";
import { post, type Row } from "../api";
import { Field, getError } from "../components/ui";
import {
  CAREER_STAGE_LIST,
  CareerStageIcon,
  getCareerStageMeta,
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

  const chosenMeta = selectedStage ? getCareerStageMeta(selectedStage) : null;

  return (
    <div className="simple-login">
      <section className="login-panel">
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
              <label htmlFor="login-career-stage-select">
                当前职业资历阶段
                {stageRequired ? <strong className="login-stage-req-tag">请先选择</strong> : "（匹配专属老板人设）"}
              </label>
              <small className={stageRequired ? "login-stage-req-hint" : "muted"}>
                {stageRequired ? (
                  <>
                    <AlertCircle size={13} /> 该账号尚未设定老板人设，请先在下拉框中选择资历阶段后再进入工作台
                  </>
                ) : (
                  "已有老板设定可直接登录（系统自动评估资历）；未设定账号需先选择"
                )}
              </small>
            </div>
            <select
              id="login-career-stage-select"
              className="login-stage-select"
              aria-label="选择职业资历阶段"
              value={selectedStage || ""}
              disabled={busy}
              onChange={(e) => {
                const val = (e.target.value || "") as CareerStageId | "";
                setSelectedStage(val || null);
                setStageRequired(false);
                setError("");
              }}
            >
              <option value="">请选择职业资历阶段（已有老板设定可留空直接登录）</option>
              {CAREER_STAGE_LIST.map((stage) => (
                <option key={stage.id} value={stage.id}>
                  Lv.{stage.level} {stage.label} · {stage.personaMode}
                </option>
              ))}
            </select>
            {chosenMeta && (
              <div className={`login-stage-preview tone-${chosenMeta.badgeTone}`}>
                <div className="login-stage-preview-top">
                  <span className="login-stage-icon">
                    <CareerStageIcon stage={chosenMeta.id} size={14} />
                  </span>
                  <strong>Lv.{chosenMeta.level} {chosenMeta.label}</strong>
                  <span className="login-stage-mode">{chosenMeta.personaMode}</span>
                </div>
                <small>{chosenMeta.summary}</small>
              </div>
            )}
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
