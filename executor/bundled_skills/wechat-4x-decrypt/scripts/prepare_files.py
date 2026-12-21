#!/usr/bin/env python3
"""聊天往来文件提取（prepare_files.py）：定位会话中互发的文件消息 -> 从 xwechat_files/<账号>/msg/file/<YYYY-MM>/ 匹配原文件 -> 拷贝至 <out-dir>/files/ 并写 manifest.json。

原理（微信 4.x Windows / macOS 通用）：
  * 文件消息：(local_type & 0xFFFFFFFF) == 49 且 (local_type >> 32) == 6
  * 消息 XML 中包含 <title>原文件名</title>、<totallen>字节数</totallen>、<md5>文件md5</md5>
  * 本地缓存原文件（明文未加密）位于：<微信数据根>/xwechat_files/<账号>/msg/file/<YYYY-MM>/
  * 拷贝至：<out-dir>/files/<YYYYMMDD_HHMMSS>_<我|对方>_<安全文件名>
  * 产出：<out-dir>/files/manifest.json（供 export_chat.py 内嵌链接及 CRM 自动归档至 7-客户档案）
"""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import hashlib
import html
import json
import os
import re
import shutil
import sqlite3
import sys

try:
    import zstandard
    DZ = zstandard.ZstdDecompressor()
except ImportError:
    DZ = None

ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)


def open_ro(path: str) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.text_factory = lambda b: b.decode("utf-8", "replace")
    return con


def find_msg_table(root: str, session: str):
    want = "Msg_" + hashlib.md5(session.encode()).hexdigest()
    for p in sorted(glob.glob(os.path.join(root, "**", "*.db"), recursive=True)):
        try:
            con = open_ro(p)
            row = con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (want,)
            ).fetchone()
            con.close()
            if row:
                return p, want
        except sqlite3.Error:
            continue
    return None, None


def load_name2id(db_path: str) -> dict[int, str]:
    con = open_ro(db_path)
    out: dict[int, str] = {}
    try:
        cols = [c[1] for c in con.execute('PRAGMA table_info("Name2Id")')]
        name_col = next((c for c in cols if c.lower() in ("user_name", "username", "name")), None)
        if name_col:
            for row in con.execute(f'SELECT rowid,"{name_col}" FROM Name2Id'):
                out[int(row[0])] = row[1]
    except sqlite3.Error:
        pass
    con.close()
    return out


def decompress(v, ct) -> str:
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    raw = bytes(v)
    if (ct == 4 or raw[:4] == ZSTD_MAGIC) and DZ is not None:
        try:
            return DZ.decompress(raw, max_output_size=1 << 22).decode("utf-8", "replace")
        except Exception:
            try:
                return DZ.stream_reader(raw).read().decode("utf-8", "replace")
            except Exception:
                return ""
    return raw.decode("utf-8", "replace")


def pick_xml(xml: str, *names: str) -> str:
    for n in names:
        m = re.search(rf"<{n}>\s*(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?\s*</{n}>", xml, re.S)
        if m and m.group(1).strip():
            return html.unescape(m.group(1)).strip()
        m2 = re.search(rf'{n}\s*=\s*"([^"]*)"', xml)
        if m2 and m2.group(1).strip():
            return html.unescape(m2.group(1)).strip()
    return ""


def _clean_wxid(name: str) -> str:
    name = (name or "").rstrip("/\\")
    m = re.match(r"^(.+)_[0-9a-fA-F]{4,16}$", name)
    return m.group(1) if m else name


def find_file_dirs(wechat_root: str = "", self_wxid: str = "") -> list[tuple[str, str]]:
    """Locate `(<account_dir>/msg/file, <self_wxid>)` directories across WeChat 4.x data roots."""
    roots: list[str] = []
    if wechat_root:
        roots = [os.path.expanduser(wechat_root)]
    else:
        try:
            import find_wechat
            roots = list(find_wechat.data_roots())
        except Exception:
            roots = []
        fallbacks = (
            (
                "~/Library/Containers/com.tencent.xinWeChat/Data/Documents",
                "~/Library/Containers/com.tencent.xinWeChat/Data/Library/Application Support/com.tencent.xinWeChat",
                "~/Documents",
            )
            if sys.platform == "darwin"
            else (r"D:\WeChat\信息存储", "~/Documents")
        )
        for d in fallbacks:
            ed = os.path.expanduser(d)
            if os.path.isdir(ed) and ed not in roots:
                roots.append(ed)

    clean_self = _clean_wxid(self_wxid) if self_wxid else ""
    found: list[tuple[str, str]] = []
    seen = set()
    for r in roots:
        for acc in sorted(glob.glob(os.path.join(r, "xwechat_files", "*"))):
            acc_wxid = _clean_wxid(os.path.basename(acc))
            if clean_self and acc_wxid != clean_self:
                continue
            for cand in (os.path.join(acc, "msg", "file"), os.path.join(acc, "FileStorage", "File")):
                if os.path.isdir(cand) and cand not in seen:
                    seen.add(cand)
                    found.append((cand, acc_wxid))
    return found


def safe_filename(name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", (name or "").strip())
    return cleaned[:100] or "attachment.bin"


def file_md5(path: str) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest().lower()


def main() -> int:
    ap = argparse.ArgumentParser(description="提取微信 4.x 会话中互发的本地缓存文件（PDF/Office/图片等）")
    ap.add_argument("--decrypted-dir", required=True)
    ap.add_argument("--session", required=True, help="会话 username（wxid）")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--self-wxid", default="", help="我的 wxid（可选，自动识别）")
    ap.add_argument("--wechat-root", default="", help="含 xwechat_files 的根目录（可选）")
    ap.add_argument("--since", default="", help="起始日期 YYYY-MM-DD（可选）")
    ap.add_argument("--until", default="", help="结束日期 YYYY-MM-DD（可选）")
    args = ap.parse_args()

    db, table = find_msg_table(args.decrypted_dir, args.session)
    if not db:
        print(f"[NG] 找不到会话表: {args.session}")
        return 1

    t_from = int(dt.datetime.strptime(args.since, "%Y-%m-%d").timestamp()) if args.since else None
    t_to = (
        int(dt.datetime.strptime(args.until, "%Y-%m-%d").replace(hour=23, minute=59, second=59).timestamp())
        if args.until
        else None
    )

    file_dirs = find_file_dirs(args.wechat_root, args.self_wxid)
    inferred_self = _clean_wxid(args.self_wxid) or (file_dirs[0][1] if file_dirs else "")

    # Index all local cached files under `msg/file/**`
    candidates_by_size: dict[int, list[str]] = {}
    candidates_by_name: dict[str, list[str]] = {}
    all_cached_files: list[str] = []
    for fdir, _ in file_dirs:
        for root_d, _, fnames in os.walk(fdir):
            for fn in fnames:
                if fn.startswith("."):
                    continue
                full_p = os.path.join(root_d, fn)
                try:
                    sz = os.path.getsize(full_p)
                except OSError:
                    continue
                if sz <= 0:
                    continue
                all_cached_files.append(full_p)
                candidates_by_size.setdefault(sz, []).append(full_p)
                candidates_by_name.setdefault(fn.lower(), []).append(full_p)

    id2name = load_name2id(db)
    con = open_ro(db)
    rows = con.execute(
        f'SELECT local_id, create_time, local_type, real_sender_id, message_content, '
        f'WCDB_CT_message_content FROM "{table}" ORDER BY create_time, sort_seq'
    ).fetchall()
    con.close()

    out_files_dir = os.path.join(args.out_dir, "files")
    os.makedirs(out_files_dir, exist_ok=True)

    manifest_files: dict[str, dict] = {}
    total_file_msgs = 0
    exported_count = 0
    md5_cache: dict[str, str] = {}

    def _get_md5(p: str) -> str:
        if p not in md5_cache:
            try:
                md5_cache[p] = file_md5(p)
            except OSError:
                md5_cache[p] = ""
        return md5_cache[p]

    for lid, ts, lt, sid, mc, ct in rows:
        if t_from is not None and ts < t_from:
            continue
        if t_to is not None and ts > t_to:
            continue
        base = lt & 0xFFFFFFFF
        sub = lt >> 32
        if not (base == 49 and sub == 6):
            continue
        total_file_msgs += 1
        xml = decompress(mc, ct)
        title = pick_xml(xml, "title", "filename") or f"file_{lid}"
        want_md5 = pick_xml(xml, "md5").lower()
        try:
            want_len = int(pick_xml(xml, "totallen") or 0)
        except ValueError:
            want_len = 0

        matched_src = None
        if want_len > 0 and want_len in candidates_by_size:
            same_sz = candidates_by_size[want_len]
            if want_md5:
                for cand in same_sz:
                    if _get_md5(cand) == want_md5:
                        matched_src = cand
                        break
            if not matched_src:
                # Match by stem prefix (handles WeChat duplicate suffix like `方案(1).pdf`)
                stem_low = os.path.splitext(title)[0].lower()
                for cand in same_sz:
                    if os.path.basename(cand).lower().startswith(stem_low):
                        matched_src = cand
                        break
            if not matched_src and len(same_sz) == 1:
                matched_src = same_sz[0]

        if not matched_src and title.lower() in candidates_by_name:
            cands = candidates_by_name[title.lower()]
            if want_md5:
                matched_src = next((c for c in cands if _get_md5(c) == want_md5), None)
            if not matched_src:
                matched_src = cands[-1]

        if not matched_src and want_md5:
            for cand in all_cached_files:
                if _get_md5(cand) == want_md5:
                    matched_src = cand
                    break

        if not matched_src:
            continue

        sender_wxid = id2name.get(sid, "")
        who = "我" if (inferred_self and sender_wxid == inferred_self) else "对方"
        ts_prefix = dt.datetime.fromtimestamp(ts).strftime("%Y%m%d_%H%M%S")
        dest_name = f"{ts_prefix}_{who}_{safe_filename(title)}"
        dest_path = os.path.join(out_files_dir, dest_name)
        try:
            shutil.copy2(matched_src, dest_path)
            exported_count += 1
            manifest_files[str(lid)] = {
                "file": dest_name,
                "orig_name": title,
                "sender": who,
                "time": dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S"),
                "bytes": os.path.getsize(dest_path),
            }
        except OSError:
            continue

    manifest = {
        "files": manifest_files,
        "stats": {
            "file_msgs": total_file_msgs,
            "exported": exported_count,
            "no_local_cache": total_file_msgs - exported_count,
        },
    }
    with open(os.path.join(out_files_dir, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)

    print(
        f"文件消息: {total_file_msgs} | 已导出原件: {exported_count} | 本地未下载缓存: {total_file_msgs - exported_count}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
