import { useEffect, useState, useRef } from "react";

import { patch, type Row } from "../api";
import type { Ctx } from "../context";
import { Field, Modal, getError } from "../components/ui";

export default function Teleprompter({
  draft,
  onClose,
  run,
  onOpenSettings,
}: {
  draft: Row;
  onClose: () => void;
  run?: Ctx["run"];
  onOpenSettings?: (draft: Row) => void;
}) {
  const [size, setSize] = useState(36),
    [speed, setSpeed] = useState(30),
    [play, setPlay] = useState(false);
  const [edit, setEdit] = useState<{ version: number; body: string } | null>(null);
  const [saved, setSaved] = useState<Row | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const current = saved && saved.version > draft.version ? saved : draft;
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!play) return;
    const timer = setInterval(() => {
      if (box.current) box.current.scrollTop += speed / 20;
    }, 50);
    return () => clearInterval(timer);
  }, [play, speed]);
  async function saveBody() {
    if (!run || !edit?.body.trim() || saving) return;
    setSaving(true);
    setError("");
    try {
      const result = await run(async () => {
        try {
          return await patch("/drafts/" + current.id, edit);
        } catch (failure) {
          setError(getError(failure));
          throw failure;
        }
      }, "口播文案已保存");
      if (result) {
        setSaved(result);
        setEdit(null);
      }
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal title={`提词器 · ${draft.title}`} onClose={() => { if (!saving) onClose(); }}>
      <div className="button-row">
        <label>
          字号{" "}
          <input
            type="range"
            min="24"
            max="64"
            value={size}
            onChange={(e) => setSize(+e.target.value)}
          />
        </label>
        <label>
          速度{" "}
          <input
            type="range"
            min="5"
            max="100"
            value={speed}
            onChange={(e) => setSpeed(+e.target.value)}
          />
        </label>
        <button disabled={!!edit} onClick={() => setPlay(!play)}>
          {play ? "暂停" : "开始滚动"}
        </button>
        {run && !current.read_only && (
          <button disabled={!!edit} onClick={() => {
            setPlay(false);
            setError("");
            setEdit({ version: current.version, body: current.body ?? "" });
          }}>
            编辑文案
          </button>
        )}
        <button
          disabled={!!edit}
          onClick={() => {
            setPlay(false);
            if (box.current) box.current.scrollTop = 0;
          }}
        >
          重置
        </button>
      </div>
      {edit ? (
        <form onSubmit={event => { event.preventDefault(); void saveBody(); }}>
          <Field label="口播文案">
            <textarea aria-label="口播文案" rows={12} required maxLength={20000} value={edit.body}
              disabled={saving} onChange={event => setEdit({ ...edit, body: event.target.value })} />
          </Field>
          <p className="muted">保存为新版本，需重新批准。</p>
          {error && <p role="alert" className="error-text">保存失败：{error}</p>}
          <div className="modal-actions">
            <button type="button" disabled={saving} onClick={() => setEdit(null)}>取消编辑</button>
            {onOpenSettings && (
              <button type="button" disabled={saving || edit.body !== (current.body ?? "")} onClick={() => onOpenSettings(current)}>
                稿件设置
              </button>
            )}
            <button type="submit" className="primary" disabled={saving || !edit.body.trim() || edit.body === (current.body ?? "")}>
              {saving ? "正在保存…" : "保存文案"}
            </button>
          </div>
        </form>
      ) : (
        <div className="teleprompter" ref={box} style={{ fontSize: size }}>{current.body}</div>
      )}
    </Modal>
  );
}
