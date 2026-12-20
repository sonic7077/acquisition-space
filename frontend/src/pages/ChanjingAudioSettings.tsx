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
  credential_source?: string;
  common_voices: ChanjingVoiceItem[];
  custom_voices: ChanjingVoiceItem[];
  has_more_custom?: boolean;
};

export default function ChanjingAudioSettings({
  config,
  framevideoConfig,
  run,
  onSettingsUpdated,
}: {
  config?: Row;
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

  const hasOwnCreds = Boolean(config?.app_id && config?.secret_key_configured);
  const hasInheritedCreds = Boolean(framevideoConfig?.app_id && framevideoConfig?.secret_key_configured);
  const canQuery = hasOwnCreds || hasInheritedCreds;
  const activeVoiceId = String(config?.voice_id || "").trim();
  const activeVoiceName = String(config?.voice_name || "").trim();

  async function testConnection() {
    setChecking(true);
    setCheckMsg({ text: "正在测试禅境音频连通性并读取可用音色数量…" });
    try {
      const res = (await post("/settings/chanjing-audio/check", {})) as {
        ok: boolean;
        credential_source?: string;
        common_count?: number;
        custom_count?: number;
      };
      const srcLabel =
        res.credential_source === "chanjing_audio"
          ? "独立禅境音频凭证"
          : "自动复用「数字人」禅境凭证";
      setCheckMsg({
        text: `禅境音频连接正常（${srcLabel} · 公共音色 ${res.common_count ?? 0} 个 · 可用定制音色 ${res.custom_count ?? 0} 个）`,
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
            chanjing_audio: {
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
            chanjing_audio: {
              voice_id: "",
              voice_name: "",
              voice_source: 0,
            },
          }),
        });
        onSettingsUpdated(next);
      }, "已清除默认禅境音色（将自动匹配中文公共音色）");
    } finally {
      setBindingId("");
    }
  }

  return (
    <section className="schema-preview" data-testid="chanjing-audio-panel">
      <h3>禅境音频连接与默认音色管理</h3>
      <p className="muted" style={{ fontSize: 12.5, lineHeight: 1.6 }}>
        当前凭证状态：
        <strong>
          {hasOwnCreds
            ? "已配置独立禅境音频 App ID / Secret Key"
            : hasInheritedCreds
              ? "自动复用「数字人」已保存的禅境凭证（无需重复填写）"
              : "尚未配置凭证（请先在上方填写或前往「数字人」保存 App ID 与 Secret Key）"}
        </strong>
      </p>
      <p role="status" style={{ fontSize: 13 }}>
        默认禅境音色：
        <strong>
          {activeVoiceId
            ? `${activeVoiceName || activeVoiceId}（${Number(config?.voice_source) === 1 ? "定制克隆音色" : "公共音色"}）`
            : "未指定（视频生成时自动选用禅境中文公共音色，也可选禅境公共男声/女声）"}
        </strong>
      </p>
      <div className="button-row" style={{ flexWrap: "wrap", gap: 8 }}>
        <button type="button" disabled={checking || !canQuery} onClick={() => void testConnection()}>
          {checking ? <Loader2 size={14} className="spin" /> : <ShieldCheck size={14} />}
          {checking ? "正在测试…" : "测试禅境音频连接"}
        </button>
        <button type="button" disabled={loadingVoices || !canQuery} onClick={() => void loadVoices()}>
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
