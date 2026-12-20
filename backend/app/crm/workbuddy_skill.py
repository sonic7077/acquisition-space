"""Generate downloadable WorkBuddy Skill package (`crm-wechat-sync`) for local WeChat -> CRM sync."""
from __future__ import annotations

import io
import json
import zipfile


def build_workbuddy_skill_zip(
    *,
    server_url: str,
    token_prefix: str = '',
    sync_token: str | None = None,
) -> bytes:
    """Build a ready-to-install WorkBuddy Skill ZIP (`crm-wechat-sync/`)."""
    clean_url = (server_url or 'http://127.0.0.1:8787').rstrip('/')
    token_placeholder = sync_token or (f'<{token_prefix}...请粘贴您在CRM中生成的完整同步密钥>' if token_prefix else '<请粘贴您在CRM微信同步中心生成的同步密钥>')

    skill_md = f"""---
name: crm-wechat-sync
display_name: 微信聊天记录同步至CRM知识库
display_name_en: WeChat Chat Sync to CRM Knowledge Base
description: 配合本地 wx4-chat-reader 导出本机微信 4.x 单聊记录，增量推送到「客户关系管理系统（CRM）」，自动筛选业务相关客户、按微信名称归档到共享知识库「7-客户档案/<微信名称>」并生成 AI 跟进摘要。支持 WorkBuddy 定时自动化任务每日自动运行 1-3 次。
version: 1.0.0
---

# 微信聊天记录同步至 CRM 知识库（WorkBuddy 联动技能）

## 适用场景

当用户说：
- 「把今天的微信客户聊天记录同步到 CRM 知识库」
- 「帮我跑一次微信聊天归纳并更新客户档案」
- 或在 WorkBuddy 中配置**每天定时自动执行 1~3 次**的自动化任务时使用。

## 工作链路（两步联动）

1. **导出本地微信聊天记录**：优先调用本机已安装的 `wx4-chat-reader`（Windows + 微信 4.x）增量导出个人单聊到固定目录（例如 `D:\\wx_archive`）：
   ```powershell
   & $PY "$env:USERPROFILE\\.workbuddy\\skills\\wx4-chat-reader\\scripts\\wx_by_person.py" --out "D:\\wx_archive" --only-person --since <YYYY-MM-DD> --skip-db
   ```
   > 若用户已手动将聊天记录（`.md` / `.txt` / `.csv`）整理到任意本地目录，可直接跳过第 1 步进入第 2 步。

2. **增量推送到 CRM 并触发 AI 归纳与知识库归档**：
   ```bash
   python scripts/sync_to_crm.py --archive-dir "D:\\wx_archive" --config config.json
   ```
   或直接传参：
   ```bash
   python scripts/sync_to_crm.py \\
     --archive-dir "D:\\wx_archive" \\
     --server "{clean_url}" \\
     --token "<您的CRM同步密钥>"
   ```

## 脚本特性

- **零第三方依赖**：仅使用 Python 3.9+ 标准库（`urllib`、`json`、`hashlib`、`pathlib`），无需额外 `pip install`。
- **内容哈希增量去重**：本地记录 `~/.crm_wechat_sync/state.json`，仅推送新增或有新聊天内容的联系人，不重复上传、不删除任何本地文件。
- **自动按微信名称归档**：服务端自动执行三步加工：
  1. 结合知识库 `1-老板说明书` 或微信标签筛选业务相关客户；
  2. 在共享知识库末尾主目录 **`7-客户档案`** 下自动按微信名称建立/复用 **`7-客户档案/<微信名称>`** 并写入聊天归纳与原文归档；
  3. 提炼结论性跟进摘要、需求、体况线索与下次跟进时间，送入 CRM「AI 检阅审批」队列。

## 在 WorkBuddy 中配置定时自动同步

1. 将本文件夹解压至 WorkBuddy 技能目录：
   - Windows: `C:\\Users\\<用户名>\\.workbuddy\\skills\\crm-wechat-sync\\`
   - macOS: `~/.workbuddy/skills/crm-wechat-sync/`
2. 将 `config.example.json` 复制为 `config.json`，填入您的 `sync_token` 与本地导出目录 `archive_dir`。
3. 在 WorkBuddy 桌面端「自动化 / 定时任务」中新建任务（建议每天中午 12:30、晚上 22:30 各运行一次），指令写：
   > 先使用 wx4-chat-reader 仅导出最近 2 天的个人微信聊天到 D:\\wx_archive（加 --only-person --skip-db），然后运行 crm-wechat-sync 技能中的 scripts/sync_to_crm.py 同步至 CRM 知识库，并汇报本次新增客户数和待检阅条数。

## 安全与隐私边界

- 仅同步用户本机授权导出的聊天记录，绝不读取他人账号。
- 同步密钥仅用于向用户本人所属 CRM 账号推送，可在 CRM「微信与 WorkBuddy 同步」页面随时重置作废。
"""

    sync_script = r'''#!/usr/bin/env python3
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


def collect_conversations(archive_dir: Path, *, include_groups: bool = False, max_contacts: int = 100) -> list[dict]:
    scan_root = (archive_dir / "个人") if (not include_groups and (archive_dir / "个人").is_dir()) else archive_dir
    by_contact: dict[str, dict] = {}
    for fp in sorted(scan_root.rglob("*")):
        if not fp.is_file():
            continue
        if fp.suffix.lower() not in SUPPORTED_EXTS or fp.name.lower() in IGNORED_FILES:
            continue
        rel_str = fp.relative_to(archive_dir).as_posix()
        if not include_groups and any(seg in ("群聊", "公众号", "系统", "系统消息") for seg in fp.relative_to(archive_dir).parts):
            continue
        raw = fp.read_bytes()
        if not raw or len(raw) > 10 * 1024 * 1024:
            continue
        text = decode_bytes(raw).strip()
        if not text:
            continue
        contact = infer_contact_name(archive_dir, fp)
        key = contact.lower()
        prev = by_contact.get(key)
        is_md = fp.suffix.lower() == ".md"
        if prev and (prev["_is_md"] and not is_md):
            continue
        if prev and (prev["_is_md"] == is_md) and len(prev["raw_text"]) >= len(text):
            continue
        digest = hashlib.sha256(f"{contact}\n{text}".encode("utf-8")).hexdigest()
        by_contact[key] = {
            "wechat_name": contact,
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
    parser.add_argument("--server", help="CRM 服务地址，例如 http://127.0.0.1:8787")
    parser.add_argument("--token", help="CRM 微信同步密钥（X-CRM-Sync-Token）")
    parser.add_argument("--include-groups", action="store_true", help="同时包含群聊记录")
    parser.add_argument("--force", action="store_true", help="忽略本地增量游标，强制重推")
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

    explicit_target = False
    if args.file:
        fp = Path(args.file).expanduser()
        if not fp.exists() or not fp.is_file():
            print(json.dumps({"ok": False, "error": f"文件不存在：{fp}"}, ensure_ascii=False))
            return 1
        text = decode_bytes(fp.read_bytes()).strip()
        contact = (args.wechat_name or fp.stem).strip() or "微信客户"
        digest = hashlib.sha256(f"{contact}\n{text}".encode("utf-8")).hexdigest()
        all_items = [{
            "wechat_name": contact,
            "raw_text": text[:150000],
            "file_name": fp.name,
            "content_hash": digest,
        }]
        explicit_target = True
    else:
        archive_dir = Path(args.archive_dir or cfg.get("archive_dir") or "").expanduser()
        if not archive_dir.exists() or not archive_dir.is_dir():
            print(json.dumps({"ok": False, "error": f"导出目录不存在：{archive_dir}"}, ensure_ascii=False))
            return 1
        all_items = collect_conversations(archive_dir, include_groups=args.include_groups)
        if args.contact:
            kw = args.contact.strip().lower()
            all_items = [c for c in all_items if kw in c["wechat_name"].lower()]
            explicit_target = True
            if not all_items:
                print(json.dumps({"ok": False, "error": f"在 {archive_dir} 中未找到名称包含「{args.contact}」的会话"}, ensure_ascii=False))
                return 1

    state = load_state()
    pushed_hashes: dict = state.get("hashes", {})
    pending = [c for c in all_items if args.force or pushed_hashes.get(c["wechat_name"]) != c["content_hash"]]

    if not pending:
        print(json.dumps({
            "ok": True,
            "scanned": len(all_items),
            "pushed": 0,
            "message": "所有联系人聊天记录均已是最新，无需重复同步",
        }, ensure_ascii=False))
        return 0

    totals = {"scanned": len(all_items), "pushed": 0, "matched": 0, "kb_docs": 0, "review_items": 0, "skipped_irrelevant": 0}
    batch_size = max(1, min(30, args.batch_size))
    for i in range(0, len(pending), batch_size):
        chunk = pending[i:i + batch_size]
        res = push_batch(server, token, chunk, force=args.force, skip_filter=explicit_target)
        totals["pushed"] += len(chunk)
        totals["matched"] += int(res.get("business_matched", 0))
        totals["kb_docs"] += int(res.get("kb_docs_written", 0))
        totals["review_items"] += int(res.get("review_items_created", 0))
        totals["skipped_irrelevant"] += int(res.get("skipped_irrelevant", 0))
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

    config_example = json.dumps(
        {
            'server_url': clean_url,
            'sync_token': token_placeholder,
            'archive_dir': 'D:\\wx_archive',
            'notes': '请将本文件复制为 config.json，并将 sync_token 替换为您在 CRM「微信与WorkBuddy同步」页面生成的密钥。',
        },
        ensure_ascii=False,
        indent=2,
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('crm-wechat-sync/SKILL.md', skill_md.encode('utf-8'))
        zf.writestr('crm-wechat-sync/scripts/sync_to_crm.py', sync_script.encode('utf-8'))
        zf.writestr('crm-wechat-sync/config.example.json', config_example.encode('utf-8'))
    return buf.getvalue()
