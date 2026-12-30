import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { Loader2, Mic, RefreshCw, ShieldCheck } from "lucide-react";
import { api, post, type Row } from "../api";
import { Field, getError } from "../components/ui";
import type { Ctx } from "../context";
import { toChanjingPreviewProxyUrl } from "../utils/chanjingPreviewUrl";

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
  audio_verified?: boolean;
  common_voices: ChanjingVoiceItem[];
  custom_voices: ChanjingVoiceItem[];
  has_more_custom?: boolean;
};

const SYS_PENDING_CLONE_KEY = "acq.sys_chanjing_pending_clone";

function readSysPendingClone(): { id: string; name: string } | null {
  try {
    const raw = window.sessionStorage.getItem(SYS_PENDING_CLONE_KEY);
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

function writeSysPendingClone(value: { id: string; name: string } | null) {
  try {
    if (value) window.sessionStorage.setItem(SYS_PENDING_CLONE_KEY, JSON.stringify(value));
    else window.sessionStorage.removeItem(SYS_PENDING_CLONE_KEY);
  } catch {
    // ignore storage errors
  }
}

export default function ChanjingAudioSettings({
  framevideoConfig,
  run,
  onSettingsUpdated,
}: {
  framevideoConfig?: Row;
  run: Ctx["run"];
  onSettingsUpdated: (next: Row) => void;
}) {
  const [checking, setChecking] = useState(false);
  const [checkMsg, setCheckMsg] = useState<{ text: string; error?: boolean } | null>(null);
  const [loadingVoices, setLoadingVoices] = useState(false);
  const [catalog, setCatalog] = useState<VoiceCatalogResponse | null>(null);
  const [catalogError, setCatalogError] = useState("");
  const [bindingId, setBindingId] = useState("");

  // OpenAPI voice clone state (source=0 -> works for both animation + digital human)
  const [cloneFile, setCloneFile] = useState<File | undefined>(undefined);
  const [cloneName, setCloneName] = useState("");
  const [cloneModel, setCloneModel] = useState("cicada2.0");
  const [cloneAuthorized, setCloneAuthorized] = useState(false);
  const [cloning, setCloning] = useState(false);
  const [cloneMsg, setCloneMsg] = useState<{ text: string; error?: boolean } | null>(null);
  const [pendingClone, setPendingCloneState] = useState<{ id: string; name: string } | null>(readSysPendingClone);
  const cloneFileRef = useRef<HTMLInputElement>(null);
  const autoLoadedAppRef = useRef<string>("");
  const autoBindingRef = useRef<string>("");
  const pendingCloneRef = useRef(pendingClone);
  pendingCloneRef.current = pendingClone;
  const callbacksRef = useRef({ run, onSettingsUpdated });
  callbacksRef.current = { run, onSettingsUpdated };

  const setPendingClone = useCallback((next: { id: string; name: string } | null) => {
    pendingCloneRef.current = next;
    setPendingCloneState(next);
    writeSysPendingClone(next);
  }, []);

  const appId = String(framevideoConfig?.app_id || "").trim();
  const hasCreds = Boolean(appId && framevideoConfig?.secret_key_configured);
  const audioVerified = Boolean(
    framevideoConfig?.audio_verified &&
      (!framevideoConfig?.audio_verified_app_id || framevideoConfig.audio_verified_app_id === appId) &&
      Number(framevideoConfig?.audio_common_count || 0) + Number(framevideoConfig?.audio_custom_count || 0) > 0,
  );
  const commonCount = Number(framevideoConfig?.audio_common_count || 0);
  const customCount = Number(framevideoConfig?.audio_custom_count || 0);
  const activeVoiceId = String(framevideoConfig?.voice_id || "").trim();
  const activeVoiceName = String(framevideoConfig?.voice_name || "").trim();
  const activeVoiceSource = Number(framevideoConfig?.voice_source) === 1 ? 1 : 0;

  const refreshSettings = useCallback(async () => {
    try {
      callbacksRef.current.onSettingsUpdated(await api<Row>("/settings"));
    } catch {
      // ignore transient refresh failure
    }
  }, []);

  const bindDefaultVoice = useCallback(async (item: ChanjingVoiceItem) => {
    setBindingId(item.id);
    try {
      await callbacksRef.current.run(async () => {
        const next = await api<Row>("/settings", {
          method: "PUT",
          body: JSON.stringify({
            framevideo: {
              voice_id: item.id,
              voice_name: item.name,
              voice_source: item.source,
            },
          }),
        });
        callbacksRef.current.onSettingsUpdated(next);
      }, `已将「${item.name}」设为默认禅境音色`);
      return true;
    } catch {
      return false;
    } finally {
      setBindingId("");
    }
  }, []);

  const reconcilePendingClone = useCallback(
    (res: VoiceCatalogResponse | null) => {
      const pending = pendingCloneRef.current;
      if (!pending || !res) return;
      const list = res.custom_voices || [];
      const hit = list.find((v) => v.id === pending.id);
      if (hit?.ready && autoBindingRef.current !== hit.id) {
        autoBindingRef.current = hit.id;
        setPendingClone(null);
        setCloneMsg({ text: `定制音色「${hit.name}」制作完成，正在自动设为默认禅境音色…` });
        void bindDefaultVoice({ ...hit, source: 0 }).then((ok) => {
          if (ok) {
            setCloneMsg({ text: `定制音色「${hit.name}」制作完成并已自动设为默认，可直接用于动画方案与数字人口播。` });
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
    [bindDefaultVoice, setPendingClone],
  );

  const loadVoices = useCallback(
    async ({ silent = false }: { silent?: boolean } = {}) => {
      if (!silent) {
        setLoadingVoices(true);
        setCatalogError("");
      }
      try {
        const res = await api<VoiceCatalogResponse>("/settings/chanjing-audio/voices?page=1", {
          cache: "no-store",
        });
        setCatalog(res);
        if (!silent) await refreshSettings();
        reconcilePendingClone(res);
        return res;
      } catch (failure) {
        if (!silent) setCatalogError(getError(failure));
        return null;
      } finally {
        if (!silent) setLoadingVoices(false);
      }
    },
    [reconcilePendingClone, refreshSettings],
  );

  // Auto-load voices on mount whenever credentials are verified so voices stay visible after refresh
  useEffect(() => {
    if (!hasCreds) {
      autoLoadedAppRef.current = "";
      setCatalog(null);
      return;
    }
    const key = `${appId}:${audioVerified ? "1" : "0"}`;
    if ((audioVerified || Boolean(pendingCloneRef.current)) && autoLoadedAppRef.current !== key) {
      autoLoadedAppRef.current = key;
      void loadVoices({ silent: false });
    }
  }, [hasCreds, appId, audioVerified, loadVoices]);

  const hasProcessingVoice = Boolean(
    pendingClone ||
      (catalog?.custom_voices || []).some((v) => v.status === 0 || v.status === 1),
  );

  useEffect(() => {
    if (!hasCreds || !hasProcessingVoice) return;
    let cancelled = false;
    let ticks = 0;
    const timer = window.setInterval(() => {
      ticks += 1;
      if (ticks > 45) {
        window.clearInterval(timer);
        setPendingClone(null);
        return;
      }
      void loadVoices({ silent: true }).then(() => {
        if (cancelled) return;
      });
    }, 4000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [hasCreds, hasProcessingVoice, loadVoices, setPendingClone]);

  async function testAudioConnection() {
    setChecking(true);
    setCheckMsg({ text: "正在通过禅境 API 检测音频开通状态与可用音色…" });
    try {
      const res = (await post("/settings/chanjing-audio/check", {})) as {
        ok: boolean;
        audio_verified?: boolean;
        common_count?: number;
        custom_count?: number;
      };
      await refreshSettings();
      setCheckMsg({
        text: res.audio_verified
          ? `禅境音频已通过 API 测试开通（公共音色 ${res.common_count ?? 0} 个 · 可用定制音色 ${res.custom_count ?? 0} 个），勾选上方「启用数字人」后即可在视频生成配音中选用。`
          : "禅境接口已连通，但当前账号暂未返回可用音色。",
        error: !res.audio_verified,
      });
      if (res.audio_verified) {
        void loadVoices();
      }
    } catch (failure) {
      setCheckMsg({ text: getError(failure), error: true });
    } finally {
      setChecking(false);
    }
  }

  async function clearDefaultVoice() {
    setBindingId("__clear__");
    try {
      await run(async () => {
        const next = await api<Row>("/settings", {
          method: "PUT",
          body: JSON.stringify({
            framevideo: {
              voice_id: "",
              voice_name: "",
              voice_source: 0,
            },
          }),
        });
        onSettingsUpdated(next);
      }, "已恢复自动匹配禅境中文公共音色");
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
      const res = await api<{ voice_id: string; voice_name?: string; message?: string }>("/settings/chanjing-audio/clone", {
        method: "POST",
        body: form,
      });
      const newName = res.voice_name || cloneName.trim() || res.voice_id;
      setCloneFile(undefined);
      setCloneName("");
      setCloneAuthorized(false);
      if (cloneFileRef.current) cloneFileRef.current.value = "";
      setPendingClone({ id: res.voice_id, name: newName });
      setCloneMsg({
        text: `已提交禅境 OpenAPI 定制音色「${newName}」（ID: ${res.voice_id}），系统正在自动刷新制作进度，制作完成后将自动设为默认禅境音色（约需 15–60 秒）。`,
      });
      await loadVoices();
    } catch (failure) {
      setCloneMsg({ text: getError(failure), error: true });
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
    <section className="schema-preview" data-testid="chanjing-audio-panel">
      <h3>禅境数字音频（共用当前数字人凭证）</h3>
      <p className="muted" style={{ fontSize: 12.5, lineHeight: 1.6 }}>
        无需单独配置密钥；点击上方「测试连接」或下方「测试并开通禅境音频」，通过 API 校验确认当前账号已开通且存在可用音色后，即可在待发布任务的视频生成「配音」选项中使用禅境音频。
      </p>
      <p role="status" style={{ fontSize: 13 }}>
        音频开通状态：
        {audioVerified ? (
          <strong style={{ color: "#15803d" }}>
            已通过 API 测试开通（公共音色 {commonCount} 个 · 定制音色 {customCount} 个）
          </strong>
        ) : hasCreds ? (
          <strong style={{ color: "#b45309" }}>待测试开通（请先测试连接确认可用音色）</strong>
        ) : (
          <strong className="muted">尚未配置数字人凭证</strong>
        )}
      </p>
      <p style={{ fontSize: 13 }}>
        默认禅境音色：
        <strong>
          {activeVoiceId
            ? `${activeVoiceName || activeVoiceId}（${
                activeVoiceSource === 1
                  ? "蝉镜主站音色 · 仅支持数字人口播"
                  : activeVoiceId.startsWith("C-")
                    ? "OpenAPI 定制音色 · 全方案可用"
                    : "公共音色 · 全方案可用"
              }）`
            : "自动匹配中文公共音色（全方案可用，也可在视频生成时直接选禅境公共男声 / 女声）"}
        </strong>
      </p>
      {activeVoiceId && activeVoiceSource === 1 && (
        <p className="muted" style={{ fontSize: 12, color: "#b45309", marginTop: -4 }}>
          提示：当前默认音色为蝉镜主站个人音色（source=1），蝉镜开放平台仅支持在「数字人口播」直出使用，动画方案（独立语音合成）不支持主站音色；若需动画方案使用本人声音，请展开下方上传 30 秒以上录音克隆 OpenAPI 定制音色，或切换为公共音色。
        </p>
      )}
      <div className="button-row" style={{ flexWrap: "wrap", gap: 8 }}>
        <button type="button" disabled={checking || !hasCreds} onClick={() => void testAudioConnection()}>
          {checking ? <Loader2 size={14} className="spin" /> : <ShieldCheck size={14} />}
          {checking ? "正在检测…" : "测试并开通禅境音频"}
        </button>
        <button type="button" disabled={loadingVoices || !hasCreds} onClick={() => void loadVoices()}>
          {loadingVoices ? <Loader2 size={14} className="spin" /> : <RefreshCw size={14} />}
          {loadingVoices ? "正在读取音色…" : catalog ? "刷新禅境可用音色" : "查询禅境可用音色"}
        </button>
        {activeVoiceId && (
          <button
            type="button"
            className="text-button"
            disabled={bindingId === "__clear__"}
            onClick={() => void clearDefaultVoice()}
          >
            恢复自动匹配公共音色
          </button>
        )}
      </div>

      {checkMsg && (
        <p
          role={checkMsg.error ? "alert" : "status"}
          className={checkMsg.error ? "error-text" : "muted"}
          style={!checkMsg.error ? { color: "#15803d", fontWeight: 500 } : undefined}
        >
          {checkMsg.text}
        </p>
      )}
      {cloneMsg ? (
        <p
          role={cloneMsg.error ? "alert" : "status"}
          className={cloneMsg.error ? "error-text" : "muted"}
          style={!cloneMsg.error ? { color: "#15803d", fontWeight: 500, display: "flex", alignItems: "center", gap: 6 } : undefined}
        >
          {pendingClone && !cloneMsg.error && <Loader2 size={14} className="spin" />}
          <span>{cloneMsg.text}</span>
        </p>
      ) : pendingClone ? (
        <p
          role="status"
          className="muted"
          style={{ color: "#15803d", fontWeight: 500, display: "flex", alignItems: "center", gap: 6 }}
        >
          <Loader2 size={14} className="spin" />
          <span>正在自动监测新克隆音色「{pendingClone.name}」的制作进度，完成后将自动设为默认禅境音色…</span>
        </p>
      ) : null}
      {catalogError && (
        <p role="alert" className="error-text">
          {catalogError}
        </p>
      )}

      {hasCreds && (
        <details style={{ marginTop: 12, padding: "10px 12px", borderRadius: 8, border: "1px solid #e2e8f0", background: "#fff" }}>
          <summary style={{ cursor: "pointer", fontWeight: 600, fontSize: 13 }}>
            <Mic size={13} style={{ verticalAlign: "-2px", marginRight: 5 }} />
            上传录音克隆 OpenAPI 禅境定制音色（支持动画方案 + 数字人口播）
          </summary>
          <form onSubmit={submitClone} className="settings-form" style={{ marginTop: 10 }}>
            <p className="muted" style={{ fontSize: 12, lineHeight: 1.6, margin: 0 }}>
              通过蝉镜开放平台接口创建的定制音色（<code>source=0</code>，ID 以 <code>C-Audio-</code> 开头）可同时用于<strong>动画方案</strong>和<strong>数字人口播</strong>。请上传 30 秒至 5 分钟安静清晰的 MP3 / WAV / M4A 录音（有效说话时长 ≥ 10 秒）；按蝉镜开放平台应用档位计费（0–80 蝉豆/次）。提交后系统会自动轮询制作进度并在完成后自动设为默认。
            </p>
            <Field label="声音名称">
              <input
                value={cloneName}
                maxLength={40}
                disabled={cloning}
                placeholder="例如：张总口播音色"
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
          正在加载禅境定制音色与公共音色列表…
        </p>
      )}

      {catalog && (
        <div style={{ display: "grid", gap: 14, marginTop: 12 }}>
          <div>
            <strong style={{ fontSize: 13 }}>
              OpenAPI 定制音色（全方案可用 · {openapiCustomVoices.length}）
            </strong>
            {openapiCustomVoices.length === 0 ? (
              <p className="muted" style={{ fontSize: 12, marginTop: 4 }}>
                当前暂无 OpenAPI 渠道定制音色（<code>source=0</code>）；可展开上方上传 30 秒以上录音克隆，或直接选用下方公共音色。
              </p>
            ) : (
              <div style={{ display: "grid", gap: 8, marginTop: 8 }}>
                {openapiCustomVoices.map((v) => {
                  const isCurrent = activeVoiceId === v.id;
                  const isBuilding = v.status === 0 || v.status === 1;
                  return (
                    <div
                      key={`openapi-${v.id}`}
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
                          {isCurrent ? "（当前默认）" : ""}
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
                          onClick={() => void bindDefaultVoice({ ...v, source: 0 })}
                        >
                          {isCurrent ? "已设为默认" : isBuilding ? "制作中…" : bindingId === v.id ? "保存中…" : "设为默认音色"}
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
                  const isCurrent = activeVoiceId === v.id;
                  return (
                    <div
                      key={`mainsite-${v.id}`}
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
                          {isCurrent ? "（当前默认）" : ""}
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
                          onClick={() => void bindDefaultVoice({ ...v, source: 1 })}
                        >
                          {isCurrent ? "已设为默认" : bindingId === v.id ? "保存中…" : "设为默认音色"}
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          <div>
            <strong style={{ fontSize: 13 }}>禅境公共音色（全方案可用 · {catalog.common_voices.length}）</strong>
            {catalog.common_voices.length === 0 ? (
              <p className="muted" style={{ fontSize: 12, marginTop: 4 }}>
                当前账号未返回公共音色。
              </p>
            ) : (
              <div style={{ display: "grid", gap: 8, marginTop: 8, maxHeight: 320, overflowY: "auto" }}>
                {catalog.common_voices.map((v) => {
                  const isCurrent = activeVoiceId === v.id;
                  const genderTag = v.gender === "male" ? "男声" : v.gender === "female" ? "女声" : "";
                  return (
                    <div
                      key={`common-${v.id}`}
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
                          {isCurrent ? "（当前默认）" : ""}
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
                          onClick={() => void bindDefaultVoice({ ...v, source: 0 })}
                        >
                          {isCurrent ? "已设为默认" : bindingId === v.id ? "保存中…" : "设为默认音色"}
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
