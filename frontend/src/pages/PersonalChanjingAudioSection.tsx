import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { ExternalLink, Loader2, Mic, RefreshCw, ShieldCheck } from "lucide-react";
import { api, post } from "../api";
import { Field, getError } from "../components/ui";
import { toChanjingPreviewProxyUrl } from "../utils/chanjingPreviewUrl";

export type PersonalChanjingVoiceBinding = {
  id: string;
  name: string;
  source: 0 | 1;
  voice_channel?: "common" | "openapi" | "main_site";
  preview_url?: string;
};

export type PersonalChanjingAudioStatus = {
  verified: boolean;
  common_count: number;
  custom_count: number;
  credential_source: "personal" | "system" | "none";
  system_default_voice?: { id: string; name: string; source: 0 | 1 } | null;
};

type ChanjingVoiceItem = {
  id: string;
  name: string;
  gender?: string;
  lang?: string;
  model_type?: string;
  source: 0 | 1;
  voice_channel?: "common" | "openapi" | "main_site";
  tts_supported?: boolean;
  ready: boolean;
  status?: number;
  reason?: string;
  preview_url?: string;
};

type VoiceCatalogResponse = {
  credential_source: "personal" | "system" | "none";
  audio_verified?: boolean;
  common_voices: ChanjingVoiceItem[];
  custom_voices: ChanjingVoiceItem[];
  has_more_custom?: boolean;
};

const PENDING_CLONE_STORAGE_KEY = "acq.my_chanjing_pending_clone";

function readPendingClone(): { id: string; name: string } | null {
  try {
    const raw = window.sessionStorage.getItem(PENDING_CLONE_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (parsed && typeof parsed.id === "string" && parsed.id) {
      return { id: parsed.id, name: String(parsed.name || parsed.id) };
    }
  } catch {
    // ignore storage errors
  }
  return null;
}

function writePendingClone(value: { id: string; name: string } | null) {
  try {
    if (value) window.sessionStorage.setItem(PENDING_CLONE_STORAGE_KEY, JSON.stringify(value));
    else window.sessionStorage.removeItem(PENDING_CLONE_STORAGE_KEY);
  } catch {
    // ignore storage errors
  }
}

export default function PersonalChanjingAudioSection({
  credentialSource,
  audioStatus,
  voice,
  onRefreshState,
  onVoiceChanged,
  notify,
}: {
  credentialSource: "personal" | "system" | "none";
  audioStatus?: PersonalChanjingAudioStatus;
  voice: PersonalChanjingVoiceBinding | null;
  onRefreshState: () => void;
  onVoiceChanged: (next: PersonalChanjingVoiceBinding | null) => void;
  notify: (msg: string) => void;
}) {
  const [checking, setChecking] = useState(false);
  const [checkMsg, setCheckMsg] = useState<{ text: string; error?: boolean } | null>(null);
  const [loadingVoices, setLoadingVoices] = useState(false);
  const [catalog, setCatalog] = useState<VoiceCatalogResponse | null>(null);
  const [customPage, setCustomPage] = useState(1);
  const [catalogError, setCatalogError] = useState("");
  const [customConfirmed, setCustomConfirmed] = useState(false);
  const [highlightConfirm, setHighlightConfirm] = useState(false);
  const [bindingId, setBindingId] = useState("");
  const [bindMsg, setBindMsg] = useState<{ text: string; error?: boolean } | null>(null);

  // OpenAPI voice clone state (source=0 -> works in both animation + digital human)
  const [cloneFile, setCloneFile] = useState<File | undefined>(undefined);
  const [cloneName, setCloneName] = useState("");
  const [cloneModel, setCloneModel] = useState("cicada2.0");
  const [cloneAuthorized, setCloneAuthorized] = useState(false);
  const [cloning, setCloning] = useState(false);
  const [cloneMsg, setCloneMsg] = useState<{ text: string; error?: boolean } | null>(null);
  const [pendingClone, setPendingCloneState] = useState<{ id: string; name: string } | null>(readPendingClone);
  const cloneFileRef = useRef<HTMLInputElement>(null);
  const confirmRef = useRef<HTMLLabelElement>(null);
  const autoLoadedSourceRef = useRef<string>("");
  const autoBindingRef = useRef<string>("");
  const customConfirmedRef = useRef(customConfirmed);
  customConfirmedRef.current = customConfirmed;
  const pendingCloneRef = useRef(pendingClone);
  pendingCloneRef.current = pendingClone;
  const callbacksRef = useRef({ onRefreshState, onVoiceChanged, notify });
  callbacksRef.current = { onRefreshState, onVoiceChanged, notify };

  const setPendingClone = useCallback((next: { id: string; name: string } | null) => {
    pendingCloneRef.current = next;
    setPendingCloneState(next);
    writePendingClone(next);
  }, []);

  const hasEffectiveCreds = credentialSource !== "none";
  const verified = Boolean(audioStatus?.verified);
  const commonCount = Number(audioStatus?.common_count || 0);
  const customCount = Number(audioStatus?.custom_count || 0);
  const sysDefault = audioStatus?.system_default_voice || null;

  const bindVoice = useCallback(
    async (item: ChanjingVoiceItem, { forceConfirm = false }: { forceConfirm?: boolean } = {}) => {
      const channel =
        item.voice_channel || (item.source === 1 ? "main_site" : item.id.startsWith("C-") ? "openapi" : "common");
      const isCustom = channel === "openapi" || channel === "main_site";
      const isConfirmed = forceConfirm || customConfirmedRef.current;
      if (isCustom && !isConfirmed) {
        setHighlightConfirm(true);
        setBindMsg({ text: "请先勾选下方「我确认所选定制音色为本人在禅境完成授权克隆的声音」，再点击绑定。", error: true });
        confirmRef.current?.scrollIntoView({ behavior: "smooth", block: "center" });
        return false;
      }
      setHighlightConfirm(false);
      setBindingId(item.id);
      setBindMsg(null);
      try {
        const res = await api<{ voice: PersonalChanjingVoiceBinding }>("/my/chanjing-settings/voice", {
          method: "PUT",
          body: JSON.stringify({
            voice_id: item.id,
            voice_source: channel === "main_site" ? 1 : 0,
            voice_channel: channel,
            confirmed: isCustom ? isConfirmed : true,
          }),
        });
        callbacksRef.current.onVoiceChanged(res.voice);
        callbacksRef.current.onRefreshState();
        const okText = `已绑定我的禅境声音：${res.voice.name}`;
        setBindMsg({ text: okText });
        callbacksRef.current.notify(okText);
        return true;
      } catch (err) {
        setBindMsg({ text: getError(err), error: true });
        return false;
      } finally {
        setBindingId("");
      }
    },
    [],
  );

  const reconcilePendingClone = useCallback(
    (res: VoiceCatalogResponse | null) => {
      const pending = pendingCloneRef.current;
      if (!pending || !res) return;
      const list = res.custom_voices || [];
      const hit = list.find((v) => v.id === pending.id);
      if (hit?.ready && autoBindingRef.current !== hit.id) {
        autoBindingRef.current = hit.id;
        setPendingClone(null);
        setCustomConfirmed(true);
        setCloneMsg({ text: `定制音色「${hit.name}」制作完成，正在自动绑定为你的禅境声音…` });
        void bindVoice({ ...hit, source: 0, voice_channel: "openapi" }, { forceConfirm: true }).then((ok) => {
          if (ok) {
            setCloneMsg({ text: `定制音色「${hit.name}」制作完成并已自动绑定，可直接用于动画方案与数字人口播。` });
          }
        });
      } else if (hit && hit.status !== 0 && hit.status !== 1 && !hit.ready) {
        setPendingClone(null);
        setCloneMsg({
          text: `定制音色「${hit.name}」制作失败：${hit.reason || "请检查录音时长（30 秒–5 分钟）和清晰度后重试"}`,
          error: true,
        });
      }
    },
    [bindVoice, setPendingClone],
  );

  const loadVoices = useCallback(
    async (page = 1, { silent = false }: { silent?: boolean } = {}) => {
      if (!silent) {
        setLoadingVoices(true);
        setCatalogError("");
      }
      try {
        const res = await api<VoiceCatalogResponse>(`/my/chanjing-settings/voices?page=${page}`, {
          cache: "no-store",
        });
        setCatalog(res);
        setCustomPage(page);
        if (!silent) callbacksRef.current.onRefreshState();
        reconcilePendingClone(res);
        return res;
      } catch (err) {
        if (!silent) setCatalogError(getError(err));
        return null;
      } finally {
        if (!silent) setLoadingVoices(false);
      }
    },
    [reconcilePendingClone],
  );

  // Auto-load voice catalog on mount / credential activation so voices never vanish after page refresh
  useEffect(() => {
    if (!hasEffectiveCreds) {
      autoLoadedSourceRef.current = "";
      setCatalog(null);
      return;
    }
    const key = `${credentialSource}:${verified ? "1" : "0"}`;
    if ((verified || Boolean(pendingCloneRef.current)) && autoLoadedSourceRef.current !== key) {
      autoLoadedSourceRef.current = key;
      void loadVoices(1, { silent: false });
    }
  }, [hasEffectiveCreds, credentialSource, verified, loadVoices]);

  // Auto-poll while any OpenAPI/custom voice is still building (status 0 or 1),
  // and auto-bind the newly cloned voice as soon as it becomes ready!
  const hasProcessingVoice = Boolean(
    pendingClone ||
      (catalog?.custom_voices || []).some((v) => v.status === 0 || v.status === 1),
  );

  useEffect(() => {
    if (!hasEffectiveCreds || !hasProcessingVoice) return;
    let cancelled = false;
    let ticks = 0;
    const timer = window.setInterval(() => {
      ticks += 1;
      if (ticks > 45) {
        window.clearInterval(timer);
        setPendingClone(null);
        return;
      }
      void loadVoices(customPage, { silent: true }).then(() => {
        if (cancelled) return;
      });
    }, 4000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [hasEffectiveCreds, hasProcessingVoice, customPage, loadVoices, setPendingClone]);

  async function testAudioConnection() {
    setChecking(true);
    setCheckMsg({ text: "正在通过禅境 API 检测音频开通状态与可用音色…" });
    try {
      const res = (await post("/my/chanjing-settings/audio/check", {})) as {
        ok: boolean;
        audio_verified?: boolean;
        common_count?: number;
        custom_count?: number;
      };
      onRefreshState();
      setCheckMsg({
        text: res.audio_verified
          ? `禅境音频已通过 API 测试开通（公共音色 ${res.common_count ?? 0} 个 · 可用定制音色 ${res.custom_count ?? 0} 个），现可在视频生成「配音」中选用禅境音频并绑定个人声音。`
          : "禅境接口已连通，但当前账号暂未返回可用音色。",
        error: !res.audio_verified,
      });
      if (res.audio_verified) {
        void loadVoices(1);
      }
    } catch (err) {
      setCheckMsg({ text: getError(err), error: true });
    } finally {
      setChecking(false);
    }
  }

  async function unbindVoice() {
    setBindingId("__unbind__");
    setBindMsg(null);
    try {
      await api<{ voice: null }>("/my/chanjing-settings/voice", { method: "DELETE" });
      onVoiceChanged(null);
      onRefreshState();
      const okText = "已解除个人禅境声音绑定";
      setBindMsg({ text: okText });
      notify(okText);
    } catch (err) {
      setBindMsg({ text: getError(err), error: true });
    } finally {
      setBindingId("");
    }
  }

  async function submitClone(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!cloneFile || !cloneAuthorized || cloning) return;
    setCloning(true);
    setCloneMsg({ text: "正在上传录音并提交禅境 OpenAPI 声音克隆任务…" });
    try {
      const form = new FormData();
      form.append("reference_audio", cloneFile);
      form.append("voice_name", cloneName.trim());
      form.append("model_type", cloneModel);
      form.append("authorized", "true");
      const res = await api<{ voice_id: string; voice_name?: string; message?: string }>("/my/chanjing-settings/voice/clone", {
        method: "POST",
        body: form,
      });
      const newName = res.voice_name || cloneName.trim() || res.voice_id;
      setCloneFile(undefined);
      setCloneName("");
      setCloneAuthorized(false);
      setCustomConfirmed(true);
      setHighlightConfirm(false);
      if (cloneFileRef.current) cloneFileRef.current.value = "";
      setPendingClone({ id: res.voice_id, name: newName });
      setCloneMsg({
        text: `已提交禅境 OpenAPI 定制音色「${newName}」（ID: ${res.voice_id}），系统正在自动刷新制作进度，制作完成后将自动绑定为你的禅境声音（约需 15–60 秒）。`,
      });
      await loadVoices(1);
    } catch (err) {
      setCloneMsg({ text: getError(err), error: true });
    } finally {
      setCloning(false);
    }
  }

  const openapiCustomVoices = (catalog?.custom_voices || []).filter(
    (v) => v.voice_channel === "openapi" || v.source === 0,
  );
  const mainSiteCustomVoices = (catalog?.custom_voices || []).filter(
    (v) => v.voice_channel === "main_site" || (v.voice_channel !== "openapi" && v.source === 1),
  );

  return (
    <section className="schema-preview" data-testid="personal-chanjing-audio-panel">
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
        <h3 style={{ margin: 0 }}>禅境数字音频与个人声音绑定（仅本人可用）</h3>
        <span className={`badge ${credentialSource === "none" ? "" : "good"}`}>
          {credentialSource === "personal"
            ? "当前使用：个人禅境凭证"
            : credentialSource === "system"
              ? "当前使用：平台共享禅境凭证"
              : "未配置禅境凭证"}
        </span>
      </div>
      <p className="muted" style={{ fontSize: 12, lineHeight: 1.6, marginTop: 6 }}>
        与当前数字人凭证共用（支持自有个人禅境凭证，或直接复用管理员已启用的平台禅境凭证）。通过 API 校验确认有可用音色后，可查询并试听 OpenAPI 定制音色、主站个人音色与公共音色，一键绑定为你自己的专属禅境配音（与其他成员严格隔离）。
      </p>

      <div style={{ display: "grid", gap: 6, fontSize: 13 }}>
        <p role="status" style={{ margin: 0 }}>
          音频开通状态：
          {verified ? (
            <strong style={{ color: "#15803d" }}>
              已通过 API 测试开通（公共音色 {commonCount} 个 · 定制音色 {customCount} 个）
            </strong>
          ) : hasEffectiveCreds ? (
            <strong style={{ color: "#b45309" }}>待测试开通（请点击下方「测试并开通禅境音频」检测可用音色）</strong>
          ) : (
            <strong className="muted">尚未配置数字人凭证（请在上方保存个人凭证，或联系管理员启用平台数字人）</strong>
          )}
        </p>
        <p role="status" style={{ margin: 0 }}>
          我的禅境声音：
          {voice ? (
            <strong>
              {voice.name}（
              {voice.source === 1
                ? "主站个人音色 · 仅数字人口播"
                : voice.id.startsWith("C-")
                  ? "OpenAPI 定制音色 · 全方案可用"
                  : "公共音色 · 全方案可用"}
              {" · ID: "}<code>{voice.id}</code>）
            </strong>
          ) : sysDefault ? (
            <span className="muted">
              尚未单独绑定个人声音（当前沿用平台默认：{sysDefault.name}；可在下方绑定你自己的禅境声音）
            </span>
          ) : (
            <span className="muted">尚未绑定个人声音（将自动匹配中文公共音色，可在下方查询并一键绑定）</span>
          )}
        </p>
        {voice && voice.source === 1 && (
          <p className="muted" style={{ fontSize: 12, color: "#b45309", margin: 0 }}>
            提示：主站个人音色（source=1）受蝉镜开放平台限制仅可用于「数字人口播」直出；动画方案需改选公共音色，或展开下方上传 30 秒以上录音克隆 OpenAPI 定制音色。
          </p>
        )}
      </div>

      {voice?.preview_url && (
        <div className="pixel-voice-sample" style={{ marginTop: 8 }}>
          <span className="muted">已绑定声音试听</span>
          <audio
            key={voice.preview_url}
            controls
            preload="metadata"
            src={toChanjingPreviewProxyUrl(voice.preview_url, { voiceId: voice.id, voiceSource: voice.source })}
            style={{ height: 32 }}
          />
        </div>
      )}

      <div className="button-row" style={{ flexWrap: "wrap", gap: 8, marginTop: 10 }}>
        <button
          type="button"
          disabled={checking || !hasEffectiveCreds}
          onClick={() => void testAudioConnection()}
        >
          {checking ? <Loader2 size={14} className="spin" /> : <ShieldCheck size={14} />}
          {checking ? "正在检测…" : "测试并开通禅境音频"}
        </button>
        <button
          type="button"
          disabled={loadingVoices || !hasEffectiveCreds}
          onClick={() => void loadVoices(1)}
        >
          {loadingVoices ? <Loader2 size={14} className="spin" /> : <RefreshCw size={14} />}
          {loadingVoices ? "正在读取音色…" : catalog ? "刷新禅境可用音色" : "查询禅境可用音色"}
        </button>
        {voice && (
          <button
            type="button"
            className="danger"
            disabled={bindingId === "__unbind__"}
            onClick={() => void unbindVoice()}
          >
            {bindingId === "__unbind__" ? "解除中…" : "解除绑定"}
          </button>
        )}
        <a
          href="https://www.chanjing.cc/"
          target="_blank"
          rel="noreferrer"
          style={{ display: "inline-flex", alignItems: "center", gap: 4, fontSize: 12.5, marginLeft: "auto" }}
        >
          前往禅境主站制作本人声音
          <ExternalLink size={12} />
        </a>
      </div>

      {checkMsg && (
        <p
          role={checkMsg.error ? "alert" : "status"}
          className={checkMsg.error ? "error-text" : "muted"}
          style={!checkMsg.error ? { color: "#15803d", fontWeight: 500, marginTop: 8 } : { marginTop: 8 }}
        >
          {checkMsg.text}
        </p>
      )}
      {cloneMsg ? (
        <p
          role={cloneMsg.error ? "alert" : "status"}
          className={cloneMsg.error ? "error-text" : "muted"}
          style={!cloneMsg.error ? { color: "#15803d", fontWeight: 500, marginTop: 8, display: "flex", alignItems: "center", gap: 6 } : { marginTop: 8 }}
        >
          {pendingClone && !cloneMsg.error && <Loader2 size={14} className="spin" />}
          <span>{cloneMsg.text}</span>
        </p>
      ) : pendingClone ? (
        <p
          role="status"
          className="muted"
          style={{ color: "#15803d", fontWeight: 500, marginTop: 8, display: "flex", alignItems: "center", gap: 6 }}
        >
          <Loader2 size={14} className="spin" />
          <span>正在自动监测新克隆音色「{pendingClone.name}」的制作进度，完成后将自动绑定为你的禅境声音…</span>
        </p>
      ) : null}
      {bindMsg && (
        <p
          role={bindMsg.error ? "alert" : "status"}
          className={bindMsg.error ? "error-text" : "muted"}
          style={!bindMsg.error ? { color: "#15803d", fontWeight: 500, marginTop: 8 } : { marginTop: 8 }}
        >
          {bindMsg.text}
        </p>
      )}
      {catalogError && (
        <p role="alert" className="error-text" style={{ marginTop: 8 }}>
          {catalogError}
        </p>
      )}

      {hasEffectiveCreds && (
        <details style={{ marginTop: 12, padding: "10px 12px", borderRadius: 8, border: "1px solid #e2e8f0", background: "#fff" }}>
          <summary style={{ cursor: "pointer", fontWeight: 600, fontSize: 13 }}>
            <Mic size={13} style={{ verticalAlign: "-2px", marginRight: 5 }} />
            上传录音克隆 OpenAPI 禅境定制音色（支持动画方案 + 数字人口播）
          </summary>
          <form onSubmit={submitClone} className="settings-form" style={{ marginTop: 10 }}>
            <p className="muted" style={{ fontSize: 12, lineHeight: 1.6, margin: 0 }}>
              通过蝉镜开放平台创建的定制音色（<code>source=0</code>，ID 以 <code>C-Audio-</code> 开头）可同时用于<strong>动画方案</strong>和<strong>数字人口播</strong>。请上传 30 秒至 5 分钟安静清晰的 MP3 / WAV / M4A 录音（有效说话时长 ≥ 10 秒）；按蝉镜开放平台应用档位计费（0–80 蝉豆/次）。提交后系统会自动轮询制作进度并在完成后自动绑定。
            </p>
            <Field label="声音名称">
              <input
                value={cloneName}
                maxLength={40}
                disabled={cloning}
                placeholder="例如：我的口播声音"
                onChange={(e) => setCloneName(e.target.value)}
              />
            </Field>
            <Field label="克隆模型">
              <select value={cloneModel} disabled={cloning} onChange={(e) => setCloneModel(e.target.value)}>
                <option value="cicada2.0">speech 5.0 蝉镜语音·升级版（推荐 · 高还原）</option>
                <option value="cicada1.0">speech 1.0 蝉镜语音·基础版（稳定）</option>
                <option value="cicada3.0-turbo">speech 2.0 蝉镜语音·保真版（情感丰富）</option>
              </select>
            </Field>
            <Field label="参考录音文件（MP3 / WAV / M4A，30 秒–5 分钟）">
              <input
                ref={cloneFileRef}
                type="file"
                accept=".mp3,.wav,.m4a"
                disabled={cloning}
                onChange={(e) => setCloneFile(e.target.files?.[0])}
              />
            </Field>
            <label className="check-row">
              <input
                type="checkbox"
                checked={cloneAuthorized}
                disabled={cloning}
                onChange={(e) => setCloneAuthorized(e.target.checked)}
              />
              我确认这是本人录音或已获得声音权利人授权，同意提交至蝉镜开放平台克隆
            </label>
            <div className="form-actions start">
              <button
                type="submit"
                className="primary"
                disabled={cloning || !cloneFile || !cloneAuthorized}
              >
                {cloning ? <Loader2 size={14} className="spin" /> : <Mic size={14} />}
                {cloning ? "正在上传并提交克隆…" : "提交 OpenAPI 声音克隆"}
              </button>
            </div>
          </form>
        </details>
      )}

      {loadingVoices && !catalog && (
        <p className="muted" style={{ marginTop: 12, fontSize: 12.5, display: "flex", alignItems: "center", gap: 6 }}>
          <Loader2 size={14} className="spin" />
          正在加载你的禅境定制音色与公共音色列表…
        </p>
      )}

      {catalog && (
        <div style={{ display: "grid", gap: 14, marginTop: 14 }}>
          {(openapiCustomVoices.length > 0 || mainSiteCustomVoices.length > 0) && (
            <label
              ref={confirmRef}
              className="check-row"
              style={{
                margin: 0,
                padding: highlightConfirm ? "8px 10px" : "2px 0",
                borderRadius: 8,
                border: highlightConfirm ? "1.5px solid #dc2626" : "none",
                background: highlightConfirm ? "rgba(220,38,38,0.06)" : "transparent",
              }}
            >
              <input
                type="checkbox"
                checked={customConfirmed}
                disabled={Boolean(bindingId)}
                onChange={(e) => {
                  setCustomConfirmed(e.target.checked);
                  if (e.target.checked) setHighlightConfirm(false);
                }}
              />
              我确认所选定制音色为本人在禅境完成授权克隆的声音
            </label>
          )}

          <div>
            <strong style={{ fontSize: 13 }}>
              OpenAPI 定制音色（全方案可用 · {openapiCustomVoices.length}）
            </strong>
            {openapiCustomVoices.length === 0 ? (
              <p className="muted" style={{ fontSize: 12, marginTop: 4 }}>
                当前暂无 OpenAPI 渠道定制音色；可展开上方上传 30 秒以上录音克隆，或直接选用下方公共音色。
              </p>
            ) : (
              <div style={{ display: "grid", gap: 8, marginTop: 8 }}>
                {openapiCustomVoices.map((v) => {
                  const isCurrent = voice?.id === v.id && voice?.source === 0;
                  const isBuilding = v.status === 0 || v.status === 1;
                  return (
                    <div
                      key={`my-openapi-${v.id}`}
                      style={{
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "space-between",
                        gap: 10,
                        flexWrap: "wrap",
                        padding: "8px 12px",
                        borderRadius: 8,
                        border: isCurrent ? "1.5px solid #2563eb" : "1px solid #e2e8f0",
                        background: isCurrent ? "rgba(37,99,235,0.05)" : "#fff",
                      }}
                    >
                      <div style={{ display: "grid", gap: 2 }}>
                        <span style={{ fontWeight: 600, fontSize: 13, display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                          {v.name}
                          <span className="badge good" style={{ fontSize: 11 }}>动画 + 数字人可用</span>
                          {isBuilding && <span className="badge" style={{ fontSize: 11 }}>制作中（自动刷新）</span>}
                          {isCurrent ? "（当前已绑定）" : ""}
                        </span>
                        <span className="muted" style={{ fontSize: 11.5 }}>
                          ID: {v.id}{v.model_type ? ` · ${v.model_type}` : ""} · {v.ready ? "可用" : v.reason || (isBuilding ? "制作中，完成后自动可用" : "暂不可用")}
                        </span>
                      </div>
                      <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                        {v.preview_url && (
                          <audio controls preload="metadata" src={toChanjingPreviewProxyUrl(v.preview_url, { voiceId: v.id, voiceSource: v.source })} style={{ height: 30, maxWidth: 220 }} />
                        )}
                        <button
                          type="button"
                          className={isCurrent ? "text-button" : "primary"}
                          disabled={!v.ready || isCurrent || bindingId === v.id}
                          onClick={() => void bindVoice({ ...v, source: 0, voice_channel: "openapi" })}
                        >
                          {isCurrent ? "已绑定" : isBuilding ? "制作中…" : bindingId === v.id ? "绑定中…" : "绑定为我的声音"}
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>

          {mainSiteCustomVoices.length > 0 && (
            <div>
              <strong style={{ fontSize: 13 }}>
                蝉镜主站个人音色（仅支持「数字人口播」直出 · {mainSiteCustomVoices.length}）
              </strong>
              <p className="muted" style={{ fontSize: 12, margin: "4px 0 6px" }}>
                蝉镜官方接口限制：主站网页/App 克隆的音色（<code>source=1</code>）仅支持数字人口播视频直出，不支持动画方案独立配音。
              </p>
              <div style={{ display: "grid", gap: 8 }}>
                {mainSiteCustomVoices.map((v) => {
                  const isCurrent = voice?.id === v.id && voice?.source === 1;
                  return (
                    <div
                      key={`my-mainsite-${v.id}`}
                      style={{
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "space-between",
                        gap: 10,
                        flexWrap: "wrap",
                        padding: "8px 12px",
                        borderRadius: 8,
                        border: isCurrent ? "1.5px solid #2563eb" : "1px solid #e2e8f0",
                        background: isCurrent ? "rgba(37,99,235,0.05)" : "#fff",
                      }}
                    >
                      <div style={{ display: "grid", gap: 2 }}>
                        <span style={{ fontWeight: 600, fontSize: 13, display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                          {v.name}
                          <span className="badge" style={{ fontSize: 11, color: "#92400e", background: "#fef3c7" }}>仅数字人口播</span>
                          {isCurrent ? "（当前已绑定）" : ""}
                        </span>
                        <span className="muted" style={{ fontSize: 11.5 }}>
                          ID: {v.id}{v.model_type ? ` · ${v.model_type}` : ""} · {v.ready ? "可用" : v.reason || (v.status === 1 ? "制作中" : "暂不可用")}
                        </span>
                      </div>
                      <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                        {v.preview_url && (
                          <audio controls preload="metadata" src={toChanjingPreviewProxyUrl(v.preview_url, { voiceId: v.id, voiceSource: v.source })} style={{ height: 30, maxWidth: 220 }} />
                        )}
                        <button
                          type="button"
                          className={isCurrent ? "text-button" : "secondary-button"}
                          disabled={!v.ready || isCurrent || bindingId === v.id}
                          onClick={() => void bindVoice({ ...v, source: 1, voice_channel: "main_site" })}
                        >
                          {isCurrent ? "已绑定" : bindingId === v.id ? "绑定中…" : "绑定为我的声音"}
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          {(customPage > 1 || catalog.has_more_custom) && (
            <div className="button-row">
              <button
                type="button"
                disabled={loadingVoices || customPage === 1}
                onClick={() => void loadVoices(customPage - 1)}
              >
                上一页
              </button>
              <button
                type="button"
                disabled={loadingVoices || !catalog.has_more_custom}
                onClick={() => void loadVoices(customPage + 1)}
              >
                下一页
              </button>
            </div>
          )}

          <div>
            <strong style={{ fontSize: 13 }}>禅境公共音色（全方案可用 · {catalog.common_voices.length}）</strong>
            {catalog.common_voices.length === 0 ? (
              <p className="muted" style={{ fontSize: 12, marginTop: 4 }}>
                当前禅境账号未返回公共音色。
              </p>
            ) : (
              <div style={{ display: "grid", gap: 8, marginTop: 8, maxHeight: 320, overflowY: "auto" }}>
                {catalog.common_voices.map((v) => {
                  const isCurrent = voice?.id === v.id && voice?.source === 0;
                  const genderTag = v.gender === "male" ? "男声" : v.gender === "female" ? "女声" : "";
                  return (
                    <div
                      key={`my-common-${v.id}`}
                      style={{
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "space-between",
                        gap: 10,
                        flexWrap: "wrap",
                        padding: "8px 12px",
                        borderRadius: 8,
                        border: isCurrent ? "1.5px solid #2563eb" : "1px solid #e2e8f0",
                        background: isCurrent ? "rgba(37,99,235,0.05)" : "#fff",
                      }}
                    >
                      <div style={{ display: "grid", gap: 2 }}>
                        <span style={{ fontWeight: 600, fontSize: 13 }}>
                          {v.name}
                          {genderTag ? ` · ${genderTag}` : ""}
                          {isCurrent ? "（当前已绑定）" : ""}
                        </span>
                        <span className="muted" style={{ fontSize: 11.5 }}>
                          ID: {v.id}{v.lang ? ` · ${v.lang}` : ""}
                        </span>
                      </div>
                      <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                        {v.preview_url && (
                          <audio controls preload="none" src={toChanjingPreviewProxyUrl(v.preview_url, { voiceId: v.id, voiceSource: v.source })} style={{ height: 30, maxWidth: 220 }} />
                        )}
                        <button
                          type="button"
                          className={isCurrent ? "text-button" : "secondary-button"}
                          disabled={isCurrent || bindingId === v.id}
                          onClick={() => void bindVoice({ ...v, source: 0, voice_channel: "common" })}
                        >
                          {isCurrent ? "已绑定" : bindingId === v.id ? "绑定中…" : "绑定为我的声音"}
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </div>
      )}
    </section>
  );
}
