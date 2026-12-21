#!/usr/bin/env python3
"""msg_shards.py — 读取单个会话在「全部」message_N.db 分片中的消息（纯标准库）。

微信 4.x 会把同一会话的消息按时间写进多个分片库（message_0.db ... message_N.db），
每个分片各有一张 `Msg_<md5(username)>` 表和一张独立的 `Name2Id` 表：
  * local_id 只在分片内唯一（不同分片会重复），所以全局唯一键用 `<分片文件名>:<local_id>`；
  * real_sender_id 必须用「同一分片」的 Name2Id.rowid 解析。
只读第一个命中的分片会漏掉其余分片里的消息（实测：近期消息全部在最新分片里）。
"""
from __future__ import annotations

import glob
import hashlib
import os
import sqlite3
from typing import Any


def _open_ro(path: str) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.text_factory = lambda b: b.decode("utf-8", "replace")
    return con


def _load_name2id(con: sqlite3.Connection) -> dict[int, str]:
    out: dict[int, str] = {}
    try:
        cols = [c[1] for c in con.execute('PRAGMA table_info("Name2Id")')]
        name_col = next((c for c in cols if c.lower() in ("user_name", "username", "name")), None)
        if name_col:
            for row in con.execute(f'SELECT rowid,"{name_col}" FROM Name2Id'):
                out[int(row[0])] = row[1]
    except sqlite3.Error:
        pass
    return out


def find_session_shards(root: str, session: str) -> list[tuple[str, str]]:
    """Return every `(db_path, table)` containing `Msg_<md5(session)>`, in natural shard order."""
    want = "Msg_" + hashlib.md5(session.encode()).hexdigest()
    hits: list[tuple[str, str]] = []
    for p in sorted(glob.glob(os.path.join(root, "**", "*.db"), recursive=True)):
        try:
            con = _open_ro(p)
            row = con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (want,)
            ).fetchone()
            con.close()
            if row:
                hits.append((p, want))
        except sqlite3.Error:
            continue
    return hits


def message_key(db_path: str, local_id: Any) -> str:
    """Globally unique message key across shards (`message_14.db:26`)."""
    return f"{os.path.basename(db_path)}:{local_id}"


def load_session_messages(
    root: str,
    session: str,
    *,
    where_sql: str = "",
    t_from: int | None = None,
    t_to: int | None = None,
) -> list[dict[str, Any]]:
    """Merge a session's messages from ALL shards, sorted by (create_time, sort_seq).

    Each item: {key, lid, ts, lt, sender, mc, ct, shard}
    `sender` is the resolved username (via the SAME shard's Name2Id).
    """
    out: list[dict[str, Any]] = []
    for db_path, table in find_session_shards(root, session):
        con = _open_ro(db_path)
        try:
            id2name = _load_name2id(con)
            cols = [c[1] for c in con.execute(f'PRAGMA table_info("{table}")')]
            has_seq = "sort_seq" in cols
            has_ct = "WCDB_CT_message_content" in cols
            sql = (
                f'SELECT local_id, create_time, local_type, real_sender_id, message_content, '
                f'{"WCDB_CT_message_content" if has_ct else "0"}, {"sort_seq" if has_seq else "0"} '
                f'FROM "{table}"'
            )
            conds = []
            if where_sql:
                conds.append(f"({where_sql})")
            if t_from is not None:
                conds.append(f"create_time >= {int(t_from)}")
            if t_to is not None:
                conds.append(f"create_time <= {int(t_to)}")
            if conds:
                sql += " WHERE " + " AND ".join(conds)
            for lid, ts, lt, sid, mc, ct, seq in con.execute(sql):
                out.append({
                    "key": message_key(db_path, lid),
                    "lid": lid,
                    "ts": int(ts or 0),
                    "lt": int(lt or 0),
                    "sender": id2name.get(sid, ""),
                    "mc": mc,
                    "ct": ct,
                    "seq": seq or 0,
                    "shard": os.path.basename(db_path),
                })
        except sqlite3.Error:
            pass
        finally:
            con.close()
    out.sort(key=lambda m: (m["ts"], m["seq"]))
    return out
