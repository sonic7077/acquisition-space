"""Cross-platform WorkBuddy Skill installer, native directory picker, and export commander.

Shared by:
- `executor/vcat_agent.py` (bundled inside macOS .pkg & Windows .exe desktop installers)
- `backend/app/crm/` (loopback local-host convenience fallback when running on the user's own computer)

Zero third-party dependencies (Python 3.9+ stdlib only).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
from typing import Any
import urllib.error
from urllib.parse import urlparse
import urllib.request

WORKBUDDY_SKILL_VERSION = "2.1.2"
WECHAT_DECRYPT_SKILL_VERSION = "1.2.7"


def _parse_semver(version: str) -> tuple[int, ...]:
    cleaned = str(version or "").strip().lstrip("vV")
    if not cleaned:
        return (0,)
    parts: list[int] = []
    for seg in cleaned.split("."):
        m = re.match(r"(\d+)", seg.strip())
        parts.append(int(m.group(1)) if m else 0)
    return tuple(parts) or (0,)


def is_semver_older(installed: str, target: str) -> bool:
    """Return True strictly when `installed` is semantically older than `target` (never prompts downgrades)."""
    if not str(installed or "").strip():
        return True
    a = _parse_semver(installed)
    b = _parse_semver(target)
    size = max(len(a), len(b))
    a_pad = a + (0,) * (size - len(a))
    b_pad = b + (0,) * (size - len(b))
    return a_pad < b_pad

SYNC_TO_CRM_SCRIPT = r'''#!/usr/bin/env python3
"""Zero-dependency local WeChat archive -> CRM incremental pusher for WorkBuddy."""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import sys
import urllib.error
from urllib.parse import urlparse
import urllib.request

SUPPORTED_EXTS = {".md", ".txt", ".csv"}
IGNORED_FILES = {"index.html", "search.html", "split_index.json", "readme.md", "汇总_按人统计.csv"}
STATE_FILE = Path.home() / ".crm_wechat_sync" / "state.json"
DATE_LINE_RE = re.compile(r"(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})")


def _urlopen(req: urllib.request.Request, *, timeout: int = 120):
    host = (urlparse(req.full_url).hostname or "").lower()
    if host in ("127.0.0.1", "localhost", "::1"):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        return opener.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def decode_bytes(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def infer_contact_name(root: Path, file_path: Path) -> str:
    rel = file_path.relative_to(root)
    parts = rel.parts
    stem = file_path.stem.strip()
    if re.fullmatch(r"20\d{2}-\d{2}", stem) and len(parts) >= 2:
        name = parts[-2]
    elif len(parts) >= 2 and parts[-2] not in ("个人", "群聊", "公众号", "wx_archive", "微信聊天记录_按人分类"):
        name = parts[-2]
    else:
        name = stem
    return re.sub(r"[_\-\s]*(聊天记录|微信记录|20\d{2}[-_]?\d{2}[-_]?\d{2})$", "", name).strip() or "微信客户"


def filter_text_since(text: str, since_date: str) -> str:
    """Keep header lines and messages whose date >= since_date (YYYY-MM-DD)."""
    if not since_date or not re.fullmatch(r"20\d{2}-\d{2}-\d{2}", since_date):
        return text
    lines = text.splitlines()
    kept = []
    any_dated_line = False
    keep_current = True
    for ln in lines:
        m = DATE_LINE_RE.search(ln)
        if m:
            any_dated_line = True
            y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
            cur_date = f"{y:04d}-{mo:02d}-{d:02d}"
            keep_current = cur_date >= since_date
            if keep_current:
                kept.append(ln)
        elif ln.startswith("#"):
            kept.append(ln)
        elif keep_current:
            kept.append(ln)
    if not any_dated_line:
        return text
    non_header = [x for x in kept if x.strip() and not x.strip().startswith("#")]
    return "\n".join(kept).strip() if non_header else ""


def collect_conversations(
    archive_dir: Path,
    *,
    include_groups: bool = False,
    since_date: str = "",
    tags: list[str] | None = None,
    contact_filter: str = "",
    max_contacts: int = 120,
) -> list[dict]:
    scan_root = (archive_dir / "个人") if (not include_groups and (archive_dir / "个人").is_dir()) else archive_dir
    tag_list = [t.strip() for t in (tags or []) if t.strip()]
    contact_kw = (contact_filter or "").strip().lower()
    by_contact: dict[str, dict] = {}
    for fp in sorted(scan_root.rglob("*")):
        if not fp.is_file():
            continue
        if fp.suffix.lower() not in SUPPORTED_EXTS or fp.name.lower() in IGNORED_FILES:
            continue
        rel_parts = fp.relative_to(archive_dir).parts
        rel_str = fp.relative_to(archive_dir).as_posix()
        if not include_groups and any(seg in ("群聊", "公众号", "系统", "系统消息") for seg in rel_parts):
            continue
        raw = fp.read_bytes()
        if not raw or len(raw) > 10 * 1024 * 1024:
            continue
        text = decode_bytes(raw).strip()
        if not text:
            continue
        contact = infer_contact_name(archive_dir, fp)
        if contact_kw and contact_kw not in contact.lower() and contact_kw not in rel_str.lower():
            continue
        header_tags: list[str] = []
        m_tag_hdr = re.search(r"^\s*>?\s*(?:微信标签|标签)\s*[:：]\s*(.+)$", text[:2000], re.M)
        if m_tag_hdr:
            header_tags = [
                t.strip()
                for t in re.split(r"[,，、;；]+", m_tag_hdr.group(1))
                if t.strip() and t.strip() not in ("无", "暂无", "-")
            ]
        header_remark = ""
        m_rem_hdr = re.search(r"^\s*>?\s*(?:微信备注|备注)\s*[:：]\s*(.+)$", text[:2000], re.M)
        if m_rem_hdr:
            header_remark = m_rem_hdr.group(1).strip()
        matched_tags = list(header_tags)
        if tag_list:
            tag_hits = [
                lbl for lbl in header_tags
                if any(kw.lower() in lbl.lower() for kw in tag_list)
            ]
            remark_hit = bool(header_remark) and any(kw.lower() in header_remark.lower() for kw in tag_list)
            if header_tags or header_remark:
                if not (tag_hits or remark_hit):
                    continue
                matched_tags = tag_hits or header_tags
            else:
                hay = f"{contact} {rel_str} {text[:2000]}".lower()
                matched_tags = [t for t in tag_list if t.lower() in hay]
                if not matched_tags:
                    continue
        if since_date:
            text = filter_text_since(text, since_date)
            if not text:
                continue
        key = contact.lower()
        prev = by_contact.get(key)
        is_md = fp.suffix.lower() == ".md"
        if prev and (prev["_is_md"] and not is_md):
            continue
        if prev and (prev["_is_md"] == is_md) and len(prev["raw_text"]) >= len(text):
            continue
        digest = hashlib.sha256(f"{contact}\n{since_date}\n{text}".encode("utf-8")).hexdigest()
        by_contact[key] = {
            "wechat_name": contact,
            "wechat_remark": header_remark,
            "wechat_tags": matched_tags,
            "raw_text": text[:150000],
            "file_name": rel_str,
            "content_hash": digest,
            "_is_md": is_md,
        }
    items = []
    for item in by_contact.values():
        item.pop("_is_md", None)
        items.append(item)
    return items[:max_contacts]


def push_batch(
    server: str,
    token: str,
    conversations: list[dict],
    *,
    channel: str = "workbuddy_skill",
    force: bool = False,
    skip_filter: bool = False,
) -> dict:
    url = server.rstrip("/") + "/api/crm/wechat-sync/push"
    payload = json.dumps(
        {"channel": channel, "conversations": conversations, "force": force, "skip_filter": skip_filter},
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "X-CRM-Sync-Token": token,
        },
    )
    try:
        with _urlopen(req, timeout=120) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"服务端返回 HTTP {exc.code}: {body}") from exc


def verify_connection(server: str, token: str) -> dict:
    url = server.rstrip("/") + "/api/crm/bot/query"
    payload = json.dumps({"wechat_name": "__crm_sync_healthcheck__"}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "X-CRM-Sync-Token": token,
        },
    )
    try:
        with _urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return {"ok": True, "server": server, "status": resp.status, "response": data}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        return {"ok": False, "server": server, "status": exc.code, "error": body}


def main() -> int:
    parser = argparse.ArgumentParser(description="同步本地微信聊天归档至 CRM 共享知识库")
    parser.add_argument("--config", help="JSON 配置文件路径（默认同目录 config.json）")
    parser.add_argument("--archive-dir", help="wx4-chat-reader 导出目录路径")
    parser.add_argument("--file", help="直接推送单个聊天导出文件（.md/.txt/.csv）")
    parser.add_argument("--wechat-name", help="配合 --file 指定归档的微信名或群名")
    parser.add_argument("--contact", help="仅同步名称包含该关键词的联系人或群聊")
    parser.add_argument("--tags", help="仅同步命中指定标签关键词的会话（逗号分隔）")
    parser.add_argument("--since", help="仅同步该日期及之后的聊天记录（YYYY-MM-DD）")
    parser.add_argument("--server", help="CRM 服务地址，例如 http://127.0.0.1:8787")
    parser.add_argument("--token", help="CRM 微信同步密钥（X-CRM-Sync-Token）")
    parser.add_argument("--channel", default="workbuddy_skill", help="同步通道标识")
    parser.add_argument("--include-groups", action="store_true", help="同时包含群聊记录")
    parser.add_argument("--force", action="store_true", help="忽略本地增量游标，强制重推")
    parser.add_argument("--skip-filter", action="store_true", help="跳过业务关键词筛选（定向导入指定客户/群时启用）")
    parser.add_argument("--check", action="store_true", help="仅验证服务地址与同步密钥是否有效")
    parser.add_argument("--batch-size", type=int, default=15, help="每批推送联系人数量")
    args = parser.parse_args()

    cfg: dict = {}
    cfg_path = Path(args.config) if args.config else (Path(__file__).resolve().parent.parent / "config.json")
    if cfg_path.exists():
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))

    server = str(args.server or cfg.get("server_url") or "").strip()
    token = str(args.token or cfg.get("sync_token") or "").strip()

    if not server or not token or token.startswith("<"):
        print(json.dumps({"ok": False, "error": "请配置有效的 server_url 与 sync_token"}, ensure_ascii=False))
        return 1

    if args.check:
        res = verify_connection(server, token)
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("ok") else 1

    tag_list = [t.strip() for t in re.split(r"[,，、;]+", args.tags or "") if t.strip()]
    since_date = str(args.since or "").strip()
    explicit_target = bool(args.skip_filter or args.file or args.contact or tag_list)

    if args.file:
        fp = Path(args.file).expanduser()
        if not fp.exists() or not fp.is_file():
            print(json.dumps({"ok": False, "error": f"文件不存在：{fp}"}, ensure_ascii=False))
            return 1
        text = decode_bytes(fp.read_bytes()).strip()
        if since_date:
            text = filter_text_since(text, since_date)
        if not text:
            print(json.dumps({"ok": True, "scanned": 1, "pushed": 0, "message": f"该文件在 {since_date} 之后暂无聊天消息"}, ensure_ascii=False))
            return 0
        contact = (args.wechat_name or fp.stem).strip() or "微信客户"
        digest = hashlib.sha256(f"{contact}\n{since_date}\n{text}".encode("utf-8")).hexdigest()
        all_items = [{
            "wechat_name": contact,
            "wechat_tags": tag_list,
            "raw_text": text[:150000],
            "file_name": fp.name,
            "content_hash": digest,
        }]
    else:
        archive_dir = Path(args.archive_dir or cfg.get("archive_dir") or "").expanduser()
        if not archive_dir.exists() or not archive_dir.is_dir():
            print(json.dumps({"ok": False, "error": f"导出目录不存在：{archive_dir}"}, ensure_ascii=False))
            return 1
        all_items = collect_conversations(
            archive_dir,
            include_groups=args.include_groups,
            since_date=since_date,
            tags=tag_list,
            contact_filter=args.contact or "",
        )
        if not all_items:
            desc = f"客户/群「{args.contact}」" if args.contact else (f"标签「{','.join(tag_list)}」" if tag_list else "聊天记录")
            print(json.dumps({
                "ok": True,
                "scanned": 0,
                "pushed": 0,
                "matched": 0,
                "kb_docs": 0,
                "review_items": 0,
                "skipped_irrelevant": 0,
                "details": [],
                "message": f"在目录 {archive_dir} 中未找到符合条件的{desc}" + (f"（起始日期 {since_date}）" if since_date else ""),
            }, ensure_ascii=False))
            return 0

    state = load_state()
    pushed_hashes: dict = state.get("hashes", {})
    pending = [c for c in all_items if args.force or pushed_hashes.get(c["wechat_name"]) != c["content_hash"]]

    if not pending:
        print(json.dumps({
            "ok": True,
            "scanned": len(all_items),
            "pushed": 0,
            "matched": 0,
            "kb_docs": 0,
            "review_items": 0,
            "skipped_irrelevant": 0,
            "details": [],
            "message": "所选联系人的聊天记录均已是最新，无需重复同步",
        }, ensure_ascii=False))
        return 0

    totals: dict = {
        "scanned": len(all_items),
        "pushed": 0,
        "matched": 0,
        "kb_docs": 0,
        "kb_dirs": 0,
        "review_items": 0,
        "skipped_irrelevant": 0,
        "details": [],
    }
    batch_size = max(1, min(30, args.batch_size))
    for i in range(0, len(pending), batch_size):
        chunk = pending[i:i + batch_size]
        res = push_batch(server, token, chunk, channel=args.channel, force=args.force, skip_filter=explicit_target)
        totals["pushed"] += len(chunk)
        totals["matched"] += int(res.get("business_matched", 0))
        totals["kb_docs"] += int(res.get("kb_docs_written", 0))
        totals["kb_dirs"] += int(res.get("kb_dirs_created", 0))
        totals["review_items"] += int(res.get("review_items_created", 0))
        totals["skipped_irrelevant"] += int(res.get("skipped_irrelevant", 0))
        totals["details"].extend(res.get("details") or [])
        for c in chunk:
            pushed_hashes[c["wechat_name"]] = c["content_hash"]
        state["hashes"] = pushed_hashes
        state["last_run_at"] = datetime.now().isoformat(timespec="seconds")
        save_state(state)

    print(json.dumps({"ok": True, **totals}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''


RUN_CRM_EXPORT_SCRIPT = r'''#!/usr/bin/env python3
"""CRM <-> WorkBuddy v2.0 Orchestrator (`crm-wechat-sync`).

Encapsulates the entire 6-step WeChat 4.x client export workflow into deterministic Python phases:
  --phase check    : Pull live CRM export config (tags, lookback/since, archive_dir, auto_push),
                     auto-install/upgrade wechat-4x-decrypt v1.2.4 & deps, locate WeChat 4.x & wcdb-key-tool.
  --phase decrypt  : Always extract fresh keys + decrypt a new decrypted/ snapshot (never reuse stale snapshots).
  --phase export   : Filter personal contacts strictly by WeChat Contact Tags + Remark (`query_contacts_by_tag.py`),
                     run image decryption (`prepare_images.py`), 10-category file archive (`prepare_files.py`),
                     voice preparation (`prepare_voices.py`), and incremental merge export (`export_chat.py`).
                     Optionally auto-pushes exported folders to CRM when no pending voice transcriptions remain.
  --phase finalize : Re-run incremental `export_chat.py --trans-dir` after WorkBuddy completes AudioTranscribe,
                     and push exported folders to CRM if enabled.
  --phase push     : Push exported customer folders (markdown + images + classified files) directly to CRM.

Zero third-party dependencies (Python 3.9+ stdlib only).
"""
from __future__ import annotations

import argparse
import base64
from datetime import date, datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import subprocess
import sys
import time
import urllib.error
from urllib.parse import urlparse
import urllib.request

SKILL_VERSION = "2.1.2"
TARGET_DECRYPT_VERSION = "1.2.7"

SKILL_DIR = Path(__file__).resolve().parent.parent
SKILLS_ROOT = SKILL_DIR.parent
DECRYPT_SKILL_DIR = SKILLS_ROOT / "wechat-4x-decrypt"
CONFIG_PATH = SKILL_DIR / "config.json"
DEFAULT_WORK_DIR = Path.home() / ".workbuddy" / "crm_export_work"

_IGNORED_SCAN_DIRS = {
    "decrypted", "wcdb-key-tool", "voice_wav", "voice_days", "images", "files",
    ".git", "__pycache__", ".venv", "venv", "node_modules",
}
_IGNORED_SCAN_FILES = {
    ".chat_history.json", "index.html", "search.html", "split_index.json",
    "readme.md", "汇总_按人统计.csv", "转写统计.txt", "待转录清单.txt",
    "文件分类归档清单.md", "all_keys.json", "manifest.json",
}
_MEDIA_EXTS = {
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp",
    ".pdf", ".docx", ".doc", ".xlsx", ".xlsm", ".xls", ".pptx", ".ppt",
    ".csv", ".txt", ".md", ".rtf", ".ofd",
    ".mp4", ".mov", ".mp3", ".m4a", ".wav",
    ".zip", ".rar", ".7z",
}
MAX_SINGLE_MEDIA_BYTES = 20 * 1024 * 1024
MAX_CHUNK_MEDIA_BYTES = 10 * 1024 * 1024
MAX_MEDIA_FILES_PER_CONTACT = 120


def _urlopen(req: urllib.request.Request, *, timeout: int = 120):
    host = (urlparse(req.full_url).hostname or "").lower()
    if host in ("127.0.0.1", "localhost", "::1"):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        return opener.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


def _load_local_cfg() -> dict:
    if not CONFIG_PATH.is_file():
        return {}
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_local_cfg_cache(patch_fields: dict) -> None:
    cfg = _load_local_cfg()
    if not cfg:
        return
    changed = False
    for k, v in patch_fields.items():
        if v is not None and cfg.get(k) != v:
            cfg[k] = v
            changed = True
    if changed:
        try:
            CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.chmod(CONFIG_PATH, 0o600)
        except OSError:
            pass


def _api_json(method: str, path: str, payload: dict | None = None, *, timeout: int = 90) -> dict:
    cfg = _load_local_cfg()
    server = str(cfg.get("server_url") or "").strip().rstrip("/")
    token = str(cfg.get("sync_token") or "").strip()
    if not server or not token or token.startswith("<"):
        raise RuntimeError(f"尚未配置 CRM 连接密钥：{CONFIG_PATH}")
    url = server + path
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"X-CRM-Sync-Token": token}
    if body is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with _urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        err_text = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"CRM 服务端返回 HTTP {exc.code}: {err_text[:400]}") from exc


def _parse_semver(v: str) -> tuple[int, ...]:
    cleaned = str(v or "").strip().lstrip("vV")
    if not cleaned:
        return (0,)
    out = []
    for seg in cleaned.split("."):
        m = re.match(r"(\d+)", seg.strip())
        out.append(int(m.group(1)) if m else 0)
    return tuple(out) or (0,)


def _is_older(installed: str, target: str) -> bool:
    a, b = _parse_semver(installed), _parse_semver(target)
    n = max(len(a), len(b))
    return (a + (0,) * (n - len(a))) < (b + (0,) * (n - len(b)))


def _today_str() -> str:
    return date.today().isoformat()


def _clamp_since(raw: str) -> str:
    s = str(raw or "").strip()
    if not s or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return ""
    today = _today_str()
    return today if s > today else s


def _resolve_plan(args: argparse.Namespace) -> dict:
    """Resolve live export plan: CRM live config -> local config.json cache -> CLI overrides."""
    local_cfg = _load_local_cfg()
    remote_cfg: dict = {}
    remote_error = ""
    if not getattr(args, "offline", False):
        try:
            remote_cfg = _api_json("GET", "/api/crm/bot/export-config", timeout=20)
            if isinstance(remote_cfg, dict) and remote_cfg.get("ok"):
                _save_local_cfg_cache({
                    "archive_dir": remote_cfg.get("archive_dir") or local_cfg.get("archive_dir"),
                    "local_kb_sync_dir": remote_cfg.get("local_kb_sync_dir") or local_cfg.get("local_kb_sync_dir") or "",
                    "tags": remote_cfg.get("tags"),
                    "time_mode": remote_cfg.get("time_mode"),
                    "lookback_days": remote_cfg.get("lookback_days"),
                    "export_since_date": remote_cfg.get("export_since_date"),
                    "auto_push_after_export": remote_cfg.get("auto_push_after_export"),
                })
        except Exception as exc:
            remote_error = str(exc)

    src = remote_cfg if (isinstance(remote_cfg, dict) and remote_cfg.get("ok")) else local_cfg
    config_source = "crm_live" if (isinstance(remote_cfg, dict) and remote_cfg.get("ok")) else "local_cache"

    default_dir = "D:\\wx_archive" if os.name == "nt" and Path("D:/").exists() else str(Path.home() / "wx_archive")
    out_dir_raw = str(getattr(args, "out_dir", "") or src.get("archive_dir") or local_cfg.get("archive_dir") or default_dir).strip()
    out_dir = str(Path(out_dir_raw).expanduser())

    if getattr(args, "tags", None) is not None:
        raw_tags = str(args.tags).strip()
        tags = [t.strip() for t in re.split(r"[,，、;；]+", raw_tags) if t.strip()] if raw_tags else []
    else:
        raw_tags_src = src.get("tags")
        if isinstance(raw_tags_src, list):
            tags = [str(t).strip() for t in raw_tags_src if str(t).strip()]
        else:
            tags = []

    time_mode = str(src.get("time_mode") or "recent_days").strip()
    lookback_days = max(1, int(src.get("lookback_days") or 1))
    since_date = ""

    if getattr(args, "since", ""):
        time_mode = "since_date"
        since_date = _clamp_since(args.since)
    elif getattr(args, "days", None):
        time_mode = "recent_days"
        lookback_days = max(1, int(args.days))
        since_date = (date.today() - timedelta(days=lookback_days)).isoformat()
    elif src.get("since_date") and re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(src.get("since_date"))):
        since_date = _clamp_since(str(src.get("since_date")))
    elif time_mode == "since_date" and src.get("export_since_date"):
        since_date = _clamp_since(str(src.get("export_since_date")))
    else:
        since_date = (date.today() - timedelta(days=lookback_days)).isoformat()

    auto_push = bool(src.get("auto_push_after_export", True))
    if getattr(args, "push", False):
        auto_push = True
    elif getattr(args, "no_push", False):
        auto_push = False

    work_dir = Path(getattr(args, "work_dir", "") or DEFAULT_WORK_DIR).expanduser()
    decrypted_dir = Path(getattr(args, "decrypted_dir", "") or (work_dir / "decrypted")).expanduser()
    local_kb_sync_dir_raw = str(src.get("local_kb_sync_dir") or local_cfg.get("local_kb_sync_dir") or "").strip()
    local_kb_sync_dir = str(Path(local_kb_sync_dir_raw).expanduser()) if local_kb_sync_dir_raw else ""

    return {
        "config_source": config_source,
        "remote_error": remote_error,
        "server_url": str(local_cfg.get("server_url") or ""),
        "out_dir": out_dir,
        "local_kb_sync_dir": local_kb_sync_dir,
        "tags": tags,
        "time_mode": time_mode,
        "lookback_days": lookback_days,
        "since_date": since_date,
        "include_groups": False,
        "auto_push_after_export": auto_push,
        "work_dir": str(work_dir),
        "decrypted_dir": str(decrypted_dir),
        "target_decrypt_version": str(remote_cfg.get("decrypt_skill_version") or TARGET_DECRYPT_VERSION),
        "target_crm_version": str(remote_cfg.get("crm_skill_version") or SKILL_VERSION),
    }


def _get_installed_decrypt_version() -> str:
    pf = DECRYPT_SKILL_DIR / "scripts" / "prepare_files.py"
    if not pf.is_file():
        return ""
    try:
        m = re.search(r'SKILL_VERSION\s*=\s*"([^"]+)"', pf.read_text(encoding="utf-8", errors="ignore"))
        return m.group(1) if m else "1.1.0"
    except Exception:
        return ""


def _ensure_decrypt_skill_and_deps(target_ver: str, *, auto_install: bool = True, target_crm_ver: str = "") -> dict:
    installed_ver = _get_installed_decrypt_version()
    scripts_ok = all(
        (DECRYPT_SKILL_DIR / "scripts" / fn).is_file()
        for fn in ("find_wechat.py", "query_contacts_by_tag.py", "prepare_images.py", "prepare_files.py", "prepare_voices.py", "export_chat.py")
    )
    need_decrypt_upgrade = (not scripts_ok) or _is_older(installed_ver, target_ver)
    need_crm_upgrade = bool(target_crm_ver and _is_older(SKILL_VERSION, target_crm_ver))
    upgraded = False
    crm_upgraded = False
    upgrade_error = ""
    if (need_decrypt_upgrade or need_crm_upgrade) and auto_install:
        try:
            bundle = None
            try:
                bundle = _api_json("GET", "/api/crm/wechat-sync/crm-skill-bundle", timeout=60)
            except Exception:
                bundle = _api_json("GET", "/api/crm/wechat-sync/decrypt-skill-bundle", timeout=60)
            files_map = bundle.get("decrypt_files") if isinstance(bundle.get("decrypt_files"), dict) else (bundle.get("files") if isinstance(bundle.get("files"), dict) else {})
            if files_map and need_decrypt_upgrade:
                for rel_path, content in files_map.items():
                    clean_rel = str(rel_path).replace("\\", "/").lstrip("/")
                    if not clean_rel or ".." in clean_rel.split("/"):
                        continue
                    target = DECRYPT_SKILL_DIR / clean_rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(str(content), encoding="utf-8")
                    if clean_rel.endswith(".py"):
                        try:
                            os.chmod(target, os.stat(target).st_mode | stat.S_IXUSR | stat.S_IXGRP)
                        except OSError:
                            pass
                upgraded = True
                installed_ver = _get_installed_decrypt_version()
                scripts_ok = True
            crm_map = bundle.get("crm_files") if isinstance(bundle.get("crm_files"), dict) else {}
            if crm_map and need_crm_upgrade:
                for rel_path, content in crm_map.items():
                    clean_rel = str(rel_path).replace("\\", "/").lstrip("/")
                    if not clean_rel or ".." in clean_rel.split("/") or clean_rel == "config.json":
                        continue
                    target = SKILL_DIR / clean_rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(str(content), encoding="utf-8")
                    if clean_rel.endswith(".py"):
                        try:
                            os.chmod(target, os.stat(target).st_mode | stat.S_IXUSR | stat.S_IXGRP)
                        except OSError:
                            pass
                crm_upgraded = True
        except Exception as exc:
            upgrade_error = str(exc)

    missing_pkgs = []
    for mod_name, pkg_name in (("zstandard", "zstandard"), ("Crypto", "pycryptodome"), ("pysilk", "pysilk")):
        try:
            __import__(mod_name)
        except ImportError:
            missing_pkgs.append(pkg_name)
    installed_deps = []
    if missing_pkgs and auto_install:
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "pip", "install", "--quiet", "--no-cache-dir", *missing_pkgs],
                capture_output=True, text=True, timeout=120,
            )
            if proc.returncode == 0:
                installed_deps = list(missing_pkgs)
                missing_pkgs = []
        except Exception:
            pass

    return {
        "decrypt_skill_dir": str(DECRYPT_SKILL_DIR),
        "installed_version": installed_ver,
        "target_version": target_ver,
        "scripts_ok": scripts_ok,
        "upgraded": upgraded,
        "crm_upgraded": crm_upgraded,
        "upgrade_error": upgrade_error,
        "missing_deps": missing_pkgs,
        "installed_deps": installed_deps,
    }


def _find_wcdb_key_tool(work_dir: Path) -> Path | None:
    is_win = platform.system().lower().startswith("win")
    fname = "wcdb_key_tool_windows.py" if is_win else "wcdb_key_tool_macos.py"
    candidates = [
        work_dir / "wcdb-key-tool" / fname,
        DECRYPT_SKILL_DIR / "wcdb-key-tool" / fname,
        SKILL_DIR / "wcdb-key-tool" / fname,
        Path.home() / "wcdb-key-tool" / fname,
        Path.cwd() / "wcdb-key-tool" / fname,
    ]
    for p in candidates:
        if p.is_file():
            return p
    return None


def _run_find_wechat() -> dict:
    script = DECRYPT_SKILL_DIR / "scripts" / "find_wechat.py"
    if not script.is_file():
        return {"ok": False, "db_dir": "", "raw": "未找到 find_wechat.py"}
    try:
        proc = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=30)
        out = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
        db_dir = ""
        m = re.search(r'--db-dir\s+"([^"]+)"', out) or re.search(r"--db-dir\s+'([^']+)'", out) or re.search(r"--db-dir\s+(\S+)", out)
        if m:
            db_dir = m.group(1).strip()
        return {"ok": proc.returncode == 0, "returncode": proc.returncode, "db_dir": db_dir, "raw": out.strip()[-1200:]}
    except Exception as exc:
        return {"ok": False, "db_dir": "", "raw": str(exc)}


def _build_decrypt_hint(tool_path: Path | None, db_dir: str, work_dir: Path, decrypted_dir: Path) -> str:
    is_win = platform.system().lower().startswith("win")
    keys_file = work_dir / "all_keys.json"
    db_arg = db_dir or "<db_storage路径>"
    if not tool_path:
        return (
            f'git clone --depth 1 https://github.com/TANGandXUE/wcdb-key-tool.git "{work_dir / "wcdb-key-tool"}"'
        )
    if is_win:
        return (
            f'"{sys.executable}" "{tool_path}" extract --db-dir "{db_arg}" --output "{keys_file}" && '
            f'"{sys.executable}" "{tool_path}" decrypt --keys "{keys_file}" --output "{decrypted_dir}"'
        )
    return (
        f'sudo "{sys.executable}" "{tool_path}" extract --db-dir "{db_arg}" --output "{keys_file}" && '
        f'sudo "{sys.executable}" "{tool_path}" decrypt --keys "{keys_file}" --output "{decrypted_dir}"'
    )


def _check_decrypted_freshness(decrypted_dir: Path) -> dict:
    contact_db = decrypted_dir / "contact" / "contact.db"
    if not contact_db.is_file():
        return {"exists": False, "age_minutes": None, "is_fresh": False, "contact_db": str(contact_db)}
    latest_mtime = contact_db.stat().st_mtime
    msg_dir = decrypted_dir / "message"
    if msg_dir.is_dir():
        for fp in msg_dir.glob("message_*.db"):
            try:
                latest_mtime = max(latest_mtime, fp.stat().st_mtime)
            except OSError:
                pass
    age_min = round(max(0.0, (time.time() - latest_mtime) / 60.0), 1)
    return {
        "exists": True,
        "age_minutes": age_min,
        "is_fresh": age_min <= 45.0,
        "updated_at": datetime.fromtimestamp(latest_mtime).strftime("%Y-%m-%d %H:%M:%S"),
        "contact_db": str(contact_db),
    }


def _collect_pending_voices(contact_dir: Path, since_date: str) -> list[dict]:
    voice_days = contact_dir / "voice_days"
    if not voice_days.is_dir():
        return []
    pending = []
    manifest: dict = {}
    mf_path = voice_days / "manifest.json"
    if mf_path.is_file():
        try:
            manifest = json.loads(mf_path.read_text(encoding="utf-8"))
        except Exception:
            manifest = {}
    for wav_fp in sorted(voice_days.glob("20??-??-??.wav")):
        day = wav_fp.stem
        if since_date and day < since_date:
            continue
        trans_fp = voice_days / f"trans_{day}.txt"
        needs_trans = (
            not trans_fp.is_file()
            or trans_fp.stat().st_size == 0
            or wav_fp.stat().st_mtime > trans_fp.stat().st_mtime + 2
        )
        if needs_trans:
            info = manifest.get(day) if isinstance(manifest, dict) else None
            pending.append({
                "day": day,
                "wav_path": str(wav_fp),
                "trans_path": str(trans_fp),
                "count": int(info.get("count") or 0) if isinstance(info, dict) else 0,
                "duration_sec": float(info.get("duration") or 0) if isinstance(info, dict) else 0.0,
            })
    return pending


def _extract_chat_header_identity(chat_text: str, fallback_name: str) -> tuple[str, str, str]:
    """Return `(wechat_name, wechat_id, wechat_remark)` parsed from `export_chat.py` Markdown header."""
    wname = fallback_name
    wxid = ""
    remark = ""
    head = (chat_text or "")[:2000]
    m_sess = re.search(r"^\s*>\s*会话[：:]\s*(.+?)(?:[（(]([^）)]+)[）)])?\s*$", head, re.M)
    if m_sess:
        if m_sess.group(1) and m_sess.group(1).strip():
            wname = m_sess.group(1).strip()
        if m_sess.group(2) and m_sess.group(2).strip():
            wxid = m_sess.group(2).strip()
    m_rem = re.search(r"^\s*>\s*微信备注[：:]\s*(.+)$", head, re.M)
    if m_rem:
        remark = m_rem.group(1).strip()
    return wname, wxid, remark


def _clean_match_tokens(name: str) -> list[str]:
    raw = str(name or "").strip()
    if not raw:
        return []
    out: list[str] = [raw.lower()]
    stripped = re.sub(r"[\[【(（][^\]】)）]*[\]】)）]", " ", raw).strip()
    if stripped and stripped.lower() not in out:
        out.append(stripped.lower())
    plain = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]+", "", stripped).strip().lower()
    if len(plain) >= 2 and plain not in out:
        out.append(plain)
    return out


def _find_matching_local_kb_dirs(local_kb_root: Path, folder_name: str, display_name: str, remark: str) -> list[Path]:
    """If the user also configured a separate local customer files folder (`local_kb_sync_dir`), locate
    any subfolder matching this customer (by folder name, display name, remark, or emoji-stripped name).
    """
    if not local_kb_root.is_dir():
        return []
    want_tokens: list[str] = []
    for cand in (folder_name, display_name, remark):
        for tk in _clean_match_tokens(cand):
            if len(tk) >= 2 and tk not in want_tokens:
                want_tokens.append(tk)
    if not want_tokens:
        return []
    matched: list[Path] = []
    try:
        children = sorted(p for p in local_kb_root.iterdir() if p.is_dir() and not p.name.startswith("."))
    except OSError:
        return []
    for sub in children:
        sub_tokens = _clean_match_tokens(sub.name)
        if any(wt == st for wt in want_tokens for st in sub_tokens):
            matched.append(sub)
    return matched


def _collect_contact_media_candidates(
    out_dir: Path,
    cdir: Path,
    *,
    extra_dirs: list[Path] | None = None,
) -> tuple[list[tuple[str, Path, int, int]], int]:
    """Collect ALL customer media/document files inside `cdir` (`files/`, `images/`, AND standalone docs/subfolders)
    plus any matched extra local customer directories. Returns `(items, oversize_count)` where each item is
    `(rel_path_from_out_dir, abs_path, size_bytes, priority)` with priority 0 = docs/files/ZIPs, 1 = images/.
    """
    skip_dirs = {"decrypted", "wcdb-key-tool", "voice_wav", "voice_days", ".git", "__pycache__", ".venv", "venv", "node_modules", "__macosx"}
    items: list[tuple[str, Path, int, int]] = []
    oversize_count = 0
    seen_real: set[str] = set()

    def _scan_dir(base_dir: Path, *, rel_prefix: str, is_extra_local: bool) -> None:
        nonlocal oversize_count
        if not base_dir.is_dir():
            return
        for mp in sorted(base_dir.rglob("*")):
            if not mp.is_file() or mp.name.startswith(".") or mp.name.startswith("~$"):
                continue
            try:
                rel_sub = mp.relative_to(base_dir).as_posix()
            except ValueError:
                continue
            parts_low = [seg.lower() for seg in Path(rel_sub).parts]
            if any(seg.startswith(".") or seg in skip_dirs for seg in parts_low):
                continue
            low_name = mp.name.lower()
            if low_name in _IGNORED_SCAN_FILES or low_name.startswith("trans_"):
                continue
            ext_low = mp.suffix.lower()
            if ext_low not in _MEDIA_EXTS:
                continue
            in_files = "files" in parts_low[:-1]
            in_images = "images" in parts_low[:-1]
            if not is_extra_local and not in_files and not in_images:
                # Skip chat transcript files directly at customer folder root
                if ext_low in (".html", ".htm", ".json") or (len(parts_low) == 1 and ext_low in (".md", ".csv", ".txt")):
                    continue
                if ext_low == ".md" and mp.name.startswith("与") and "聊天记录" in mp.name:
                    continue
            if is_extra_local and ext_low == ".json":
                continue
            try:
                real_key = str(mp.resolve())
                if real_key in seen_real:
                    continue
                seen_real.add(real_key)
                sz = mp.stat().st_size
            except OSError:
                continue
            if sz <= 0:
                continue
            if sz > MAX_SINGLE_MEDIA_BYTES:
                oversize_count += 1
                continue
            rel_out = f"{rel_prefix}/{rel_sub}" if rel_prefix else mp.relative_to(out_dir).as_posix()
            priority = 1 if (in_images and not is_extra_local) else 0
            items.append((rel_out, mp, sz, priority))

    _scan_dir(cdir, rel_prefix="", is_extra_local=False)
    for ex_dir in extra_dirs or []:
        try:
            if ex_dir.resolve() == cdir.resolve():
                continue
        except OSError:
            pass
        c_rel = cdir.relative_to(out_dir).as_posix()
        _scan_dir(ex_dir, rel_prefix=f"{c_rel}/files/本地资料", is_extra_local=True)

    # Documents/ZIPs/standalone files FIRST (newest first), then images/ (newest first)
    def _mtime(p: Path) -> float:
        try:
            return p.stat().st_mtime
        except OSError:
            return 0.0

    items.sort(key=lambda x: (x[3], -_mtime(x[1]), x[0]))
    return items[:MAX_MEDIA_FILES_PER_CONTACT], oversize_count


def _collect_customer_bundles_for_push(
    out_dir: Path,
    *,
    target_folders: list[str] | None = None,
    local_kb_sync_dir: str = "",
    max_contacts: int = 150,
) -> list[dict]:
    """Scan `out_dir` into per-customer bundles (chat markdown + ALL local files/images/subfolders in that folder)."""
    if not out_dir.is_dir():
        return []
    wanted_set = {str(f).strip().lower() for f in (target_folders or []) if str(f).strip()}
    candidates: list[Path] = []
    for fp in sorted(out_dir.rglob("*")):
        if not fp.is_file():
            continue
        rel_parts = fp.relative_to(out_dir).parts
        if any(p.startswith(".") or p in _IGNORED_SCAN_DIRS for p in rel_parts):
            continue
        if any(p in ("群聊", "公众号", "系统", "系统消息") for p in rel_parts):
            continue
        low = fp.name.lower()
        if low in _IGNORED_SCAN_FILES or low.startswith("trans_"):
            continue
        if fp.suffix.lower() not in {".md", ".txt", ".csv", ".json"}:
            continue
        if fp.suffix.lower() == ".json" and low != "matches.json" and "chat" not in low and "msg" not in low:
            continue
        if wanted_set:
            if fp.parent == out_dir or fp.parent.name.strip().lower() not in wanted_set:
                continue
        candidates.append(fp)

    md_stems = {(fp.parent, fp.stem) for fp in candidates if fp.suffix.lower() == ".md"}
    by_dir: dict[Path, list[dict]] = {}
    for fp in candidates:
        if fp.suffix.lower() in {".csv", ".txt"} and (fp.parent, fp.stem) in md_stems:
            continue
        try:
            raw = fp.read_bytes()
        except OSError:
            continue
        if not raw or len(raw) > 8 * 1024 * 1024:
            continue
        text = ""
        for enc in ("utf-8-sig", "utf-8", "gb18030"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if not text:
            text = raw.decode("utf-8", errors="replace")
        if not text.strip():
            continue
        by_dir.setdefault(fp.parent, []).append({
            "rel_path": fp.relative_to(out_dir).as_posix(),
            "content": text,
            "mtime": int(fp.stat().st_mtime),
        })

    local_kb_root = Path(local_kb_sync_dir).expanduser() if local_kb_sync_dir else None
    if local_kb_root is not None:
        try:
            if not local_kb_root.is_dir() or local_kb_root.resolve() == out_dir.resolve():
                local_kb_root = None
        except OSError:
            local_kb_root = None

    bundles: list[dict] = []
    for cdir in sorted(by_dir.keys()):
        chat_files = by_dir[cdir]
        # Skip group chats that were exported directly into out_dir root from earlier manual runs
        primary_txt = chat_files[0]["content"] if chat_files else ""
        wname, wxid, remark = _extract_chat_header_identity(primary_txt, cdir.name if cdir != out_dir else "")
        if "@chatroom" in wxid.lower():
            continue
        extra_dirs: list[Path] = []
        if local_kb_root is not None and cdir != out_dir:
            extra_dirs = _find_matching_local_kb_dirs(local_kb_root, cdir.name, wname, remark)
        media_items: list[tuple[str, Path, int, int]] = []
        oversize_cnt = 0
        if cdir != out_dir:
            media_items, oversize_cnt = _collect_contact_media_candidates(out_dir, cdir, extra_dirs=extra_dirs)
        bundles.append({
            "key": cdir.relative_to(out_dir).as_posix() if cdir != out_dir else wname,
            "folder_name": cdir.name if cdir != out_dir else wname,
            "wechat_name": wname or cdir.name,
            "wechat_id": wxid,
            "chat_files": chat_files,
            "media_items": media_items,
            "oversize_count": oversize_cnt,
        })
        if len(bundles) >= max_contacts:
            break
    return bundles


def _collect_virtual_files_for_push(out_dir: Path, *, max_files: int = 150) -> list[dict]:
    """Backwards-compatible flat virtual file collector (includes files/, images/ AND standalone customer folder files)."""
    bundles = _collect_customer_bundles_for_push(out_dir, max_contacts=max_files)
    files_out: list[dict] = []
    total_media_bytes = 0
    for b in bundles:
        for cf in b["chat_files"]:
            files_out.append(cf)
        for rel_out, mp, sz, _ in b["media_items"]:
            if total_media_bytes + sz > 80 * 1024 * 1024:
                continue
            try:
                raw_b = mp.read_bytes()
            except OSError:
                continue
            total_media_bytes += len(raw_b)
            files_out.append({
                "rel_path": rel_out,
                "content_b64": base64.b64encode(raw_b).decode("ascii"),
                "is_binary": True,
                "mtime": int(mp.stat().st_mtime),
            })
    return files_out


def _submit_sync_daily_and_wait(payload: dict, *, max_wait_sec: int = 420) -> dict:
    """POST to `/api/crm/wechat-sync/sync-daily` using `async_job=True` + progress polling so heavy OCR/LLM jobs
    NEVER hit Nginx 60s/120s 504 Gateway Timeouts; gracefully handles synchronous responses from older servers.
    """
    res = _api_json("POST", "/api/crm/wechat-sync/sync-daily", {**payload, "async_job": True}, timeout=180)
    if not (isinstance(res, dict) and res.get("async_job") and res.get("job_id")):
        return res
    job_id = str(res["job_id"])
    deadline = time.time() + max_wait_sec
    while time.time() < deadline:
        time.sleep(2.0)
        prog = _api_json("GET", f"/api/crm/wechat-sync/sync-progress/{job_id}", timeout=30)
        st = str(prog.get("status") or "")
        if st == "succeeded":
            return prog.get("result") if isinstance(prog.get("result"), dict) else {"ok": True, **prog}
        if st == "failed":
            raise RuntimeError(str(prog.get("error") or prog.get("message") or "CRM 异步同步任务失败"))
    raise RuntimeError(f"CRM 异步同步任务超时（>{max_wait_sec}s，job_id={job_id}）")


def _push_folder_to_crm(
    plan: dict,
    *,
    force: bool = False,
    target_folders: list[str] | None = None,
) -> dict:
    """Push customer folders to CRM PER CUSTOMER in size-safe chunks (<=10MB/req, single files up to 20MB),
    pre-deduplicating already-archived files via SHA-256 and using async polling to prevent 413/504 errors.
    """
    out_dir = Path(plan["out_dir"]).expanduser()
    bundles = _collect_customer_bundles_for_push(
        out_dir,
        target_folders=target_folders,
        local_kb_sync_dir=str(plan.get("local_kb_sync_dir") or ""),
    )
    if not bundles:
        return {"ok": True, "pushed": False, "customers_synced": 0, "message": f"目录 {out_dir} 下暂无可推送的客户聊天文件"}

    existing_shas_by_key: dict[str, set[str]] = {}
    if not force:
        try:
            chk = _api_json(
                "POST",
                "/api/crm/wechat-sync/check-media",
                {
                    "contacts": [
                        {"key": b["key"], "wechat_name": b["wechat_name"], "wechat_id": b["wechat_id"], "folder_name": b["folder_name"]}
                        for b in bundles
                    ]
                },
                timeout=30,
            )
            raw_map = chk.get("existing_shas_by_key") if isinstance(chk, dict) else {}
            if isinstance(raw_map, dict):
                for k, v in raw_map.items():
                    if isinstance(v, list):
                        existing_shas_by_key[str(k)] = {str(x).strip().lower() for x in v if x}
        except Exception:
            existing_shas_by_key = {}

    agg: dict = {
        "ok": True,
        "pushed": True,
        "file_count": 0,
        "files_uploaded": 0,
        "files_already_archived": 0,
        "files_skipped_oversize": 0,
        "customers_synced": 0,
        "customers_created": 0,
        "customers_unchanged": 0,
        "days_created": 0,
        "days_updated": 0,
        "days_unchanged": 0,
        "kb_docs_written": 0,
        "policies_imported": 0,
        "medical_reports_imported": 0,
        "proposals_imported": 0,
        "customers": [],
        "errors": [],
    }
    synced_cids: set[str] = set()
    unchanged_names: set[str] = set()

    for b in bundles:
        done_shas = existing_shas_by_key.get(b["key"], set())
        agg["files_skipped_oversize"] += int(b.get("oversize_count") or 0)
        pending_media: list[tuple[str, bytes, int]] = []
        for rel_out, mp, _, _ in b["media_items"]:
            try:
                raw_b = mp.read_bytes()
            except OSError:
                continue
            if not raw_b or len(raw_b) > MAX_SINGLE_MEDIA_BYTES:
                continue
            sha = hashlib.sha256(raw_b).hexdigest()
            if not force and sha in done_shas:
                agg["files_already_archived"] += 1
                continue
            done_shas.add(sha)
            pending_media.append((rel_out, raw_b, int(mp.stat().st_mtime)))

        # Pack unarchived media for THIS customer into <= 10 MB binary chunks (single 10-20 MB file gets own chunk)
        media_chunks: list[list[dict]] = []
        cur_chunk: list[dict] = []
        cur_bytes = 0
        for rel_out, raw_b, mtime_i in pending_media:
            sz = len(raw_b)
            if cur_chunk and (cur_bytes + sz > MAX_CHUNK_MEDIA_BYTES or len(cur_chunk) >= 25):
                media_chunks.append(cur_chunk)
                cur_chunk = []
                cur_bytes = 0
            cur_chunk.append({
                "rel_path": rel_out,
                "content_b64": base64.b64encode(raw_b).decode("ascii"),
                "is_binary": True,
                "mtime": mtime_i,
            })
            cur_bytes += sz
        if cur_chunk:
            media_chunks.append(cur_chunk)
        if not media_chunks:
            media_chunks = [[]]

        for c_idx, m_chunk in enumerate(media_chunks):
            vfiles = [*b["chat_files"], *m_chunk]
            agg["file_count"] += len(vfiles)
            agg["files_uploaded"] += len(m_chunk)
            try:
                res = _submit_sync_daily_and_wait({
                    "dir_path": str(out_dir),
                    "files": vfiles,
                    "since_date": plan.get("since_date") or "",
                    "required_tags": plan.get("tags") or [],
                    "include_groups": False,
                    "strict_tag_only": True,
                    "force": bool(force and c_idx == 0),
                })
            except Exception as exc:
                agg["errors"].append(f"{b['wechat_name']}（第 {c_idx + 1}/{len(media_chunks)} 批）：{exc}")
                continue
            agg["customers_created"] += int(res.get("customers_created") or 0)
            agg["days_created"] += int(res.get("days_created") or 0)
            agg["days_updated"] += int(res.get("days_updated") or 0)
            agg["days_unchanged"] += int(res.get("days_unchanged") or 0)
            agg["kb_docs_written"] += int(res.get("kb_docs_written") or 0)
            agg["policies_imported"] += int(res.get("policies_imported") or 0)
            agg["medical_reports_imported"] += int(res.get("medical_reports_imported") or 0)
            agg["proposals_imported"] += int(res.get("proposals_imported") or 0)
            for c_item in (res.get("customers") or []):
                if isinstance(c_item, dict):
                    cid = str(c_item.get("customer_id") or c_item.get("wechat_name") or "")
                    if cid:
                        synced_cids.add(cid)
                    agg["customers"].append(c_item)
            for u_nm in (res.get("unchanged_customers") or []):
                unchanged_names.add(str(u_nm))

    agg["customers_synced"] = len(synced_cids)
    agg["customers_unchanged"] = len([u for u in unchanged_names if u not in synced_cids])
    if agg["errors"] and agg["customers_synced"] == 0 and agg["kb_docs_written"] == 0:
        agg["ok"] = False
        agg["error"] = "；".join(agg["errors"][:3])
    return agg


def _run_py(script: Path, argv: list[str], *, timeout: int = 180) -> tuple[int, str, str]:
    proc = subprocess.run([sys.executable, str(script), *argv], capture_output=True, text=True, timeout=timeout)
    return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()


def phase_check(args: argparse.Namespace) -> dict:
    plan = _resolve_plan(args)
    Path(plan["out_dir"]).mkdir(parents=True, exist_ok=True)
    work_dir = Path(plan["work_dir"])
    work_dir.mkdir(parents=True, exist_ok=True)

    skill_check = _ensure_decrypt_skill_and_deps(
        plan["target_decrypt_version"],
        auto_install=not args.offline,
        target_crm_ver=plan.get("target_crm_version") or "",
    )
    wechat = _run_find_wechat()
    tool_path = _find_wcdb_key_tool(work_dir)
    freshness = _check_decrypted_freshness(Path(plan["decrypted_dir"]))
    hint = _build_decrypt_hint(tool_path, wechat.get("db_dir") or "", work_dir, Path(plan["decrypted_dir"]))

    return {
        "ok": True,
        "phase": "check",
        "skill_version": SKILL_VERSION,
        "os": platform.system(),
        "python": sys.executable,
        "plan": plan,
        "decrypt_skill": skill_check,
        "wechat": wechat,
        "wcdb_key_tool": str(tool_path) if tool_path else "",
        "decrypted_snapshot": freshness,
        "decrypt_command_hint": hint,
    }


def phase_decrypt(args: argparse.Namespace) -> dict:
    plan = _resolve_plan(args)
    work_dir = Path(plan["work_dir"])
    work_dir.mkdir(parents=True, exist_ok=True)
    decrypted_dir = Path(plan["decrypted_dir"])
    wechat = _run_find_wechat()
    db_dir = str(args.db_dir or wechat.get("db_dir") or "").strip()
    tool_path = _find_wcdb_key_tool(work_dir)
    hint = _build_decrypt_hint(tool_path, db_dir, work_dir, decrypted_dir)

    if not db_dir:
        return {"ok": False, "phase": "decrypt", "error": "未检测到已登录的微信 4.x 数据库目录，请确认微信处于运行并已登录状态。", "wechat": wechat}
    if not tool_path:
        return {"ok": False, "phase": "decrypt", "error": "未找到 wcdb-key-tool，请先克隆或下载 wcdb-key-tool。", "install_hint": hint}

    keys_file = work_dir / "all_keys.json"
    is_win = platform.system().lower().startswith("win")
    if is_win:
        rc1, out1, err1 = _run_py(tool_path, ["extract", "--db-dir", db_dir, "--output", str(keys_file)], timeout=120)
        if rc1 != 0:
            return {"ok": False, "phase": "decrypt", "step": "extract", "error": (err1 or out1)[-600:], "command_hint": hint}
        rc2, out2, err2 = _run_py(tool_path, ["decrypt", "--keys", str(keys_file), "--output", str(decrypted_dir)], timeout=180)
        if rc2 != 0:
            return {"ok": False, "phase": "decrypt", "step": "decrypt", "error": (err2 or out2)[-600:], "command_hint": hint}
        return {
            "ok": True,
            "phase": "decrypt",
            "decrypted_dir": str(decrypted_dir),
            "snapshot": _check_decrypted_freshness(decrypted_dir),
            "message": "已完成最新微信 4.x 密钥提取与全库解密。",
        }

    # macOS requires sudo for lldb/task_for_pid; try non-interactive sudo -n first, else return exact command
    try:
        p1 = subprocess.run(
            ["sudo", "-n", sys.executable, str(tool_path), "extract", "--db-dir", db_dir, "--output", str(keys_file)],
            capture_output=True, text=True, timeout=180,
        )
        if p1.returncode == 0:
            p2 = subprocess.run(
                ["sudo", "-n", sys.executable, str(tool_path), "decrypt", "--keys", str(keys_file), "--output", str(decrypted_dir)],
                capture_output=True, text=True, timeout=180,
            )
            if p2.returncode == 0:
                return {
                    "ok": True,
                    "phase": "decrypt",
                    "decrypted_dir": str(decrypted_dir),
                    "snapshot": _check_decrypted_freshness(decrypted_dir),
                    "message": "已完成 macOS 微信 4.x 密钥提取与全库解密。",
                }
            return {"ok": False, "phase": "decrypt", "step": "decrypt", "error": (p2.stderr or p2.stdout)[-600:], "needs_sudo_command": hint}
    except Exception:
        pass
    return {
        "ok": False,
        "phase": "decrypt",
        "needs_sudo": True,
        "needs_sudo_command": hint,
        "message": "macOS 提取微信 4.x 密钥需要 sudo 权限，请执行 needs_sudo_command 生成最新 decrypted 快照后再继续 --phase export。",
    }


def _export_single_contact(
    *,
    contact: dict,
    decrypted_dir: Path,
    out_root: Path,
    since_date: str,
    run_media: bool = True,
) -> dict:
    wxid = str(contact.get("username") or "").strip()
    display_name = str(contact.get("display_name") or wxid).strip()
    folder_name = str(contact.get("export_folder_name") or display_name or wxid).strip()
    tags_list = contact.get("tags") if isinstance(contact.get("tags"), list) else []
    remark = str(contact.get("remark") or "").strip()
    contact_dir = out_root / folder_name
    contact_dir.mkdir(parents=True, exist_ok=True)

    scripts_dir = DECRYPT_SKILL_DIR / "scripts"
    entry: dict = {
        "wxid": wxid,
        "display_name": display_name,
        "export_folder_name": folder_name,
        "contact_dir": str(contact_dir),
        "tags": tags_list,
        "remark": remark,
        "steps": {},
        "pending_voices": [],
    }

    if run_media:
        rc_img, out_img, err_img = _run_py(
            scripts_dir / "prepare_images.py",
            ["--decrypted-dir", str(decrypted_dir), "--session", wxid, "--out-dir", str(contact_dir)],
            timeout=180,
        )
        entry["steps"]["images"] = {"ok": rc_img == 0, "summary": (out_img or err_img).splitlines()[-1] if (out_img or err_img) else ""}

        file_argv = ["--decrypted-dir", str(decrypted_dir), "--session", wxid, "--out-dir", str(contact_dir)]
        if since_date:
            file_argv += ["--since", since_date]
        rc_file, out_file, err_file = _run_py(scripts_dir / "prepare_files.py", file_argv, timeout=180)
        entry["steps"]["files"] = {"ok": rc_file == 0, "summary": (out_file or err_file).splitlines()[-1] if (out_file or err_file) else ""}

        rc_vc, out_vc, err_vc = _run_py(
            scripts_dir / "prepare_voices.py",
            ["--decrypted-dir", str(decrypted_dir), "--session", wxid, "--out-dir", str(contact_dir)],
            timeout=180,
        )
        entry["steps"]["voices"] = {"ok": rc_vc == 0, "summary": (out_vc or err_vc).splitlines()[-1] if (out_vc or err_vc) else ""}

    pending_voices = _collect_pending_voices(contact_dir, since_date)
    entry["pending_voices"] = pending_voices

    exp_argv = [
        "--decrypted-dir", str(decrypted_dir),
        "--session", wxid,
        "--out-dir", str(contact_dir),
        "--name", display_name,
    ]
    if since_date:
        exp_argv += ["--since", since_date]
    if tags_list:
        exp_argv += ["--tags", ",".join(str(t) for t in tags_list if str(t).strip())]
    if remark:
        exp_argv += ["--remark", remark]
    voice_days_dir = contact_dir / "voice_days"
    if voice_days_dir.is_dir():
        exp_argv += ["--trans-dir", str(voice_days_dir)]

    rc_exp, out_exp, err_exp = _run_py(scripts_dir / "export_chat.py", exp_argv, timeout=180)
    entry["steps"]["export"] = {"ok": rc_exp == 0, "output": (out_exp or err_exp)[-500:]}
    entry["ok"] = rc_exp == 0
    return entry


def _unpack_existing_zips_in_archive(out_dir: Path, *, target_folders: list[str] | None = None) -> list[dict]:
    """Sweep customer folders inside `out_dir` and automatically unpack any legacy/unpacked customer `.zip`
    archives under `<contact>/files/` into per-category subfolders using `prepare_files.py --unpack-existing-only`.
    """
    prep_script = DECRYPT_SKILL_DIR / "scripts" / "prepare_files.py"
    if not out_dir.is_dir() or not prep_script.is_file():
        return []
    wanted = {str(f).strip().lower() for f in (target_folders or []) if str(f).strip()}
    unpacked_reports: list[dict] = []
    for cdir in sorted(p for p in out_dir.iterdir() if p.is_dir() and not p.name.startswith(".")):
        if cdir.name in _IGNORED_SCAN_DIRS or cdir.name in ("群聊", "公众号", "系统", "系统消息"):
            continue
        if wanted and cdir.name.strip().lower() not in wanted:
            continue
        files_dir = cdir / "files"
        if not files_dir.is_dir():
            continue
        has_zip = any(p.is_file() and p.suffix.lower() == ".zip" for p in files_dir.rglob("*.zip"))
        if not has_zip:
            continue
        rc_u, out_u, err_u = _run_py(
            prep_script,
            ["--unpack-existing-only", "--out-dir", str(cdir)],
            timeout=180,
        )
        unpacked_reports.append({
            "folder": cdir.name,
            "ok": rc_u == 0,
            "summary": ((out_u or err_u).splitlines()[-1] if (out_u or err_u) else ""),
        })
    return unpacked_reports


def phase_export(args: argparse.Namespace) -> dict:
    plan = _resolve_plan(args)
    out_root = Path(plan["out_dir"])
    out_root.mkdir(parents=True, exist_ok=True)
    work_dir = Path(plan["work_dir"])
    work_dir.mkdir(parents=True, exist_ok=True)
    decrypted_dir = Path(plan["decrypted_dir"])

    skill_check = _ensure_decrypt_skill_and_deps(
        plan["target_decrypt_version"],
        auto_install=not args.offline,
        target_crm_ver=plan.get("target_crm_version") or "",
    )
    if not skill_check["scripts_ok"]:
        return {"ok": False, "phase": "export", "error": "wechat-4x-decrypt 技能未就绪，请先运行 --phase check 或安装技能。", "decrypt_skill": skill_check}

    fresh = _check_decrypted_freshness(decrypted_dir)
    if not fresh["exists"]:
        return {
            "ok": False,
            "phase": "export",
            "needs_decrypt": True,
            "error": f"未找到解密目录 {decrypted_dir}/contact/contact.db，请先执行重新解密（--phase decrypt）。",
        }
    if not args.allow_stale and fresh["age_minutes"] is not None and fresh["age_minutes"] > 120:
        return {
            "ok": False,
            "phase": "export",
            "needs_decrypt": True,
            "decrypted_snapshot": fresh,
            "error": f"解密快照已过期（距今 {fresh['age_minutes']} 分钟，生成于 {fresh['updated_at']}），为避免漏掉当日最新消息，请先重新解密后再导出（如确认复用请加 --allow-stale）。",
        }

    query_script = DECRYPT_SKILL_DIR / "scripts" / "query_contacts_by_tag.py"
    q_argv = ["--decrypted-dir", str(decrypted_dir), "--json"]
    if plan["tags"]:
        q_argv += ["--tags", ",".join(plan["tags"])]
    else:
        q_argv.append("--all-tagged")

    rc_q, out_q, err_q = _run_py(query_script, q_argv, timeout=60)
    if rc_q != 0:
        return {"ok": False, "phase": "export", "error": f"按标签+备注查询联系人失败: {(err_q or out_q)[-500:]}"}

    try:
        q_data = json.loads(out_q)
    except json.JSONDecodeError as exc:
        return {"ok": False, "phase": "export", "error": f"query_contacts_by_tag.py 返回非 JSON: {exc}", "raw": out_q[:500]}

    raw_contacts = q_data.get("contacts") if isinstance(q_data.get("contacts"), list) else []
    # Hard safety guard: strictly personal contacts (never *@chatroom)
    contacts = [c for c in raw_contacts if isinstance(c, dict) and "@chatroom" not in str(c.get("username") or "")]
    dup_warnings = q_data.get("duplicate_display_names") if isinstance(q_data.get("duplicate_display_names"), list) else []

    if not contacts:
        return {
            "ok": True,
            "phase": "export",
            "plan": plan,
            "matched_count": 0,
            "contacts": [],
            "duplicate_display_names": [],
            "pending_voice_contacts": [],
            "message": f"本次按微信通讯录「标签 + 备注」未匹配到符合关键字「{'、'.join(plan['tags']) or '全部已打标签'}」的个人联系人。",
        }

    results = []
    pending_voice_contacts = []
    for c in contacts:
        r = _export_single_contact(
            contact=c,
            decrypted_dir=decrypted_dir,
            out_root=out_root,
            since_date=plan["since_date"],
            run_media=True,
        )
        results.append(r)
        if r["pending_voices"]:
            pending_voice_contacts.append({
                "wxid": r["wxid"],
                "display_name": r["display_name"],
                "export_folder_name": r["export_folder_name"],
                "voice_days_dir": str(Path(r["contact_dir"]) / "voice_days"),
                "pending_voices": r["pending_voices"],
            })

    state_file = work_dir / "last_export_state.json"
    state_obj = {
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "plan": plan,
        "decrypted_dir": str(decrypted_dir),
        "contacts": contacts,
        "pending_voice_contacts": pending_voice_contacts,
        "duplicate_display_names": dup_warnings,
    }
    state_file.write_text(json.dumps(state_obj, ensure_ascii=False, indent=2), encoding="utf-8")

    # Also sweep & auto-unpack any legacy raw customer `.zip` files across `out_root` before pushing to CRM
    legacy_zip_unpacked = _unpack_existing_zips_in_archive(out_root)

    crm_push_result = None
    auto_sync_error = ""
    exported_folders = [str(r.get("export_folder_name") or "").strip() for r in results if str(r.get("export_folder_name") or "").strip()]
    if plan["auto_push_after_export"] and not pending_voice_contacts and not args.offline:
        try:
            crm_push_result = _push_folder_to_crm(plan, force=False, target_folders=exported_folders)
            if isinstance(crm_push_result, dict) and crm_push_result.get("ok") is False:
                auto_sync_error = str(crm_push_result.get("error") or "自动同步导入 CRM 返回失败状态")
        except Exception as exc:
            auto_sync_error = str(exc)
            crm_push_result = {"ok": False, "error": auto_sync_error}
        if auto_sync_error:
            try:
                _api_json("POST", "/api/crm/bot/export-status", {"status": "failed", "error": auto_sync_error}, timeout=15)
            except Exception:
                pass

    return {
        "ok": not bool(auto_sync_error),
        "phase": "export",
        "plan": plan,
        "decrypted_snapshot": fresh,
        "matched_count": len(results),
        "duplicate_display_names": dup_warnings,
        "contacts": results,
        "legacy_zip_unpacked": legacy_zip_unpacked,
        "pending_voice_contacts": pending_voice_contacts,
        "needs_voice_transcribe": len(pending_voice_contacts) > 0,
        "crm_push_result": crm_push_result,
        "auto_sync_failed": bool(auto_sync_error),
        "error": f"微信聊天已导出到本地，但自动同步导入 CRM 失败：{auto_sync_error}" if auto_sync_error else "",
        "next_step": (
            f"自动同步导入 CRM 失败：{auto_sync_error}，请向用户明确报错并提示检查 CRM 服务连通性或同步密钥。"
            if auto_sync_error
            else (
                "检测到待转写语音，请对 pending_voice_contacts 中每个 wav_path 调用 AudioTranscribe 并写入对应的 trans_path，完成后运行 `python scripts/run_crm_export.py --phase finalize --json` 回填语音并自动导入 CRM。"
                if pending_voice_contacts
                else "导出与自动同步导入 CRM 已全部完成。"
            )
        ),
    }


def phase_finalize(args: argparse.Namespace) -> dict:
    plan = _resolve_plan(args)
    work_dir = Path(plan["work_dir"])
    state_file = work_dir / "last_export_state.json"
    if not state_file.is_file():
        return {"ok": False, "phase": "finalize", "error": f"未找到上次导出状态文件：{state_file}"}
    state = json.loads(state_file.read_text(encoding="utf-8"))
    saved_plan = state.get("plan") if isinstance(state.get("plan"), dict) else plan
    decrypted_dir = Path(args.decrypted_dir or state.get("decrypted_dir") or plan["decrypted_dir"]).expanduser()
    out_root = Path(args.out_dir or saved_plan.get("out_dir") or plan["out_dir"]).expanduser()
    since_date = args.since or saved_plan.get("since_date") or plan["since_date"]

    pending_wxids = {str(x.get("wxid") or "") for x in (state.get("pending_voice_contacts") or []) if isinstance(x, dict)}
    contacts = [c for c in (state.get("contacts") or []) if isinstance(c, dict)]
    reexported = []
    for c in contacts:
        wxid = str(c.get("username") or "")
        if pending_wxids and wxid not in pending_wxids:
            continue
        r = _export_single_contact(
            contact=c,
            decrypted_dir=decrypted_dir,
            out_root=out_root,
            since_date=since_date,
            run_media=False,
        )
        reexported.append(r)

    should_push = bool(saved_plan.get("auto_push_after_export", True)) or plan["auto_push_after_export"]
    if args.push:
        should_push = True
    elif args.no_push:
        should_push = False

    crm_push_result = None
    auto_sync_error = ""
    if should_push and not args.offline:
        merged_plan = {**saved_plan, "out_dir": str(out_root), "since_date": since_date}
        state_folders = [
            str(c.get("export_folder_name") or c.get("display_name") or "").strip()
            for c in contacts
            if str(c.get("export_folder_name") or c.get("display_name") or "").strip()
        ]
        try:
            crm_push_result = _push_folder_to_crm(merged_plan, force=False, target_folders=state_folders or None)
            if isinstance(crm_push_result, dict) and crm_push_result.get("ok") is False:
                auto_sync_error = str(crm_push_result.get("error") or "自动同步导入 CRM 返回失败状态")
        except Exception as exc:
            auto_sync_error = str(exc)
            crm_push_result = {"ok": False, "error": auto_sync_error}
        if auto_sync_error:
            try:
                _api_json("POST", "/api/crm/bot/export-status", {"status": "failed", "error": auto_sync_error}, timeout=15)
            except Exception:
                pass

    return {
        "ok": not bool(auto_sync_error),
        "phase": "finalize",
        "reexported_count": len(reexported),
        "reexported": reexported,
        "crm_push_result": crm_push_result,
        "auto_sync_failed": bool(auto_sync_error),
        "error": f"语音回填已完成，但自动同步导入 CRM 失败：{auto_sync_error}" if auto_sync_error else "",
    }


def phase_push(args: argparse.Namespace) -> dict:
    plan = _resolve_plan(args)
    unpacked = _unpack_existing_zips_in_archive(Path(plan["out_dir"]).expanduser())
    res = _push_folder_to_crm(plan, force=bool(args.force))
    return {"ok": bool(res.get("ok", True)), "phase": "push", "plan": plan, "legacy_zip_unpacked": unpacked, **res}


def phase_unpack_zips(args: argparse.Namespace) -> dict:
    """Standalone helper: unpack and classify any raw customer `.zip` archives under `out_dir` into category folders."""
    plan = _resolve_plan(args)
    out_root = Path(plan["out_dir"]).expanduser()
    unpacked = _unpack_existing_zips_in_archive(out_root)
    return {"ok": True, "phase": "unpack-zips", "out_dir": str(out_root), "unpacked_folders": unpacked}


def phase_reload_config(args: argparse.Namespace) -> dict:
    """Fast config-only reload: fetch latest live export rules from CRM and update local `config.json` cache."""
    plan = _resolve_plan(args)
    return {
        "ok": True,
        "phase": "reload-config",
        "config_source": plan.get("config_source") or "local_cache",
        "remote_error": plan.get("remote_error") or "",
        "config_path": str(CONFIG_PATH),
        "plan": plan,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="CRM WeChat Daily Export Orchestrator (v2.1.2)")
    ap.add_argument("--phase", choices=("check", "decrypt", "export", "finalize", "push", "unpack-zips", "reload-config"), default="check")
    ap.add_argument("--decrypted-dir", default="", help="解密目录路径（默认 ~/.workbuddy/crm_export_work/decrypted）")
    ap.add_argument("--work-dir", default="", help="临时工作目录（默认 ~/.workbuddy/crm_export_work）")
    ap.add_argument("--db-dir", default="", help="微信 4.x db_storage 路径（仅 --phase decrypt 可选覆盖）")
    ap.add_argument("--out-dir", default="", help="导出保存目录（留空自动读取 CRM 最新配置）")
    ap.add_argument("--tags", default=None, help="标签/备注匹配关键字，逗号分隔（留空自动读取 CRM 最新配置）")
    ap.add_argument("--days", type=int, default=None, help="最近 N 天（留空自动读取 CRM 最新配置）")
    ap.add_argument("--since", default="", help="起始日期 YYYY-MM-DD（留空自动读取 CRM 最新配置）")
    ap.add_argument("--push", action="store_true", help="导出完成后强制推送至 CRM 客户档案")
    ap.add_argument("--no-push", action="store_true", help="本次仅导出到本地文件夹，不自动推送至 CRM")
    ap.add_argument("--force", action="store_true", help="推送 CRM 时忽略增量游标强制刷新")
    ap.add_argument("--allow-stale", action="store_true", help="允许复用超过 2 小时的旧 decrypted 快照")
    ap.add_argument("--offline", action="store_true", help="离线模式（仅使用本地 config.json 缓存，不请求 CRM）")
    ap.add_argument("--json", action="store_true", help="输出标准 JSON（WorkBuddy 推荐）")
    args = ap.parse_args()

    dispatch = {
        "check": phase_check,
        "decrypt": phase_decrypt,
        "export": phase_export,
        "finalize": phase_finalize,
        "push": phase_push,
        "unpack-zips": phase_unpack_zips,
        "reload-config": phase_reload_config,
    }
    try:
        result = dispatch[args.phase](args)
    except Exception as exc:
        result = {"ok": False, "phase": args.phase, "error": str(exc)}

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
'''


CRM_MCP_SERVER_SCRIPT = r'''#!/usr/bin/env python3
"""Zero-dependency official stdio MCP Server for Tencent WorkBuddy (`crm-wechat-sync`).

Registered automatically in `~/.workbuddy/mcp.json` under `mcpServers.crm-wechat-sync`.
Reads live `server_url`, `sync_token`, and `archive_dir` from `~/.workbuddy/skills/crm-wechat-sync/config.json`
so secrets are never stored in `mcp.json` and token rotations take effect immediately.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import urllib.error
from urllib.parse import urlparse
import urllib.request

SERVER_INFO = {"name": "crm-wechat-sync", "version": "2.1.2"}
DEFAULT_PROTOCOL_VERSION = "2024-11-05"
SKILL_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = SKILL_DIR / "config.json"
SYNC_SCRIPT_PATH = Path(__file__).resolve().parent / "sync_to_crm.py"
ORCHESTRATOR_SCRIPT_PATH = Path(__file__).resolve().parent / "run_crm_export.py"


def _urlopen(req: urllib.request.Request, *, timeout: int = 60):
    host = (urlparse(req.full_url).hostname or "").lower()
    if host in ("127.0.0.1", "localhost", "::1"):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        return opener.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


def _load_cfg() -> dict:
    if not CONFIG_PATH.is_file():
        return {}
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _api_json(method: str, path: str, payload: dict | None = None, *, timeout: int = 60) -> dict:
    cfg = _load_cfg()
    server = str(cfg.get("server_url") or "").strip().rstrip("/")
    token = str(cfg.get("sync_token") or "").strip()
    if not server or not token or token.startswith("<"):
        raise RuntimeError(f"尚未完成 CRM 同步密钥配置，请在 CRM 页面点击「一键安装技能与 MCP」（配置文件：{CONFIG_PATH}）")
    url = server + path
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"X-CRM-Sync-Token": token}
    if body is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with _urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        err_text = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"CRM 服务端返回 HTTP {exc.code}: {err_text[:400]}") from exc


TOOLS_SPEC = [
    {
        "name": "crm_get_export_config",
        "description": "实时获取 CRM 网页端「微信与 WorkBuddy 同步」保存的最新导出规则：导出目录(archive_dir)、标签+备注匹配关键字(tags)、时间范围(time_mode/lookback_days/since_date)及是否导出后自动推送 CRM(auto_push_after_export)。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "crm_install_wechat_decrypt_skill",
        "description": "当本机 WorkBuddy 尚未安装或需要升级 crm-wechat-sync（v2.1.2 编排技能）或 wechat-4x-decrypt（v1.2.7：支持聊天 .zip 压缩包与历史旧压缩包自动解压并按内含文件真实类别分别存至保单与核保理赔/体检与医疗/方案与计划书等十类目录、增量合并导出不覆盖历史、按微信标签+备注模糊匹配筛选、语音转写、图片解密导出）时，直接通过 MCP 从 CRM 服务端拉取最新技能包并落盘到 ~/.workbuddy/skills/（自动补齐 zstandard/pycryptodome/pysilk 依赖）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "force": {
                    "type": "boolean",
                    "description": "即使已安装也强制覆盖升级为最新版（默认 true）",
                    "default": True,
                },
                "install_deps": {
                    "type": "boolean",
                    "description": "自动安装缺失的 Python 导出依赖包（默认 true）",
                    "default": True,
                },
            },
        },
    },
    {
        "name": "crm_pull_pending_commands",
        "description": "从获客空间 CRM 网页端拉取待执行的微信导出/归纳指令（含标签、客户名/群名、起始日期、保存目录和完整提示词）以及生效中的定时同步规则。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "dispatch_via": {
                    "type": "string",
                    "description": "拉取渠道过滤：workbuddy_mcp（默认）或 any",
                    "default": "workbuddy_mcp",
                },
                "claim": {
                    "type": "boolean",
                    "description": "是否同时将拉取到的待办指令标记为执行中（默认 true）",
                    "default": True,
                },
                "limit": {
                    "type": "integer",
                    "description": "单次最多拉取条数（默认 5）",
                    "default": 5,
                },
            },
        },
    },
    {
        "name": "crm_report_command_result",
        "description": "向 CRM 网页端回传指令执行结果（成功/失败、摘要、同步客户数与写入知识库篇数），实时更新网页端指令队列状态。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "command_id": {"type": "string", "description": "指令 ID（来自 crm_pull_pending_commands）"},
                "status": {"type": "string", "enum": ["succeeded", "failed"], "description": "执行结果状态"},
                "result_summary": {"type": "string", "description": "向用户展示的执行结果摘要"},
                "error_message": {"type": "string", "description": "失败时的错误详情（可选）"},
                "synced_contacts": {"type": "integer", "description": "本次命中的客户数（可选）"},
                "kb_docs_written": {"type": "integer", "description": "本次写入共享知识库「客户档案」的文档数（可选）"},
            },
            "required": ["command_id", "status", "result_summary"],
        },
    },
    {
        "name": "crm_push_wechat_chats",
        "description": "将微信聊天记录推送至 CRM 共享知识库「客户档案/<微信名称>」并生成 AI 检阅摘要。支持三种输入：1) 直接传 wechat_name + raw_text 文本；2) 传单个 file_path 文件；3) 传本地导出目录 archive_dir 并按 tags/contact/since_date 筛选。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "wechat_name": {"type": "string", "description": "直接推送单条会话时的客户微信名或群名"},
                "raw_text": {"type": "string", "description": "直接推送单条会话时的聊天记录正文（Markdown/纯文本）"},
                "wechat_tags": {"type": "array", "items": {"type": "string"}, "description": "客户标签列表（可选）"},
                "archive_dir": {"type": "string", "description": "本地微信导出目录路径（留空默认取 config.json 的 archive_dir）"},
                "file_path": {"type": "string", "description": "单个聊天记录文件路径（.md/.txt/.csv）"},
                "tags": {"type": "string", "description": "按标签筛选（逗号分隔，可选）"},
                "contact": {"type": "string", "description": "按指定客户或群名筛选（可选）"},
                "since_date": {"type": "string", "description": "起始日期 YYYY-MM-DD（可选）"},
                "include_groups": {"type": "boolean", "description": "是否包含群聊（默认 false）", "default": False},
                "force": {"type": "boolean", "description": "忽略增量游标强制重推（默认 true）", "default": True},
            },
        },
    },
    {
        "name": "crm_query_customer_archive",
        "description": "按客户姓名或微信名称查询 CRM 中的客户档案、跟进级别、下次跟进时间与已登记保单信息。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "wechat_name": {"type": "string", "description": "客户微信名称或姓名"},
            },
            "required": ["wechat_name"],
        },
    },
    {
        "name": "crm_list_schedules",
        "description": "查询 CRM 网页端配置的所有微信定时同步规则（含标签、客户、起始回看天数、保存目录与上次执行状态）。",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def _handle_tool_call(name: str, args: dict) -> dict:
    if name == "crm_get_export_config":
        return _api_json("GET", "/api/crm/bot/export-config", timeout=30)

    if name == "crm_install_wechat_decrypt_skill":
        decrypt_dir = SKILL_DIR.parent / "wechat-4x-decrypt"
        prep_f = decrypt_dir / "scripts" / "prepare_files.py"
        already_latest = (
            (decrypt_dir / "SKILL.md").is_file()
            and (decrypt_dir / "scripts" / "export_chat.py").is_file()
            and prep_f.is_file()
            and 'SKILL_VERSION = "1.2.7"' in prep_f.read_text(encoding="utf-8", errors="ignore")
            and ORCHESTRATOR_SCRIPT_PATH.is_file()
            and 'SKILL_VERSION = "2.1.2"' in ORCHESTRATOR_SCRIPT_PATH.read_text(encoding="utf-8", errors="ignore")
        )
        written_count = 0
        crm_written = 0
        if not already_latest or bool(args.get("force", True)):
            bundle = None
            try:
                bundle = _api_json("GET", "/api/crm/wechat-sync/crm-skill-bundle", timeout=60)
            except Exception:
                bundle = _api_json("GET", "/api/crm/wechat-sync/decrypt-skill-bundle", timeout=60)
            files_map = bundle.get("decrypt_files") if isinstance(bundle.get("decrypt_files"), dict) else bundle.get("files")
            if not isinstance(files_map, dict) or not files_map:
                raise RuntimeError("CRM 服务端返回的 wechat-4x-decrypt 技能包为空")
            for rel_path, content in files_map.items():
                clean_rel = str(rel_path).replace("\\", "/").lstrip("/")
                if not clean_rel or ".." in clean_rel.split("/"):
                    continue
                target = decrypt_dir / clean_rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(str(content), encoding="utf-8")
                if clean_rel.endswith(".py"):
                    try:
                        os.chmod(target, os.stat(target).st_mode | stat.S_IXUSR | stat.S_IXGRP)
                    except OSError:
                        pass
                written_count += 1
            crm_map = bundle.get("crm_files") if isinstance(bundle.get("crm_files"), dict) else {}
            for rel_path, content in crm_map.items():
                clean_rel = str(rel_path).replace("\\", "/").lstrip("/")
                if not clean_rel or ".." in clean_rel.split("/") or clean_rel == "config.json":
                    continue
                target = SKILL_DIR / clean_rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(str(content), encoding="utf-8")
                if clean_rel.endswith(".py"):
                    try:
                        os.chmod(target, os.stat(target).st_mode | stat.S_IXUSR | stat.S_IXGRP)
                    except OSError:
                        pass
                crm_written += 1

        deps_installed = []
        if bool(args.get("install_deps", True)):
            missing = []
            for mod_name, pkg_name in (("zstandard", "zstandard"), ("Crypto", "pycryptodome"), ("pysilk", "pysilk")):
                try:
                    __import__(mod_name)
                except ImportError:
                    missing.append(pkg_name)
            if missing:
                try:
                    proc = subprocess.run(
                        [sys.executable, "-m", "pip", "install", "--quiet", "--no-cache-dir", *missing],
                        capture_output=True,
                        text=True,
                        timeout=120,
                    )
                    if proc.returncode == 0:
                        deps_installed = missing
                except Exception:
                    pass

        return {
            "ok": True,
            "installed": True,
            "version": "1.2.7",
            "crm_skill_version": "2.1.2",
            "already_existed": already_latest,
            "skill_dir": str(decrypt_dir),
            "crm_skill_dir": str(SKILL_DIR),
            "written_count": written_count,
            "crm_written_count": crm_written,
            "deps_installed": deps_installed,
            "message": f"crm-wechat-sync v2.1.2 与 wechat-4x-decrypt v1.2.7 技能已就绪（{SKILL_DIR}），支持自动拉取 CRM 最新标签/时间/目录配置、聊天与历史压缩包自动解压并逐个分类归档、增量导出、语音转写、图片解密与按客户分块自动同步本地文件。",
        }

    if name == "crm_pull_pending_commands":
        return _api_json(
            "POST",
            "/api/crm/bot/commands/pull",
            {
                "dispatch_via": str(args.get("dispatch_via") or "workbuddy_mcp"),
                "claim": bool(args.get("claim", True)),
                "limit": int(args.get("limit") or 5),
            },
        )

    if name == "crm_report_command_result":
        cmd_id = str(args.get("command_id") or "").strip()
        if not cmd_id:
            raise ValueError("缺少 command_id")
        return _api_json(
            "POST",
            f"/api/crm/bot/commands/{cmd_id}/report",
            {
                "status": str(args.get("status") or "succeeded"),
                "result_summary": str(args.get("result_summary") or ""),
                "error_message": str(args.get("error_message") or ""),
                "executor_source": "workbuddy_mcp",
                "synced_contacts": int(args.get("synced_contacts") or 0),
                "kb_docs_written": int(args.get("kb_docs_written") or 0),
            },
        )

    if name == "crm_query_customer_archive":
        qname = str(args.get("wechat_name") or "").strip()
        if not qname:
            raise ValueError("请提供 wechat_name")
        return _api_json("POST", "/api/crm/bot/query", {"wechat_name": qname})

    if name == "crm_list_schedules":
        return _api_json("GET", "/api/crm/bot/schedules")

    if name == "crm_push_wechat_chats":
        raw_text = str(args.get("raw_text") or "").strip()
        wechat_name = str(args.get("wechat_name") or "").strip()
        if raw_text and wechat_name:
            tags_val = args.get("wechat_tags") if isinstance(args.get("wechat_tags"), list) else []
            digest = hashlib.sha256(f"{wechat_name}\n{raw_text}".encode("utf-8")).hexdigest()
            return _api_json(
                "POST",
                "/api/crm/wechat-sync/push",
                {
                    "channel": "workbuddy_mcp",
                    "force": bool(args.get("force", True)),
                    "skip_filter": True,
                    "conversations": [
                        {
                            "wechat_name": wechat_name,
                            "wechat_tags": [str(t).strip() for t in tags_val if str(t).strip()],
                            "raw_text": raw_text[:150000],
                            "file_name": f"{wechat_name}.md",
                            "content_hash": digest,
                        }
                    ],
                },
                timeout=120,
            )

        cfg = _load_cfg()
        cmd = [sys.executable, str(SYNC_SCRIPT_PATH), "--channel", "workbuddy_mcp"]
        file_path = str(args.get("file_path") or "").strip()
        if file_path:
            cmd += ["--file", file_path]
            if wechat_name:
                cmd += ["--wechat-name", wechat_name]
        else:
            arch = str(args.get("archive_dir") or cfg.get("archive_dir") or "").strip()
            if not arch:
                raise ValueError("请传入 archive_dir、file_path 或 wechat_name + raw_text")
            cmd += ["--archive-dir", arch]
        if args.get("tags"):
            cmd += ["--tags", str(args["tags"]), "--skip-filter"]
        if args.get("contact"):
            cmd += ["--contact", str(args["contact"]), "--skip-filter"]
        if args.get("since_date"):
            cmd += ["--since", str(args["since_date"])]
        if args.get("include_groups"):
            cmd.append("--include-groups")
        if args.get("force", True):
            cmd.append("--force")
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        out = (proc.stdout or "").strip()
        for line in reversed(out.splitlines()):
            if line.strip().startswith("{"):
                try:
                    parsed = json.loads(line.strip())
                    if proc.returncode == 0 and parsed.get("ok"):
                        return parsed
                    raise RuntimeError(parsed.get("error") or out)
                except json.JSONDecodeError:
                    pass
        if proc.returncode != 0:
            raise RuntimeError((proc.stderr or out or "sync_to_crm.py 执行失败")[-400:])
        return {"ok": True, "output": out}

    raise ValueError(f"未知 MCP 工具: {name}")


def _write_rpc(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _dispatch_message(msg: dict) -> None:
    method = str(msg.get("method") or "")
    msg_id = msg.get("id")
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

    # JSON-RPC notifications have no id and require no response
    if msg_id is None:
        return

    try:
        if method == "initialize":
            client_ver = str(params.get("protocolVersion") or DEFAULT_PROTOCOL_VERSION)
            _write_rpc({
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "protocolVersion": client_ver,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": SERVER_INFO,
                },
            })
            return

        if method == "ping":
            _write_rpc({"jsonrpc": "2.0", "id": msg_id, "result": {}})
            return

        if method == "tools/list":
            _write_rpc({"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS_SPEC}})
            return

        if method == "tools/call":
            tool_name = str(params.get("name") or "")
            tool_args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            try:
                data = _handle_tool_call(tool_name, tool_args)
                _write_rpc({
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}],
                        "isError": False,
                    },
                })
            except Exception as exc:
                _write_rpc({
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)}],
                        "isError": True,
                    },
                })
            return

        _write_rpc({
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        })
    except Exception as exc:
        _write_rpc({
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {"code": -32603, "message": str(exc)},
        })


def _serve_stdio() -> int:
    while True:
        line = sys.stdin.readline()
        if not line:
            break
        raw = line.strip()
        if not raw:
            continue
        # Support Content-Length framed clients if any
        if raw.lower().startswith("content-length:"):
            try:
                length = int(raw.split(":", 1)[1].strip())
            except ValueError:
                continue
            while True:
                hdr = sys.stdin.readline()
                if not hdr or hdr in ("\r\n", "\n"):
                    break
            body = sys.stdin.read(length)
            if not body:
                break
            raw = body.strip()
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(msg, dict):
            _dispatch_message(msg)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="WorkBuddy CRM WeChat Sync MCP Server")
    parser.add_argument("--self-test", action="store_true", help="验证配置与 CRM 连通性")
    args = parser.parse_args()
    if args.self_test:
        res = _api_json("GET", "/api/crm/bot/schedules")
        print(json.dumps({"ok": True, "server_info": SERVER_INFO, "tools": [t["name"] for t in TOOLS_SPEC], "schedules_count": len(res.get("items") or [])}, ensure_ascii=False))
        return 0
    return _serve_stdio()


if __name__ == "__main__":
    sys.exit(main())
'''


def build_workbuddy_recurring_mcp_prompt() -> str:
    return (
        "请调用 crm-wechat-sync MCP 的 crm_pull_pending_commands 工具检查 CRM 网页端是否有待执行的微信导出或同步指令。"
        "如果没有待执行指令，直接回复「暂无新指令」即可结束；"
        "如果有待执行指令，请严格按照指令中的 prompt、保存目录(save_dir)、标签(tags)、客户/群名(contact_name)与起始日期(since_date)执行导出和整理，"
        "完成后调用 crm_push_wechat_chats 将聊天记录写入 CRM 共享知识库「客户档案」，"
        "最后务必调用 crm_report_command_result 把 command_id、status 和执行摘要回报给 CRM 网页端。"
    )


def build_skill_trigger_prompt() -> str:
    """Return the clean 1-sentence WorkBuddy scheduled task / chat trigger for `crm-wechat-sync` v2.0."""
    return (
        "请使用 crm-wechat-sync 技能执行今天的 CRM 客户微信导出任务"
        "（自动同步 CRM 最新保存的标签关键字、时间范围与导出目录，完整处理语音转写、图片解密与十类文件分类归档，并自动同步导入 CRM 客户档案；若自动同步失败请明确报错提示）。"
    )


def build_skill_markdown(server_url: str, default_archive_dir: str = "") -> str:
    clean_url = (server_url or "http://127.0.0.1:8787").rstrip("/")
    sample_dir = default_archive_dir or ("D:\\wx_archive" if platform.system().lower().startswith("win") else "~/wx_archive")
    return f"""---
name: crm-wechat-sync
display_name: CRM 微信客户聊天定时导出与同步
display_name_en: CRM WeChat Client Daily Export & Sync
description: 一键编排执行 CRM 客户微信 4.x 聊天记录导出、语音转文字、图片解密、聊天与历史 .zip 压缩包自动解压并按内含文件真实类别（保单/体检/方案等十类）分类归档，并默认在导出后自动增量推送至 CRM「客户档案与跟进」与共享知识库「客户档案」。当用户或定时任务说"执行今天的 CRM 客户微信导出任务"、"同步微信客户聊天到 CRM"、"按标签导出微信客户记录"时使用。
version: {WORKBUDDY_SKILL_VERSION}
---

# CRM 微信客户聊天定时导出与同步（v{WORKBUDDY_SKILL_VERSION} 编排技能）

本技能已封装完整的微信导出与 CRM 自动导入工作流，无需在定时任务里粘贴长指令。
定时任务或对话中只需一句触发语即可自动读取 CRM 网页端最新保存的**标签关键字、时间范围与保存目录**，并在导出完成后**默认自动增量导入 CRM 客户档案**（也支持口头临时覆盖，如“导出最近 7 天带抖音标签的客户”）。

---

## 标准执行流程（严格按顺序执行 4 步）

> 本技能脚本位于同目录 `scripts/run_crm_export.py`（零第三方依赖），会自动联动本机 `~/.workbuddy/skills/wechat-4x-decrypt`（v{WECHAT_DECRYPT_SKILL_VERSION}）。

### 1. 拉取 CRM 最新配置 & 环境预检（自动补装/升级依赖）

```bash
python3 scripts/run_crm_export.py --phase check --json
```

- 脚本会自动从 CRM（`{clean_url}`）读取最新配置（若离线则回退本机 `config.json`），自动检查并升级 `wechat-4x-decrypt` 至 `v{WECHAT_DECRYPT_SKILL_VERSION}`，补齐 Python 依赖，并探测微信 4.x `db_storage` 路径。
- 若用户本次口头指定了临时条件，可在命令中透传覆盖参数：`--tags "抖音,视频号"`、`--days 3`、`--since 2026-12-20`、`--out-dir "{sample_dir}"`。

### 2. 每次强制重新解密最新微信数据库快照

> **硬性规则**：每次执行都必须重新「提取密钥 + 解密」生成最新 `decrypted/` 快照，**严禁复用旧快照**（旧快照不包含当日最新消息）。

```bash
python3 scripts/run_crm_export.py --phase decrypt --json
```

- **Windows**：自动完成密钥提取与全库解密。
- **macOS**：若提示 `needs_sudo: true`，按返回的 `needs_sudo_command` 执行 `sudo` 解密（或参照 `wechat-4x-decrypt/SKILL.md` 完成最新解密到 `plan.decrypted_dir`）。

### 3. 一键编排导出与默认自动导入 CRM

```bash
python3 scripts/run_crm_export.py --phase export --json
```

单条命令自动完成全部确定性操作：
1. 严格调用 `query_contacts_by_tag.py` 从 `contact.db` 的「标签 + 备注」模糊匹配**个人联系人**（严禁搜聊天正文、严禁导出任何群聊 `*@chatroom`），自动检测完全重名联系人并分配 `export_folder_name`；
2. 对每位命中联系人依次执行 `prepare_images.py`（解密 `.dat` 图片）、`prepare_files.py`（**自动解压聊天及历史遗留的 `.zip` 客户压缩包，将包内每份文件按真实业务类别分别存入 `files/保单与核保理赔/`、`files/体检与医疗/`、`files/方案与计划书/` 等十类目录并清理原压缩包**，严禁传 `--flat` 或 `--no-unzip`）、`prepare_voices.py`（准备语音）、`export_chat.py`（增量合并去重，严禁 `--overwrite` 或 `--no-files`）；
3. 若导出目录中已有旧版遗留未解压的客户 `.zip`（如 `本人保单.zip`、`本人体检报告.zip`），`--phase export` 与 `--phase push` 也会自动调用 `prepare_files.py --unpack-existing-only` 全部补解压并按类存放（也可单独执行 `python3 scripts/run_crm_export.py --phase unpack-zips --json`）；
4. 若无待转写语音，默认自动将导出的客户聊天记录、图片与分类文件（含已解压文件）增量推送导入 CRM「客户档案与跟进」与知识库「客户档案」。若自动同步失败，脚本将返回 `ok: false` 与 `auto_sync_failed: true`，此时必须向用户**明确抛出失败提示与原因**，严禁报喜不报忧。

### 4. 语音转写回填（仅当有待转写语音时执行）& 自动导入汇报

- 检查上一步 JSON 返回的 `pending_voice_contacts`：
  - **若为空数组 `[]`**：直接向用户汇报结果（若 `auto_sync_failed: true` 必须明确突出失败提示）。
  - **若非空**：对每个待转写项中的 `wav_path` 调用 `AudioTranscribe` 工具转写，并将转写结果（保留 `[起,止,speaker]` 行首）写入对应的 `trans_path`（`trans_YYYY-MM-DD.txt`），全部写完后运行收尾命令回填语音并自动推送导入 CRM：
    ```bash
    python3 scripts/run_crm_export.py --phase finalize --json
    ```

---

## 汇报规范

完成后用简洁中文向用户汇报：
1. 本次生效的配置来源（CRM 实时配置 / 本地缓存）、匹配关键字、时间范围与导出目录；
2. 命中的个人客户名称、微信标签/备注及重名提醒（如有）；
3. 导出消息、图片解密、压缩包解压拆解与十类文件分类存放明细、语音转写概况；
4. 自动同步导入 CRM 结果（同步客户数、新增/更新跟进天数及知识库归档数）；**若自动同步失败，必须在首行醒目抛出失败原因与排查建议**。

## 硬性安全边界

- **严禁删除或清空导出目录**，严禁向 `prepare_files.py` / `export_chat.py` 传递 `--overwrite`、`--no-files`、`--no-unzip` 或 `--flat`；
- **严禁按聊天正文关键词筛选**，严禁导出微信群聊（`*@chatroom`）；
- 完整鉴权密钥安全保存在同目录 `config.json`（权限 `600`），请勿在汇报中打印 `sync_token`。

服务地址：`{clean_url}` · 默认导出目录：`{sample_dir}`
"""


def build_skill_files_dict(
    *,
    server_url: str,
    sync_token: str = "",
    token_prefix: str = "",
    archive_dir: str = "",
    export_defaults: dict[str, Any] | None = None,
) -> dict[str, str]:
    clean_url = (server_url or "http://127.0.0.1:8787").rstrip("/")
    default_dir = archive_dir or suggest_default_archive_dir()
    token_placeholder = sync_token or (
        f"<{token_prefix}...请粘贴您在CRM中生成的完整同步密钥>" if token_prefix else "<请粘贴您在CRM微信同步中心生成的同步密钥>"
    )
    defaults = export_defaults if isinstance(export_defaults, dict) else {}
    config_example = json.dumps(
        {
            "server_url": clean_url,
            "sync_token": token_placeholder,
            "archive_dir": default_dir,
            "tags": defaults.get("tags") if isinstance(defaults.get("tags"), list) else [],
            "time_mode": str(defaults.get("time_mode") or "recent_days"),
            "lookback_days": int(defaults.get("lookback_days") or 1),
            "export_since_date": str(defaults.get("export_since_date") or ""),
            "auto_push_after_export": bool(defaults.get("auto_push_after_export", True)),
            "notes": "本文件为模板；通过页面一键安装或一次性安装包安装后会自动生成 config.json。",
        },
        ensure_ascii=False,
        indent=2,
    ) + "\n"
    return {
        "SKILL.md": build_skill_markdown(clean_url, default_dir),
        "scripts/run_crm_export.py": RUN_CRM_EXPORT_SCRIPT,
        "scripts/sync_to_crm.py": SYNC_TO_CRM_SCRIPT,
        "scripts/crm_mcp_server.py": CRM_MCP_SERVER_SCRIPT,
        "config.example.json": config_example,
    }


def suggest_default_archive_dir() -> str:
    sys_name = platform.system().lower()
    if sys_name.startswith("win"):
        if Path("D:/").exists():
            return "D:\\wx_archive"
        return str(Path.home() / "wx_archive")
    return str(Path.home() / "wx_archive")


def _os_label(sys_name: str) -> str:
    if sys_name == "darwin":
        return "macOS"
    if sys_name.startswith("win"):
        return "Windows"
    return "Linux"


def open_native_directory_picker(
    prompt: str = "请选择或新建微信聊天记录保存目录",
    initial_dir: str = "",
) -> dict[str, Any]:
    """Open native OS folder picker dialog (with 'New Folder' creation support on macOS & Windows)."""
    sys_name = platform.system().lower()
    clean_prompt = (prompt or "请选择或新建保存目录").replace('"', "").replace("'", "")
    init_path = Path(initial_dir).expanduser() if (initial_dir or "").strip() else None
    if init_path and not init_path.is_dir():
        init_path = init_path.parent if init_path.parent.is_dir() else None

    if sys_name == "darwin":
        loc_clause = ""
        if init_path and init_path.is_dir():
            safe_loc = str(init_path).replace("\\", "\\\\").replace('"', '\\"')
            loc_clause = f' default location (POSIX file "{safe_loc}")'
        script = (
            f'set chosen to choose folder with prompt "{clean_prompt}"{loc_clause}\n'
            'return POSIX path of chosen\n'
        )
        proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=300)
        if proc.returncode != 0:
            err = (proc.stderr or "").strip()
            if "-128" in err or "User canceled" in err:
                return {"cancelled": True, "path": "", "os_platform": sys_name}
            raise RuntimeError(err or "打开 macOS 目录选择弹窗失败")
        chosen = (proc.stdout or "").strip().rstrip("/") or "/"
        return {"cancelled": False, "path": chosen, "os_platform": sys_name, "exists": Path(chosen).is_dir()}

    if sys_name.startswith("win"):
        init_clause = ""
        if init_path and init_path.is_dir():
            safe_win = str(init_path).replace("'", "''")
            init_clause = f"$dlg.SelectedPath = '{safe_win}'; "
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$dlg = New-Object System.Windows.Forms.FolderBrowserDialog; "
            f"$dlg.Description = '{clean_prompt}'; "
            "$dlg.ShowNewFolderButton = $true; "
            f"{init_clause}"
            "$top = New-Object System.Windows.Forms.Form; $top.TopMost = $true; "
            "if ($dlg.ShowDialog($top) -eq [System.Windows.Forms.DialogResult]::OK) { "
            "  Write-Output $dlg.SelectedPath "
            "}"
        )
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-STA", "-Command", ps],
            capture_output=True,
            text=True,
            timeout=300,
        )
        if proc.returncode != 0:
            raise RuntimeError((proc.stderr or "").strip() or "打开 Windows 文件夹选择弹窗失败")
        chosen = (proc.stdout or "").strip()
        if not chosen:
            return {"cancelled": True, "path": "", "os_platform": sys_name}
        return {"cancelled": False, "path": chosen, "os_platform": sys_name, "exists": Path(chosen).is_dir()}

    cmd = ["zenity", "--file-selection", "--directory", f"--title={clean_prompt}"]
    if init_path and init_path.is_dir():
        cmd.append(f"--filename={str(init_path)}/")
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if proc.returncode == 1:
        return {"cancelled": True, "path": "", "os_platform": sys_name}
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or "").strip() or "打开目录选择弹窗失败")
    chosen = (proc.stdout or "").strip()
    return {"cancelled": not chosen, "path": chosen, "os_platform": sys_name, "exists": bool(chosen and Path(chosen).is_dir())}


def open_directory_in_explorer(raw_path: str) -> bool:
    p = Path(str(raw_path or "").strip()).expanduser()
    if not str(raw_path or "").strip():
        return False
    p.mkdir(parents=True, exist_ok=True)
    sys_name = platform.system().lower()
    try:
        if sys_name == "darwin":
            subprocess.Popen(["open", str(p)])
        elif sys_name.startswith("win"):
            subprocess.Popen(["explorer", str(p)])
        else:
            subprocess.Popen(["xdg-open", str(p)])
        return True
    except Exception:
        return False


def get_workbuddy_local_status() -> dict[str, Any]:
    sys_name = platform.system().lower()
    wb_root = Path.home() / ".workbuddy"
    skills_root = wb_root / "skills"
    crm_skill_dir = skills_root / "crm-wechat-sync"
    crm_script = crm_skill_dir / "scripts" / "sync_to_crm.py"
    crm_orchestrator = crm_skill_dir / "scripts" / "run_crm_export.py"
    crm_skill_md = crm_skill_dir / "SKILL.md"
    crm_cfg_path = crm_skill_dir / "config.json"
    crm_installed_ver = ""
    if crm_skill_md.is_file():
        try:
            m_cv = re.search(r"^version:\s*([^\s]+)", crm_skill_md.read_text(encoding="utf-8", errors="ignore"), re.M)
            crm_installed_ver = m_cv.group(1).strip() if m_cv else ("1.5.0" if crm_script.is_file() else "")
        except Exception:
            crm_installed_ver = "1.5.0" if crm_script.is_file() else ""
    crm_orchestrator_ready = bool(
        crm_orchestrator.is_file()
        and crm_installed_ver
        and not is_semver_older(crm_installed_ver, WORKBUDDY_SKILL_VERSION)
    )
    crm_needs_update = bool(not crm_orchestrator_ready)

    wx4_dir = skills_root / "wx4-chat-reader"
    wx4_by_person = wx4_dir / "scripts" / "wx_by_person.py"
    wx4_export = wx4_dir / "scripts" / "wx_export.py"
    wx4_venv_py = (
        Path.home() / ".wx_export_work" / "venv" / ("Scripts/python.exe" if sys_name.startswith("win") else "bin/python")
    )
    decrypt_skill_dir = skills_root / "wechat-4x-decrypt"
    decrypt_export_py = decrypt_skill_dir / "scripts" / "export_chat.py"
    decrypt_skill_md = decrypt_skill_dir / "SKILL.md"
    decrypt_prep_files_py = decrypt_skill_dir / "scripts" / "prepare_files.py"
    decrypt_installed = decrypt_export_py.is_file() and decrypt_skill_md.is_file()
    decrypt_version = ""
    if decrypt_installed:
        try:
            pf_txt = decrypt_prep_files_py.read_text(encoding="utf-8", errors="ignore") if decrypt_prep_files_py.is_file() else ""
            m_ver = re.search(r'SKILL_VERSION\s*=\s*"([^"]+)"', pf_txt)
            decrypt_version = m_ver.group(1) if m_ver else "1.1.0"
        except Exception:
            decrypt_version = "1.1.0"
    decrypt_needs_update = bool(decrypt_installed and is_semver_older(decrypt_version, WECHAT_DECRYPT_SKILL_VERSION))

    wb_app_found = wb_root.is_dir() or (sys_name == "darwin" and Path("/Applications/WorkBuddy.app").exists())
    wechat_cli = shutil.which("wechat-cli") or ""
    mcp_cfg_path = wb_root / "mcp.json"
    mcp_script_path = crm_skill_dir / "scripts" / "crm_mcp_server.py"
    mcp_registered = False
    mcp_enabled = False
    mcp_command = ""
    if mcp_cfg_path.is_file():
        try:
            mcp_doc = json.loads(mcp_cfg_path.read_text(encoding="utf-8"))
            entry = (mcp_doc.get("mcpServers") or {}).get("crm-wechat-sync")
            if isinstance(entry, dict) and entry.get("command"):
                mcp_registered = True
                mcp_enabled = not bool(entry.get("disabled", False))
                mcp_command = str(entry.get("command") or "")
        except Exception:
            pass

    cfg_data: dict[str, Any] = {}
    if crm_cfg_path.is_file():
        try:
            cfg_data = json.loads(crm_cfg_path.read_text(encoding="utf-8"))
        except Exception:
            cfg_data = {}

    has_token = bool(str(cfg_data.get("sync_token") or "").strip()) and not str(cfg_data.get("sync_token") or "").startswith("<")
    can_direct_export = bool(decrypt_installed or (sys_name.startswith("win") and wx4_by_person.is_file()) or wechat_cli)
    if decrypt_installed:
        export_hint = f"已安装跨平台微信 4.x 导出技能 wechat-4x-decrypt v{decrypt_version}（支持 Windows / macOS、语音转文字、图片解密与其他文件十类智能归档）：在 WorkBuddy 定时任务添加导出指令后，点击 CRM 同步按钮即可按天导入跟进并将往来文件分类归入知识库。"
    elif can_direct_export:
        export_hint = "本机已具备本地微信聊天记录导出能力，导出至保存目录后点击 CRM 同步按钮即可按天导入客户跟进。"
    else:
        export_hint = "请先点击「一键安装微信导出 Skill 到 WorkBuddy」，自动部署跨平台 wechat-4x-decrypt 技能。"

    return {
        "os_platform": sys_name,
        "os_label": _os_label(sys_name),
        "arch": platform.machine().lower(),
        "hostname": platform.node(),
        "workbuddy_installed": wb_app_found,
        "workbuddy_dir": str(wb_root),
        "wechat_4x_decrypt_installed": decrypt_installed,
        "wechat_4x_decrypt_version": decrypt_version,
        "wechat_4x_decrypt_latest_version": WECHAT_DECRYPT_SKILL_VERSION,
        "wechat_4x_decrypt_needs_update": decrypt_needs_update,
        "wechat_4x_decrypt_dir": str(decrypt_skill_dir),
        "crm_skill_installed": crm_script.is_file() or crm_orchestrator.is_file(),
        "crm_skill_version": crm_installed_ver,
        "crm_skill_latest_version": WORKBUDDY_SKILL_VERSION,
        "crm_skill_needs_update": crm_needs_update,
        "crm_orchestrator_ready": crm_orchestrator_ready,
        "crm_skill_dir": str(crm_skill_dir),
        "crm_skill_configured": bool(crm_cfg_path.is_file() and has_token and cfg_data.get("server_url")),
        "configured_server_url": str(cfg_data.get("server_url") or ""),
        "has_sync_token": has_token,
        "saved_archive_dir": str(cfg_data.get("archive_dir") or ""),
        "default_suggested_dir": suggest_default_archive_dir(),
        "wx4_reader_installed": wx4_by_person.is_file() and wx4_export.is_file(),
        "wx4_reader_dir": str(wx4_dir),
        "wx4_reader_venv_ready": wx4_venv_py.is_file(),
        "wechat_cli_installed": bool(wechat_cli),
        "can_direct_export_wechat": can_direct_export,
        "export_capability_hint": export_hint,
        "mcp_config_path": str(mcp_cfg_path),
        "mcp_server_script": str(mcp_script_path),
        "mcp_registered": mcp_registered and mcp_script_path.is_file(),
        "mcp_enabled": mcp_registered and mcp_enabled and mcp_script_path.is_file(),
        "mcp_command": mcp_command,
        "workbuddy_recurring_prompt": build_workbuddy_recurring_mcp_prompt(),
        "scheduler": get_local_scheduler_status(),
    }


def _find_python_for_mcp() -> str:
    """Resolve a stable executable Python 3 interpreter (prefer WorkBuddy's own bundled Python)."""
    wb_py_root = Path.home() / ".workbuddy" / "binaries" / "python"
    if wb_py_root.is_dir():
        cands = []
        for cand in sorted(wb_py_root.rglob("python*")):
            if not cand.is_file():
                continue
            if not re.fullmatch(r"python(\d+(\.\d+)?)?(\.exe)?", cand.name.lower()):
                continue
            if "man" in cand.parts or "share" in cand.parts:
                continue
            if not (cand.suffix.lower() == ".exe" or os.access(cand, os.X_OK)):
                continue
            cands.append(cand)
        if cands:
            return str(cands[-1])
    if not getattr(sys, "frozen", False):
        return sys.executable
    for name in ("python3", "python"):
        found = shutil.which(name)
        if found:
            return found
    for mac_cand in ("/opt/homebrew/bin/python3", "/usr/local/bin/python3", "/usr/bin/python3"):
        if Path(mac_cand).is_file():
            return mac_cand
    return sys.executable


def _smoke_test_mcp_stdio(python_bin: str, script_path: Path) -> tuple[bool, list[str], str]:
    """Spawn crm_mcp_server.py and verify standard JSON-RPC initialize + tools/list handshake."""
    init_req = json.dumps({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "acq-smoke", "version": "1.0"}},
    })
    list_req = json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    try:
        proc = subprocess.run(
            [python_bin, str(script_path)],
            input=f"{init_req}\n{list_req}\n",
            capture_output=True,
            text=True,
            timeout=10,
        )
        lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip().startswith("{")]
        tools: list[str] = []
        init_ok = False
        for ln in lines:
            obj = json.loads(ln)
            if obj.get("id") == 1 and isinstance(obj.get("result"), dict):
                init_ok = True
            if obj.get("id") == 2 and isinstance(obj.get("result"), dict):
                tools = [str(t.get("name") or "") for t in (obj["result"].get("tools") or []) if isinstance(t, dict)]
        if init_ok and tools:
            return True, tools, ""
        return False, tools, (proc.stderr or proc.stdout or "MCP 握手响应异常")[:240]
    except Exception as exc:
        return False, [], str(exc)


def register_workbuddy_mcp_server(
    *,
    server_url: str = "",
    sync_token: str = "",
    archive_dir: str = "",
) -> dict[str, Any]:
    """Ensure crm_mcp_server.py exists and safely merge `crm-wechat-sync` into `~/.workbuddy/mcp.json`."""
    wb_root = Path.home() / ".workbuddy"
    wb_root.mkdir(parents=True, exist_ok=True)
    skill_dir = wb_root / "skills" / "crm-wechat-sync"
    mcp_script = skill_dir / "scripts" / "crm_mcp_server.py"

    # Always make sure skill scripts & config.json are up to date (avoid recursion via register_mcp=False)
    install_workbuddy_crm_skill(
        server_url=server_url,
        sync_token=sync_token,
        archive_dir=archive_dir,
        register_mcp=False,
    )

    py_bin = _find_python_for_mcp()
    mcp_cfg_path = wb_root / "mcp.json"
    doc: dict[str, Any] = {}
    if mcp_cfg_path.is_file():
        try:
            parsed = json.loads(mcp_cfg_path.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                doc = parsed
        except Exception:
            doc = {}
    servers = doc.get("mcpServers")
    if not isinstance(servers, dict):
        servers = {}
        doc["mcpServers"] = servers

    servers["crm-wechat-sync"] = {
        "type": "stdio",
        "command": py_bin,
        "args": [str(mcp_script)],
        "disabled": False,
    }
    tmp_path = wb_root / ".mcp.json.tmp"
    tmp_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp_path, mcp_cfg_path)

    verified, tool_names, err_msg = _smoke_test_mcp_stdio(py_bin, mcp_script)
    return {
        "ok": True,
        "mcp_config_path": str(mcp_cfg_path),
        "mcp_server_script": str(mcp_script),
        "mcp_command": py_bin,
        "mcp_verified": verified,
        "tool_names": tool_names,
        "verify_error": err_msg,
        "restart_hint": "已写入 ~/.workbuddy/mcp.json；如 WorkBuddy 当前已打开，重启一次 WorkBuddy 即可在 MCP 工具列表中看到 crm-wechat-sync（共 5 个工具）。",
        "status": get_workbuddy_local_status(),
    }


def launch_workbuddy_with_prompt(prompt: str = "") -> dict[str, Any]:
    """Copy prompt to OS clipboard and bring Tencent WorkBuddy desktop app to the foreground."""
    sys_name = platform.system().lower()
    copied = False
    clean_prompt = str(prompt or "").strip()
    if clean_prompt:
        try:
            utf8_bytes = clean_prompt.encode("utf-8")
            if sys_name == "darwin":
                clip_env = {**os.environ, "LANG": "en_US.UTF-8", "LC_ALL": "en_US.UTF-8", "LC_CTYPE": "UTF-8"}
                subprocess.run(["pbcopy"], input=utf8_bytes, env=clip_env, timeout=5, check=True)
                copied = True
            elif sys_name.startswith("win"):
                subprocess.run(
                    [
                        "powershell",
                        "-NoProfile",
                        "-Command",
                        "[Console]::InputEncoding = [System.Text.Encoding]::UTF8; Set-Clipboard -Value ([Console]::In.ReadToEnd())",
                    ],
                    input=utf8_bytes,
                    timeout=5,
                    check=True,
                )
                copied = True
            else:
                for clip_cmd in (["wl-copy"], ["xclip", "-selection", "clipboard"]):
                    if shutil.which(clip_cmd[0]):
                        subprocess.run(clip_cmd, input=utf8_bytes, timeout=5, check=True)
                        copied = True
                        break
        except Exception:
            copied = False

    launched = False
    launch_detail = ""
    try:
        if sys_name == "darwin":
            if Path("/Applications/WorkBuddy.app").exists():
                proc = subprocess.run(["open", "-a", "WorkBuddy"], capture_output=True, text=True, timeout=10)
                launched = proc.returncode == 0
                launch_detail = (proc.stderr or "").strip()
            if not launched:
                proc = subprocess.run(["open", "workbuddy://"], capture_output=True, text=True, timeout=10)
                launched = proc.returncode == 0
                launch_detail = (proc.stderr or "").strip()
        elif sys_name.startswith("win"):
            subprocess.Popen(["cmd", "/c", "start", "", "workbuddy://"], shell=False)
            launched = True
        else:
            if shutil.which("xdg-open"):
                subprocess.Popen(["xdg-open", "workbuddy://"])
                launched = True
    except Exception as exc:
        launch_detail = str(exc)

    paste_shortcut = "Cmd+V" if sys_name == "darwin" else "Ctrl+V"
    msg = (
        f"已将指令复制到剪贴板并唤起 WorkBuddy 客户端，直接在对话框按 {paste_shortcut} 回车即可执行"
        if (launched and copied)
        else (
            "已唤起 WorkBuddy 客户端（请粘贴指令执行）"
            if launched
            else f"已复制指令到剪贴板，但未检测到已安装的 WorkBuddy 桌面客户端（{launch_detail or '请手动打开 WorkBuddy'}）"
        )
    )
    return {
        "ok": launched or copied,
        "launched": launched,
        "copied_to_clipboard": copied,
        "message": msg,
    }


def load_bundled_decrypt_skill_files() -> dict[str, str]:
    """Load bundled `wechat-4x-decrypt` skill files from `executor/bundled_skills/wechat-4x-decrypt` if available."""
    out: dict[str, str] = {}
    try:
        here = Path(__file__).resolve().parent
    except Exception:
        return out
    candidates = [
        here / "bundled_skills" / "wechat-4x-decrypt",
        here.parent / "executor" / "bundled_skills" / "wechat-4x-decrypt",
    ]
    for root in candidates:
        if root.is_dir() and (root / "SKILL.md").is_file():
            for fp in sorted(root.rglob("*")):
                if fp.is_file() and "__pycache__" not in fp.parts:
                    rel = fp.relative_to(root).as_posix()
                    try:
                        out[rel] = fp.read_text(encoding="utf-8")
                    except UnicodeDecodeError:
                        continue
            break
    return out


def install_workbuddy_decrypt_skill(files: dict[str, str] | None = None) -> dict[str, Any]:
    """Install/upgrade `wechat-4x-decrypt` (v1.2.3) into `~/.workbuddy/skills/wechat-4x-decrypt/`."""
    skill_files = files if isinstance(files, dict) and files else load_bundled_decrypt_skill_files()
    if not skill_files:
        return {"installed": False, "written_files": [], "reason": "no_bundled_decrypt_files"}
    skill_dir = Path.home() / ".workbuddy" / "skills" / "wechat-4x-decrypt"
    written: list[str] = []
    for rel_path, content in skill_files.items():
        clean_rel = str(rel_path).replace("\\", "/").lstrip("/")
        if not clean_rel or ".." in clean_rel.split("/"):
            continue
        target = skill_dir / clean_rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(str(content), encoding="utf-8")
        if clean_rel.endswith(".py"):
            try:
                os.chmod(target, os.stat(target).st_mode | stat.S_IXUSR | stat.S_IXGRP)
            except OSError:
                pass
        written.append(str(target))
    return {"installed": True, "skill_dir": str(skill_dir), "written_files": written}


def build_simple_workbuddy_schedule_prompt(
    *,
    save_dir: str,
    time_mode: str = "recent_days",
    lookback_days: int = 1,
    since_date: str = "",
    tags: list[str] | None = None,
    targets: list[str] | None = None,
) -> str:
    """Build a concise, copy-paste-ready WorkBuddy scheduled task prompt for `wechat-4x-decrypt` (strictly tag-based)."""
    out_dir = (save_dir or suggest_default_archive_dir()).strip()
    clean_tags = [str(t).strip() for t in (tags or []) if str(t).strip()]

    if time_mode == "since_date" and since_date:
        time_desc = f"从 {since_date} 起至今"
        since_arg_hint = f"--since {since_date}"
    else:
        days = max(1, int(lookback_days or 1))
        time_desc = "最近 1 天（昨天至今天）" if days == 1 else f"最近 {days} 天"
        since_arg_hint = f"--since <今天往前推{days}天的YYYY-MM-DD日期>"

    if clean_tags:
        scope_desc = f"微信通讯录「标签 + 备注」中模糊匹配包含关键字「{'、'.join(clean_tags)}」的个人联系人"
        tag_cli = f'--tags "{",".join(clean_tags)}"'
    else:
        scope_desc = "微信通讯录中打有客户标签或填写了客户备注的个人联系人"
        tag_cli = "--all-tagged"

    return (
        f"请使用 wechat-4x-decrypt 技能（v{WECHAT_DECRYPT_SKILL_VERSION}），在微信保持登录的状态下，从「微信通讯录标签 + 备注」中模糊匹配并导出 {time_desc} 内 {scope_desc} 的微信聊天记录与往来文件：\n"
        f"1. 【每次重新解密获取当日最新消息】每次执行都必须重新「提取密钥 + 解密」生成最新 decrypted 快照，不要复用旧的 decrypted 目录（旧快照里没有之后的新消息）；\n"
        f"2. 【按微信通讯录『标签 + 备注』模糊匹配筛选个人客户】解密数据库后，必须运行 `python scripts/query_contacts_by_tag.py --decrypted-dir decrypted {tag_cli} --json` 从 contact.db（contact_label 标签 + contact.remark 备注）筛出标签名或通讯录备注包含上述任一关键字的个人联系人 wxid、标签与备注（严禁使用 query_messages.py --keywords 搜索聊天正文关键词，严禁导出任何群聊 *@chatroom）；\n"
        f"3. 【三大媒体完整处理：语音转写 + 图片解密 + 其他文件分类归档】对每位命中的个人联系人，依次完成：\n"
        f"   - 语音：运行 prepare_voices.py 并调用 AudioTranscribe 逐天转写回填；\n"
        f"   - 图片：运行 prepare_images.py 解密 .dat(V2) 图片到 `<客户目录>/images/`；\n"
        f"   - 其他文件与压缩包分类整理：运行 prepare_files.py 提取 PDF/Office/视频/压缩包/分享链接，自动解压客户聊天中的 `.zip` 压缩包并将每份文件按十类业务与文件形态归入 `<客户目录>/files/<分类目录>/`，生成 `files/文件分类归档清单.md`；\n"
        f"4. 每位命中的个人客户单独存放在导出根目录 \"{out_dir}\" 下的子文件夹中（若存在完全重名联系人，使用返回的 `export_folder_name` 区分目录；调用 export_chat.py 时传 {since_arg_hint} --out-dir \"{out_dir}/<export_folder_name>\" --name \"<客户显示名>\" --tags \"<该客户微信标签>\" --remark \"<该客户微信备注>\"）；\n"
        f"5. 【增量保存不覆盖历史】export_chat.py / prepare_files.py 默认把本次新消息与该客户目录里以前导出的记录和文件去重合并，只追加新增内容；严禁删除或清空客户目录、严禁传 --overwrite；\n"
        f"6. 导出完成后简要汇报本次通过「标签 + 备注」模糊匹配命中的个人客户名称、重名提醒（如有）、微信标签/备注、消息条数以及分类归档的图片与文件概况即可。"
    )


_IGNORED_SCAN_DIRS = {
    "decrypted",
    "wcdb-key-tool",
    "voice_wav",
    "voice_days",
    "images",
    "files",
    ".git",
    "__pycache__",
    ".venv",
    "venv",
    "node_modules",
}
_IGNORED_SCAN_FILES = {
    ".chat_history.json",
    "index.html",
    "search.html",
    "split_index.json",
    "readme.md",
    "汇总_按人统计.csv",
    "转写统计.txt",
    "待转录清单.txt",
    "文件分类归档清单.md",
    "all_keys.json",
    "manifest.json",
}


def read_local_wechat_export_folder(
    dir_path: str,
    *,
    include_groups: bool = False,
    max_files: int = 150,
) -> dict[str, Any]:
    """Read exported customer chat files from a local directory so online/local CRM can analyze & import by day."""
    clean = str(dir_path or "").strip()
    if not clean:
        raise ValueError("请先指定微信聊天记录保存目录")
    root = Path(clean).expanduser()
    if not root.exists() or not root.is_dir():
        return {
            "ok": True,
            "exists": False,
            "dir_path": str(root),
            "file_count": 0,
            "files": [],
            "message": f"本地目录尚未创建或暂无文件：{root}",
        }

    # First pass: collect candidate chat files
    candidates: list[Path] = []
    for fp in sorted(root.rglob("*")):
        if not fp.is_file():
            continue
        rel_parts = fp.relative_to(root).parts
        if any(p.startswith(".") or p in _IGNORED_SCAN_DIRS for p in rel_parts):
            continue
        if not include_groups and any(p in ("群聊", "公众号", "系统", "系统消息") for p in rel_parts):
            continue
        low_name = fp.name.lower()
        if low_name in _IGNORED_SCAN_FILES or low_name.startswith("trans_"):
            continue
        if fp.suffix.lower() not in {".md", ".txt", ".csv", ".json"}:
            continue
        if fp.suffix.lower() == ".json" and low_name not in {"matches.json"} and "chat" not in low_name and "msg" not in low_name:
            continue
        candidates.append(fp)

    # Deduplicate same stem in same folder (prefer .md over .csv / .txt when export_chat.py wrote both)
    md_stems = {(fp.parent, fp.stem) for fp in candidates if fp.suffix.lower() == ".md"}
    files_out: list[dict[str, Any]] = []
    for fp in candidates:
        if fp.suffix.lower() in {".csv", ".txt"} and (fp.parent, fp.stem) in md_stems:
            continue
        try:
            raw = fp.read_bytes()
        except OSError:
            continue
        if not raw or len(raw) > 5 * 1024 * 1024:
            continue
        text = ""
        for enc in ("utf-8-sig", "utf-8", "gb18030"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if not text:
            text = raw.decode("utf-8", errors="replace")
        if not text.strip():
            continue
        files_out.append({
            "rel_path": fp.relative_to(root).as_posix(),
            "content": text,
            "mtime": int(fp.stat().st_mtime),
        })
        if len(files_out) >= max_files:
            break

    # Also attach ALL local files inside each customer folder (`files/`, `images/`, AND standalone docs/subfolders) as base64
    import base64 as _b64

    media_exts = {
        ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp",
        ".pdf", ".docx", ".doc", ".xlsx", ".xlsm", ".xls", ".pptx", ".ppt",
        ".csv", ".txt", ".md", ".rtf", ".ofd",
        ".mp4", ".mov", ".mp3", ".m4a", ".wav",
        ".zip", ".rar", ".7z",
    }
    skip_sub_dirs = {"decrypted", "wcdb-key-tool", "voice_wav", "voice_days", ".git", "__pycache__", "__macosx"}
    seen_customer_dirs = {fp.parent for fp in candidates if fp.parent != root}
    total_media_bytes = 0
    for cdir in sorted(seen_customer_dirs):
        cust_media: list[tuple[int, float, Path]] = []
        for mp in sorted(cdir.rglob("*")):
            if not mp.is_file() or mp.name.startswith(".") or mp.name.startswith("~$"):
                continue
            rel_sub = mp.relative_to(cdir).as_posix()
            sub_parts_low = [seg.lower() for seg in Path(rel_sub).parts]
            if any(seg.startswith(".") or seg in skip_sub_dirs for seg in sub_parts_low):
                continue
            low_nm = mp.name.lower()
            if low_nm in _IGNORED_SCAN_FILES or low_nm.startswith("trans_"):
                continue
            ext_low = mp.suffix.lower()
            if ext_low not in media_exts:
                continue
            in_files = "files" in sub_parts_low[:-1]
            in_images = "images" in sub_parts_low[:-1]
            if not in_files and not in_images:
                if ext_low in (".html", ".htm", ".json") or (len(sub_parts_low) == 1 and ext_low in (".md", ".csv", ".txt")):
                    continue
                if ext_low == ".md" and mp.name.startswith("与") and "聊天记录" in mp.name:
                    continue
            try:
                mt = mp.stat().st_mtime
            except OSError:
                mt = 0.0
            cust_media.append((1 if in_images else 0, -mt, mp))
        cust_media.sort(key=lambda t: (t[0], t[1], str(t[2])))
        for _, _, mp in cust_media[:80]:
            try:
                m_raw = mp.read_bytes()
            except OSError:
                continue
            if not m_raw or len(m_raw) > 20 * 1024 * 1024:
                continue
            if total_media_bytes + len(m_raw) > 80 * 1024 * 1024:
                continue
            total_media_bytes += len(m_raw)
            files_out.append({
                "rel_path": mp.relative_to(root).as_posix(),
                "content_b64": _b64.b64encode(m_raw).decode("ascii"),
                "is_binary": True,
                "mtime": int(mp.stat().st_mtime),
            })

    return {
        "ok": True,
        "exists": True,
        "dir_path": str(root),
        "file_count": len(files_out),
        "files": files_out,
    }


def install_workbuddy_crm_skill(
    *,
    server_url: str = "",
    sync_token: str = "",
    archive_dir: str = "",
    export_defaults: dict[str, Any] | None = None,
    files: dict[str, str] | None = None,
    decrypt_files: dict[str, str] | None = None,
    init_wx4_venv: bool = False,
    register_mcp: bool = True,
) -> dict[str, Any]:
    """Install/update `~/.workbuddy/skills/crm-wechat-sync/` (v2.0) & write `config.json` in one step."""
    skills_root = Path.home() / ".workbuddy" / "skills"
    skill_dir = skills_root / "crm-wechat-sync"
    cfg_path = skill_dir / "config.json"

    existing_cfg: dict[str, Any] = {}
    if cfg_path.is_file():
        try:
            existing_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception:
            existing_cfg = {}

    final_server = (server_url or str(existing_cfg.get("server_url") or "") or "http://127.0.0.1:8787").strip().rstrip("/")
    final_token = (sync_token or str(existing_cfg.get("sync_token") or "")).strip()
    final_dir = (archive_dir or str(existing_cfg.get("archive_dir") or "") or suggest_default_archive_dir()).strip()
    defaults = export_defaults if isinstance(export_defaults, dict) else {}

    skill_files = files or build_skill_files_dict(
        server_url=final_server,
        sync_token=final_token,
        archive_dir=final_dir,
        export_defaults=defaults,
    )
    written: list[str] = []
    for rel_path, content in skill_files.items():
        clean_rel = str(rel_path).replace("\\", "/").lstrip("/")
        if ".." in clean_rel.split("/"):
            continue
        target = skill_dir / clean_rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(str(content), encoding="utf-8")
        if clean_rel.endswith(".py"):
            try:
                os.chmod(target, os.stat(target).st_mode | stat.S_IXUSR | stat.S_IXGRP)
            except OSError:
                pass
        written.append(str(target))

    if final_dir:
        try:
            Path(final_dir).expanduser().mkdir(parents=True, exist_ok=True)
        except OSError:
            pass

    if final_token and not final_token.startswith("<"):
        sync_keys = ("tags", "time_mode", "lookback_days", "export_since_date", "auto_push_after_export", "local_kb_sync_dir")
        cfg_obj = {
            **{k: v for k, v in existing_cfg.items() if k in sync_keys},
            **{k: v for k, v in defaults.items() if k in sync_keys and v is not None},
            "server_url": final_server,
            "sync_token": final_token,
            "archive_dir": final_dir,
        }
        cfg_path.write_text(json.dumps(cfg_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        try:
            os.chmod(cfg_path, 0o600)
        except OSError:
            pass
        written.append(str(cfg_path))

    wx4_init_msg = ""
    if init_wx4_venv and platform.system().lower().startswith("win"):
        setup_py = skills_root / "wx4-chat-reader" / "scripts" / "setup_env.py"
        if setup_py.is_file():
            try:
                proc = subprocess.run([sys.executable, str(setup_py)], capture_output=True, text=True, timeout=180)
                wx4_init_msg = "wx4-chat-reader 运行环境初始化成功" if proc.returncode == 0 else (proc.stderr or proc.stdout)[:240]
            except Exception as exc:
                wx4_init_msg = f"wx4-chat-reader 初始化跳过：{exc}"

    decrypt_res = install_workbuddy_decrypt_skill(decrypt_files)
    written.extend(decrypt_res.get("written_files") or [])

    mcp_info: dict[str, Any] = {}
    if register_mcp:
        try:
            mcp_info = register_workbuddy_mcp_server(
                server_url=final_server,
                sync_token=final_token,
                archive_dir=final_dir,
            )
        except Exception as exc:
            mcp_info = {"ok": False, "error": str(exc)}

    return {
        "ok": True,
        "skill_dir": str(skill_dir),
        "decrypt_skill_installed": bool(decrypt_res.get("installed")),
        "decrypt_skill_dir": decrypt_res.get("skill_dir") or "",
        "written_files": written,
        "wx4_init_message": wx4_init_msg,
        "mcp_registered": bool(mcp_info.get("ok")) if register_mcp else False,
        "mcp_verified": bool(mcp_info.get("mcp_verified")) if register_mcp else False,
        "mcp_tool_names": mcp_info.get("tool_names") or [],
        "status": get_workbuddy_local_status(),
    }


def reload_workbuddy_skill_rules(
    *,
    server_url: str = "",
    sync_token: str = "",
    archive_dir: str = "",
    export_defaults: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Sync updated CRM export rules into `~/.workbuddy/skills/crm-wechat-sync/config.json` AND actively
    invoke the installed `crm-wechat-sync` skill (`run_crm_export.py --phase reload-config --json`) so
    the skill immediately re-reads the latest rules from CRM."""
    skills_root = Path.home() / ".workbuddy" / "skills"
    skill_dir = skills_root / "crm-wechat-sync"
    cfg_path = skill_dir / "config.json"
    orchestrator = skill_dir / "scripts" / "run_crm_export.py"

    existing_cfg: dict[str, Any] = {}
    if cfg_path.is_file():
        try:
            parsed = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                existing_cfg = parsed
        except Exception:
            existing_cfg = {}

    final_server = (server_url or str(existing_cfg.get("server_url") or "") or "http://127.0.0.1:8787").strip().rstrip("/")
    final_token = (sync_token or str(existing_cfg.get("sync_token") or "")).strip()
    final_dir = (archive_dir or str(existing_cfg.get("archive_dir") or "") or suggest_default_archive_dir()).strip()
    defaults = export_defaults if isinstance(export_defaults, dict) else {}

    cfg_written = False
    if skill_dir.is_dir() or final_token:
        skill_dir.mkdir(parents=True, exist_ok=True)
        sync_keys = ("tags", "time_mode", "lookback_days", "export_since_date", "auto_push_after_export", "local_kb_sync_dir")
        cfg_obj: dict[str, Any] = {
            **{k: v for k, v in existing_cfg.items() if k in sync_keys},
            **{k: v for k, v in defaults.items() if k in sync_keys and v is not None},
            "server_url": final_server,
            "sync_token": final_token,
            "archive_dir": final_dir,
        }
        cfg_path.write_text(json.dumps(cfg_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        try:
            os.chmod(cfg_path, 0o600)
        except OSError:
            pass
        cfg_written = True

    skill_reloaded = False
    config_source = "local_config_synced" if cfg_written else "none"
    effective_plan: dict[str, Any] = {
        "out_dir": final_dir,
        "tags": list(defaults.get("tags") or []) if isinstance(defaults.get("tags"), list) else [],
        "time_mode": str(defaults.get("time_mode") or "recent_days"),
        "lookback_days": int(defaults.get("lookback_days") or 1),
        "since_date": str(defaults.get("since_date") or defaults.get("export_since_date") or ""),
    }
    reload_error = ""

    if orchestrator.is_file():
        py_bin = _find_python_for_mcp()
        script_txt = ""
        try:
            script_txt = orchestrator.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            script_txt = ""
        phase_arg = "reload-config" if "reload-config" in script_txt else "check"
        try:
            proc = subprocess.run(
                [py_bin, str(orchestrator), "--phase", phase_arg, "--json"],
                capture_output=True,
                text=True,
                timeout=18,
                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            )
            raw_out = (proc.stdout or "").strip()
            if raw_out:
                j_start = raw_out.find("{")
                if j_start >= 0:
                    parsed_out = json.loads(raw_out[j_start:])
                    if isinstance(parsed_out, dict) and parsed_out.get("ok"):
                        skill_reloaded = True
                        pl = parsed_out.get("plan") if isinstance(parsed_out.get("plan"), dict) else {}
                        if pl:
                            effective_plan = {
                                "out_dir": pl.get("out_dir") or effective_plan["out_dir"],
                                "tags": pl.get("tags") if isinstance(pl.get("tags"), list) else effective_plan["tags"],
                                "time_mode": pl.get("time_mode") or effective_plan["time_mode"],
                                "lookback_days": int(pl.get("lookback_days") or effective_plan["lookback_days"]),
                                "since_date": pl.get("since_date") or effective_plan["since_date"],
                            }
                            config_source = str(pl.get("config_source") or parsed_out.get("config_source") or "crm_live")
                    elif isinstance(parsed_out, dict) and parsed_out.get("error"):
                        reload_error = str(parsed_out["error"])[:240]
            elif proc.returncode != 0:
                reload_error = (proc.stderr or "")[:240]
        except Exception as exc:
            reload_error = str(exc)[:240]

    return {
        "ok": True,
        "skill_installed": orchestrator.is_file(),
        "skill_reloaded": bool(skill_reloaded or cfg_written),
        "live_fetched": bool(skill_reloaded and config_source == "crm_live"),
        "config_written": cfg_written,
        "config_path": str(cfg_path),
        "config_source": config_source,
        "effective_plan": effective_plan,
        "reload_error": reload_error,
        "status": get_workbuddy_local_status(),
    }


def ensure_bundled_skill_on_startup(server_url: str = "") -> None:
    """Called when the desktop agent starts up so installer users get crm-wechat-sync + MCP automatically."""
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("ACQ_SKIP_USER_ENV") == "1":
        return
    try:
        skills_root = Path.home() / ".workbuddy" / "skills"
        skill_dir = skills_root / "crm-wechat-sync"
        skill_script = skill_dir / "scripts" / "sync_to_crm.py"
        orchestrator_script = skill_dir / "scripts" / "run_crm_export.py"
        mcp_script = skill_dir / "scripts" / "crm_mcp_server.py"
        crm_skill_md = skill_dir / "SKILL.md"
        installed_crm_ver = ""
        if crm_skill_md.is_file():
            m_cv = re.search(r"^version:\s*([^\s]+)", crm_skill_md.read_text(encoding="utf-8", errors="ignore"), re.M)
            if m_cv:
                installed_crm_ver = m_cv.group(1).strip()
        has_latest_crm = bool(
            orchestrator_script.is_file()
            and installed_crm_ver
            and not is_semver_older(installed_crm_ver, WORKBUDDY_SKILL_VERSION)
        )
        decrypt_script = skills_root / "wechat-4x-decrypt" / "scripts" / "export_chat.py"
        tag_script = skills_root / "wechat-4x-decrypt" / "scripts" / "query_contacts_by_tag.py"
        prep_files_script = skills_root / "wechat-4x-decrypt" / "scripts" / "prepare_files.py"
        installed_decrypt_ver = ""
        if prep_files_script.is_file():
            m_ver = re.search(
                r'SKILL_VERSION\s*=\s*"([^"]+)"',
                prep_files_script.read_text(encoding="utf-8", errors="ignore"),
            )
            if m_ver:
                installed_decrypt_ver = m_ver.group(1)
        has_latest_decrypt = bool(
            prep_files_script.is_file()
            and installed_decrypt_ver
            and not is_semver_older(installed_decrypt_ver, WECHAT_DECRYPT_SKILL_VERSION)
        )
        if (
            not skill_script.is_file()
            or not orchestrator_script.is_file()
            or not has_latest_crm
            or not mcp_script.is_file()
            or not decrypt_script.is_file()
            or not tag_script.is_file()
            or not has_latest_decrypt
        ):
            install_workbuddy_crm_skill(server_url=server_url, register_mcp=True)
    except Exception:
        pass


def build_workbuddy_command_prompt(
    *,
    target_mode: str,
    tags: list[str],
    contact_name: str,
    since_date: str,
    include_groups: bool,
    save_dir: str,
) -> str:
    target_desc = (
        f"客户「{contact_name}」"
        if target_mode == "contact" and contact_name
        else (f"微信通讯录标签或备注包含「{'、'.join(tags)}」的个人客户" if target_mode == "tags" and tags else "微信通讯录中打有标签或备注的个人客户")
    )
    since_desc = f"从 {since_date} 起的" if since_date else "最新"
    out_dir = save_dir or suggest_default_archive_dir()
    extra_args: list[str] = [f'--out-dir "{out_dir}"']
    if since_date:
        extra_args.append(f"--since {since_date}")
    if target_mode == "tags" and tags:
        extra_args.append(f'--tags "{",".join(tags)}"')
    arg_str = " ".join(extra_args)
    return (
        f"请使用 crm-wechat-sync（v{WORKBUDDY_SKILL_VERSION}，联动 wechat-4x-decrypt v{WECHAT_DECRYPT_SKILL_VERSION}）导出 {target_desc} {since_desc}聊天记录到 \"{out_dir}\"（run_crm_export.py {arg_str}）："
        "每次重新解密最新微信库，完整处理语音转写、图片解密，并将聊天中及目录内历史遗留的保单/体检/方案等 .zip 压缩包自动解压，把包内每份文件按真实业务类别分别存入 files/保单与核保理赔、files/体检与医疗、files/方案与计划书等十类目录（严禁 --no-unzip 或 --flat），"
        "完成后自动增量同步导入 CRM「客户档案与跟进」和共享知识库「客户档案」，并向我汇报本次命中的客户列表、压缩包解压分类明细与同步结果。"
    )


def _find_python_for_script() -> str:
    return _find_python_for_mcp()


def _has_chat_files_in_dir(root: Path, *, include_groups: bool) -> int:
    scan_root = (root / "个人") if (not include_groups and (root / "个人").is_dir()) else root
    count = 0
    if not scan_root.is_dir():
        return 0
    for fp in scan_root.rglob("*"):
        if fp.is_file() and fp.suffix.lower() in {".md", ".txt", ".csv"} and fp.name.lower() not in {"readme.md", "汇总_按人统计.csv"}:
            count += 1
    return count


def run_workbuddy_export_command(
    *,
    target_mode: str = "all",
    tags: list[str] | None = None,
    contact_name: str = "",
    since_date: str = "",
    include_groups: bool = False,
    save_dir: str = "",
    server_url: str = "",
    sync_token: str = "",
    force: bool = True,
) -> dict[str, Any]:
    """Execute a web-dispatched WorkBuddy export & CRM knowledge-base sync command."""
    steps: list[dict[str, Any]] = []
    sys_name = platform.system().lower()
    clean_tags = [str(t).strip() for t in (tags or []) if str(t).strip()]
    clean_contact = str(contact_name or "").strip()
    clean_since = str(since_date or "").strip()
    target_dir = Path(save_dir.strip() if (save_dir or "").strip() else suggest_default_archive_dir()).expanduser()

    prompt_text = build_workbuddy_command_prompt(
        target_mode=target_mode,
        tags=clean_tags,
        contact_name=clean_contact,
        since_date=clean_since,
        include_groups=include_groups,
        save_dir=str(target_dir),
    )

    # Step 1: Ensure save directory & installed skill
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        steps.append({"step": "prepare_dir", "status": "ok", "message": f"保存目录已就绪：{target_dir}"})
    except Exception as exc:
        steps.append({"step": "prepare_dir", "status": "error", "message": f"创建保存目录失败：{exc}"})
        return {"ok": False, "save_dir": str(target_dir), "steps": steps, "workbuddy_prompt": prompt_text, "error": f"创建保存目录失败：{exc}"}

    # Ensure crm-wechat-sync skill & config.json updated with save_dir / server / token
    install_workbuddy_crm_skill(server_url=server_url, sync_token=sync_token, archive_dir=str(target_dir))
    status = get_workbuddy_local_status()
    steps.append({"step": "ensure_skill", "status": "ok", "message": f"WorkBuddy 技能 crm-wechat-sync 已就绪（{status['crm_skill_dir']}）"})

    # Step 2: Run local WeChat export if supported on this OS
    exported_fresh = False
    if sys_name.startswith("win") and status["wx4_reader_installed"]:
        wx4_dir = Path(status["wx4_reader_dir"])
        venv_py = Path.home() / ".wx_export_work" / "venv" / "Scripts" / "python.exe"
        if not venv_py.is_file():
            setup_py = wx4_dir / "scripts" / "setup_env.py"
            if setup_py.is_file():
                subprocess.run([_find_python_for_script(), str(setup_py)], capture_output=True, text=True, timeout=180)
        py_exec = str(venv_py) if venv_py.is_file() else _find_python_for_script()
        if target_mode == "contact" and clean_contact:
            cmd = [py_exec, str(wx4_dir / "scripts" / "wx_export.py"), "export", "--out", str(target_dir), "--contact", clean_contact]
            if clean_since:
                cmd += ["--since", clean_since]
        else:
            cmd = [py_exec, str(wx4_dir / "scripts" / "wx_by_person.py"), "--out", str(target_dir), "--skip-db"]
            if not include_groups:
                cmd.append("--only-person")
            if clean_since:
                cmd += ["--since", clean_since]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
            if proc.returncode == 0:
                exported_fresh = True
                steps.append({"step": "export_wechat", "status": "ok", "message": "已调用本机 WorkBuddy wx4-chat-reader 完成微信聊天记录导出"})
            else:
                detail = (proc.stderr or proc.stdout or "").strip()[-300:]
                steps.append({"step": "export_wechat", "status": "warn", "message": f"wx4-chat-reader 执行返回异常（请确认微信 4.x 已登录）：{detail}"})
        except Exception as exc:
            steps.append({"step": "export_wechat", "status": "warn", "message": f"调用 wx4-chat-reader 失败：{exc}"})
    elif status["wechat_cli_installed"]:
        cli_bin = shutil.which("wechat-cli") or "wechat-cli"
        cmd = [cli_bin, "export", "--out", str(target_dir)]
        if target_mode == "contact" and clean_contact:
            cmd += ["--contact", clean_contact]
        if clean_since:
            cmd += ["--since", clean_since]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
            if proc.returncode == 0:
                exported_fresh = True
                steps.append({"step": "export_wechat", "status": "ok", "message": "已调用本机 wechat-cli 完成微信聊天记录导出"})
            else:
                steps.append({"step": "export_wechat", "status": "warn", "message": f"wechat-cli 导出异常：{(proc.stderr or proc.stdout)[-240:]}"})
        except Exception as exc:
            steps.append({"step": "export_wechat", "status": "warn", "message": f"调用 wechat-cli 失败：{exc}"})
    else:
        existing_count = _has_chat_files_in_dir(target_dir, include_groups=(include_groups or target_mode == "contact"))
        if existing_count > 0:
            steps.append({
                "step": "export_wechat",
                "status": "ok",
                "message": f"检测到保存目录已有 {existing_count} 个聊天记录文件，直接按条件筛选同步（当前系统：{_os_label(sys_name)}）",
            })
        else:
            steps.append({
                "step": "export_wechat",
                "status": "needs_source",
                "message": (
                    f"已为你创建保存目录 {target_dir}。当前设备为 {_os_label(sys_name)}，未检测到可直接读取本机微信加密库的导出引擎；"
                    "请在 Windows + 微信 4.x 设备执行，或将微信导出的 .md/.txt/.csv 文件放入该保存目录后再次点击「立即执行」，"
                    "也可复制下方精准指令发给本地 WorkBuddy 执行。"
                ),
            })
            return {
                "ok": False,
                "needs_export_source": True,
                "save_dir": str(target_dir),
                "steps": steps,
                "workbuddy_prompt": prompt_text,
                "status": status,
                "error": f"保存目录 {target_dir} 内暂无聊天记录文件，请先放入导出文件或在 Windows 微信端触发导出。",
            }

    # Step 3: Push filtered records to CRM shared Knowledge Base `客户档案/<微信名称>`
    sync_script = Path.home() / ".workbuddy" / "skills" / "crm-wechat-sync" / "scripts" / "sync_to_crm.py"
    sync_cmd = [
        _find_python_for_script(),
        str(sync_script),
        "--archive-dir",
        str(target_dir),
        "--channel",
        "workbuddy_commander",
    ]
    if server_url:
        sync_cmd += ["--server", server_url]
    if sync_token:
        sync_cmd += ["--token", sync_token]
    if clean_since:
        sync_cmd += ["--since", clean_since]
    if target_mode == "contact" and clean_contact:
        sync_cmd += ["--contact", clean_contact, "--skip-filter"]
    elif target_mode == "tags" and clean_tags:
        sync_cmd += ["--tags", ",".join(clean_tags), "--skip-filter"]
    if include_groups or target_mode == "contact":
        sync_cmd.append("--include-groups")
    if force:
        sync_cmd.append("--force")

    try:
        proc = subprocess.run(sync_cmd, capture_output=True, text=True, timeout=240)
        raw_out = (proc.stdout or "").strip()
        parsed: dict[str, Any] = {}
        for line in reversed(raw_out.splitlines()):
            if line.strip().startswith("{"):
                try:
                    parsed = json.loads(line.strip())
                    break
                except Exception:
                    pass
        if proc.returncode == 0 and parsed.get("ok"):
            steps.append({
                "step": "sync_to_crm",
                "status": "ok",
                "message": (
                    parsed.get("message")
                    or f"同步完成：扫描 {parsed.get('scanned', 0)} 个会话，业务命中 {parsed.get('matched', 0)} 位，写入知识库 {parsed.get('kb_docs', 0)} 份文档（新建目录 {parsed.get('kb_dirs', 0)} 个）"
                ),
            })
            return {
                "ok": True,
                "exported_fresh": exported_fresh,
                "save_dir": str(target_dir),
                "steps": steps,
                "sync_result": parsed,
                "workbuddy_prompt": prompt_text,
                "status": status,
            }
        err_msg = parsed.get("error") or (proc.stderr or raw_out or "同步脚本执行失败")[-300:]
        steps.append({"step": "sync_to_crm", "status": "error", "message": err_msg})
        return {
            "ok": False,
            "exported_fresh": exported_fresh,
            "save_dir": str(target_dir),
            "steps": steps,
            "sync_result": parsed,
            "workbuddy_prompt": prompt_text,
            "error": err_msg,
        }
    except Exception as exc:
        steps.append({"step": "sync_to_crm", "status": "error", "message": f"推送至 CRM 知识库失败：{exc}"})
        return {
            "ok": False,
            "save_dir": str(target_dir),
            "steps": steps,
            "workbuddy_prompt": prompt_text,
            "error": str(exc),
        }


# ---------------------------------------------------------------------------
# Scheme 3: Built-in Local Agent Scheduler (zero WorkBuddy UI / credits)
# ---------------------------------------------------------------------------

_SCHEDULER_LOCK = threading.Lock()
_SCHEDULER_INSTANCE: "CrmWechatScheduler | None" = None


def _http_bot_json(server_url: str, sync_token: str, method: str, path: str, payload: dict[str, Any] | None = None, *, timeout: int = 30) -> dict[str, Any]:
    url = server_url.rstrip("/") + path
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"X-CRM-Sync-Token": sync_token}
    if body is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    host = (urlparse(url).hostname or "").lower()
    if host in ("127.0.0.1", "localhost", "::1"):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


class CrmWechatScheduler:
    """Background scheduler inside vcat_agent v3.5+ executing CRM `local_agent` schedules & queued commands."""

    def __init__(self, state_dir: Path | None = None, *, poll_interval_sec: float = 30.0) -> None:
        self.state_dir = (
            Path(state_dir).expanduser()
            if state_dir is not None
            else Path(os.environ.get("VCAT_STATE_DIR") or (Path.home() / ".acquisition-vcat-agent")).expanduser()
        )
        self.state_file = self.state_dir / "crm_scheduler_state.json"
        self.poll_interval_sec = max(5.0, float(poll_interval_sec))
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.running = False
        self.last_tick_at: str | None = None
        self.last_error: str | None = None
        self.total_schedules = 0
        self.active_local_schedules = 0
        self.last_run: dict[str, Any] | None = None

    def _load_persist(self) -> dict[str, Any]:
        if self.state_file.is_file():
            try:
                data = json.loads(self.state_file.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
        return {"last_fired_date": {}, "last_fired_ts": {}}

    def _save_persist(self, data: dict[str, Any]) -> None:
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_file.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.state_file)
        except Exception:
            pass

    @staticmethod
    def _read_skill_cfg() -> tuple[str, str, str]:
        cfg_path = Path.home() / ".workbuddy" / "skills" / "crm-wechat-sync" / "config.json"
        if not cfg_path.is_file():
            return "", "", ""
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            srv = str(cfg.get("server_url") or "").strip().rstrip("/")
            tok = str(cfg.get("sync_token") or "").strip()
            arch = str(cfg.get("archive_dir") or "").strip()
            if not srv or not tok or tok.startswith("<"):
                return "", "", ""
            return srv, tok, arch
        except Exception:
            return "", "", ""

    @staticmethod
    def _parse_iso_local_ts(raw: str | None) -> float | None:
        if not raw:
            return None
        try:
            dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            return dt.timestamp()
        except Exception:
            return None

    def _is_schedule_due(self, sched: dict[str, Any], persist: dict[str, Any], now_dt: datetime) -> bool:
        sid = str(sched.get("id") or "")
        if not sid or not sched.get("enabled", True):
            return False
        if str(sched.get("executor_mode") or "local_agent") != "local_agent":
            return False
        stype = str(sched.get("schedule_type") or "daily")
        now_ts = now_dt.timestamp()
        created_ts = self._parse_iso_local_ts(sched.get("created_at"))

        if stype == "daily":
            today_str = now_dt.strftime("%Y-%m-%d")
            if (persist.get("last_fired_date") or {}).get(sid) == today_str:
                return False
            raw_time = str(sched.get("run_time") or "21:00").strip()
            m = re.match(r"^([01]\d|2[0-3]):([0-5]\d)$", raw_time)
            if not m:
                return False
            target_dt = now_dt.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0)
            if now_dt < target_dt:
                return False
            # Do not surprise-fire today if the rule was created strictly after today's scheduled minute
            if created_ts is not None and created_ts > (target_dt.timestamp() + 59):
                return False
            return True

        if stype == "interval_hours":
            try:
                hours = max(1, min(168, int(sched.get("interval_hours") or 6)))
            except (TypeError, ValueError):
                hours = 6
            last_ts = (persist.get("last_fired_ts") or {}).get(sid)
            if last_ts is None:
                last_ts = self._parse_iso_local_ts(sched.get("last_run_at")) or created_ts or now_ts
            return (now_ts - float(last_ts)) >= hours * 3600

        return False

    def _execute_export_and_summarize(
        self,
        *,
        server_url: str,
        sync_token: str,
        default_dir: str,
        target_mode: str,
        tags: list[str],
        contact_name: str,
        since_date: str,
        include_groups: bool,
        save_dir: str,
        force: bool,
    ) -> tuple[str, str, int, int]:
        res = run_workbuddy_export_command(
            target_mode=target_mode,
            tags=tags,
            contact_name=contact_name,
            since_date=since_date,
            include_groups=include_groups,
            save_dir=save_dir or default_dir,
            server_url=server_url,
            sync_token=sync_token,
            force=force,
        )
        sync_res = res.get("sync_result") if isinstance(res.get("sync_result"), dict) else {}
        matched = int(sync_res.get("matched") or 0)
        kb_docs = int(sync_res.get("kb_docs") or 0)
        if res.get("ok"):
            summary = str(sync_res.get("message") or f"定时同步成功：命中 {matched} 位客户，写入知识库 {kb_docs} 篇")
            return "succeeded", summary, matched, kb_docs
        if res.get("needs_export_source"):
            return "idle_no_files", f"保存目录 {res.get('save_dir') or save_dir or default_dir} 暂无新增聊天导出文件（待放入导出文件或在 Windows 微信端运行）", 0, 0
        return "failed", str(res.get("error") or "本机执行端同步异常"), matched, kb_docs

    def tick_once(self, *, now_dt: datetime | None = None) -> dict[str, Any]:
        cur_dt = now_dt or datetime.now()
        srv, tok, default_dir = self._read_skill_cfg()
        with self._lock:
            self.last_tick_at = cur_dt.isoformat(timespec="seconds")
        if not srv or not tok:
            return {"skipped": True, "reason": "unconfigured"}

        executed = 0
        try:
            # 1. Pull any explicitly queued `local_agent` commands (e.g. triggered remotely from web UI)
            pulled = _http_bot_json(srv, tok, "POST", "/api/crm/bot/commands/pull", {"dispatch_via": "local_agent", "claim": True, "limit": 2})
            for cmd in (pulled.get("commands") or []):
                cid = str(cmd.get("id") or "")
                if not cid:
                    continue
                st, summary, matched, kb_docs = self._execute_export_and_summarize(
                    server_url=srv,
                    sync_token=tok,
                    default_dir=default_dir,
                    target_mode=str(cmd.get("target_mode") or "all"),
                    tags=cmd.get("tags") if isinstance(cmd.get("tags"), list) else [],
                    contact_name=str(cmd.get("contact_name") or ""),
                    since_date=str(cmd.get("since_date") or ""),
                    include_groups=bool(cmd.get("include_groups", False)),
                    save_dir=str(cmd.get("save_dir") or default_dir),
                    force=True,
                )
                if cmd.get("schedule_id"):
                    _http_bot_json(
                        srv,
                        tok,
                        "POST",
                        f"/api/crm/bot/schedules/{cmd['schedule_id']}/run-log",
                        {
                            "command_id": cid,
                            "status": st,
                            "summary": summary,
                            "matched": matched,
                            "kb_docs": kb_docs,
                            "save_dir": str(cmd.get("save_dir") or default_dir),
                            "executor_source": "local_agent_scheduler",
                        },
                    )
                else:
                    _http_bot_json(
                        srv,
                        tok,
                        "POST",
                        f"/api/crm/bot/commands/{cid}/report",
                        {
                            "status": "succeeded" if st in ("succeeded", "idle_no_files") else "failed",
                            "result_summary": summary,
                            "error_message": "" if st in ("succeeded", "idle_no_files") else summary,
                            "executor_source": "local_agent_scheduler",
                            "synced_contacts": matched,
                            "kb_docs_written": kb_docs,
                        },
                    )
                executed += 1
                with self._lock:
                    self.last_run = {"at": cur_dt.isoformat(timespec="seconds"), "status": st, "summary": summary, "command_id": cid}

            # 2. Check recurring `local_agent` schedules
            sched_resp = _http_bot_json(srv, tok, "GET", "/api/crm/bot/schedules")
            schedules = sched_resp.get("items") if isinstance(sched_resp.get("items"), list) else []
            active_local = [s for s in schedules if s.get("enabled", True) and str(s.get("executor_mode") or "local_agent") == "local_agent"]
            with self._lock:
                self.total_schedules = len(schedules)
                self.active_local_schedules = len(active_local)
                self.last_error = None

            persist = self._load_persist()
            for sched in active_local:
                if not self._is_schedule_due(sched, persist, cur_dt):
                    continue
                sid = str(sched["id"])
                persist.setdefault("last_fired_date", {})[sid] = cur_dt.strftime("%Y-%m-%d")
                persist.setdefault("last_fired_ts", {})[sid] = cur_dt.timestamp()
                self._save_persist(persist)

                lookback = int(sched.get("lookback_days") or 0)
                eff_since = (cur_dt.date() - timedelta(days=lookback)).isoformat() if lookback > 0 else str(sched.get("since_date") or "")
                st, summary, matched, kb_docs = self._execute_export_and_summarize(
                    server_url=srv,
                    sync_token=tok,
                    default_dir=default_dir,
                    target_mode=str(sched.get("target_mode") or "all"),
                    tags=sched.get("tags") if isinstance(sched.get("tags"), list) else [],
                    contact_name=str(sched.get("contact_name") or ""),
                    since_date=eff_since,
                    include_groups=bool(sched.get("include_groups", False)),
                    save_dir=str(sched.get("save_dir") or default_dir),
                    force=False,
                )
                _http_bot_json(
                    srv,
                    tok,
                    "POST",
                    f"/api/crm/bot/schedules/{sid}/run-log",
                    {
                        "status": st,
                        "summary": summary,
                        "matched": matched,
                        "kb_docs": kb_docs,
                        "since_date": eff_since,
                        "save_dir": str(sched.get("save_dir") or default_dir),
                        "executor_source": "local_agent_scheduler",
                    },
                )
                executed += 1
                with self._lock:
                    self.last_run = {"at": cur_dt.isoformat(timespec="seconds"), "status": st, "summary": summary, "schedule_id": sid, "schedule_name": sched.get("name")}

            # 3. Daily CRM auto-import: when the server cannot read the export folder itself (online deployment),
            #    read the local folder here and push it so CRM imports tag-only customers incrementally.
            try:
                ai_cfg = _http_bot_json(srv, tok, "GET", "/api/crm/bot/auto-import")
            except Exception:
                ai_cfg = {}
            if ai_cfg.get("enabled") and ai_cfg.get("due") and not ai_cfg.get("server_can_read_dir"):
                target_dir = str(ai_cfg.get("dir") or default_dir or "").strip()
                folder: dict[str, Any] = {}
                try:
                    folder = read_local_wechat_export_folder(target_dir, include_groups=False) if target_dir else {}
                except Exception as exc:
                    folder = {"exists": False, "files": [], "message": str(exc)[:200]}
                files = folder.get("files") or []
                resp = _http_bot_json(
                    srv,
                    tok,
                    "POST",
                    "/api/crm/bot/auto-import/run",
                    {"files": files, "message": str(folder.get("message") or "")},
                    timeout=180,
                )
                executed += 1
                with self._lock:
                    self.last_run = {
                        "at": cur_dt.isoformat(timespec="seconds"),
                        "status": "auto_import_started" if resp.get("started") else str(resp.get("reason") or "skipped"),
                        "summary": f"CRM 自动导入：推送 {len(files)} 个文件（目录 {target_dir}）",
                    }
        except Exception as exc:
            with self._lock:
                self.last_error = str(exc)[:240]
        return {"ok": True, "executed": executed}

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self.running = True

            def _loop() -> None:
                # Brief delay so local HTTP & server finish startup
                self._stop_event.wait(4.0)
                while not self._stop_event.is_set():
                    try:
                        self.tick_once()
                    except Exception:
                        pass
                    self._stop_event.wait(self.poll_interval_sec)

            self._thread = threading.Thread(target=_loop, daemon=True, name="crm-wechat-scheduler")
            self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        with self._lock:
            self.running = False

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": self.running,
                "poll_interval_sec": self.poll_interval_sec,
                "last_tick_at": self.last_tick_at,
                "total_schedules": self.total_schedules,
                "active_local_schedules": self.active_local_schedules,
                "last_run": self.last_run,
                "last_error": self.last_error,
            }


def start_crm_scheduler(state_dir: Path | None = None) -> CrmWechatScheduler:
    global _SCHEDULER_INSTANCE
    with _SCHEDULER_LOCK:
        if _SCHEDULER_INSTANCE is None:
            _SCHEDULER_INSTANCE = CrmWechatScheduler(state_dir=state_dir)
        _SCHEDULER_INSTANCE.start()
        return _SCHEDULER_INSTANCE


def get_local_scheduler_status() -> dict[str, Any]:
    with _SCHEDULER_LOCK:
        if _SCHEDULER_INSTANCE is None:
            return {
                "running": False,
                "poll_interval_sec": 30.0,
                "last_tick_at": None,
                "total_schedules": 0,
                "active_local_schedules": 0,
                "last_run": None,
                "last_error": None,
            }
        return _SCHEDULER_INSTANCE.snapshot()
