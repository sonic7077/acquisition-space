import { useState } from "react";
import { Loader2, RefreshCw, ShieldCheck } from "lucide-react";
import { api, post, type Row } from "../api";
import { getError } from "../components/ui";
import type { Ctx } from "../context";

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
  audio_verified?: boolean;
  common_voices: ChanjingVoiceItem[];
  custom_voices: ChanjingVoiceItem[];
  has_more_custom?: boolean;
};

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

  const hasCreds = Boolean(framevideoConfig?.app_id && framevideoConfig?.secret_key_configured);
  const audioVerified = Boolean(
    framevideoConfig?.audio_verified &&
      (!framevideoConfig?.audio_verified_app_id || framevideoConfig.audio_verified_app_id === framevideoConfig.app_id) &&
      Number(framevideoConfig?.audio_common_count || 0) + Number(framevideoConfig?.audio_custom_count || 0) > 0,
  );
  const commonCount = Number(framevideoConfig?.audio_common_count || 0);
  const customCount = Number(framevideoConfig?.audio_custom_count || 0);
  const activeVoiceId = String(framevideoConfig?.voice_id || "").trim();
  const activeVoiceName = String(framevideoConfig?.voice_name || "").trim();

  async function refreshSettings() {
    try {
      onSettingsUpdated(await api<Row>("/settings"));
    } catch {
      // ignore transient refresh failure
    }
  }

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
    } catch (failure) {
      setCheckMsg({ text: getError(failure), error: true });
    } finally {
      setChecking(false);
    }
  }

  async function loadVoices() {
    setLoadingVoices(true);
    setCatalogError("");
    try {
      const res = await api<VoiceCatalogResponse>("/settings/chanjing-audio/voices?page=1", {
        cache: "no-store",
      });
      setCatalog(res);
      await refreshSettings();
    } catch (failure) {
      setCatalogError(getError(failure));
    } finally {
      setLoadingVoices(false);
    }
  }

  async function bindDefaultVoice(item: ChanjingVoiceItem) {
    setBindingId(item.id);
    try {
      await run(async () => {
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
        onSettingsUpdated(next);
      }, `已将「${item.name}」设为默认禅境音色`);
    } finally {
      setBindingId("");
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
            ? `${activeVoiceName || activeVoiceId}（${Number(framevideoConfig?.voice_source) === 1 ? "定制克隆音色" : "公共音色"}）`
            : "自动匹配中文公共音色（也可在视频生成时直接选禅境公共男声 / 女声）"}
        </strong>
      </p>
      <div className="button-row" style={{ flexWrap: "wrap", gap: 8 }}>
        <button type="button" disabled={checking || !hasCreds} onClick={() => void testAudioConnection()}>
          {checking ? <Loader2 size={14} className="spin" /> : <ShieldCheck size={14} />}
          {checking ? "正在检测…" : "测试并开通禅境音频"}
        </button>
        <button type="button" disabled={loadingVoices || !hasCreds} onClick={() => void loadVoices()}>
          {loadingVoices ? <Loader2 size={14} className="spin" /> : <RefreshCw size={14} />}
          {loadingVoices ? "正在读取音色…" : "查询禅境可用音色"}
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
      {catalogError && (
        <p role="alert" className="error-text">
          {catalogError}
        </p>
      )}

      {catalog && (
        <div style={{ display: "grid", gap: 14, marginTop: 12 }}>
          <div>
            <strong style={{ fontSize: 13 }}>禅境定制克隆音色（{catalog.custom_voices.length}）</strong>
            {catalog.custom_voices.length === 0 ? (
              <p className="muted" style={{ fontSize: 12, marginTop: 4 }}>
                当前账号暂无主站定制克隆音色，可直接选用下方公共音色。
              </p>
            ) : (
              <div style={{ display: "grid", gap: 8, marginTop: 8 }}>
                {catalog.custom_voices.map((v) => {
                  const isCurrent = activeVoiceId === v.id;
                  return (
                    <div
                      key={`custom-${v.id}`}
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
                          {isCurrent ? "（当前默认）" : ""}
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
                          disabled={!v.ready || isCurrent || bindingId === v.id}
                          onClick={() => void bindDefaultVoice(v)}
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

          <div>
            <strong style={{ fontSize: 13 }}>禅境公共音色（{catalog.common_voices.length}）</strong>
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
                          <audio controls preload="none" src={v.preview_url} style={{ height: 30, maxWidth: 220 }} />
                        )}
                        <button
                          type="button"
                          className={isCurrent ? "text-button" : "secondary-button"}
                          disabled={isCurrent || bindingId === v.id}
                          onClick={() => void bindDefaultVoice(v)}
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
