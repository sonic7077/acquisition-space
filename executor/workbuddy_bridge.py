"""Cross-platform WorkBuddy Skill installer, native directory picker, and export commander.

Shared by:
- `executor/vcat_agent.py` (bundled inside macOS .pkg & Windows .exe desktop installers)
- `backend/app/crm/` (loopback local-host convenience fallback when running on the user's own computer)

Zero third-party dependencies (Python 3.9+ stdlib only).
"""
from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import platform
import shutil
import stat
import subprocess
import sys
from typing import Any

WORKBUDDY_SKILL_VERSION = "1.2.0"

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
        matched_tags = []
        if tag_list:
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


def build_skill_markdown(server_url: str, default_archive_dir: str = "") -> str:
    clean_url = (server_url or "http://127.0.0.1:8787").rstrip("/")
    sample_dir = default_archive_dir or ("D:\\wx_archive" if platform.system().lower().startswith("win") else "~/wx_archive")
    return f"""---
name: crm-wechat-sync
display_name: 微信聊天记录同步至CRM知识库
display_name_en: WeChat Chat Sync to CRM Knowledge Base
description: 配合本机 wx4-chat-reader 导出微信聊天记录，支持按微信标签、指定客户或群聊、起始日期筛选，自动保存至客户指定目录并增量推送至 CRM 共享知识库「7-客户档案/<微信名称>」。
version: {WORKBUDDY_SKILL_VERSION}
---

# 微信聊天记录同步至 CRM 共享知识库（WorkBuddy 指挥技能）

本技能已由「获客空间一次性安装包 / 页面一键配置」自动部署，无需手动解压或编辑配置文件。

## 支持的指挥参数

- `--archive-dir <目录>`：客户自选的本地保存目录（默认读取 `config.json` 中的 `archive_dir`，例如 `{sample_dir}`）
- `--tags "抖音,VIP客户"`：按微信标签/备注筛选导出
- `--contact "客户名或群名"`：按单个客户或群名定向导出
- `--since YYYY-MM-DD`：仅导出该日期及之后的聊天记录
- `--include-groups`：包含群聊记录（默认仅个人单聊）
- `--file <文件> --wechat-name <名称>`：直接推送单个已导出文件

## 标准调用示例

```bash
# 1. 验证连接与密钥
python scripts/sync_to_crm.py --check

# 2. 导出并同步指定标签、指定起始日期起的聊天记录
python scripts/sync_to_crm.py --archive-dir "{sample_dir}" --tags "抖音,保险咨询" --since 2026-12-01 --force

# 3. 导出并同步指定客户或群聊
python scripts/sync_to_crm.py --archive-dir "{sample_dir}" --contact "悄咪搞系统小分队" --include-groups --since 2026-12-01 --force
```

服务地址：`{clean_url}`（完整鉴权密钥已安全保存在同目录 `config.json` 中）。
"""


def build_skill_files_dict(
    *,
    server_url: str,
    sync_token: str = "",
    token_prefix: str = "",
    archive_dir: str = "",
) -> dict[str, str]:
    clean_url = (server_url or "http://127.0.0.1:8787").rstrip("/")
    default_dir = archive_dir or suggest_default_archive_dir()
    token_placeholder = sync_token or (
        f"<{token_prefix}...请粘贴您在CRM中生成的完整同步密钥>" if token_prefix else "<请粘贴您在CRM微信同步中心生成的同步密钥>"
    )
    config_example = json.dumps(
        {
            "server_url": clean_url,
            "sync_token": token_placeholder,
            "archive_dir": default_dir,
            "notes": "本文件为模板；通过页面一键安装或一次性安装包安装后会自动生成 config.json。",
        },
        ensure_ascii=False,
        indent=2,
    ) + "\n"
    return {
        "SKILL.md": build_skill_markdown(clean_url, default_dir),
        "scripts/sync_to_crm.py": SYNC_TO_CRM_SCRIPT,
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
    crm_cfg_path = crm_skill_dir / "config.json"

    wx4_dir = skills_root / "wx4-chat-reader"
    wx4_by_person = wx4_dir / "scripts" / "wx_by_person.py"
    wx4_export = wx4_dir / "scripts" / "wx_export.py"
    wx4_venv_py = (
        Path.home() / ".wx_export_work" / "venv" / ("Scripts/python.exe" if sys_name.startswith("win") else "bin/python")
    )

    wb_app_found = wb_root.is_dir() or (sys_name == "darwin" and Path("/Applications/WorkBuddy.app").exists())
    wechat_cli = shutil.which("wechat-cli") or ""

    cfg_data: dict[str, Any] = {}
    if crm_cfg_path.is_file():
        try:
            cfg_data = json.loads(crm_cfg_path.read_text(encoding="utf-8"))
        except Exception:
            cfg_data = {}

    has_token = bool(str(cfg_data.get("sync_token") or "").strip()) and not str(cfg_data.get("sync_token") or "").startswith("<")
    can_direct_export = bool((sys_name.startswith("win") and wx4_by_person.is_file()) or wechat_cli)
    if can_direct_export:
        export_hint = "本机已具备直接导出本地微信聊天记录并推送的能力"
    elif sys_name == "darwin":
        export_hint = "当前为 macOS 设备：支持弹窗自选保存目录、一键安装 WorkBuddy 技能及将保存目录内已导出记录精准推送至知识库；直接解密微信 4.x 需在 Windows + 微信 4.x 端执行，或通过 WorkBuddy/微信导出的文件放入保存目录后一键归档。"
    else:
        export_hint = "未检测到 wx4-chat-reader 或 wechat-cli；已支持扫描指定保存目录中的导出记录并同步至知识库。"

    return {
        "os_platform": sys_name,
        "os_label": _os_label(sys_name),
        "arch": platform.machine().lower(),
        "hostname": platform.node(),
        "workbuddy_installed": wb_app_found,
        "workbuddy_dir": str(wb_root),
        "crm_skill_installed": crm_script.is_file(),
        "crm_skill_version": WORKBUDDY_SKILL_VERSION if crm_script.is_file() else "",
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
    }


def install_workbuddy_crm_skill(
    *,
    server_url: str = "",
    sync_token: str = "",
    archive_dir: str = "",
    files: dict[str, str] | None = None,
    init_wx4_venv: bool = False,
) -> dict[str, Any]:
    """Install/update `~/.workbuddy/skills/crm-wechat-sync/` & write `config.json` in one step."""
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

    skill_files = files or build_skill_files_dict(
        server_url=final_server,
        sync_token=final_token,
        archive_dir=final_dir,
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
        cfg_obj = {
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

    return {
        "ok": True,
        "skill_dir": str(skill_dir),
        "written_files": written,
        "wx4_init_message": wx4_init_msg,
        "status": get_workbuddy_local_status(),
    }


def ensure_bundled_skill_on_startup(server_url: str = "") -> None:
    """Called when the desktop agent starts up so installer users get crm-wechat-sync automatically."""
    try:
        skill_script = Path.home() / ".workbuddy" / "skills" / "crm-wechat-sync" / "scripts" / "sync_to_crm.py"
        if not skill_script.is_file():
            install_workbuddy_crm_skill(server_url=server_url)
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
        f"客户/群聊「{contact_name}」"
        if target_mode == "contact" and contact_name
        else (f"带有标签「{'、'.join(tags)}」的联系人" if target_mode == "tags" and tags else "全部个人微信单聊")
    )
    since_desc = f"从 {since_date} 起的" if since_date else "全部时间段的"
    out_dir = save_dir or suggest_default_archive_dir()
    script_flags = [f'--archive-dir "{out_dir}"', "--force"]
    if since_date:
        script_flags.append(f"--since {since_date}")
    if target_mode == "contact" and contact_name:
        script_flags.append(f'--contact "{contact_name}"')
    elif target_mode == "tags" and tags:
        script_flags.append(f'--tags "{",".join(tags)}"')
    if include_groups or target_mode == "contact":
        script_flags.append("--include-groups")

    wx_flags = f'--out "{out_dir}" --skip-db'
    if not include_groups and target_mode != "contact":
        wx_flags += " --only-person"
    if since_date:
        wx_flags += f" --since {since_date}"
    if target_mode == "contact" and contact_name:
        export_hint = f'使用 wx4-chat-reader 技能导出 {target_desc} {since_desc}聊天记录到 "{out_dir}"（wx_export.py export --contact "{contact_name}" --out "{out_dir}"' + (f" --since {since_date}" if since_date else "") + "）"
    else:
        export_hint = f'使用 wx4-chat-reader 技能导出 {target_desc} {since_desc}聊天记录到 "{out_dir}"（wx_by_person.py {wx_flags}）'
    return (
        f"请{export_hint}，然后运行 crm-wechat-sync 技能中的 scripts/sync_to_crm.py {' '.join(script_flags)} "
        "将聊天记录自动归纳并归档到 CRM 共享知识库「7-客户档案」，完成后向我汇报本次同步的客户列表和知识库目录。"
    )


def _find_python_for_script() -> str:
    if not getattr(sys, "frozen", False):
        return sys.executable
    for name in ("python3", "python"):
        found = shutil.which(name)
        if found:
            return found
    wb_py_root = Path.home() / ".workbuddy" / "binaries" / "python"
    if wb_py_root.is_dir():
        for cand in wb_py_root.rglob("python*"):
            if cand.is_file() and cand.name in ("python", "python3", "python.exe"):
                return str(cand)
    return sys.executable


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

    # Step 3: Push filtered records to CRM shared Knowledge Base `7-客户档案/<微信名称>`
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
