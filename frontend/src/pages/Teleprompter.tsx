import { useEffect, useState, useRef } from "react";

import { patch, type Row } from "../api";
import type { Ctx } from "../context";
import { Field, Modal, getError } from "../components/ui";

export default function Teleprompter({
  draft,
  onClose,
  run,
  onOpenSettings,
  onSaved,
}: {
  draft: Row;
  onClose: () => void;
  run?: Ctx["run"];
  onOpenSettings?: (draft: Row) => void;
  onSaved?: (draft: Row) => void;
}) {
  const [size, setSize] = useState(36),
    [speed, setSpeed] = useState(30),
    [play, setPlay] = useState(false);
  const [edit, setEdit] = useState<{ version: number; body: string } | null>(null);
  const [localBody, setLocalBody] = useState<string | null>(null);
  const [saved, setSaved] = useState<Row | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const current = saved && saved.version > draft.version ? saved : draft;
  const displayedBody = localBody !== null ? localBody : (current.body ?? "");
  const hasLocalOverride = localBody !== null && localBody !== (current.body ?? "");
  const canPersistDraft = Boolean(run && !current.read_only);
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
        setLocalBody(null);
        setEdit(null);
        onSaved?.(result);
      }
    } finally {
      setSaving(false);
    }
  }
  function applyLocalOnly() {
    if (!edit) return;
    setLocalBody(edit.body);
    setEdit(null);
  }

  return (
    <Modal title={`提词器 · ${draft.title}`} onClose={() => { if (!saving) onClose(); }}>
      <div className="button-row" style={{ flexWrap: "wrap", alignItems: "center" }}>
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
        <button disabled={!!edit} onClick={() => {
          setPlay(false);
          setError("");
          setEdit({ version: current.version, body: displayedBody });
        }}>
          编辑文案
        </button>
        {hasLocalOverride && !edit && (
          <button type="button" onClick={() => setLocalBody(null)}>
            恢复原稿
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
      {hasLocalOverride && !edit && (
        <p className="muted" style={{ margin: "6px 0 0", fontSize: 12 }}>
          当前为临时编辑后的提词文本（未改动原稿与审批状态），点击「恢复原稿」可还原。
        </p>
      )}
      {edit ? (
        <form onSubmit={event => { event.preventDefault(); if (canPersistDraft) void saveBody(); else applyLocalOnly(); }}>
          <Field label="口播文案">
            <textarea aria-label="口播文案" rows={12} required maxLength={20000} value={edit.body}
              disabled={saving} onChange={event => setEdit({ ...edit, body: event.target.value })} />
          </Field>
          <p className="muted">
            {canPersistDraft
              ? "可「仅用于本次提词」（不改动审批状态），或「保存文案」写入稿件新版本（需重新批准）。"
              : "支持直接修改停顿、断句与口语化表达，应用后立即用于本次提词滚动。"}
          </p>
          {error && <p role="alert" className="error-text">保存失败：{error}</p>}
          <div className="modal-actions">
            <button type="button" disabled={saving} onClick={() => setEdit(null)}>取消编辑</button>
            {onOpenSettings && (
              <button type="button" disabled={saving || edit.body !== (current.body ?? "")} onClick={() => onOpenSettings(current)}>
                稿件设置
              </button>
            )}
            <button type="button" disabled={saving || !edit.body.trim()} onClick={applyLocalOnly}>
              仅用于本次提词
            </button>
            {canPersistDraft && (
              <button type="submit" className="primary" disabled={saving || !edit.body.trim() || edit.body === (current.body ?? "")}>
                {saving ? "正在保存…" : "保存文案"}
              </button>
            )}
          </div>
        </form>
      ) : (
        <div className="teleprompter" ref={box} style={{ fontSize: size }}>{displayedBody}</div>
      )}
    </Modal>
  );
}
