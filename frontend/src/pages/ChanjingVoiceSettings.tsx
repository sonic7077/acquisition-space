import { useEffect, useState } from "react";
import { api } from "../api";
import { Field, getError } from "../components/ui";
import { toChanjingPreviewProxyUrl } from "../utils/chanjingPreviewUrl";

type Voice = { id: string; name: string; ready: boolean; status?: number; reason?: string; preview_url?: string };
type Binding = { id: string; name: string; preview_url?: string };
const endpoint = "/settings/framevideo/voice";

export default function ChanjingVoiceSettings({ revision }: { revision: number }) {
  const [binding, setBinding] = useState<Binding | null>(null);
  const [voices, setVoices] = useState<Voice[]>();
  const [pageNumber, setPageNumber] = useState(1);
  const [hasMore, setHasMore] = useState(false);
  const [selected, setSelected] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    setBinding(null);
    setVoices(undefined);
    setSelected("");
    setConfirmed(false);
    setError("");
    api<{ voice: Binding | null }>(endpoint, { signal: controller.signal })
      .then(result => { if (!controller.signal.aborted) setBinding(result.voice); })
      .catch(failure => { if (!controller.signal.aborted) setError(getError(failure)); });
    return () => controller.abort();
  }, [revision]);

  async function loadVoices(page: number) {
    setBusy(true);
    setError("");
    try {
      const result = await api<{ voices: Voice[]; has_more: boolean }>(`${endpoint}/catalog?page=${page}`);
      setVoices(result.voices);
      setSelected("");
      setConfirmed(false);
      setPageNumber(page);
      setHasMore(result.has_more);
    } catch (failure) {
      setError(getError(failure));
    } finally {
      setBusy(false);
    }
  }

  async function saveBinding(method: "PUT" | "DELETE") {
    setBusy(true);
    setError("");
    try {
      const result = await api<{ voice: Binding | null }>(endpoint, {
        method,
        ...(method === "PUT" ? { body: JSON.stringify({ voice_id: selected, confirmed }) } : {}),
      });
      setBinding(result.voice);
      setConfirmed(false);
    } catch (failure) {
      setError(getError(failure));
    } finally {
      setBusy(false);
    }
  }

  const chosenVoice = voices?.find(item => item.id === selected);

  return <section className="schema-preview">
    <h3>蝉镜本人声音</h3>
    <p>在与开放平台应用关联的蝉镜主站账号中完成本人声音克隆后，回到此处查询并绑定，即可在「蝉镜数字人 · FrameVideo」配音中直接选择本人声音。</p>
    <p role="status">{binding ? `已绑定蝉镜本人声音：${binding.name}` : "尚未绑定蝉镜本人声音"}</p>
    {binding?.preview_url && (
      <div className="pixel-voice-sample">
        <span className="muted">已绑定声音试听</span>
        <audio controls preload="metadata" src={toChanjingPreviewProxyUrl(binding.preview_url, { voiceId: binding.id, voiceSource: 1 })} aria-label="试听已绑定蝉镜本人声音" />
      </div>
    )}
    <div className="button-row">
      <button type="button" disabled={busy} onClick={() => void loadVoices(1)}>查询蝉镜定制音色</button>
      {binding && <button type="button" className="danger" disabled={busy} onClick={() => void saveBinding("DELETE")}>解除绑定</button>}
    </div>
    {voices && <>
      {voices.length ? <Field label="蝉镜主站定制音色">
        <select value={selected} disabled={busy} onChange={event => {
          setSelected(event.target.value);
          setConfirmed(false);
        }}>
          <option value="">请选择制作完成的本人声音</option>
          {voices.map(voice => <option key={voice.id} value={voice.id} disabled={!voice.ready}>
            {voice.name} · {voice.ready ? "可用" : voice.reason || (voice.status === 1 ? "制作中" : "暂不可用")}
          </option>)}
        </select>
      </Field> : <p>当前蝉镜账号未返回主站定制音色。</p>}
      {chosenVoice?.preview_url && (
        <div className="pixel-voice-sample">
          <span className="muted">试听：{chosenVoice.name}</span>
          <audio key={chosenVoice.id} controls preload="metadata" src={toChanjingPreviewProxyUrl(chosenVoice.preview_url, { voiceId: chosenVoice.id, voiceSource: 1 })} aria-label={`试听 ${chosenVoice.name}`} />
        </div>
      )}
      {(pageNumber > 1 || hasMore) && <div className="button-row">
        <button type="button" disabled={busy || pageNumber === 1} onClick={() => void loadVoices(pageNumber - 1)}>上一页</button>
        <button type="button" disabled={busy || !hasMore} onClick={() => void loadVoices(pageNumber + 1)}>下一页</button>
      </div>}
      {selected && <div className="settings-form">
        <label className="check-row"><input type="checkbox" checked={confirmed} disabled={busy}
          onChange={event => setConfirmed(event.target.checked)} />我确认这是本人在蝉镜完成授权克隆的声音</label>
        <div className="form-actions start"><button className="primary" type="button" disabled={busy || !confirmed}
          onClick={() => void saveBinding("PUT")}>绑定蝉镜本人声音</button></div>
      </div>}
    </>}
    {error && <p role="alert" className="error-text">{error}</p>}
  </section>;
}
