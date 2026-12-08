import { useState } from "react";
import { api } from "../api";
import type { Ctx } from "../context";
import { Modal, getError } from "./ui";

export default function DeleteRecordButton({
  run, url, label, name, description, onDeleted, textButton, disabled,
}: {
  run: Ctx["run"];
  url: string;
  label: string;
  name: string;
  description?: string;
  onDeleted?: () => void;
  textButton?: boolean;
  disabled?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function confirm() {
    setBusy(true);
    setError("");
    try {
      const removed = await run(async () => {
        try {
          return await api(url, { method: "DELETE" });
        } catch (failure) {
          setError(getError(failure));
          throw failure;
        }
      }, `${label}已删除`);
      if (removed) {
        setOpen(false);
        onDeleted?.();
      }
    } finally {
      setBusy(false);
    }
  }

  function close() {
    if (!busy) setOpen(false);
  }

  return <>
    <button type="button" className={textButton ? "text-button danger" : "danger"} disabled={disabled}
      onClick={() => { setError(""); setOpen(true); }}>
      删除{label}
    </button>
    {open && <Modal title={`删除${label}`} onClose={close}>
      <p>确认删除「{name}」？</p>
      {description && <p className="muted">{description}</p>}
      {error && <p className="error-text" role="alert">{error}</p>}
      <div className="modal-actions">
        <button type="button" autoFocus disabled={busy} onClick={close}>取消</button>
        <button type="button" className="danger" disabled={busy} onClick={confirm}>
          {busy ? "正在删除…" : "确认删除"}
        </button>
      </div>
    </Modal>}
  </>;
}
