import { useState } from "react";
import { ExternalLink, Loader2, RefreshCw, ShieldCheck } from "lucide-react";
import { api, post } from "../api";
import { getError } from "../components/ui";

export type PersonalChanjingVoiceBinding = {
  id: string;
  name: string;
  source: 0 | 1;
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
  source: 0 | 1;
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
  const [bindingId, setBindingId] = useState("");
  const [bindMsg, setBindMsg] = useState<{ text: string; error?: boolean } | null>(null);

  const hasEffectiveCreds = credentialSource !== "none";
  const verified = Boolean(audioStatus?.verified);
  const commonCount = Number(audioStatus?.common_count || 0);
  const customCount = Number(audioStatus?.custom_count || 0);
  const sysDefault = audioStatus?.system_default_voice || null;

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
    } catch (err) {
      setCheckMsg({ text: getError(err), error: true });
    } finally {
      setChecking(false);
    }
  }

  async function loadVoices(page = 1) {
    setLoadingVoices(true);
    setCatalogError("");
    setBindMsg(null);
    try {
      const res = await api<VoiceCatalogResponse>(`/my/chanjing-settings/voices?page=${page}`, {
        cache: "no-store",
      });
      setCatalog(res);
      setCustomPage(page);
      onRefreshState();
    } catch (err) {
      setCatalogError(getError(err));
    } finally {
      setLoadingVoices(false);
    }
  }

  async function bindVoice(item: ChanjingVoiceItem) {
    if (item.source === 1 && !customConfirmed) {
      setBindMsg({ text: "请先勾选下方授权确认，再绑定禅境主站定制克隆音色。", error: true });
      return;
    }
    setBindingId(item.id);
    setBindMsg(null);
    try {
      const res = await api<{ voice: PersonalChanjingVoiceBinding }>("/my/chanjing-settings/voice", {
        method: "PUT",
        body: JSON.stringify({
          voice_id: item.id,
          voice_source: item.source,
          confirmed: item.source === 1 ? customConfirmed : true,
        }),
      });
      onVoiceChanged(res.voice);
      onRefreshState();
      const okText = `已绑定我的禅境声音：${res.voice.name}`;
      setBindMsg({ text: okText });
      notify(okText);
    } catch (err) {
      setBindMsg({ text: getError(err), error: true });
    } finally {
      setBindingId("");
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
        与当前数字人凭证共用（支持自有个人禅境凭证，或直接复用管理员已启用的平台禅境凭证）。通过 API 校验确认有可用音色后，可查询并试听禅境主站定制克隆音色与公共音色，一键绑定为你自己的专属禅境配音（与其他成员严格隔离）。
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
              {voice.name}（{voice.source === 1 ? "定制克隆音色" : "公共音色"} · ID: <code>{voice.id}</code>）
            </strong>
          ) : sysDefault ? (
            <span className="muted">
              尚未单独绑定个人声音（当前沿用平台默认：{sysDefault.name}；可在下方绑定你自己的禅境声音）
            </span>
          ) : (
            <span className="muted">尚未绑定个人声音（将自动匹配中文公共音色，可在下方查询并一键绑定）</span>
          )}
        </p>
      </div>

      {voice?.preview_url && (
        <div className="pixel-voice-sample" style={{ marginTop: 8 }}>
          <span className="muted">已绑定声音试听</span>
          <audio key={voice.preview_url} controls preload="none" src={voice.preview_url} style={{ height: 32 }} />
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
          {loadingVoices ? "正在读取音色…" : "查询禅境可用音色"}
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

      {catalog && (
        <div style={{ display: "grid", gap: 14, marginTop: 14 }}>
          <div>
            <strong style={{ fontSize: 13 }}>禅境定制克隆音色（本人声音 · {catalog.custom_voices.length}）</strong>
            {catalog.custom_voices.length === 0 ? (
              <p className="muted" style={{ fontSize: 12, marginTop: 4 }}>
                当前禅境账号暂无主站定制克隆音色；可前往禅境主站完成声音克隆后再查询绑定，或直接选用下方公共音色。
              </p>
            ) : (
              <>
                <label className="check-row" style={{ marginTop: 8, marginBottom: 4 }}>
                  <input
                    type="checkbox"
                    checked={customConfirmed}
                    disabled={Boolean(bindingId)}
                    onChange={(e) => setCustomConfirmed(e.target.checked)}
                  />
                  我确认所选定制音色为本人在禅境完成授权克隆的声音
                </label>
                <div style={{ display: "grid", gap: 8, marginTop: 6 }}>
                  {catalog.custom_voices.map((v) => {
                    const isCurrent = voice?.id === v.id && voice?.source === 1;
                    return (
                      <div
                        key={`my-custom-${v.id}`}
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
                            {isCurrent ? "（当前已绑定）" : ""}
                          </span>
                          <span className="muted" style={{ fontSize: 11.5 }}>
                            ID: {v.id} · {v.ready ? "可用" : v.reason || (v.status === 1 ? "制作中" : "暂不可用")}
                          </span>
                        </div>
                        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                          {v.preview_url && (
                            <audio controls preload="none" src={v.preview_url} style={{ height: 30, maxWidth: 220 }} />
                          )}
                          <button
                            type="button"
                            className={isCurrent ? "text-button" : "primary"}
                            disabled={!v.ready || isCurrent || !customConfirmed || bindingId === v.id}
                            onClick={() => void bindVoice(v)}
                          >
                            {isCurrent ? "已绑定" : bindingId === v.id ? "绑定中…" : "绑定为我的声音"}
                          </button>
                        </div>
                      </div>
                    );
                  })}
                </div>
                {(customPage > 1 || catalog.has_more_custom) && (
                  <div className="button-row" style={{ marginTop: 8 }}>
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
              </>
            )}
          </div>

          <div>
            <strong style={{ fontSize: 13 }}>禅境公共音色（{catalog.common_voices.length}）</strong>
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
                          <audio controls preload="none" src={v.preview_url} style={{ height: 30, maxWidth: 220 }} />
                        )}
                        <button
                          type="button"
                          className={isCurrent ? "text-button" : "secondary-button"}
                          disabled={isCurrent || bindingId === v.id}
                          onClick={() => void bindVoice(v)}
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
