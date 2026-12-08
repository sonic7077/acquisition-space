import { useRef, useState, type FormEvent } from "react";
import { api, post, type Row } from "../api";
import { Field, getError } from "../components/ui";
import type { Ctx } from "../context";

type ClonedVoice = { voice_id: string; voice_name: string };
const MAX_BYTES = 20 * 1024 * 1024;

export default function MiniMaxVoiceSettings({
  config,
  run,
  onSettingsUpdated,
}: {
  config?: Row;
  run: Ctx["run"];
  onSettingsUpdated: (next: Row) => void;
}) {
  const [checking, setChecking] = useState(false);
  const [checkMsg, setCheckMsg] = useState<{ text: string; error?: boolean } | null>(null);
  const [voices, setVoices] = useState<ClonedVoice[]>([]);
  const [sample, setSample] = useState<File>();
  const [voiceName, setVoiceName] = useState("");
  const [customVoiceId, setCustomVoiceId] = useState("");
  const [authorized, setAuthorized] = useState(false);
  const [cloning, setCloning] = useState(false);
  const [error, setError] = useState("");
  const inputRef = useRef<HTMLInputElement>(null);

  const hasKey = Boolean(config?.api_key_configured);

  async function testConnection() {
    setChecking(true);
    setError("");
    setCheckMsg({ text: "正在验证 MiniMax API Key 并读取已有克隆音色…" });
    try {
      const res = await post("/settings/minimax-tts/check", {}) as { ok: boolean; cloned_voices?: ClonedVoice[] };
      const list = Array.isArray(res.cloned_voices) ? res.cloned_voices : [];
      setVoices(list);
      setCheckMsg({
        text: list.length
          ? `MiniMax 连接正常，共读取到 ${list.length} 个可用音色。`
          : "MiniMax 连接正常，当前账号尚未创建克隆音色（可在下方上传音频一键克隆）。",
      });
    } catch (failure) {
      setCheckMsg({ text: getError(failure), error: true });
    } finally {
      setChecking(false);
    }
  }

  async function bindExistingVoice(voice: ClonedVoice) {
    await run(async () => {
      const next = await api<Row>("/settings", {
        method: "PUT",
        body: JSON.stringify({
          minimax_tts: { voice_id: voice.voice_id, voice_name: voice.voice_name },
        }),
      });
      onSettingsUpdated(next);
    }, `已设为默认 MiniMax 音色：${voice.voice_name}`);
  }

  async function handleClone(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!sample || !authorized || cloning) return;
    setCloning(true);
    setError("");
    try {
      const form = new FormData();
      form.append("reference_audio", sample);
      form.append("authorized", "true");
      if (voiceName.trim()) form.append("voice_name", voiceName.trim());
      if (customVoiceId.trim()) form.append("voice_id", customVoiceId.trim());
      const res = await run(
        () => api<{ voice_id: string; voice_name: string }>("/settings/minimax-tts/clone", { method: "POST", body: form }),
        "MiniMax 音色已克隆并设为默认音色",
      );
      if (res) {
        const refreshed = await api<Row>("/settings");
        onSettingsUpdated(refreshed);
        setSample(undefined);
        setVoiceName("");
        setCustomVoiceId("");
        setAuthorized(false);
        if (inputRef.current) inputRef.current.value = "";
      }
    } catch (failure) {
      setError(getError(failure));
    } finally {
      setCloning(false);
    }
  }

  return <section className="schema-preview" aria-labelledby="minimax-voice-section">
    <h3 id="minimax-voice-section">MiniMax 连通性测试与一键声音克隆</h3>
    <p className="muted">
      保存 API Key 后，可测试连接并读取已有音色，或直接上传 10 秒–5 分钟清晰人声（MP3/M4A/WAV，≤20 MB）完成快速复刻并绑定为默认音色。
      MiniMax 复刻音色需在 7 天内至少使用一次配音以长期保留。
    </p>
    <p role="status">
      {config?.voice_id
        ? `当前默认 MiniMax 音色：${config.voice_name ? `${config.voice_name}（${config.voice_id}）` : config.voice_id}`
        : "尚未绑定默认 MiniMax 克隆音色（也可在视频生成时临时上传参考音频）"}
    </p>
    <div className="button-row">
      <button type="button" disabled={checking || !hasKey} onClick={() => void testConnection()}>
        {checking ? "正在验证…" : "测试连接并读取已有音色"}
      </button>
    </div>
    {checkMsg && (
      <p role={checkMsg.error ? "alert" : "status"} className={checkMsg.error ? "error-text" : "muted"}>
        {checkMsg.text}
      </p>
    )}
    {voices.length > 0 && (
      <div style={{ marginTop: 10, marginBottom: 14 }}>
        <p className="muted">点击可将已有音色设为默认配音：</p>
        <div className="button-row">
          {voices.map(item => (
            <button key={item.voice_id} type="button" onClick={() => void bindExistingVoice(item)}>
              使用：{item.voice_name}（{item.voice_id}）
            </button>
          ))}
        </div>
      </div>
    )}
    <form onSubmit={handleClone} className="settings-form" style={{ marginTop: 14 }}>
      <Field label="上传参考音频一键克隆（MP3 / M4A / WAV，建议 10 秒以上，≤ 20 MB）">
        <input
          ref={inputRef}
          type="file"
          accept=".mp3,.m4a,.wav"
          disabled={cloning || !hasKey}
          onChange={event => {
            setError("");
            const file = event.target.files?.[0];
            if (file && (!file.size || file.size > MAX_BYTES)) {
              setError("参考音频须大于 0 且不超过 20 MB");
              setSample(undefined);
              if (inputRef.current) inputRef.current.value = "";
              return;
            }
            setSample(file);
          }}
        />
      </Field>
      {sample && <>
        <Field label="音色名称（可选）">
          <input
            value={voiceName}
            maxLength={80}
            placeholder="例如：张伟口播声音"
            disabled={cloning}
            onChange={event => setVoiceName(event.target.value)}
          />
        </Field>
        <Field label="自定义音色 ID（可选，留空自动生成）">
          <input
            value={customVoiceId}
            maxLength={256}
            placeholder="8–256位，字母开头，仅含字母数字与 - _"
            disabled={cloning}
            onChange={event => setCustomVoiceId(event.target.value)}
          />
        </Field>
        <label className="check-row">
          <input
            type="checkbox"
            checked={authorized}
            disabled={cloning}
            onChange={event => setAuthorized(event.target.checked)}
          />
          我确认这是本人录音或已获得声音权利人授权，同意上传至 MiniMax 进行声音复刻。
        </label>
        <div className="form-actions start">
          <button type="submit" className="primary" disabled={cloning || !authorized || !hasKey}>
            {cloning ? "正在克隆音色…" : "上传并克隆为默认音色"}
          </button>
        </div>
      </>}
      {error && <p role="alert" className="error-text">{error}</p>}
    </form>
  </section>;
}
