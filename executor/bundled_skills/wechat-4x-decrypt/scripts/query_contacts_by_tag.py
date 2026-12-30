#!/usr/bin/env python3
"""query_contacts_by_tag.py -- 根据微信 4.x 通讯录「标签 + 备注」模糊匹配筛出个人联系人（纯标准库 · v1.2.4）。

原理（微信 4.0 / 4.1 Windows & macOS 通用）：
1. 在解密目录中定位 `contact/contact.db`（或 `contact.db`）；
2. 从 `contact_label` 表读取所有自定义标签：`label_id_` (或 `label_id`) -> `label_name_` (或 `label_name`)；
3. 从 `contact` 表读取联系人行（跳过已删除、群聊 `@chatroom`、公众号 `gh_*` 及系统号）：
   - 解析 `contact.extra_buffer`（Protobuf 二进制扩展字段，Field 30 存放逗号分隔的标签 ID）及明文标签列；
   - 同时读取联系人的 `remark`（微信通讯录备注）；
4. 默认从「微信通讯录标签 + 通讯录备注」中进行大小写不敏感的模糊（子串包含）匹配，例如 `--tags "抖音,保险"` 会命中：
   - 微信标签含 `抖音` / `抖音客户` / `保险咨询` 的个人联系人，或
   - 微信备注含 `抖音` / `保险`（如备注为 `张女士-抖音咨询重疾`）的个人联系人；
   绝不搜索聊天正文关键词，也绝不导出任何群聊（`@chatroom`）。

用法：
    # 查看当前微信所有标签及人数
    python scripts/query_contacts_by_tag.py --decrypted-dir decrypted --list-tags

    # 筛出微信标签名包含「抖音」或「保险顾问」关键字的个人联系人（输出 JSON 供批量导出）
    python scripts/query_contacts_by_tag.py --decrypted-dir decrypted --tags "抖音,保险顾问" --json

    # 如需仅精确匹配完整标签名，可附加 --exact
    python scripts/query_contacts_by_tag.py --decrypted-dir decrypted --tags "抖音客户" --exact --json

    # 筛出所有打有任意微信标签的联系人
    python scripts/query_contacts_by_tag.py --decrypted-dir decrypted --all-tagged --json
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sqlite3
import sys
from typing import Any

ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
SYSTEM_USERNAMES = {
    "filehelper",
    "weixin",
    "fmessage",
    "medianote",
    "floatbottle",
    "qmessage",
    "tmessage",
    "qqmail",
    "newsapp",
    "mphelper",
    "lbsapp",
    "shakeapp",
    "feedsapp",
    "voipapp",
    "voiceinputapp",
    "linkedinplugin",
    "notifymessage",
}


def open_ro(path: str) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.text_factory = lambda b: b.decode("utf-8", "replace")
    return con


def all_tables(con: sqlite3.Connection) -> list[str]:
    try:
        return [
            r[0]
            for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table','view')"
            )
        ]
    except sqlite3.Error:
        return []


def table_cols(con: sqlite3.Connection, table: str) -> list[str]:
    try:
        return [r[1] for r in con.execute(f'PRAGMA table_info("{table}")')]
    except sqlite3.Error:
        return []


def pick_col(cols: list[str], *candidates: str) -> str | None:
    low = {c.lower(): c for c in cols}
    for cand in candidates:
        if cand.lower() in low:
            return low[cand.lower()]
    return None


def find_contact_dbs(root: str) -> list[str]:
    direct = [
        os.path.join(root, "contact", "contact.db"),
        os.path.join(root, "contact.db"),
    ]
    found = [p for p in direct if os.path.isfile(p)]
    for p in sorted(glob.glob(os.path.join(root, "**", "*contact*.db"), recursive=True)):
        if os.path.isfile(p) and "fts" not in os.path.basename(p).lower() and p not in found:
            found.append(p)
    return found


def _maybe_decompress_blob(raw: bytes) -> bytes:
    if not raw or raw[:4] != ZSTD_MAGIC:
        return raw
    try:
        import zstandard  # optional

        dz = zstandard.ZstdDecompressor()
        try:
            return dz.decompress(raw, max_output_size=1 << 20)
        except Exception:
            return dz.stream_reader(raw).read()
    except Exception:
        return raw


def _read_varint(buf: bytes, pos: int) -> tuple[int, int] | tuple[None, int]:
    result = 0
    shift = 0
    n = len(buf)
    while pos < n and shift < 70:
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            return result, pos
        shift += 7
    return None, pos


def decode_protobuf_fields(blob: bytes | memoryview | None) -> dict[int, list[tuple[int, Any]]]:
    """Minimal zero-dependency Protobuf wire decoder returning {field_number: [(wire_type, value), ...]}."""
    if not blob:
        return {}
    buf = _maybe_decompress_blob(bytes(blob))
    pos = 0
    n = len(buf)
    fields: dict[int, list[tuple[int, Any]]] = {}
    while pos < n:
        tag, next_pos = _read_varint(buf, pos)
        if tag is None or tag <= 0:
            break
        pos = next_pos
        field_num = tag >> 3
        wire_type = tag & 0x07
        if field_num <= 0 or field_num > 10000:
            break
        if wire_type == 0:  # Varint
            val, pos = _read_varint(buf, pos)
            if val is None:
                break
            fields.setdefault(field_num, []).append((0, val))
        elif wire_type == 1:  # 64-bit fixed
            if pos + 8 > n:
                break
            fields.setdefault(field_num, []).append((1, buf[pos : pos + 8]))
            pos += 8
        elif wire_type == 2:  # Length-delimited
            length, pos = _read_varint(buf, pos)
            if length is None or length < 0 or pos + length > n:
                break
            fields.setdefault(field_num, []).append((2, buf[pos : pos + length]))
            pos += length
        elif wire_type == 5:  # 32-bit fixed
            if pos + 4 > n:
                break
            fields.setdefault(field_num, []).append((5, buf[pos : pos + 4]))
            pos += 4
        else:
            # Unsupported legacy group wire type (3/4) or corrupt tail
            break
    return fields


def _parse_id_tokens_from_field_entries(
    entries: list[tuple[int, Any]],
    valid_ids: set[int] | None = None,
) -> list[int]:
    ids: list[int] = []
    for wtype, val in entries:
        if wtype == 0 and isinstance(val, int):
            if valid_ids is None or val in valid_ids:
                ids.append(val)
        elif wtype == 2 and isinstance(val, (bytes, bytearray)):
            raw_b = bytes(val)
            if not raw_b:
                continue
            try:
                txt = raw_b.decode("utf-8").strip()
            except UnicodeDecodeError:
                txt = ""
            if txt and re.fullmatch(r"[,，\s]*\d+(?:[,，\s]+\d+)*[,，\s]*", txt):
                for tok in re.findall(r"\d+", txt):
                    num = int(tok)
                    if valid_ids is None or num in valid_ids:
                        ids.append(num)
            elif valid_ids:
                # Packed varints fallback
                p = 0
                packed: list[int] = []
                ok_packed = True
                while p < len(raw_b):
                    v, p = _read_varint(raw_b, p)
                    if v is None or v not in valid_ids:
                        ok_packed = False
                        break
                    packed.append(v)
                if ok_packed and packed:
                    ids.extend(packed)
    return list(dict.fromkeys(ids))


def load_label_map(con: sqlite3.Connection) -> dict[int, str]:
    """Load `{label_id: label_name}` from `contact_label` table."""
    label_map: dict[int, str] = {}
    for t in all_tables(con):
        if "label" not in t.lower():
            continue
        cols = table_cols(con, t)
        c_id = pick_col(cols, "label_id_", "label_id", "labelid", "id")
        c_name = pick_col(cols, "label_name_", "label_name", "labelname", "name")
        if not (c_id and c_name):
            continue
        try:
            for lid, lname in con.execute(f'SELECT "{c_id}", "{c_name}" FROM "{t}"'):
                if lid is None or lname is None:
                    continue
                name_str = str(lname).strip()
                if not name_str:
                    continue
                try:
                    label_map[int(lid)] = name_str
                except (TypeError, ValueError):
                    continue
        except sqlite3.Error:
            continue
    return label_map


def is_personal_contact(username: str) -> bool:
    u = (username or "").strip()
    if not u:
        return False
    low = u.lower()
    if low.endswith("@chatroom") or low.startswith("gh_") or low in SYSTEM_USERNAMES:
        return False
    if low.startswith("weixin") or low.startswith("brandsession") or low.startswith("notification_"):
        return False
    return True


def load_all_tagged_contacts(decrypted_dir: str) -> tuple[dict[int, str], list[dict[str, Any]]]:
    """Return `(label_map, contacts_with_tags)` from `contact.db` inside `decrypted_dir`."""
    dbs = find_contact_dbs(decrypted_dir)
    if not dbs:
        raise FileNotFoundError(
            f"在 {decrypted_dir} 下未找到解密后的 contact.db，请先执行解密流程。"
        )

    merged_labels: dict[int, str] = {}
    contacts_by_user: dict[str, dict[str, Any]] = {}

    for db_path in dbs:
        con = open_ro(db_path)
        try:
            label_map = load_label_map(con)
            merged_labels.update(label_map)
            valid_ids = set(label_map.keys())

            tables = all_tables(con)
            target_table = next((t for t in tables if t.lower() == "contact"), None)
            if not target_table:
                continue
            cols = table_cols(con, target_table)
            c_user = pick_col(cols, "username", "user_name")
            if not c_user:
                continue
            c_remark = pick_col(cols, "remark")
            c_nick = pick_col(cols, "nick_name", "nickname", "display_name")
            c_alias = pick_col(cols, "alias")
            c_del = pick_col(cols, "delete_flag", "is_deleted")
            c_label_txt = pick_col(cols, "label_id_list", "labelidlist", "labels")
            c_extra = pick_col(cols, "extra_buffer", "ext_buffer", "lvbuff")

            select_cols = [c_user, c_remark, c_nick, c_alias, c_del, c_label_txt, c_extra]
            present_cols = [c for c in select_cols if c]
            sql = "SELECT " + ", ".join(f'"{c}"' for c in present_cols) + f' FROM "{target_table}"'

            raw_rows: list[tuple[dict[str, Any], dict[int, list[tuple[int, Any]]]]] = []
            field30_hits = 0

            for row in con.execute(sql):
                rec = dict(zip(present_cols, row))
                uname = str(rec.get(c_user) or "").strip()
                if not is_personal_contact(uname):
                    continue
                if c_del and rec.get(c_del) not in (None, 0, "0"):
                    continue
                pb_fields = decode_protobuf_fields(rec.get(c_extra)) if c_extra and rec.get(c_extra) else {}
                if 30 in pb_fields and _parse_id_tokens_from_field_entries(pb_fields[30], valid_ids):
                    field30_hits += 1
                raw_rows.append((rec, pb_fields))

            # Auto-calibrate candidate protobuf field ONLY if Field 30 had 0 hits across the table
            chosen_pb_field = 30
            if field30_hits == 0 and valid_ids:
                candidate_scores: dict[int, int] = {}
                for _, pb_fields in raw_rows:
                    for fnum, entries in pb_fields.items():
                        for wtype, val in entries:
                            if wtype == 2 and isinstance(val, (bytes, bytearray)):
                                try:
                                    s = bytes(val).decode("utf-8").strip()
                                except UnicodeDecodeError:
                                    continue
                                if re.fullmatch(r",?\d+(?:,\d+)+,?", s):
                                    nums = [int(x) for x in re.findall(r"\d+", s)]
                                    if nums and all(x in valid_ids for x in nums):
                                        candidate_scores[fnum] = candidate_scores.get(fnum, 0) + 3
                if candidate_scores:
                    chosen_pb_field = max(candidate_scores.items(), key=lambda kv: kv[1])[0]

            for rec, pb_fields in raw_rows:
                uname = str(rec.get(c_user) or "").strip()
                label_ids: list[int] = []
                if c_label_txt and rec.get(c_label_txt):
                    for tok in re.findall(r"\d+", str(rec.get(c_label_txt))):
                        num = int(tok)
                        if num in valid_ids:
                            label_ids.append(num)
                if chosen_pb_field in pb_fields:
                    label_ids.extend(
                        _parse_id_tokens_from_field_entries(pb_fields[chosen_pb_field], valid_ids)
                    )
                label_ids = list(dict.fromkeys(label_ids))
                tag_names = [label_map[i] for i in label_ids if i in label_map]
                remark = str(rec.get(c_remark) or "").strip() if c_remark else ""
                nick = str(rec.get(c_nick) or "").strip() if c_nick else ""
                alias = str(rec.get(c_alias) or "").strip() if c_alias else ""
                display_name = remark or nick or alias or uname

                contacts_by_user[uname] = {
                    "username": uname,
                    "display_name": display_name,
                    "remark": remark,
                    "nick_name": nick,
                    "alias": alias,
                    "label_ids": label_ids,
                    "all_tags": tag_names,
                }
        finally:
            con.close()

    return merged_labels, list(contacts_by_user.values())


def get_contact_meta_for_session(decrypted_dir: str, session_username: str) -> dict[str, Any]:
    """Return `{'tags': [...], 'remark': '...'}` for a personal contact session."""
    target = (session_username or "").strip()
    if not target or not is_personal_contact(target):
        return {"tags": [], "remark": ""}
    try:
        _, contacts = load_all_tagged_contacts(decrypted_dir)
    except Exception:
        return {"tags": [], "remark": ""}
    for c in contacts:
        if c["username"] == target:
            return {
                "tags": list(c.get("all_tags") or []),
                "remark": str(c.get("remark") or "").strip(),
            }
    return {"tags": [], "remark": ""}


def get_tags_for_session(decrypted_dir: str, session_username: str) -> list[str]:
    """Convenience helper used by `export_chat.py` to auto-embed a contact's WeChat tags."""
    return list(get_contact_meta_for_session(decrypted_dir, session_username).get("tags") or [])


def parse_tag_arg(raw: str) -> list[str]:
    return [t.strip() for t in re.split(r"[,，、;；\n]+", raw or "") if t.strip()]


def main() -> int:
    ap = argparse.ArgumentParser(
        description="根据微信 4.x 通讯录「标签 + 备注」模糊匹配筛出个人联系人（不搜聊天正文、不导群聊）"
    )
    ap.add_argument("--decrypted-dir", required=True, help="解密后的数据库目录（含 contact/contact.db）")
    ap.add_argument(
        "--tags",
        default="",
        help="目标关键字，多个用逗号分隔（默认从微信通讯录『标签 + 备注』模糊包含匹配；严格不搜聊天正文，不导群聊）",
    )
    ap.add_argument(
        "--tags-only",
        action="store_true",
        help="仅匹配微信通讯录标签（不匹配通讯录备注）",
    )
    ap.add_argument(
        "--exact",
        action="store_true",
        help="改用完全一致匹配（默认模糊包含匹配）",
    )
    ap.add_argument("--all-tagged", action="store_true", help="列出所有打有任意微信通讯录标签（或填写了备注）的个人联系人")
    ap.add_argument("--list-tags", action="store_true", help="列出当前微信通讯录全部自定义标签及对应人数")
    ap.add_argument("--json", action="store_true", help="以 JSON 输出结果（供自动化批量导出使用）")
    args = ap.parse_args()

    try:
        label_map, contacts = load_all_tagged_contacts(args.decrypted_dir)
    except FileNotFoundError as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"[NG] {exc}", file=sys.stderr)
        return 1

    tag_counts: dict[str, int] = {name: 0 for name in label_map.values()}
    for c in contacts:
        for tname in c["all_tags"]:
            tag_counts[tname] = tag_counts.get(tname, 0) + 1

    if args.list_tags:
        summary = [
            {"label_id": lid, "tag": name, "contact_count": tag_counts.get(name, 0)}
            for lid, name in sorted(label_map.items(), key=lambda kv: kv[0])
        ]
        if args.json:
            print(json.dumps({"ok": True, "total_tags": len(summary), "tags": summary}, ensure_ascii=False, indent=2))
        else:
            print(f"微信通讯录共 {len(summary)} 个标签：")
            for item in summary:
                print(f"  - [{item['label_id']}] {item['tag']}（{item['contact_count']} 人）")
        return 0

    wanted = parse_tag_arg(args.tags)
    if not wanted and not args.all_tagged:
        ap.error("请通过 --tags 指定至少一个标签/备注关键字，或传 --all-tagged / --list-tags")

    include_remark = not args.tags_only
    match_mode = "exact" if args.exact else "fuzzy_tag_and_remark" if include_remark else "contains"
    wanted_pairs = [(w, w.strip().lower()) for w in wanted if w.strip()]

    _group_src_re = re.compile(r'(?:来自)?群聊\s*["“「『\'](.*?)["”」』\']\s*(?:的|中的)?')

    def _strip_group_source(remark: str) -> str:
        """Drop WeChat auto source annotations like `群聊"XX VIP群"的小王` so group names never hit remark keywords."""
        return _group_src_re.sub(' ', remark or '').strip()

    def _text_matches(candidate: str, kw_low: str) -> bool:
        c_low = candidate.strip().lower()
        if not c_low:
            return False
        return (c_low == kw_low) if args.exact else (kw_low in c_low)

    matched_label_names = (
        [
            lname
            for lname in label_map.values()
            if any(_text_matches(lname, w_low) for _, w_low in wanted_pairs)
        ]
        if wanted_pairs
        else list(label_map.values())
    )

    matched_contacts: list[dict[str, Any]] = []
    for c in contacts:
        ctags = list(c["all_tags"])
        cremark = str(c.get("remark") or "").strip()
        cremark_match = _strip_group_source(cremark)
        if not ctags and not (include_remark and cremark_match):
            continue
        match_sources: list[str] = []
        remark_kw_hits: list[str] = []
        if args.all_tagged and not wanted_pairs:
            tag_hits = list(ctags)
            if tag_hits:
                match_sources.append("tag")
            elif include_remark and cremark:
                match_sources.append("remark")
            if not match_sources:
                continue
            hit_keywords: list[str] = []
        else:
            tag_hits = [
                t for t in ctags
                if any(_text_matches(t, w_low) for _, w_low in wanted_pairs)
            ]
            if tag_hits:
                match_sources.append("tag")
            if include_remark and cremark_match:
                remark_kw_hits = [
                    w_orig for w_orig, w_low in wanted_pairs
                    if _text_matches(cremark_match, w_low)
                ]
                if remark_kw_hits:
                    match_sources.append("remark")
            if not match_sources:
                continue
            hit_keywords = list(dict.fromkeys([
                *[w_orig for w_orig, w_low in wanted_pairs if any(_text_matches(t, w_low) for t in tag_hits)],
                *remark_kw_hits,
            ]))

        matched_contacts.append(
            {
                "username": c["username"],
                "display_name": c["display_name"],
                "remark": cremark,
                "nick_name": c["nick_name"],
                "alias": c["alias"],
                "matched_tags": tag_hits,
                "matched_remark_keywords": remark_kw_hits,
                "match_sources": match_sources,
                "matched_keywords": hit_keywords,
                "all_tags": ctags,
            }
        )

    matched_contacts.sort(key=lambda x: (x["display_name"], x["username"]))

    # Detect exact duplicate display names across different WeChat contacts and assign safe export folder names
    name_buckets: dict[str, list[dict[str, Any]]] = {}
    for item in matched_contacts:
        name_buckets.setdefault(item["display_name"].strip().lower(), []).append(item)
    duplicate_display_names: list[dict[str, Any]] = []
    for _, bucket in name_buckets.items():
        if len(bucket) > 1:
            duplicate_display_names.append({
                "display_name": bucket[0]["display_name"],
                "count": len(bucket),
                "usernames": [b["username"] for b in bucket],
            })
            for b in bucket:
                suf = b["username"][-6:] if len(b["username"]) >= 6 else b["username"]
                b["export_folder_name"] = f"{b['display_name']}-{suf}"
                b["is_duplicate_name"] = True
        else:
            bucket[0]["export_folder_name"] = bucket[0]["display_name"]
            bucket[0]["is_duplicate_name"] = False

    if args.json:
        print(
            json.dumps(
                {
                    "ok": True,
                    "match_mode": match_mode,
                    "requested_tags": wanted,
                    "matched_labels": matched_label_names,
                    "available_tags": list(label_map.values()),
                    "count": len(matched_contacts),
                    "duplicate_display_names": duplicate_display_names,
                    "contacts": matched_contacts,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        if wanted:
            scope_zh = "标签" if args.tags_only else "标签+备注"
            mode_zh = "精确匹配" if args.exact else "模糊匹配"
            scope_label = f"{scope_zh}{mode_zh}「{'、'.join(wanted)}」"
        else:
            scope_label = "任意微信标签/备注"
        print(f"按微信通讯录{scope_label}命中 {len(matched_contacts)} 位个人联系人：")
        for c in matched_contacts:
            dup_flag = " [⚠️重名联系人]" if c.get("is_duplicate_name") else ""
            rem_txt = f" | 微信备注: {c['remark']}" if c.get("remark") else ""
            print(
                f"  - {c['display_name']}{dup_flag} ({c['username']}) | 命中标签: {', '.join(c['matched_tags']) or '-'}{rem_txt} | 全部微信标签: {', '.join(c['all_tags']) or '-'}"
            )
        if duplicate_display_names:
            dup_names = "、".join(d["display_name"] for d in duplicate_display_names)
            print(f"[提示] 检测到完全重名的微信联系人：{dup_names}，导出时建议使用 export_folder_name 区分目录。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
