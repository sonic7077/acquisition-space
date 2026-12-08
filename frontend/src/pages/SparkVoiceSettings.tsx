import { useEffect, useRef, useState, type FormEvent } from "react";
import { Mic, Square } from "lucide-react";
import { api } from "../api";
import DeleteRecordButton from "../components/DeleteRecordButton";
import { Field, getError } from "../components/ui";
import type { Ctx } from "../context";

const ENDPOINT = "/settings/pixel-voice";
const MAX_BYTES = 10 * 1024 * 1024;
const RECORDER_FORMATS = [
  { mime: "audio/webm;codecs=opus", extension: "webm" },
  { mime: "audio/mp4", extension: "m4a" },
  { mime: "audio/ogg;codecs=opus", extension: "ogg" },
];

type VoiceStatus = { configured: boolean };
type Recording = { stream?: MediaStream; recorder?: MediaRecorder; deadline?: number };

function releaseRecording(recording: Recording) {
  window.clearTimeout(recording.deadline);
  if (recording.recorder && recording.recorder.state !== "inactive") recording.recorder.stop();
  recording.stream?.getTracks().forEach(track => track.stop());
}

export default function SparkVoiceSettings({ run }: { run: Ctx["run"] }) {
  const [configured, setConfigured] = useState<boolean>();
  const [loadError, setLoadError] = useState("");
  const [retry, setRetry] = useState(0);
  const [sample, setSample] = useState<File>();
  const [preview, setPreview] = useState("");
  const [reference, setReference] = useState("");
  const [authorized, setAuthorized] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [recordState, setRecordState] = useState<"starting" | "recording" | "finishing">();
  const active = useRef<Recording | undefined>(undefined);
  const input = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const controller = new AbortController();
    setLoadError("");
    api<VoiceStatus>(ENDPOINT, { signal: controller.signal }).then(result => {
      if (!controller.signal.aborted) setConfigured(result.configured);
    }).catch(failure => {
      if (!controller.signal.aborted) setLoadError(getError(failure));
    });
    return () => controller.abort();
  }, [retry]);

  useEffect(() => {
    const sampleUrl = sample ? URL.createObjectURL(sample) : "";
    setPreview(sampleUrl);
    return () => {
      // Revoke the URL associated with this particular sample.
      if (sampleUrl) URL.revokeObjectURL(sampleUrl);
    };
  }, [sample]);

  useEffect(() => () => {
    const recording = active.current;
    active.current = undefined;
    if (recording) releaseRecording(recording);
  }, []);

  function selectSample(file?: File) {
    setError("");
    setAuthorized(false);
    setReference("");
    if (file && (!file.size || file.size > MAX_BYTES)) {
      setError("参考音频须大于 0 且不超过 10 MB");
      setSample(undefined);
      if (input.current) input.current.value = "";
      return;
    }
    setSample(file);
  }

  function cancelRecording() {
    const recording = active.current;
    active.current = undefined;
    setRecordState(undefined);
    if (recording) releaseRecording(recording);
  }

  function finishRecording() {
    const recording = active.current;
    if (!recording?.recorder || recording.recorder.state === "inactive") return;
    setRecordState("finishing");
    window.clearTimeout(recording.deadline);
    recording.recorder.stop();
  }

  async function startRecording() {
    setError("");
    if (active.current) return;
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
      setError("当前浏览器环境无法录音，请使用 HTTPS 或本机地址打开，或上传音频文件。");
      return;
    }
    const format = RECORDER_FORMATS.find(item => MediaRecorder.isTypeSupported(item.mime));
    if (!format) {
      setError("浏览器暂无可用的录音格式，请上传音频文件。");
      return;
    }
    const recording: Recording = {};
    active.current = recording;
    setRecordState("starting");
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      recording.stream = stream;
      if (active.current !== recording) {
        releaseRecording(recording);
        return;
      }
      const recorder = new MediaRecorder(stream, { mimeType: format.mime });
      recording.recorder = recorder;
      const chunks: Blob[] = [];
      recorder.ondataavailable = event => {
        if (active.current === recording && event.data.size) chunks.push(event.data);
      };
      recorder.onerror = () => {
        if (active.current !== recording) return;
        cancelRecording();
        setError("录音中断，请重新录制或上传音频。");
      };
      recorder.onstop = () => {
        if (active.current !== recording) return;
        cancelRecording();
        if (input.current) input.current.value = "";
        const file = new File(chunks, `本人录音.${format.extension}`, { type: recorder.mimeType });
        selectSample(file);
      };
      recorder.start();
      recording.deadline = window.setTimeout(finishRecording, 30_000);
      setRecordState("recording");
    } catch {
      if (active.current !== recording) return;
      cancelRecording();
      setError("无法打开麦克风，请检查浏览器授权和设备后重试，或上传音频。");
    }
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!sample || !authorized || busy || recordState) return;
    const form = new FormData();
    form.append("reference_audio", sample);
    form.append("authorized", "true");
    if (reference.trim()) form.append("reference_text", reference.trim());
    setBusy(true);
    setError("");
    try {
      const result = await run(async () => {
        try {
          return await api<VoiceStatus>(ENDPOINT, { method: "PUT", body: form });
        } catch (failure) {
          setError(getError(failure));
          throw failure;
        }
      }, "本人音频已保存");
      if (result) {
        setConfigured(result.configured);
        selectSample();
        if (input.current) input.current.value = "";
      }
    } finally {
      setBusy(false);
    }
  }

  return <section className="schema-preview" aria-labelledby="spark-own-voice">
    <h3 id="spark-own-voice">本人音频</h3>
    <p className="muted">可上传或录制本人音频，保存后用于视频生成时克隆本人音色。建议录制 2–30 秒清晰人声，最多 10 MB。</p>
    <p role="status" className={configured ? "spark-voice-saved" : undefined}>{configured === undefined
      ? loadError ? "音频状态读取失败" : "正在读取本人音频状态…"
      : configured ? <><strong>已保存本人音频</strong><span>已授权用于视频配音</span></> : "未保存本人音频"}</p>
    {loadError && <>
      <p role="alert" className="error-text">{loadError}</p>
      <button type="button" onClick={() => setRetry(attempt => attempt + 1)}>重新读取</button>
    </>}
    {configured !== undefined && <form id="spark-voice-form" onSubmit={save}>
      <Field label="上传本人音频">
        <input type="file" ref={input} accept=".wav,.mp3,.m4a,.flac,.webm,.ogg"
          disabled={busy || !!recordState} onChange={event => selectSample(event.target.files?.[0])} />
      </Field>
      <div className="button-row">
        {!recordState && <button type="button" disabled={busy} onClick={startRecording}><Mic size={16} />开始录音</button>}
        {recordState === "starting" && <span role="status">正在等待麦克风授权…</span>}
        {recordState === "recording" && <>
          <span role="status">正在录音，30 秒后自动结束</span>
          <button type="button" onClick={finishRecording}><Square size={14} />结束录音</button>
        </>}
        {recordState === "finishing" && <span role="status">正在处理录音…</span>}
        {recordState && <button type="button" onClick={cancelRecording}>取消录音</button>}
      </div>
      {sample && <>
        {configured && <p className="muted">保存后，这段新音频将替换当前录音。</p>}
        {preview && <audio controls preload="metadata" src={preview} aria-label="试听待保存音频" />}
        <Field label="参考音频原文（可选）">
          <textarea rows={2} value={reference} maxLength={500} disabled={busy || !!recordState}
            onChange={event => setReference(event.target.value)} />
        </Field>
        <label className="check-row">
          <input type="checkbox" checked={authorized} disabled={busy || !!recordState}
            onChange={event => setAuthorized(event.target.checked)} />
          这是本人录音，我同意用它为视频生成配音。
        </label>
      </>}
      {error && <p role="alert" className="error-text">{error}</p>}
    </form>}
    {(sample || configured) && <div className="form-actions start">
      {sample && <button type="submit" form="spark-voice-form" className="primary" disabled={!authorized || busy || !!recordState}>
        {busy ? "正在保存音频…" : "保存本人音频"}
      </button>}
      {configured && <DeleteRecordButton run={run} url={ENDPOINT} label="本人音频"
        name="已保存的参考音频" disabled={busy || !!recordState}
        onDeleted={() => setConfigured(false)} />}
    </div>}
  </section>;
}
