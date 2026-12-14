import { useEffect, useRef, useState, type FormEvent } from "react";
import { Loader2, RefreshCw, Trash2, Volume2 } from "lucide-react";
import { api, post, type Row } from "../api";
import { Field, fmt, getError } from "../components/ui";
import type { Ctx } from "../context";

type ClonedVoice = { voice_id: string; voice_name: string };
type AdminUserVoice = {
  id: string;
  voice_id: string;
  voice_name: string;
  is_default: boolean;
  source?: string;
  credential_scope?: "personal" | "system";
  owner_id: string;
  owner_name: string;
  owner_username: string;
  owner_role: string;
  team_name?: string;
  is_self?: boolean;
  created_at?: string | null;
  updated_at?: string | null;
};

const MAX_BYTES = 20 * 1024 * 1024;
const ROLE_LABELS: Record<string, string> = {
  admin: "管理员",
  leader: "团队长",
  member: "成员",
};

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

  // Admin overview of ALL users' cloned voices
  const [allUserVoices, setAllUserVoices] = useState<AdminUserVoice[]>([]);
  const [allVoicesLoading, setAllVoicesLoading] = useState(false);
  const [allVoicesError, setAllVoicesError] = useState("");
  const [voiceSearch, setVoiceSearch] = useState("");
  const [auditioningId, setAuditioningId] = useState("");
  const [auditionAudio, setAuditionAudio] = useState<{ id: string; label: string; url: string } | null>(null);
  const [deletingId, setDeletingId] = useState("");

  const hasKey = Boolean(config?.api_key_configured);

  function loadAllUserVoices() {
    setAllVoicesLoading(true);
    setAllVoicesError("");
    api<{ voices: AdminUserVoice[] }>("/settings/minimax-tts/voices", { cache: "no-store" })
      .then((res) => setAllUserVoices(Array.isArray(res?.voices) ? res.voices : []))
      .catch((err) => setAllVoicesError(getError(err)))
      .finally(() => setAllVoicesLoading(false));
  }

  useEffect(() => {
    loadAllUserVoices();
  }, [config?.voice_id, config?.voice_name]);

  useEffect(() => {
    return () => {
      if (auditionAudio?.url) URL.revokeObjectURL(auditionAudio.url);
    };
  }, [auditionAudio]);

  async function testConnection() {
    setChecking(true);
    setError("");
    setCheckMsg({ text: "正在验证音频服务 API Key 并读取已有克隆音色…" });
    try {
      const res = await post("/settings/minimax-tts/check", {}) as { ok: boolean; cloned_voices?: ClonedVoice[] };
      const list = Array.isArray(res.cloned_voices) ? res.cloned_voices : [];
      setVoices(list);
      setCheckMsg({
        text: list.length
          ? `音频服务连接正常，共读取到 ${list.length} 个云端可用音色。`
          : "音频服务连接正常，当前账号尚未创建克隆音色（可在下方上传音频一键克隆）。",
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
      loadAllUserVoices();
    }, `已绑定为管理员个人音色：${voice.voice_name}`);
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
        "管理员个人音频音色已克隆并保存",
      );
      if (res) {
        const refreshed = await api<Row>("/settings");
        onSettingsUpdated(refreshed);
        loadAllUserVoices();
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

  async function auditionUserVoice(item: AdminUserVoice) {
    setAuditioningId(item.id);
    setAllVoicesError("");
    try {
      const resp = await fetch(`/api/my/voice-clone/${encodeURIComponent(item.id)}/preview`, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      if (!resp.ok) {
        let msg = `试听生成失败（HTTP ${resp.status}）`;
        try {
          const errJson = await resp.json();
          if (errJson?.detail) msg = String(errJson.detail);
        } catch {
          // ignore
        }
        throw new Error(msg);
      }
      const blob = await resp.blob();
      const url = URL.createObjectURL(blob);
      setAuditionAudio((prev) => {
        if (prev?.url) URL.revokeObjectURL(prev.url);
        return { id: item.id, label: `${item.owner_name} · ${item.voice_name}`, url };
      });
    } catch (err) {
      setAllVoicesError(getError(err));
    } finally {
      setAuditioningId("");
    }
  }

  async function deleteUserVoice(item: AdminUserVoice) {
    if (!window.confirm(`确定删除「${item.owner_name}」的克隆音色「${item.voice_name}」吗？`)) return;
    setDeletingId(item.id);
    setAllVoicesError("");
    try {
      await run(async () => {
        await api(`/my/voice-clone/${encodeURIComponent(item.id)}`, { method: "DELETE" });
        if (auditionAudio?.id === item.id) {
          URL.revokeObjectURL(auditionAudio.url);
          setAuditionAudio(null);
        }
        if (item.is_self) {
          const refreshed = await api<Row>("/settings");
          onSettingsUpdated(refreshed);
        }
        loadAllUserVoices();
      }, `已删除音色：${item.voice_name}`);
    } catch (err) {
      setAllVoicesError(getError(err));
    } finally {
      setDeletingId("");
    }
  }

  const filteredUserVoices = allUserVoices.filter((item) => {
    const q = voiceSearch.trim().toLowerCase();
    if (!q) return true;
    return `${item.owner_name} ${item.owner_username} ${item.team_name || ""} ${item.voice_name} ${item.voice_id}`
      .toLowerCase()
      .includes(q);
  });

  return <>
    <section className="schema-preview" aria-labelledby="minimax-voice-section">
      <h3 id="minimax-voice-section">音频连通性测试与管理员声音克隆</h3>
      <p className="muted">
        保存 API Key 并启用音频服务后，每位团队长与成员可在各自的「个人配置 → 声音克隆」自行上传录音克隆专属声音（严格按账号隔离、互不共享）；管理员可在此管理自己的声音并查看全员克隆音色。
      </p>
      <p role="status">
        {config?.voice_id
          ? `管理员当前个人音色：${config.voice_name ? `${config.voice_name}（${config.voice_id}）` : config.voice_id}（仅管理员本人使用，不会共享给其他成员）`
          : "管理员尚未绑定个人克隆音色（也可在视频生成时临时上传参考音频）"}
      </p>
      <div className="button-row">
        <button type="button" disabled={checking || !hasKey} onClick={() => void testConnection()}>
          {checking ? "正在验证…" : "测试连接并读取云端音色"}
        </button>
      </div>
      {checkMsg && (
        <p role={checkMsg.error ? "alert" : "status"} className={checkMsg.error ? "error-text" : "muted"}>
          {checkMsg.text}
        </p>
      )}
      {voices.length > 0 && (
        <div style={{ marginTop: 10, marginBottom: 14 }}>
          <p className="muted">点击可将已有云端音色绑定为管理员个人配音：</p>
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
              placeholder="例如：张总口播声音"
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
            我确认这是本人录音或已获得声音权利人授权，同意上传用于音频声音复刻。
          </label>
          <div className="form-actions start">
            <button type="submit" className="primary" disabled={cloning || !authorized || !hasKey}>
              {cloning ? "正在克隆音色…" : "上传并克隆为管理员个人音色"}
            </button>
          </div>
        </>}
        {error && <p role="alert" className="error-text">{error}</p>}
      </form>
    </section>

    <section className="schema-preview" aria-labelledby="all-user-voices-section" style={{ marginTop: 16 }}>
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, flexWrap: "wrap", marginBottom: 8 }}>
        <div>
          <h3 id="all-user-voices-section" style={{ margin: 0 }}>
            全员克隆声音清单（{allUserVoices.length} 个）
          </h3>
          <p className="muted" style={{ margin: "4px 0 0", fontSize: 12 }}>
            仅管理员可查看全员克隆声音；各成员之间严格数据隔离，普通成员与团队长只能查看和使用自己的克隆声音。
          </p>
        </div>
        <div className="button-row" style={{ gap: 8 }}>
          <input
            aria-label="搜索成员或音色"
            value={voiceSearch}
            onChange={(e) => setVoiceSearch(e.target.value)}
            placeholder="按姓名、账号或音色名筛选"
            style={{ maxWidth: 210 }}
          />
          <button type="button" disabled={allVoicesLoading} onClick={loadAllUserVoices}>
            <RefreshCw size={13} className={allVoicesLoading ? "spin" : ""} />
            刷新清单
          </button>
        </div>
      </div>

      {allVoicesError && <p role="alert" className="error-text">{allVoicesError}</p>}

      {auditionAudio && (
        <div style={{ margin: "8px 0 12px", display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
          <small className="muted">正在试听「{auditionAudio.label}」：</small>
          <audio key={auditionAudio.url} controls autoPlay preload="auto" src={auditionAudio.url} />
        </div>
      )}

      {filteredUserVoices.length === 0 ? (
        <p className="muted" style={{ margin: "10px 0 0" }}>
          {allVoicesLoading ? "正在加载全员克隆声音清单…" : "暂无符合条件的克隆声音记录。"}
        </p>
      ) : (
        <div className="table-scroll" style={{ marginTop: 10 }}>
          <table>
            <thead>
              <tr>
                <th>所属用户</th>
                <th>音色名称</th>
                <th>音色 ID</th>
                <th>创建时间</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {filteredUserVoices.map((item) => {
                const isAuditioning = auditioningId === item.id;
                const isDeleting = deletingId === item.id;
                return (
                  <tr key={`${item.owner_id}-${item.id}`}>
                    <td>
                      <strong>{item.owner_name}</strong>
                      {item.is_self && <span className="badge good" style={{ marginLeft: 6 }}>本人</span>}
                      <div>
                        <small className="muted">
                          {item.owner_username} · {ROLE_LABELS[item.owner_role] || item.owner_role}
                          {item.team_name ? ` · ${item.team_name}` : ""}
                        </small>
                      </div>
                    </td>
                    <td>
                      <span>{item.voice_name}</span>
                      {item.is_default && <span className="badge" style={{ marginLeft: 6 }}>默认</span>}
                      <span className="badge" style={{ marginLeft: 6 }}>
                        {item.credential_scope === "personal" ? "个人密钥" : "平台服务"}
                      </span>
                    </td>
                    <td><code>{item.voice_id}</code></td>
                    <td><small className="muted">{item.created_at ? fmt(item.created_at) : "历史配置"}</small></td>
                    <td>
                      <div className="button-row" style={{ gap: 6 }}>
                        <button
                          type="button"
                          disabled={(!hasKey && item.credential_scope !== "personal") || Boolean(auditioningId) || isDeleting}
                          onClick={() => void auditionUserVoice(item)}
                        >
                          {isAuditioning ? <Loader2 size={12} className="spin" /> : <Volume2 size={12} />}
                          {isAuditioning ? "生成中…" : "试听"}
                        </button>
                        <button
                          type="button"
                          className="danger"
                          disabled={isDeleting}
                          onClick={() => void deleteUserVoice(item)}
                        >
                          <Trash2 size={12} />
                          删除
                        </button>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  </>;
}
